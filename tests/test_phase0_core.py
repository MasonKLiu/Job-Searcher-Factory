"""Phase 0 verification tests: SSOT profile, StealthGuard, HITL state machine, SQLite DB, LLM."""

from __future__ import annotations

from pathlib import Path

import pytest

from job_factory.core.config import (
    FactorySettings,
    load_region_rules,
    load_yaml_file,
)
from job_factory.core.db import ApprovalLogRecord, Database, JobRecord
from job_factory.core.llm import LLMClient
from job_factory.core.state_machine import (
    InvalidStateTransitionError,
    JobStatus,
    assert_valid_transition,
)
from job_factory.core.stealth import StealthGuard

EXAMPLE_PROFILE = Path("config/examples/master_profile.example.yaml")
EXAMPLE_BLOCKLIST = Path("config/examples/stealth_blocklist.example.yaml")


def test_master_profile_targets_jp_primary_and_tw_backup() -> None:
    profile = load_yaml_file(EXAMPLE_PROFILE)
    assert profile["targeting"]["primary_market"] == "jp"
    assert profile["targeting"]["backup_market"] == "tw"
    assert profile["targeting"]["markets"]["jp"]["enabled"] is True
    assert profile["targeting"]["markets"]["tw"]["enabled"] is True

    # Anti-hallucination guardrail: Japanese JLPT N2 is not yet certified
    ja_langs = [lang for lang in profile["languages"] if lang["name"] == "Japanese"]
    assert len(ja_langs) == 1
    assert ja_langs[0]["certified"] is False


def test_stealth_guard_blocks_current_employer_and_internships() -> None:
    blocklist = load_yaml_file(EXAMPLE_BLOCKLIST)
    guard = StealthGuard(blocklist)

    # Current employer variants MUST be blocked
    assert not guard.check_job(company="Your Current Employer", title="Full-Stack Engineer").allowed
    assert not guard.check_job(company="現職公司名稱", title="AI Engineer").allowed
    assert not guard.check_job(
        company="Unknown Subsidiary", url="https://careers.current-employer.com/jobs/123"
    ).allowed
    assert not guard.check_job(
        company="Recruiting Agency", contact_email="hr@current-employer.com"
    ).allowed

    # Non-mid-career titles MUST be blocked
    assert not guard.check_job(company="Mercari", title="新卒ソフトウェアエンジニア").allowed
    assert not guard.check_job(company="Line Yahoo", title="Software Engineering Intern").allowed

    # Legitimate target jobs MUST be allowed
    ok = guard.check_job(
        company="Mercari",
        title="Senior Full-Stack / AI Engineer",
        url="https://careers.mercari.com/jobs/999",
    )
    assert ok.allowed


def test_state_machine_enforces_hitl_approval_gate() -> None:
    # Cannot skip approval to APPLIED
    with pytest.raises(InvalidStateTransitionError):
        assert_valid_transition(JobStatus.DISCOVERED, JobStatus.APPLIED)
    with pytest.raises(InvalidStateTransitionError):
        assert_valid_transition(JobStatus.PENDING_APPROVAL, JobStatus.APPLIED)

    # Valid path through approval gate
    db = Database(Path(":memory:"))
    db.init_db()
    with db.session() as session:
        job = JobRecord(
            dedup_hash="abc123",
            source="tokyodev",
            market="jp",
            company="SmartNews",
            title="AI / Full-Stack Engineer",
            url="https://example.com/job/1",
        )
        session.add(job)
        session.flush()

        for next_state in [
            JobStatus.QUALIFIED,
            JobStatus.DRAFTING,
            JobStatus.PENDING_APPROVAL,
            JobStatus.APPROVED,
            JobStatus.APPLIED,
        ]:
            db.transition_job(session, job, next_state, actor="human")

        session.commit()
        assert job.status == JobStatus.APPLIED.value
        logs = session.query(ApprovalLogRecord).filter_by(job_id=job.id).all()
        assert len(logs) == 5


def test_region_compliance_rules() -> None:
    jp = load_region_rules("jp")
    uk = load_region_rules("uk")
    tw = load_region_rules("tw")

    assert jp["compliance_checks"]["forbid_unverified_jlpt_cert"] is True
    assert "rirekisho" in jp["required_documents_ja"]
    assert "shokumu_keirekisho" in jp["required_documents_ja"]

    assert uk["compliance_checks"]["allow_photo"] is False
    assert uk["compliance_checks"]["allow_dob"] is False
    assert tw["compliance_checks"]["allow_photo"] is False


def test_llm_client_tier_resolution() -> None:
    settings = FactorySettings(
        llm_provider="gemini",
        llm_fast_model="gemini-2.5-flash",
        llm_strong_model="gemini-2.5-pro",
    )
    client = LLMClient(settings)
    assert client.resolve_model("fast") == "gemini-2.5-flash"
    assert client.resolve_model("strong") == "gemini-2.5-pro"
