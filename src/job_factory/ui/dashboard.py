"""Apple Liquid Glass Local Web Dashboard for HITL Approvals, Inline PDF Preview & CRM."""

from __future__ import annotations

import hmac
import json
import mimetypes
import secrets
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from job_factory.agents.council import ROLES
from job_factory.core.config import FactorySettings
from job_factory.core.db import (
    CouncilSessionRecord,
    Database,
    DocumentRecord,
    EmailRecord,
    JobRecord,
)
from job_factory.core.state_machine import JobStatus
from job_factory.documents.renderer import DocumentFactory
from job_factory.execution.dispatcher import ApplicationDispatcher

UI_TEMPLATES_DIR = Path(__file__).parent / "templates"


def _build_jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(UI_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )


MEETING_LABELS = {"evaluate": "評估會議", "write": "寫作會議", "reply": "回信會議"}
KIND_LABELS = {
    "brief": "開場簡報",
    "opinion": "意見",
    "rebuttal": "反駁",
    "draft": "草稿",
    "review": "審查",
    "verdict": "裁決",
    "error": "失敗",
}


def council_sessions_view(session: Any, limit: int = 12) -> list[dict[str, Any]]:
    """Plain-dict view of recent council meetings, grouped by round, for the dashboard."""
    titles: dict[int, str] = {}
    records = (
        session.query(CouncilSessionRecord)
        .order_by(CouncilSessionRecord.created_at.desc())
        .limit(limit)
        .all()
    )
    job_ids = {r.job_id for r in records if r.job_id is not None}
    if job_ids:
        for job in session.query(JobRecord).filter(JobRecord.id.in_(job_ids)).all():
            titles[job.id] = f"{job.title} · {job.company}"
    out: list[dict[str, Any]] = []
    for rec in records:
        rounds: dict[int, list[dict[str, Any]]] = {}
        for msg in sorted(rec.messages, key=lambda m: (m.round, m.id)):
            spec = ROLES.get(msg.role)
            rounds.setdefault(msg.round, []).append(
                {
                    "role": msg.role,
                    "role_title": spec.title_zh if spec else msg.role,
                    "kind": msg.kind,
                    "kind_label": KIND_LABELS.get(msg.kind, msg.kind),
                    "provider": msg.provider or "rule",
                    "content": msg.content,
                }
            )
        out.append(
            {
                "id": rec.id,
                "job_id": rec.job_id,
                "job_title": titles.get(rec.job_id, "") if rec.job_id else "",
                "meeting": rec.meeting,
                "meeting_label": MEETING_LABELS.get(rec.meeting, rec.meeting),
                "status": rec.status,
                "verdict": rec.verdict or "—",
                "score": rec.score,
                "summary": rec.summary,
                "llm_calls": rec.llm_calls,
                "created_at": rec.created_at.strftime("%m-%d %H:%M") if rec.created_at else "",
                "rounds": [{"round": k, "messages": v} for k, v in sorted(rounds.items())],
            }
        )
    return out


def render_dashboard_html(db: Database, csrf_token: str = "") -> str:
    """Render the Apple Liquid Glass HITL Approval + CRM Dashboard HTML."""
    with db.session() as session:
        pending = (
            session.query(JobRecord)
            .filter_by(status=JobStatus.PENDING_APPROVAL.value)
            .order_by(JobRecord.score.desc())
            .all()
        )
        approved_and_applied = (
            session.query(JobRecord)
            .filter(
                JobRecord.status.in_(
                    [
                        JobStatus.APPROVED.value,
                        JobStatus.READY_TO_SUBMIT.value,
                        JobStatus.APPLIED.value,
                        JobStatus.REPLIED.value,
                        JobStatus.INTERVIEWING.value,
                    ]
                )
            )
            .order_by(JobRecord.updated_at.desc())
            .limit(25)
            .all()
        )
        qualified = (
            session.query(JobRecord)
            .filter_by(status=JobStatus.QUALIFIED.value)
            .order_by(JobRecord.score.desc())
            .limit(24)
            .all()
        )
        emails = (
            session.query(EmailRecord)
            .order_by(EmailRecord.received_at.desc())
            .limit(20)
            .all()
        )
        docs_by_job: dict[int, list[DocumentRecord]] = {}
        for d in session.query(DocumentRecord).order_by(DocumentRecord.id.desc()).all():
            existing = docs_by_job.setdefault(d.job_id, [])
            # Keep the latest artifact per (doc_type, language)
            if not any(x.doc_type == d.doc_type and x.language == d.language for x in existing):
                existing.append(d)

        councils = council_sessions_view(session)

        counts = {
            "approved": sum(1 for j in approved_and_applied if j.status == JobStatus.APPROVED.value),
            "applied": sum(
                1
                for j in approved_and_applied
                if j.status not in (JobStatus.APPROVED.value, JobStatus.READY_TO_SUBMIT.value)
            ),
        }

    env = _build_jinja_env()
    template = env.get_template("dashboard.html")
    return template.render(
        pending=pending,
        approved_and_applied=approved_and_applied,
        qualified=qualified,
        emails=emails,
        docs_by_job=docs_by_job,
        counts=counts,
        councils=councils,
        csrf_token=csrf_token,
    )


def resolve_safe_document_path(db: Database, doc_id: int, allowed_root: Path = Path("data/outputs")) -> Path | None:
    """Resolve a DocumentRecord path safely, preventing any path traversal outside data/outputs."""
    with db.session() as session:
        doc = session.get(DocumentRecord, doc_id)
        if doc is None:
            return None
        candidate = Path(doc.file_path).resolve()
    root_resolved = allowed_root.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError:
        return None
    return candidate if candidate.exists() and candidate.is_file() else None


