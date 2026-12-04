"""Phase 3 & Phase 4 tests: ChannelEvaluator, HITL Dispatcher, CommsAgent, InboxWatcher, Dashboard."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from job_factory.core.config import load_yaml_file
from job_factory.core.db import ApplicationRecord, Database, DocumentRecord, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.core.stealth import StealthGuard
from job_factory.execution.channel import ChannelEvaluator
from job_factory.execution.dispatcher import ApplicationDispatcher, ApprovalRequiredError
from job_factory.execution.gmail_client import GmailClient
from job_factory.inbox.comms_agent import CommsAgent
from job_factory.inbox.watcher import InboxWatcher
from job_factory.ui.dashboard import render_dashboard_html, resolve_safe_document_path

EXAMPLE_BLOCKLIST = Path("config/examples/stealth_blocklist.example.yaml")


def test_channel_evaluator_routes_correctly() -> None:
    ev = ChannelEvaluator()

    j_email = JobRecord(
        dedup_hash="e1", source="direct", market="jp", company="AI Co",
        title="AI Engineer", url="https://aico.jp", contact_email="hr@aico.jp",
    )
    assert ev.evaluate(j_email).channel == "email"

    j_ats = JobRecord(
        dedup_hash="e2", source="tokyodev", market="jp", company="Stripe",
        title="Senior Engineer", url="https://boards.greenhouse.io/stripe/jobs/123",
    )
    assert ev.evaluate(j_ats).channel == "ats_playwright"

    j_portal = JobRecord(
        dedup_hash="e3", source="104", market="tw", company="Tech TW",
        title="Full-Stack", url="https://www.104.com.tw/job/999",
    )
    assert ev.evaluate(j_portal).channel == "assisted_pack"


def test_dispatcher_enforces_hitl_approval_and_dispatches(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    guard = StealthGuard(load_yaml_file(EXAMPLE_BLOCKLIST))
    dispatcher = ApplicationDispatcher(db=db, stealth_guard=guard, gmail_client=GmailClient())

    # Seed a PENDING_APPROVAL job with a fake audited PDF and cover letter
    pdf_file = tmp_path / "ats_cv_en.pdf"
    pdf_file.write_bytes(b"%PDF-1.4 mock")
    cl_file = tmp_path / "cover_letter_en.md"
    cl_file.write_text("Subject: Application for AI Engineer\n\nHello team!", encoding="utf-8")

    with db.session() as session:
        job = JobRecord(
            dedup_hash="disp1",
            source="tokyodev",
            market="jp",
            company="Mercari",
            title="Senior AI Engineer",
            url="https://boards.greenhouse.io/mercari/jobs/1",
            contact_email="recruiting@mercari.com",
            status=JobStatus.PENDING_APPROVAL.value,
        )
        session.add(job)
        session.flush()
        session.add(
            DocumentRecord(
                job_id=job.id, doc_type="ats_cv", language="en",
                file_path=str(pdf_file), audit_passed=True,
            )
        )
        session.add(
            DocumentRecord(
                job_id=job.id, doc_type="cover_letter", language="en",
                file_path=str(cl_file), audit_passed=True,
            )
        )
        session.commit()
        job_id = job.id

    # Must block before human approval
    with pytest.raises(ApprovalRequiredError):
        dispatcher.dispatch(job_id, dry_run=True)

    # Approve and dispatch via Email dry-run
    dispatcher.approve_job(job_id)
    res = dispatcher.dispatch(job_id, dry_run=True, output_root=tmp_path)
    assert res.channel == "email"
    assert res.mode == "gmail_dry_run"

    with db.session() as session:
        updated = session.get(JobRecord, job_id)
        assert updated is not None
        # Dry-run never changes the CRM
        assert updated.status == JobStatus.APPROVED.value


def test_comms_agent_triage_and_inbox_watcher_crm_sync() -> None:
    db = Database(Path(":memory:"))
    db.init_db()

    with db.session() as session:
        job_jp = JobRecord(
            dedup_hash="in1",
            source="tokyodev",
            market="jp",
            company="Synspective",
            title="FullStack Engineer",
            url="https://example.com/syn",
            status=JobStatus.APPLIED.value,
        )
        job_old = JobRecord(
            dedup_hash="in2",
            source="tokyodev",
            market="jp",
            company="Meetsmore",
            title="Senior Software Engineer",
            url="https://example.com/mm",
            status=JobStatus.APPLIED.value,
        )
        session.add_all([job_jp, job_old])
        session.flush()
        session.add(
            ApplicationRecord(
                job_id=job_old.id,
                channel="assisted_pack",
                submitted_at=datetime.now(UTC) - timedelta(days=10),
            )
        )
        session.commit()
        jp_id = job_jp.id

    watcher = InboxWatcher(db=db, comms_agent=CommsAgent(llm_client=None))
    summary = watcher.ingest_messages(
        [
            {
                "gmail_message_id": "msg-001",
                "gmail_thread_id": "thr-001",
                "sender": "recruiting@synspective.com",
                "recipient": "candidate@example.com",
                "subject": "【Synspective】カジュアル面談・一次面接のご案内",
                "body_snippet": "ご応募ありがとうございます。面接の日程調整をさせていただきたくご連絡しました。",
            },
            # Duplicate message ID should be skipped
            {
                "gmail_message_id": "msg-001",
                "gmail_thread_id": "thr-001",
                "sender": "recruiting@synspective.com",
                "recipient": "candidate@example.com",
                "subject": "Duplicate",
                "body_snippet": "Duplicate",
            },
        ]
    )
    assert summary.new_emails == 1
    assert summary.matched_jobs == 1
    assert summary.replies_drafted == 1

    with db.session() as session:
        job = session.get(JobRecord, jp_id)
        assert job is not None
        assert job.status == JobStatus.INTERVIEWING.value

    # Check overdue follow-up detection (>= 7 days)
    followups = watcher.find_due_followups(days=7)
    assert len(followups) == 1
    assert followups[0].company == "Meetsmore"
    assert followups[0].days_since_applied >= 10

    # Check Apple Liquid Glass Dashboard renders without error
    html = render_dashboard_html(db)
    assert "Job-Searcher-Factory" in html
    assert "previewDrawer" in html
    assert "Synspective" in html


def test_dashboard_document_preview_blocks_path_traversal(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    safe_dir = tmp_path / "outputs"
    safe_dir.mkdir()
    good_pdf = safe_dir / "cv.pdf"
    good_pdf.write_bytes(b"%PDF-1.4 ok")

    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("top-secret", encoding="utf-8")

    with db.session() as session:
        job = JobRecord(
            dedup_hash="sec1", source="test", market="jp", company="SafeCo",
            title="Engineer", url="https://example.com",
        )
        session.add(job)
        session.flush()
        d_ok = DocumentRecord(
            job_id=job.id, doc_type="ats_cv", language="en", file_path=str(good_pdf), audit_passed=True
        )
        d_bad = DocumentRecord(
            job_id=job.id, doc_type="ats_cv", language="en", file_path=str(secret_file), audit_passed=True
        )
        session.add_all([d_ok, d_bad])
        session.commit()
        ok_id, bad_id = d_ok.id, d_bad.id

    assert resolve_safe_document_path(db, ok_id, allowed_root=safe_dir) == good_pdf.resolve()
    assert resolve_safe_document_path(db, bad_id, allowed_root=safe_dir) is None
