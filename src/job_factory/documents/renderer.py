"""Deterministic HTML->PDF Document Factory (Chromium/Edge Headless + Jinja2)."""

from __future__ import annotations

import base64
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from job_factory.agents.auditor import AuditorAgent, AuditReport
from job_factory.agents.tailor import TailorAgent, TailoredPackage
from job_factory.core.config import (
    FactorySettings,
    load_master_profile,
    load_region_rules,
)
from job_factory.core.db import Database, DocumentRecord, JobRecord
from job_factory.core.providers import LLMRouter
from job_factory.core.state_machine import JobStatus

TEMPLATES_DIR = Path(__file__).parent / "templates"

BROWSER_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path("/usr/bin/chromium"),
    Path("/usr/bin/chromium-browser"),
    Path("/usr/bin/google-chrome"),
]

TEMPLATE_BY_DOC_TYPE = {
    "ats_cv": "ats_cv_en.html",
    "modern_resume": "resume_zh_tw.html",
    "rirekisho": "rirekisho_ja.html",
    "shokumu_keirekisho": "shokumu_keirekisho_ja.html",
}


@dataclass
class GeneratedArtifact:
    doc_type: str
    language: str
    html_path: Path | None
    pdf_path: Path | None
    text_path: Path | None = None


@dataclass
class DraftGenerationResult:
    package: TailoredPackage
    output_dir: Path
    artifacts: list[GeneratedArtifact] = field(default_factory=list)
    audit: AuditReport = field(default_factory=lambda: AuditReport(passed=True))
    council_session_id: str = ""
    council_verdict: str = ""


def find_browser_executable() -> Path | None:
    """Locate a local Chromium/Edge executable for headless A4 PDF rendering."""
    for path in BROWSER_CANDIDATES:
        if path.exists():
            return path
    return None


def _slugify(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u3040-\u30ff\u4e00-\u9fff]+", "_", value).strip("_")
    return cleaned[:48] or "job"


def _load_photo_data_uri(profile: dict[str, Any]) -> str:
    photo_str = str(profile.get("identity", {}).get("photo_path_jp", "")).strip()
    if not photo_str:
        return ""
    photo_path = Path(photo_str)
    if not photo_path.exists():
        return ""
    suffix = photo_path.suffix.lower().lstrip(".") or "jpeg"
    mime = "jpeg" if suffix in ("jpg", "jpeg") else suffix
    encoded = base64.b64encode(photo_path.read_bytes()).decode("ascii")
    return f"data:image/{mime};base64,{encoded}"


def render_html_to_pdf(html_path: Path, pdf_path: Path, browser_exe: Path | None = None) -> bool:
    """Render a local HTML file to A4 PDF using headless Edge/Chrome."""
    exe = browser_exe or find_browser_executable()
    if exe is None:
        return False
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    # Throwaway browser profile lives in the system temp dir (not next to the user's PDFs);
    # Edge on Windows can keep files locked briefly, so cleanup errors are ignored.
    with tempfile.TemporaryDirectory(prefix="jobfactory_pdf_", ignore_cleanup_errors=True) as tmp_profile:
        cmd = [
            str(exe),
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            "--no-pdf-header-footer",
            f"--user-data-dir={tmp_profile}",
            f"--print-to-pdf={pdf_path.resolve()}",
            html_path.resolve().as_uri(),
        ]
        if str(exe).startswith("/usr/"):
            cmd.insert(1, "--no-sandbox")
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    return proc.returncode == 0 and pdf_path.exists() and pdf_path.stat().st_size > 0


