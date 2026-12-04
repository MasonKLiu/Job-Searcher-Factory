"""Apple Liquid Glass Local Web Dashboard for HITL Approvals, Inline PDF Preview & CRM."""

from __future__ import annotations

import json
import mimetypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

from jinja2 import Environment, FileSystemLoader, select_autoescape

from job_factory.core.config import FactorySettings
from job_factory.core.db import Database, DocumentRecord, EmailRecord, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.documents.renderer import DocumentFactory
from job_factory.execution.dispatcher import ApplicationDispatcher

UI_TEMPLATES_DIR = Path(__file__).parent / "templates"


def _build_jinja_env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(UI_TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def render_dashboard_html(db: Database) -> str:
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

        counts = {
            "approved": sum(1 for j in approved_and_applied if j.status == JobStatus.APPROVED.value),
            "applied": sum(1 for j in approved_and_applied if j.status != JobStatus.APPROVED.value),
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


def serve_dashboard(port: int = 8765, settings: FactorySettings | None = None) -> None:
    """Start the local HITL Approval & CRM Dashboard server (127.0.0.1 only)."""
    cfg = settings or FactorySettings()
    db = Database(cfg.factory_db_path)
    db.init_db()
    dispatcher = ApplicationDispatcher.from_settings(cfg)
    doc_factory = DocumentFactory.from_settings(cfg)

    class Handler(BaseHTTPRequestHandler):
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
            ctype = self.headers.get("Content-Type", "")
            if "application/json" in ctype and raw:
                return dict(json.loads(raw))
            parsed = parse_qs(raw)
            return {k: v[0] for k, v in parsed.items() if v}

        def do_GET(self) -> None:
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

            body = render_dashboard_html(db).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            try:
                data = self._read_body_dict()
                job_id = int(data.get("job_id", 0))
                if job_id <= 0:
                    self._send_json({"ok": False, "error": "Missing job_id"}, status=400)
                    return

                if self.path in ("/api/approve", "/approve"):
                    dispatcher.approve_job(job_id, comment="Approved via Web Dashboard")
                    self._send_json({"ok": True, "job_id": job_id, "status": "approved"})
                    return
                if self.path in ("/api/skip", "/skip"):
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
                        send_email_live=bool(data.get("send", False)),
                        dry_run=bool(data.get("dry_run", False)),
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

    server = HTTPServer(("127.0.0.1", port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
