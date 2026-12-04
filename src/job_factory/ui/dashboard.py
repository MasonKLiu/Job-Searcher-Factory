"""Zero-dependency local HTTP Dashboard for Human-in-the-Loop approvals & Inbox CRM."""

from __future__ import annotations

from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs

from job_factory.core.config import FactorySettings
from job_factory.core.db import Database, DocumentRecord, EmailRecord, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.execution.dispatcher import ApplicationDispatcher


def render_dashboard_html(db: Database) -> str:
    """Render the local HITL Approval + CRM Dashboard HTML."""
    with db.session() as session:
        pending = (
            session.query(JobRecord)
            .filter_by(status=JobStatus.PENDING_APPROVAL.value)
            .order_by(JobRecord.score.desc())
            .all()
        )
        qualified = (
            session.query(JobRecord)
            .filter_by(status=JobStatus.QUALIFIED.value)
            .order_by(JobRecord.score.desc())
            .limit(20)
            .all()
        )
        emails = (
            session.query(EmailRecord)
            .order_by(EmailRecord.received_at.desc())
            .limit(15)
            .all()
        )
        docs_by_job: dict[int, list[DocumentRecord]] = {}
        for d in session.query(DocumentRecord).all():
            docs_by_job.setdefault(d.job_id, []).append(d)

    pending_rows = []
    for job in pending:
        doc_links = ", ".join(escape(d.doc_type) for d in docs_by_job.get(job.id, [])) or "No docs"
        pending_rows.append(
            f"<tr><td>#{job.id}</td><td>{escape(job.market.upper())}</td>"
            f"<td><strong>{job.score or 0:.1f}</strong></td>"
            f"<td>{escape(job.company)}</td><td><a href='{escape(job.url)}' target='_blank'>{escape(job.title)}</a></td>"
            f"<td>{doc_links}</td>"
            f"<td><form method='post' action='/approve' style='display:inline'>"
            f"<input type='hidden' name='job_id' value='{job.id}'/>"
            f"<button class='btn-ok'>Approve</button></form> "
            f"<form method='post' action='/skip' style='display:inline'>"
            f"<input type='hidden' name='job_id' value='{job.id}'/>"
            f"<button class='btn-skip'>Skip</button></form></td></tr>"
        )

    qual_rows = [
        f"<tr><td>#{j.id}</td><td>{escape(j.market.upper())}</td><td>{j.score or 0:.1f}</td>"
        f"<td>{escape(j.company)}</td><td><a href='{escape(j.url)}' target='_blank'>{escape(j.title)}</a></td>"
        f"<td>{escape(j.salary_raw or '-')}</td><td>{escape(j.score_rationale or '-')}</td></tr>"
        for j in qualified
    ]

    email_rows = [
        f"<tr><td>#{e.id}</td><td>{escape(e.classification)}</td><td>{escape(e.sender)}</td>"
        f"<td>{escape(e.subject)}</td><td><pre>{escape((e.draft_reply or '-')[:400])}</pre></td></tr>"
        for e in emails
    ]

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8" />
  <title>Job-Searcher-Factory — HITL Approval &amp; CRM</title>
  <style>
    body {{ font-family: "Segoe UI", "Microsoft JhengHei", sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
    h1 {{ margin-bottom: 4px; }}
    .sub {{ color: #475569; margin-bottom: 20px; }}
    h2 {{ margin-top: 26px; border-left: 4px solid #2563eb; padding-left: 10px; }}
    table {{ width: 100%; border-collapse: collapse; background: #fff; box-shadow: 0 1px 3px rgba(0,0,0,0.08); }}
    th, td {{ border: 1px solid #e2e8f0; padding: 8px 10px; text-align: left; font-size: 13px; vertical-align: top; }}
    th {{ background: #f1f5f9; }}
    .btn-ok {{ background: #16a34a; color: #fff; border: 0; padding: 5px 10px; border-radius: 4px; cursor: pointer; }}
    .btn-skip {{ background: #64748b; color: #fff; border: 0; padding: 5px 10px; border-radius: 4px; cursor: pointer; }}
    pre {{ white-space: pre-wrap; margin: 0; font-size: 12px; background: #f8fafc; padding: 6px; border-radius: 4px; }}
  </style>
</head>
<body>
  <h1>Job-Searcher-Factory Dashboard</h1>
  <div class="sub">Human-in-the-Loop Approval Gate &amp; Career CRM (Japan Primary / Taiwan Backup)</div>

  <h2>Pending Human Approval ({len(pending)})</h2>
  <table>
    <tr><th>ID</th><th>Market</th><th>Score</th><th>Company</th><th>Title</th><th>Audited Docs</th><th>Action</th></tr>
    {"".join(pending_rows) or "<tr><td colspan='7'>No jobs pending approval. Run <code>jobfactory draft &lt;id&gt;</code> first.</td></tr>"}
  </table>

  <h2>Qualified Shortlist ({len(qualified)})</h2>
  <table>
    <tr><th>ID</th><th>Market</th><th>Score</th><th>Company</th><th>Title</th><th>Salary</th><th>Rationale</th></tr>
    {"".join(qual_rows) or "<tr><td colspan='7'>No qualified jobs yet.</td></tr>"}
  </table>

  <h2>Inbox &amp; Draft Replies ({len(emails)})</h2>
  <table>
    <tr><th>ID</th><th>Category</th><th>From</th><th>Subject</th><th>Suggested Reply Draft</th></tr>
    {"".join(email_rows) or "<tr><td colspan='5'>No inbound emails synced yet.</td></tr>"}
  </table>
</body>
</html>"""


def serve_dashboard(port: int = 8765, settings: FactorySettings | None = None) -> None:
    """Start the local HITL Approval & CRM Dashboard server (127.0.0.1 only)."""
    cfg = settings or FactorySettings()
    db = Database(cfg.factory_db_path)
    db.init_db()
    dispatcher = ApplicationDispatcher.from_settings(cfg)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = render_dashboard_html(db).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            params = parse_qs(raw)
            job_id = int(params.get("job_id", ["0"])[0])
            if job_id > 0:
                if self.path == "/approve":
                    dispatcher.approve_job(job_id)
                elif self.path == "/skip":
                    dispatcher.skip_job(job_id)
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", port), Handler)
    try:
        server.serve_forever()
    finally:
        server.server_close()