class DocumentFactory:
    """End-to-end Phase 2 orchestrator: TailorAgent -> Jinja2/PDF Bot -> AuditorAgent -> SQLite."""

    def __init__(
        self,
        db: Database,
        profile: dict[str, Any],
        tailor_agent: TailorAgent,
        auditor_agent: AuditorAgent | None = None,
        output_root: Path = Path("data/outputs/applications"),
        council: Any | None = None,
    ) -> None:
        self.council = council  # agents.council.Council (optional write meeting)
        self.db = db
        self.profile = profile
        self.tailor_agent = tailor_agent
        self.auditor_agent = auditor_agent or AuditorAgent()
        self.output_root = output_root
        self.jinja = Environment(
            loader=FileSystemLoader(str(TEMPLATES_DIR)),
            autoescape=select_autoescape(["html", "xml"]),
        )

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> DocumentFactory:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        profile = load_master_profile(cfg)
        tailor = TailorAgent.from_settings(cfg)
        from job_factory.agents.council import Council  # local: avoid import cycle

        council = Council(db=db, profile=profile, router=LLMRouter(cfg))
        return cls(db=db, profile=profile, tailor_agent=tailor, council=council)

    def generate_for_job(
        self,
        job_id: int,
        *,
        language_override: str | None = None,
        use_llm: bool = True,
        render_pdf: bool = True,
        use_council: bool = False,
    ) -> DraftGenerationResult:
        with self.db.session() as session:
            job = session.get(JobRecord, job_id)
            if job is None:
                raise ValueError(f"Job #{job_id} not found in database.")

            package = self.tailor_agent.tailor(
                job,
                language_override=language_override,
                use_llm=use_llm,
            )
            region_rules = load_region_rules(job.market)

            council_sid, council_verdict = "", ""
            if use_council and use_llm and self.council is not None and self.council.is_available("write"):
                outcome = self.council.refine_package(job, package)
                council_sid, council_verdict = outcome.session_id, outcome.verdict
                if outcome.package is not None:
                    package = outcome.package

            folder_name = f"job_{job.id}_{_slugify(job.company)}_{package.language}"
            out_dir = self.output_root / folder_name
            out_dir.mkdir(parents=True, exist_ok=True)

            now = datetime.now(UTC)
            context = {
                "profile": self.profile,
                "package": package,
                "generated_date_ja": f"{now.year}年{now.month}月{now.day}日",
                "photo_data_uri": (
                    _load_photo_data_uri(self.profile)
                    if region_rules.get("compliance_checks", {}).get("allow_photo", False)
                    else ""
                ),
            }

            rendered_texts: dict[str, str] = {}
            artifacts: list[GeneratedArtifact] = []

            for doc_type in package.doc_types:
                if doc_type == "cover_letter":
                    cl_path = out_dir / f"cover_letter_{package.language}.md"
                    cl_content = (
                        f"Subject: {package.cover_letter_subject}\n\n"
                        f"{package.cover_letter_body}\n"
                    )
                    cl_path.write_text(cl_content, encoding="utf-8")
                    rendered_texts["cover_letter"] = cl_content
                    artifacts.append(
                        GeneratedArtifact(
                            doc_type="cover_letter",
                            language=package.language,
                            html_path=None,
                            pdf_path=None,
                            text_path=cl_path,
                        )
                    )
                    continue

                template_name = TEMPLATE_BY_DOC_TYPE.get(doc_type)
                if not template_name:
                    continue
                template = self.jinja.get_template(template_name)
                html_str = template.render(**context)
                html_path = out_dir / f"{doc_type}_{package.language}.html"
                html_path.write_text(html_str, encoding="utf-8")
                rendered_texts[doc_type] = html_str

                pdf_path = out_dir / f"{doc_type}_{package.language}.pdf"
                pdf_ok = render_html_to_pdf(html_path, pdf_path) if render_pdf else False
                artifacts.append(
                    GeneratedArtifact(
                        doc_type=doc_type,
                        language=package.language,
                        html_path=html_path,
                        pdf_path=pdf_path if pdf_ok else None,
                    )
                )

            audit = self.auditor_agent.audit(
                package=package,
                rendered_texts=rendered_texts,
                profile=self.profile,
                region_rules=region_rules,
            )

            # Record generated artifacts in SQLite
            audit_summary = "; ".join(f"[{f.severity}] {f.code}: {f.message}" for f in audit.findings)
            for art in artifacts:
                target_file = art.pdf_path or art.text_path or art.html_path
                if target_file is None:
                    continue
                session.add(
                    DocumentRecord(
                        job_id=job.id,
                        doc_type=art.doc_type,
                        language=art.language,
                        file_path=str(target_file),
                        audit_passed=audit.passed,
                        audit_notes=audit_summary,
                    )
                )

            # Transition QUALIFIED -> DRAFTING -> PENDING_APPROVAL (only if audit passed)
            current = JobStatus(job.status)
            if current == JobStatus.QUALIFIED:
                self.db.transition_job(
                    session, job, JobStatus.DRAFTING, actor="document_factory", action="start_draft"
                )
                current = JobStatus.DRAFTING
            if current == JobStatus.DRAFTING and audit.passed:
                self.db.transition_job(
                    session,
                    job,
                    JobStatus.PENDING_APPROVAL,
                    actor="auditor_agent",
                    action="audit_passed",
                    comment=audit_summary or "All compliance & SSOT checks passed",
                )

            session.commit()
            return DraftGenerationResult(
                council_session_id=council_sid,
                council_verdict=council_verdict,
                package=package,
                output_dir=out_dir,
                artifacts=artifacts,
                audit=audit,
            )