class DashboardServer(HTTPServer):
    """HTTPServer carrying the per-process CSRF token and the Host names it answers to."""

    csrf_token: str
    allowed_hosts: set[str]


def _allowed_hosts(host: str, port: int) -> set[str]:
    names = {"127.0.0.1", "localhost", "[::1]"}
    if host not in ("0.0.0.0", "::", ""):
        names.add(host)
    return {f"{n}:{port}" for n in names}


def create_dashboard_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    settings: FactorySettings | None = None,
) -> DashboardServer:
    """Build the HITL dashboard server.

    Every state-changing request must be JSON, carry the per-process `X-CSRF-Token`
    embedded in the page, and come from an allowed Host/Origin. This stops other web
    pages (CSRF) and DNS-rebinding sites from approving or sending applications.
    """
    cfg = settings or FactorySettings()
    db = Database(cfg.factory_db_path)
    db.init_db()
    dispatcher = ApplicationDispatcher.from_settings(cfg)
    doc_factory = DocumentFactory.from_settings(cfg)
    csrf_token = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        server: DashboardServer

        def _host_allowed(self) -> bool:
            return self.headers.get("Host", "").lower() in self.server.allowed_hosts

        def _origin_allowed(self) -> bool:
            origin = self.headers.get("Origin")
            if origin is None:
                return True  # same-origin fetch without Origin header (older browsers)
            parsed = urlparse(origin)
            return parsed.scheme == "http" and parsed.netloc.lower() in self.server.allowed_hosts

        def _csrf_ok(self) -> bool:
            sent = self.headers.get("X-CSRF-Token", "")
            return bool(sent) and hmac.compare_digest(sent, self.server.csrf_token)

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_body_dict(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else ""
            parsed = json.loads(raw) if raw else {}
            return dict(parsed) if isinstance(parsed, dict) else {}

        def do_GET(self) -> None:
            if not self._host_allowed():
                self._send_json({"ok": False, "error": "Forbidden host"}, status=403)
                return
            if self.path.startswith("/api/docs/"):
                doc_id_str = self.path.removeprefix("/api/docs/").split("?", 1)[0]
                if not doc_id_str.isdigit():
                    self._send_json({"ok": False, "error": "Invalid doc id"}, status=400)
                    return
                file_path = resolve_safe_document_path(db, int(doc_id_str))
                if file_path is None:
                    self._send_json({"ok": False, "error": "Document not found"}, status=404)
                    return
                data = file_path.read_bytes()
                mime, _ = mimetypes.guess_type(str(file_path))
                if file_path.suffix.lower() == ".md":
                    mime = "text/plain; charset=utf-8"
                elif file_path.suffix.lower() == ".pdf":
                    mime = "application/pdf"
                self.send_response(200)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Disposition", f'inline; filename="{file_path.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return

            body = render_dashboard_html(db, csrf_token=self.server.csrf_token).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            ctype = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if not (self._host_allowed() and self._origin_allowed()):
                self._send_json({"ok": False, "error": "Forbidden origin"}, status=403)
                return
            if ctype != "application/json" or not self._csrf_ok():
                self._send_json({"ok": False, "error": "CSRF check failed"}, status=403)
                return
            try:
                data = self._read_body_dict()
                job_id = int(data.get("job_id", 0))
                if job_id <= 0:
                    self._send_json({"ok": False, "error": "Missing job_id"}, status=400)
                    return

                if self.path == "/api/approve":
                    dispatcher.approve_job(job_id, comment="Approved via Web Dashboard")
                    self._send_json({"ok": True, "job_id": job_id, "status": "approved"})
                    return
                if self.path == "/api/submitted":
                    dispatcher.mark_submitted(job_id, comment="Marked submitted via Web Dashboard")
                    self._send_json({"ok": True, "job_id": job_id, "status": "applied"})
                    return
                if self.path == "/api/skip":
                    dispatcher.skip_job(job_id, comment="Skipped via Web Dashboard")
                    self._send_json({"ok": True, "job_id": job_id, "status": "skipped"})
                    return
                if self.path == "/api/draft":
                    lang = str(data.get("lang") or "").strip() or None
                    res = doc_factory.generate_for_job(
                        job_id=job_id,
                        language_override=lang,
                        use_llm=False,
                        render_pdf=True,
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "job_id": job_id,
                            "audit_passed": res.audit.passed,
                            "language": res.package.language,
                        }
                    )
                    return
                if self.path == "/api/apply":
                    res = dispatcher.dispatch(
                        job_id=job_id,
                        send_email_live=data.get("send") is True,
                        dry_run=data.get("dry_run") is True,
                    )
                    self._send_json(
                        {
                            "ok": True,
                            "job_id": job_id,
                            "channel": res.channel,
                            "mode": res.mode,
                            "artifact_path": res.artifact_path,
                        }
                    )
                    return

                self._send_json({"ok": False, "error": "Unknown endpoint"}, status=404)
            except Exception as exc:  # noqa: BLE001
                self._send_json({"ok": False, "error": str(exc)}, status=400)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = DashboardServer((host, port), Handler)
    server.csrf_token = csrf_token
    server.allowed_hosts = _allowed_hosts(host, server.server_address[1])
    return server


def serve_dashboard(
    port: int = 8765,
    settings: FactorySettings | None = None,
    host: str = "127.0.0.1",
) -> None:
    """Start the local HITL Approval & CRM Dashboard server (127.0.0.1 by default)."""
    server = create_dashboard_server(host=host, port=port, settings=settings)
    try:
        server.serve_forever()
    finally:
        server.server_close()
