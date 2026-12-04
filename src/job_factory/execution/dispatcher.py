"""Application Dispatcher: enforces HITL approval + StealthGuard before any delivery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from job_factory.core.config import FactorySettings, load_master_profile
from job_factory.core.db import ApplicationRecord, Database, DocumentRecord, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.core.stealth import StealthGuard
from job_factory.execution.channel import ChannelEvaluator
from job_factory.execution.gmail_client import GmailClient


@dataclass(frozen=True)
class DispatchResult:
    job_id: int
    channel: str
    mode: str  # gmail_draft | gmail_sent | dry_run | assisted_pack | ats_manifest
    artifact_path: str
    notes: str


class ApprovalRequiredError(PermissionError):
    """Raised when attempting to dispatch a job that has not been approved by the human."""


class ApplicationDispatcher:
    """Executes approved job applications safely via Email, ATS manifest, or Assisted Pack."""

    def __init__(
        self,
        db: Database,
        stealth_guard: StealthGuard,
        gmail_client: GmailClient | None = None,
        channel_evaluator: ChannelEvaluator | None = None,
    ) -> None:
        self.db = db
        self.stealth_guard = stealth_guard
        self.gmail_client = gmail_client or GmailClient()
        self.channel_evaluator = channel_evaluator or ChannelEvaluator()

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> ApplicationDispatcher:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        guard = StealthGuard.from_yaml(cfg.stealth_blocklist_path)
        return cls(db=db, stealth_guard=guard, gmail_client=GmailClient(cfg))

    def approve_job(self, job_id: int, *, comment: str = "Approved by human") -> JobRecord:
        with self.db.session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found.")
            self.db.transition_job(
                session,
                job,
                JobStatus.APPROVED,
                actor="human",
                action="approve_apply",
                comment=comment,
            )
            session.commit()
            return job

    def skip_job(self, job_id: int, *, comment: str = "Skipped by human") -> JobRecord:
        with self.db.session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found.")
            self.db.transition_job(
                session,
                job,
                JobStatus.SKIPPED,
                actor="human",
                action="skip",
                comment=comment,
            )
            session.commit()
            return job

    def mark_submitted(self, job_id: int, *, comment: str = "Submitted by human") -> JobRecord:
        """Human confirms a prepared draft / apply pack was actually sent or submitted."""
        with self.db.session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found.")
            if job.status != JobStatus.READY_TO_SUBMIT.value:
                raise ValueError(f"Job #{job_id} is '{job.status}', expected 'ready_to_submit'.")
            app_rec = (
                session.query(ApplicationRecord)
                .filter_by(job_id=job.id)
                .order_by(ApplicationRecord.id.desc())
                .first()
            )
            if app_rec is not None and app_rec.submitted_at is None:
                app_rec.submitted_at = datetime.now(UTC)
            self.db.transition_job(
                session,
                job,
                JobStatus.APPLIED,
                actor="human",
                action="mark_submitted",
                comment=comment,
            )
            session.commit()
            return job

    def dispatch(
        self,
        job_id: int,
        *,
        send_email_live: bool = False,
        dry_run: bool = False,
        output_root: Path = Path("data/outputs/applications"),
    ) -> DispatchResult:
        with self.db.session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found.")

            # Hard HITL guardrail
            if job.status != JobStatus.APPROVED.value:
                raise ApprovalRequiredError(
                    f"Job #{job_id} is in state '{job.status}'. "
                    "Human approval (`jobfactory approve <id>`) is REQUIRED before dispatching."
                )

            # Defense-in-depth Stealth check right before execution
            stealth = self.stealth_guard.check_job(
                company=job.company,
                title=job.title,
                url=job.url,
                contact_email=job.contact_email,
            )
            if not stealth.allowed:
                raise PermissionError(f"StealthGuard blocked dispatch: {stealth.reason}")

            docs = (
                session.query(DocumentRecord)
                .filter_by(job_id=job.id, audit_passed=True)
                .all()
            )
            pdf_paths = [
                Path(d.file_path)
                for d in docs
                if d.file_path.lower().endswith(".pdf") and Path(d.file_path).exists()
            ]
            cover_doc = next((d for d in docs if d.doc_type == "cover_letter"), None)
            subject, body = self._parse_cover_letter(cover_doc, job)

            decision = self.channel_evaluator.evaluate(job)
            job.apply_channel = decision.channel

            if decision.channel == "email":
                recipient = job.contact_email or job.url.removeprefix("mailto:")
                if send_email_live and not dry_run:
                    g_res = self.gmail_client.send_message(
                        to=recipient, subject=subject, body=body, attachments=pdf_paths, dry_run=False
                    )
                    mode = f"gmail_{g_res.mode}"
                else:
                    g_res = self.gmail_client.create_draft(
                        to=recipient, subject=subject, body=body, attachments=pdf_paths, dry_run=dry_run
                    )
                    mode = f"gmail_{g_res.mode}"
                artifact_path = g_res.message_id
                notes = f"{decision.reason} | attachments={g_res.attachments}"
            else:
                pack_dir = (
                    Path(cover_doc.file_path).parent
                    if cover_doc and Path(cover_doc.file_path).exists()
                    else output_root / f"job_{job.id}_pack"
                )
                pack_dir.mkdir(parents=True, exist_ok=True)
                pack_md = pack_dir / "ASSISTED_APPLY_PACK.md"
                pack_md.write_text(
                    self._render_assisted_pack(job, decision.channel, decision.reason, subject, body, pdf_paths),
                    encoding="utf-8",
                )
                if decision.channel == "ats_playwright":
                    manifest = pack_dir / "ats_prefill_manifest.json"
                    profile = load_master_profile()
                    ident = profile.get("identity", {})
                    manifest.write_text(
                        json.dumps(
                            {
                                "job_id": job.id,
                                "url": job.url,
                                "full_name": ident.get("full_name_en", ""),
                                "email": ident.get("email", ""),
                                "phone": ident.get("phone_tw", ""),
                                "github": ident.get("links", {}).get("github", ""),
                                "linkedin": ident.get("links", {}).get("linkedin", ""),
                                "portfolio": ident.get("links", {}).get("portfolio", ""),
                                "resume_pdfs": [str(p.resolve()) for p in pdf_paths],
                                "stop_before_submit": True,
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                        encoding="utf-8",
                    )
                    mode = "ats_manifest"
                else:
                    mode = "assisted_pack"
                artifact_path = str(pack_md)
                notes = decision.reason

            if dry_run:
                # Dry-run never touches the CRM: no application record, no state change.
                session.rollback()
                return DispatchResult(
                    job_id=job_id,
                    channel=decision.channel,
                    mode=mode,
                    artifact_path=artifact_path,
                    notes=notes,
                )

            # Only a live-sent email is a real submission. Drafts and apply packs wait for the
            # human to press Send/Submit, then `jobfactory submitted <id>` marks them APPLIED.
            really_sent = mode == "gmail_sent"
            app_rec = ApplicationRecord(
                job_id=job.id,
                channel=decision.channel,
                submitted_at=datetime.now(UTC) if really_sent else None,
                external_reference=artifact_path,
                notes=notes,
            )
            session.add(app_rec)
            self.db.transition_job(
                session,
                job,
                JobStatus.APPLIED if really_sent else JobStatus.READY_TO_SUBMIT,
                actor="dispatcher",
                action=f"dispatch_{mode}",
                comment=notes,
            )
            session.commit()
            return DispatchResult(
                job_id=job.id,
                channel=decision.channel,
                mode=mode,
                artifact_path=artifact_path,
                notes=notes,
            )

    @staticmethod
    def _parse_cover_letter(cover_doc: DocumentRecord | None, job: JobRecord) -> tuple[str, str]:
        if cover_doc and Path(cover_doc.file_path).exists():
            raw = Path(cover_doc.file_path).read_text(encoding="utf-8")
            lines = raw.splitlines()
            if lines and lines[0].startswith("Subject:"):
                subject = lines[0].removeprefix("Subject:").strip()
                body = "\n".join(lines[1:]).strip()
                return subject, body
            return f"Application for {job.title}", raw.strip()
        return f"Application for {job.title}", f"Applying for {job.title} at {job.company}."

    @staticmethod
    def _render_assisted_pack(
        job: JobRecord,
        channel: str,
        reason: str,
        subject: str,
        body: str,
        pdf_paths: list[Path],
    ) -> str:
        pdf_bullets = "\n".join(f"- `{p.resolve()}`" for p in pdf_paths) or "- (No PDF attached)"
        return (
            f"# Assisted Apply Pack — Job #{job.id}\n\n"
            f"- **Company**: {job.company}\n"
            f"- **Title**: {job.title}\n"
            f"- **Market**: {job.market.upper()}\n"
            f"- **Apply URL**: {job.url}\n"
            f"- **Channel**: `{channel}` ({reason})\n\n"
            f"## Attached Audited PDFs\n{pdf_bullets}\n\n"
            f"## Subject\n`{subject}`\n\n"
            f"## Message / Cover Letter\n\n{body}\n"
        )
