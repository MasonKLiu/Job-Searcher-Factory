"""Regression tests for the safety fixes: honest APPLIED state, inbox matching, CSRF, persona."""

from __future__ import annotations

import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from job_factory.core.config import FactorySettings, load_yaml_file
from job_factory.core.db import Database, DocumentRecord, JobRecord
from job_factory.core.persona import candidate_brief, signer_names
from job_factory.core.state_machine import JobStatus
from job_factory.core.stealth import StealthGuard
from job_factory.execution.dispatcher import ApplicationDispatcher
from job_factory.execution.gmail_client import GmailActionResult, GmailClient
from job_factory.inbox.comms_agent import CommsAgent, classify_email
from job_factory.inbox.watcher import InboxWatcher
from job_factory.ui.dashboard import create_dashboard_server

EXAMPLE_PROFILE = Path("config/examples/master_profile.example.yaml")
EXAMPLE_BLOCKLIST = Path("config/examples/stealth_blocklist.example.yaml")


class FakeGmail(GmailClient):
    def __init__(self) -> None:
        self.sent: list[str] = []

    def _result(self, mode: str, to: str, subject: str) -> GmailActionResult:
        return GmailActionResult(mode=mode, message_id=f"{mode}-1", thread_id="t-1", to=to, subject=subject, attachments=[])

    def create_draft(self, *, to, subject, body, attachments=None, dry_run=False):  # type: ignore[override]
        return self._result("dry_run" if dry_run else "draft", to, subject)

    def send_message(self, *, to, subject, body, attachments=None, dry_run=False):  # type: ignore[override]
        self.sent.append(to)
        return self._result("dry_run" if dry_run else "sent", to, subject)


def _seed_approved(db: Database, tmp_path: Path, dedup: str = "s1") -> int:
    cl = tmp_path / f"cover_{dedup}.md"
    cl.write_text("Subject: Hi\n\nBody", encoding="utf-8")
    with db.session() as session:
        job = JobRecord(
            dedup_hash=dedup, source="t", market="jp", company="Acme Robotics", title="Engineer",
            url="https://example.com/j", contact_email="jobs@acme-robotics.co.jp",
            status=JobStatus.APPROVED.value,
        )
        session.add(job)
        session.flush()
        session.add(DocumentRecord(job_id=job.id, doc_type="cover_letter", language="en", file_path=str(cl), audit_passed=True))
        session.commit()
        return job.id


