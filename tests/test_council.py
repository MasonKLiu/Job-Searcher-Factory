"""Agent Council: role debate, review-and-revise loop, blackboard records, graceful degradation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel

from job_factory.agents.council import (
    Council,
    CriticOpinion,
    EvaluationVerdict,
    FactReview,
    LetterDraft,
    MatchOpinion,
    Rebuttal,
    ReplyDraft,
    ResearchNotes,
    StyleReview,
    evaluate_pending_with_council,
)
from job_factory.agents.tailor import TailorAgent
from job_factory.core.config import load_yaml_file
from job_factory.core.db import AgentMessageRecord, CouncilSessionRecord, Database, JobRecord
from job_factory.core.providers import LLMResponse, ProviderUnavailableError
from job_factory.core.state_machine import JobStatus

EXAMPLE_PROFILE = Path("config/examples/master_profile.example.yaml")


class FakeRouter:
    """Returns scripted answers per (role route, schema); records every call."""

    def __init__(self, script: dict[str, list[Any]], down: set[str] | None = None) -> None:
        self.script = script
        self.down = down or set()
        self.calls: list[tuple[str, str]] = []

    def is_available(self, role: str) -> bool:
        return role not in self.down

    def generate_structured(self, role: str, prompt: str, schema: type[BaseModel], *, system_prompt: str = ""):
        self.calls.append((role, schema.__name__))
        if role in self.down:
            raise ProviderUnavailableError(f"{role} down")
        queue = self.script[f"{role}:{schema.__name__}"]
        answer = queue.pop(0) if len(queue) > 1 else queue[0]
        return answer, LLMResponse(provider=f"fake-{role}", model="m", content="")


def _db_with_job(status: JobStatus = JobStatus.QUALIFIED, score: float = 72.0) -> tuple[Database, int]:
    db = Database(Path(":memory:"))
    db.init_db()
    with db.session() as session:
        job = JobRecord(
            dedup_hash="c1", source="tokyodev", market="jp", company="Acme AI", title="Senior AI Engineer",
            url="https://example.com/1", description="Build LLM agents with Python and Next.js. Visa sponsorship.",
            language_requirement="english", score=score, status=status.value,
        )
        session.add(job)
        session.commit()
        return db, job.id


def _eval_script(decision: str, score: float) -> dict[str, list[Any]]:
    return {
        "researcher:ResearchNotes": [ResearchNotes(must_haves=["Python", "LLM"], summary_zh="需要 LLM 實務")],
        "evaluator:MatchOpinion": [MatchOpinion(score=80, fit_points=["LLM agents"], argument_zh="技術高度吻合")],
        "critic:CriticOpinion": [CriticOpinion(suggested_score=55, rejection_risks=["無日本經驗"], argument_zh="缺在地經驗")],
        "evaluator:Rebuttal": [Rebuttal(revised_score=76, concede=["在地經驗"], argument_zh="略降分數")],
        "critic:Rebuttal": [Rebuttal(revised_score=62, push_back=["簽證"], argument_zh="仍有簽證風險")],
        "captain:EvaluationVerdict": [EvaluationVerdict(score=score, decision=decision, rationale_zh="綜合判斷")],
    }


def test_evaluation_meeting_runs_three_rounds_and_records_blackboard() -> None:
    db, job_id = _db_with_job()
    router = FakeRouter(_eval_script("pursue", 78))
    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=router)  # type: ignore[arg-type]

    outcomes = evaluate_pending_with_council(council, qualify_min_score=70, min_baseline=60)
    assert len(outcomes) == 1 and outcomes[0].verdict == "pursue" and outcomes[0].score == 78
    assert outcomes[0].llm_calls == 6

    with db.session() as session:
        msgs = session.query(AgentMessageRecord).order_by(AgentMessageRecord.id).all()
        kinds = [(m.round, m.role, m.kind) for m in msgs]
        assert kinds[0] == (0, "captain", "brief")
        assert {(1, "researcher", "opinion"), (1, "matcher", "opinion"), (1, "critic", "opinion")} <= set(kinds)
        assert {(2, "matcher", "rebuttal"), (2, "critic", "rebuttal")} <= set(kinds)
        assert kinds[-1] == (3, "captain", "verdict")
        job = session.get(JobRecord, job_id)
        assert job.score == 78 and "Agent 會議 pursue" in job.score_rationale

    # Already discussed jobs are not re-convened automatically
    assert evaluate_pending_with_council(council, qualify_min_score=70, min_baseline=60) == []


def test_skip_verdict_moves_job_out_of_shortlist() -> None:
    db, job_id = _db_with_job()
    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=FakeRouter(_eval_script("skip", 50)))  # type: ignore[arg-type]
    evaluate_pending_with_council(council, qualify_min_score=70, min_baseline=60)
    with db.session() as session:
        assert session.get(JobRecord, job_id).status == JobStatus.FILTERED_OUT.value


def test_captain_down_falls_back_to_team_average() -> None:
    db, _ = _db_with_job()
    router = FakeRouter(_eval_script("pursue", 90), down={"captain"})
    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=router)  # type: ignore[arg-type]
    with db.session() as session:
        job = session.query(JobRecord).first()
    out = council.evaluate_job(job, baseline_score=72)
    assert out.status == "degraded" and out.score == round((80 + 76 + 62) / 3, 1)


def _package(db: Database):
    profile = load_yaml_file(EXAMPLE_PROFILE)
    with db.session() as session:
        job = session.query(JobRecord).first()
    return profile, job, TailorAgent(profile=profile, llm_client=None).tailor(job, use_llm=False)


def test_write_meeting_revises_until_fact_checker_and_auditor_pass() -> None:
    db, _ = _db_with_job()
    profile, job, package = _package(db)
    bad = LetterDraft(subject="S", motivation="M", cover_letter_body="I passed JLPT N2 certified. Best regards", change_note_zh="初稿")
    good = LetterDraft(subject="S2", motivation="M2", cover_letter_body="Grounded letter. Best regards", change_note_zh="移除未證實證照")
    router = FakeRouter(
        {
            "tailor:LetterDraft": [bad, good],
            "critic:StyleReview": [StyleReview(quality=8, comment_zh="不錯")],
            "fact_checker:FactReview": [FactReview(unsupported_claims=[], comment_zh="無問題")],
        }
    )
    council = Council(db=db, profile=profile, router=router)  # type: ignore[arg-type]
    out = council.refine_package(job, package)

    assert out.verdict == "approve"
    assert out.package.cover_letter_body == "Grounded letter. Best regards"
    assert router.calls.count(("tailor", "LetterDraft")) == 2  # revised once after the rule auditor objected
    with db.session() as session:
        msgs = session.query(AgentMessageRecord).filter_by(session_id=out.session_id).all()
        assert any(m.provider == "rules" and "JLPT" in m.content for m in msgs)
        rec = session.get(CouncilSessionRecord, out.session_id)
        assert rec.meeting == "write" and rec.verdict == "approve" and rec.rounds == 2


def test_write_meeting_keeps_template_when_writer_unavailable() -> None:
    db, _ = _db_with_job()
    profile, job, package = _package(db)
    council = Council(db=db, profile=profile, router=FakeRouter({}, down={"tailor"}))  # type: ignore[arg-type]
    out = council.refine_package(job, package)
    assert out.verdict == "needs_human" and out.package.cover_letter_body == package.cover_letter_body
    assert not council.is_available("write")


def test_reply_meeting_revises_low_quality_draft() -> None:
    db, job_id = _db_with_job(JobStatus.APPLIED)
    router = FakeRouter(
        {
            "tailor:ReplyDraft": [ReplyDraft(reply="hi"), ReplyDraft(reply="Dear team, thank you ...")],
            "critic:StyleReview": [StyleReview(quality=4, issues=["too casual"], comment_zh="太隨便")],
        }
    )
    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=router)  # type: ignore[arg-type]
    out = council.draft_reply(job_id=job_id, sender="hr@acme.ai", subject="Interview", body="Let's talk", template="T", lang="en")
    assert out.reply == "Dear team, thank you ..." and out.llm_calls == 3


def test_dashboard_shows_council_room_transcript() -> None:
    from job_factory.ui.dashboard import render_dashboard_html

    db, job_id = _db_with_job()
    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=FakeRouter(_eval_script("pursue", 78)))  # type: ignore[arg-type]
    with db.session() as session:
        job = session.get(JobRecord, job_id)
    council.evaluate_job(job, baseline_score=72)

    html = render_dashboard_html(db, csrf_token="t")
    assert "Agent 會議室 (1)" in html
    assert "評估會議" in html and "Senior AI Engineer" in html
    assert "fake-critic" in html and "缺在地經驗" in html
    assert "verdict-pursue" in html


def test_role_prompts_pin_traditional_chinese() -> None:
    db, job_id = _db_with_job()
    seen: list[str] = []

    class SpyRouter(FakeRouter):
        def generate_structured(self, role, prompt, schema, *, system_prompt=""):
            seen.append(system_prompt)
            return super().generate_structured(role, prompt, schema, system_prompt=system_prompt)

    council = Council(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), router=SpyRouter(_eval_script("pursue", 78)))  # type: ignore[arg-type]
    with db.session() as session:
        job = session.get(JobRecord, job_id)
    council.evaluate_job(job, baseline_score=72)
    assert seen and all("Traditional Chinese" in s for s in seen)