def test_draft_is_ready_to_submit_not_applied_until_human_confirms(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    disp = ApplicationDispatcher(db=db, stealth_guard=StealthGuard(load_yaml_file(EXAMPLE_BLOCKLIST)), gmail_client=FakeGmail())
    job_id = _seed_approved(db, tmp_path)

    res = disp.dispatch(job_id, send_email_live=False)
    assert res.mode == "gmail_draft"
    with db.session() as session:
        job = session.get(JobRecord, job_id)
        assert job.status == JobStatus.READY_TO_SUBMIT.value
        assert job.applications[0].submitted_at is None

    # Follow-up clock must not start for unsent drafts
    watcher = InboxWatcher(db=db, comms_agent=CommsAgent(llm_client=None))
    assert watcher.find_due_followups(days=0) == []

    disp.mark_submitted(job_id)
    with db.session() as session:
        job = session.get(JobRecord, job_id)
        assert job.status == JobStatus.APPLIED.value
        assert job.applications[0].submitted_at is not None


def test_live_send_is_applied(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    gmail = FakeGmail()
    disp = ApplicationDispatcher(db=db, stealth_guard=StealthGuard(load_yaml_file(EXAMPLE_BLOCKLIST)), gmail_client=gmail)
    job_id = _seed_approved(db, tmp_path)
    res = disp.dispatch(job_id, send_email_live=True)
    assert res.mode == "gmail_sent" and gmail.sent == ["jobs@acme-robotics.co.jp"]
    with db.session() as session:
        assert session.get(JobRecord, job_id).status == JobStatus.APPLIED.value


def test_unclassified_mail_does_not_change_status() -> None:
    category, status, _ = classify_email("Weekly newsletter", "Top 10 tech companies this week")
    assert category == "other" and status is None


def test_inbox_ignores_unapplied_jobs_and_newsletter_mentions() -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    with db.session() as session:
        discovered = JobRecord(dedup_hash="d1", source="t", market="jp", company="Mercari", title="E", url="u1")
        applied = JobRecord(
            dedup_hash="d2", source="t", market="jp", company="Acme Robotics", title="E", url="u2",
            contact_email="jobs@acme-robotics.co.jp", status=JobStatus.APPLIED.value,
        )
        session.add_all([discovered, applied])
        session.commit()
        discovered_id, applied_id = discovered.id, applied.id

    watcher = InboxWatcher(db=db, comms_agent=CommsAgent(llm_client=None))
    watcher.ingest_messages(
        [
            {"gmail_message_id": "m1", "gmail_thread_id": "t1", "sender": "news@media.example",
             "subject": "Mercari interview tips", "body_snippet": "How to ace an interview at Mercari"},
            {"gmail_message_id": "m2", "gmail_thread_id": "t2", "sender": "Taro <taro@acme-robotics.co.jp>",
             "subject": "Next steps", "body_snippet": "We would like to schedule an interview."},
        ]
    )
    with db.session() as session:
        assert session.get(JobRecord, discovered_id).status == JobStatus.DISCOVERED.value
        assert session.get(JobRecord, applied_id).status == JobStatus.INTERVIEWING.value


def test_persona_comes_from_profile_only() -> None:
    profile = load_yaml_file(EXAMPLE_PROFILE)
    names = signer_names(profile)
    assert names.en == "Your Name"
    assert "Your Name" in names.for_lang("ja")
    assert "Japanese" in candidate_brief(profile)
    agent = CommsAgent(llm_client=None, profile=profile)
    triage = agent.triage(sender="hr@x.jp", subject="面接のご案内", body="面接の日程調整をお願いします", company="X")
    assert "Your Name" in triage.draft_reply


def test_no_personal_names_hardcoded_in_source() -> None:
    src = "\n".join(p.read_text(encoding="utf-8") for p in Path("src").rglob("*.py"))
    assert not re.search(r"Mason|劉", src)


@pytest.fixture()
def dashboard(tmp_path: Path):
    settings = FactorySettings(
        factory_db_path=tmp_path / "f.db",
        master_profile_path=EXAMPLE_PROFILE,
        stealth_blocklist_path=EXAMPLE_BLOCKLIST,
        _env_file=None,
    )
    server = create_dashboard_server(host="127.0.0.1", port=0, settings=settings)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def _post(server, path: str, body: str, headers: dict[str, str]) -> int:
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    conn.request("POST", path, body=body, headers=headers)
    status = conn.getresponse().status
    conn.close()
    return status


def test_dashboard_rejects_cross_site_posts(dashboard) -> None:
    port = dashboard.server_address[1]
    host = f"127.0.0.1:{port}"
    form = "job_id=1&send=1"
    assert _post(dashboard, "/api/approve", form, {"Host": host, "Content-Type": "application/x-www-form-urlencoded"}) == 403
    js = json.dumps({"job_id": 1})
    assert _post(dashboard, "/api/approve", js, {"Host": host, "Content-Type": "application/json"}) == 403
    evil = {"Host": host, "Content-Type": "application/json", "X-CSRF-Token": dashboard.csrf_token, "Origin": "http://evil.example"}
    assert _post(dashboard, "/api/approve", js, evil) == 403
    rebinding = {"Host": f"evil.example:{port}", "Content-Type": "application/json", "X-CSRF-Token": dashboard.csrf_token}
    assert _post(dashboard, "/api/approve", js, rebinding) == 403
    good = {"Host": host, "Content-Type": "application/json", "X-CSRF-Token": dashboard.csrf_token, "Origin": f"http://{host}"}
    # Passes the guard; job 1 does not exist so the handler answers 400, not 403
    assert _post(dashboard, "/api/approve", js, good) == 400
