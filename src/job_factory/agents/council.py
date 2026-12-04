"""Agent Council: a Grok-style team of role agents that talk, debate and review each other.

Three meetings sit on the judgement points of the deterministic pipeline:

- evaluate: researcher + matcher + critic think in parallel, then matcher and critic rebut each
  other, then the captain synthesises a score and a pursue / maybe / skip verdict.
- write:    writer drafts the cover letter from SSOT facts only, critic (recruiter view) and
  fact-checker (LLM + rule auditor) review in parallel, the writer revises (max N rounds),
  then the captain approves or flags it for the human.
- reply:    writer drafts an inbound-mail reply, critic checks etiquette, writer revises once.

Every utterance is stored in `agent_messages` (the shared blackboard) so the dashboard can show
why a job was recommended and how a letter changed. Each role is routed to its own provider chain
(config/providers.yaml), so different vendors review each other. Any failure degrades gracefully
to the existing deterministic result; the human approval gate is unchanged.
"""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from job_factory.agents.auditor import AuditorAgent
from job_factory.agents.tailor import TailoredPackage
from job_factory.core.config import FactorySettings, load_master_profile, load_region_rules
from job_factory.core.db import AgentMessageRecord, CouncilSessionRecord, Database, JobRecord
from job_factory.core.persona import candidate_brief, uncertified_language_notes
from job_factory.core.providers import LLMRouter, ProviderUnavailableError

Meeting = Literal["evaluate", "write", "reply"]


@dataclass(frozen=True)
class RoleSpec:
    key: str
    title_zh: str
    route: str  # provider role in config/providers.yaml
    persona: str


ZH_TW_RULE = (
    "Language rule: every field whose name ends in _zh must be written in Traditional Chinese "
    "as used in Taiwan (繁體中文，臺灣用語). Never use Simplified Chinese characters."
)

ROLES: dict[str, RoleSpec] = {
    "captain": RoleSpec(
        "captain", "隊長", "captain",
        "You are the team captain. You weigh every teammate's argument, resolve disagreements "
        "explicitly, and give one clear decision. You never invent facts.",
    ),
    "researcher": RoleSpec(
        "researcher", "調查員", "researcher",
        "You are the researcher. Read the job description closely and extract hard requirements, "
        "nice-to-haves, visa / relocation / language signals, salary signals and red flags. "
        "Only state what the posting says or clearly implies; mark guesses as guesses.",
    ),
    "matcher": RoleSpec(
        "matcher", "審評員", "evaluator",
        "You are the matcher. Compare the job with the candidate's profile and expectations "
        "(salary floor, markets, visa needs, language level) and score the fit honestly.",
    ),
    "critic": RoleSpec(
        "critic", "反方招募官", "critic",
        "You are a sceptical senior recruiter at the hiring company. Argue why this candidate "
        "would be rejected or why the material is weak. Be concrete and blunt, not rude.",
    ),
    "writer": RoleSpec(
        "writer", "撰稿員", "tailor",
        "You are the writer. You write persuasive, natural application text in the requested "
        "language and local business etiquette, using ONLY the candidate facts you are given.",
    ),
    "fact_checker": RoleSpec(
        "fact_checker", "事實審查員", "fact_checker",
        "You are the fact-checker. Compare every factual claim in the text with the candidate facts "
        "given. Flag any number, title, certificate, employer, skill or duration not supported.",
    ),
}


# ----------------------------- structured outputs -----------------------------
class ResearchNotes(BaseModel):
    must_haves: list[str] = Field(default_factory=list)
    nice_to_haves: list[str] = Field(default_factory=list)
    visa_language_salary_signals: list[str] = Field(default_factory=list)
    red_flags: list[str] = Field(default_factory=list)
    summary_zh: str = ""


class MatchOpinion(BaseModel):
    score: float = Field(ge=0, le=100)
    fit_points: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    argument_zh: str = ""


class CriticOpinion(BaseModel):
    rejection_risks: list[str] = Field(default_factory=list)
    suggested_score: float = Field(ge=0, le=100)
    argument_zh: str = ""


class Rebuttal(BaseModel):
    revised_score: float = Field(ge=0, le=100)
    concede: list[str] = Field(default_factory=list)
    push_back: list[str] = Field(default_factory=list)
    argument_zh: str = ""


class EvaluationVerdict(BaseModel):
    score: float = Field(ge=0, le=100)
    decision: Literal["pursue", "maybe", "skip"]
    rationale_zh: str
    key_risks: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(default_factory=list)


class LetterDraft(BaseModel):
    subject: str
    motivation: str
    cover_letter_body: str
    change_note_zh: str = ""


class StyleReview(BaseModel):
    quality: int = Field(ge=1, le=10)
    issues: list[str] = Field(default_factory=list)
    comment_zh: str = ""


class FactReview(BaseModel):
    unsupported_claims: list[str] = Field(default_factory=list)
    comment_zh: str = ""


class WriteVerdict(BaseModel):
    decision: Literal["approve", "needs_human"]
    summary_zh: str


class ReplyDraft(BaseModel):
    reply: str
    change_note_zh: str = ""


# ----------------------------- results -----------------------------
@dataclass
class CouncilOutcome:
    session_id: str
    meeting: str
    status: str = "done"
    verdict: str = ""
    score: float | None = None
    summary: str = ""
    llm_calls: int = 0
    package: TailoredPackage | None = None
    reply: str = ""
    errors: list[str] = field(default_factory=list)


class Council:
    """Runs council meetings and records the conversation on the shared blackboard."""

    def __init__(
        self,
        db: Database,
        profile: dict[str, Any],
        router: LLMRouter,
        *,
        max_write_rounds: int = 2,
        min_quality: int = 7,
        auditor: AuditorAgent | None = None,
    ) -> None:
        self.db = db
        self.profile = profile
        self.router = router
        self.max_write_rounds = max_write_rounds
        self.min_quality = min_quality
        self.auditor = auditor or AuditorAgent()

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> Council:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        return cls(db=db, profile=load_master_profile(cfg), router=LLMRouter(cfg))

    # ----------------------------- availability -----------------------------
    def is_available(self, meeting: Meeting = "evaluate") -> bool:
        needed = {
            "evaluate": ("captain", "matcher"),
            "write": ("writer",),
            "reply": ("writer",),
        }[meeting]
        return all(self.router.is_available(ROLES[r].route) for r in needed)

    # ----------------------------- blackboard -----------------------------
    def _open(self, meeting: str, job_id: int | None) -> str:
        sid = str(uuid.uuid4())
        with self.db.session() as session:
            session.add(CouncilSessionRecord(id=sid, job_id=job_id, meeting=meeting))
            session.commit()
        return sid

    def _post(
        self,
        sid: str,
        job_id: int | None,
        rnd: int,
        role: str,
        kind: str,
        content: str,
        *,
        provider: str = "",
        payload: BaseModel | dict[str, Any] | None = None,
    ) -> None:
        if isinstance(payload, BaseModel):
            payload = payload.model_dump()
        with self.db.session() as session:
            session.add(
                AgentMessageRecord(
                    session_id=sid,
                    job_id=job_id,
                    round=rnd,
                    role=role,
                    kind=kind,
                    provider=provider,
                    content=content,
                    payload_json=json.dumps(payload, ensure_ascii=False) if payload else "",
                )
            )
            session.commit()

    def _close(self, sid: str, outcome: CouncilOutcome, rounds: int) -> None:
        with self.db.session() as session:
            rec = session.get(CouncilSessionRecord, sid)
            if rec is None:
                return
            rec.status = outcome.status
            rec.verdict = outcome.verdict
            rec.score = outcome.score
            rec.summary = outcome.summary
            rec.rounds = rounds
            rec.llm_calls = outcome.llm_calls
            rec.finished_at = datetime.now(UTC)
            session.commit()

    def _ask(self, role: str, task: str, schema: type[BaseModel]) -> tuple[BaseModel, str]:
        spec = ROLES[role]
        system = f"{spec.persona}\n{ZH_TW_RULE}\nCandidate: {candidate_brief(self.profile)}"
        result, resp = self.router.generate_structured(spec.route, task, schema, system_prompt=system)
        return result, resp.provider

    def _ask_many(
        self, jobs: dict[str, tuple[str, str, type[BaseModel]]]
    ) -> dict[str, tuple[BaseModel | None, str, str]]:
        """Run several roles in parallel. Returns role -> (result|None, provider, error)."""

        def run(item: tuple[str, str, type[BaseModel]]) -> tuple[BaseModel | None, str, str]:
            role, task, schema = item
            try:
                result, provider = self._ask(role, task, schema)
                return result, provider, ""
            except ProviderUnavailableError as exc:
                return None, "", str(exc)

        with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
            futures = {key: pool.submit(run, item) for key, item in jobs.items()}
            return {key: fut.result() for key, fut in futures.items()}

    # ----------------------------- helpers -----------------------------
    @staticmethod
    def _job_text(job: JobRecord) -> str:
        return (
            f"Company: {job.company}\nTitle: {job.title}\nMarket: {job.market}\n"
            f"Location: {job.location}\nWork mode: {job.work_mode}\nSalary: {job.salary_raw or 'not stated'}\n"
            f"URL: {job.url}\nDescription:\n{(job.description or '')[:3500]}"
        )

    def _expectations(self) -> str:
        markets = (self.profile.get("targeting", {}) or {}).get("markets", {}) or {}
        return json.dumps(markets, ensure_ascii=False)

    def _facts(self, package: TailoredPackage) -> str:
        lines = [f"Headline: {package.headline}", f"Summary: {package.summary}"]
        pitch = (self.profile.get("cover_letter_pitch", {}) or {}).get(package.language) or ""
        if pitch:
            lines.append(f"Pitch: {pitch}")
        lines += [f"- [{h.source_id}] {h.text}" for h in package.selected_highlights]
        lines += [f"- [{p.source_id}] {p.name}: {p.description}" for p in package.selected_projects]
        for group, skills in package.skills_grouped.items():
            if skills:
                lines.append(f"Skills/{group}: {', '.join(skills)}")
        notes = uncertified_language_notes(self.profile)
        if notes:
            lines.append("Uncertified (never claim certification): " + "; ".join(notes))
        ident = self.profile.get("identity", {}) or {}
        lines.append(f"Signature names: {ident.get('full_name_en', '')} / {ident.get('full_name_ja', '')} / {ident.get('full_name_zh', '')}")
        lines.append(f"Email: {ident.get('email', '')}")
        return "\n".join(lines)

    @staticmethod
    def _bullets(items: list[str]) -> str:
        return "\n".join(f"・{i}" for i in items) if items else "（無）"

    # ============================== EVALUATE ==============================
    def evaluate_job(self, job: JobRecord, *, baseline_score: float | None = None) -> CouncilOutcome:
        sid = self._open("evaluate", job.id)
        out = CouncilOutcome(session_id=sid, meeting="evaluate")
        job_text = self._job_text(job)
        brief = (
            f"議題：是否值得投遞 #{job.id} {job.company}《{job.title}》。"
            f"規則引擎初評 {baseline_score if baseline_score is not None else job.score}"
            f"（{job.score_rationale or '無'}）。調查員拆解 JD，審評員對照期望打分，反方招募官找拒絕理由。"
        )
        self._post(sid, job.id, 0, "captain", "brief", brief)

        # Round 1: think in parallel
        r1 = self._ask_many(
            {
                "researcher": ("researcher", f"Analyse this job posting.\n{job_text}", ResearchNotes),
                "matcher": (
                    "matcher",
                    (f"Candidate expectations per market: {self._expectations()}\n"
                    f"Rule-engine baseline: {baseline_score}\n{job_text}"),
                    MatchOpinion,
                ),
                "critic": ("critic", f"Why might the company reject this candidate?\n{job_text}", CriticOpinion),
            }
        )
        opinions: dict[str, BaseModel] = {}
        for role, (result, provider, err) in r1.items():
            if result is None:
                out.errors.append(f"{role}: {err}")
                self._post(sid, job.id, 1, role, "error", err[:500])
                continue
            out.llm_calls += 1
            opinions[role] = result
            text = getattr(result, "argument_zh", "") or getattr(result, "summary_zh", "")
            self._post(sid, job.id, 1, role, "opinion", text, provider=provider, payload=result)

        matcher = opinions.get("matcher")
        if matcher is None:
            out.status = "degraded"
            out.summary = "審評員無法發言，維持規則分數。"
            self._close(sid, out, rounds=1)
            return out

        # Round 2: matcher and critic rebut each other
        transcript_r1 = json.dumps(
            {k: v.model_dump() for k, v in opinions.items()}, ensure_ascii=False
        )
        r2_jobs: dict[str, tuple[str, str, type[BaseModel]]] = {
            "matcher": (
                "matcher",
                (f"Round 1 opinions from the team: {transcript_r1}\n"
                "Respond to the critic: concede valid points, push back on weak ones, revise your score."),
                Rebuttal,
            )
        }
        if "critic" in opinions:
            r2_jobs["critic"] = (
                "critic",
                (f"Round 1 opinions from the team: {transcript_r1}\n"
                "Respond to the matcher: concede or push back, give your revised score."),
                Rebuttal,
            )
        rebuttals: dict[str, BaseModel] = {}
        for role, (result, provider, err) in self._ask_many(r2_jobs).items():
            if result is None:
                out.errors.append(f"{role}: {err}")
                self._post(sid, job.id, 2, role, "error", err[:500])
                continue
            out.llm_calls += 1
            rebuttals[role] = result
            self._post(sid, job.id, 2, role, "rebuttal", result.argument_zh, provider=provider, payload=result)

        # Round 3: captain synthesis
        debate = json.dumps(
            {
                "round1": {k: v.model_dump() for k, v in opinions.items()},
                "round2": {k: v.model_dump() for k, v in rebuttals.items()},
            },
            ensure_ascii=False,
        )
        try:
            verdict, provider = self._ask(
                "captain",
                f"Job:\n{job_text}\n\nTeam debate: {debate}\n"
                "Decide: pursue (apply), maybe, or skip. Give the final 0-100 score, a Traditional "
                "Chinese rationale (<=120 chars), key risks and interview talking points.",
                EvaluationVerdict,
            )
            out.llm_calls += 1
        except ProviderUnavailableError as exc:
            # Captain unavailable: average the voices we have.
            scores = [matcher.score] + [r.revised_score for r in rebuttals.values()]
            avg = round(sum(scores) / len(scores), 1)
            verdict = EvaluationVerdict(
                score=avg,
                decision="pursue" if avg >= 75 else "maybe" if avg >= 60 else "skip",
                rationale_zh="隊長無法發言，取團隊分數平均。",
            )
            provider = "fallback"
            out.status = "degraded"
            out.errors.append(f"captain: {exc}")
        self._post(sid, job.id, 3, "captain", "verdict", verdict.rationale_zh, provider=provider, payload=verdict)
        out.verdict = verdict.decision
        out.score = round(float(verdict.score), 1)
        out.summary = verdict.rationale_zh
        if out.errors and out.status == "done":
            out.status = "degraded"
        self._close(sid, out, rounds=3)
        return out

    # ============================== WRITE ==============================
    def refine_package(self, job: JobRecord, package: TailoredPackage) -> CouncilOutcome:
        """Writer -> (critic || fact-checker + rule auditor) -> revise loop -> captain."""
        sid = self._open("write", job.id)
        out = CouncilOutcome(session_id=sid, meeting="write", package=package)
        facts = self._facts(package)
        job_text = self._job_text(job)
        region_rules = load_region_rules(job.market)
        lang = package.language
        self._post(
            sid, job.id, 0, "captain", "brief",
            f"議題：為 {job.company}《{job.title}》撰寫 {lang} 求職信。只能使用履歷事實；"
            f"反方招募官與事實審查員審稿，最多 {self.max_write_rounds} 輪修訂。",
        )
        current = LetterDraft(
            subject=package.cover_letter_subject,
            motivation=package.motivation_text,
            cover_letter_body=package.cover_letter_body,
        )
        feedback = ""
        rnd = 0
        approved_draft: LetterDraft | None = None
        while rnd < self.max_write_rounds:
            rnd += 1
            task = (
                f"Language: {lang}. Job:\n{job_text}\n\nCandidate facts (the ONLY facts you may use):\n{facts}\n\n"
                f"Current draft:\n{current.model_dump_json()}\n"
                + (f"\nReviewer feedback to fix:\n{feedback}\n" if feedback else "")
                + "Rewrite the subject, motivation paragraph and full cover letter body so they speak to "
                "this job's needs. Keep the signature, contact lines and local etiquette "
                "(Japanese keigo ending with 何卒よろしくお願い申し上げます for ja)."
            )
            try:
                draft, provider = self._ask("writer", task, LetterDraft)
                out.llm_calls += 1
            except ProviderUnavailableError as exc:
                out.errors.append(f"writer: {exc}")
                self._post(sid, job.id, rnd, "writer", "error", str(exc)[:500])
                break
            self._post(sid, job.id, rnd, "writer", "draft", draft.change_note_zh or "完成初稿", provider=provider, payload=draft)
            current = draft

            reviews = self._ask_many(
                {
                    "critic": (
                        "critic",
                        (f"Job:\n{job_text}\n\nReview this application letter as the recruiter:\n"
                        f"{draft.model_dump_json()}\nRate 1-10 and list concrete issues."),
                        StyleReview,
                    ),
                    "fact_checker": (
                        "fact_checker",
                        (f"Candidate facts:\n{facts}\n\nLetter:\n{draft.model_dump_json()}\n"
                        "List every claim not supported by the facts."),
                        FactReview,
                    ),
                }
            )
            issues: list[str] = []
            quality = 10
            for role, (result, provider, err) in reviews.items():
                if result is None:
                    out.errors.append(f"{role}: {err}")
                    self._post(sid, job.id, rnd, role, "error", err[:500])
                    continue
                out.llm_calls += 1
                self._post(sid, job.id, rnd, role, "review", result.comment_zh, provider=provider, payload=result)
                if isinstance(result, StyleReview):
                    quality = result.quality
                    if result.quality < self.min_quality:
                        issues += result.issues
                if isinstance(result, FactReview):
                    issues += [f"Unsupported claim: {c}" for c in result.unsupported_claims]

            # Deterministic auditor always has the last word on hallucination & PII rules
            trial = package.model_copy(
                update={
                    "cover_letter_subject": draft.subject,
                    "motivation_text": draft.motivation,
                    "cover_letter_body": draft.cover_letter_body,
                }
            )
            audit = self.auditor.audit(trial, {"cover_letter": draft.cover_letter_body}, self.profile, region_rules)
            rule_errors = [f.message for f in audit.findings if f.severity == "error"]
            if rule_errors:
                issues += rule_errors
                self._post(sid, job.id, rnd, "fact_checker", "review", "規則審查未通過：" + "；".join(rule_errors), provider="rules")

            if not issues and quality >= self.min_quality:
                approved_draft = draft
                break
            feedback = "\n".join(f"- {i}" for i in issues) or f"- Recruiter rated it {quality}/10; make it stronger."

        final = approved_draft
        if final is not None:
            out.package = package.model_copy(
                update={
                    "cover_letter_subject": final.subject,
                    "motivation_text": final.motivation,
                    "cover_letter_body": final.cover_letter_body,
                    "used_llm": True,
                }
            )
            out.verdict = "approve"
            out.summary = f"第 {rnd} 輪通過審稿。"
        else:
            out.verdict = "needs_human"
            out.summary = "審稿未在輪數內通過，保留原始範本信，請人工確認。" if out.llm_calls else "撰稿員無法發言，保留原始範本信。"
            out.status = "degraded"
        self._post(sid, job.id, rnd + 1, "captain", "verdict", out.summary, provider="council")
        self._close(sid, out, rounds=rnd)
        return out

    # ============================== REPLY ==============================
    def draft_reply(
        self, *, job_id: int | None, sender: str, subject: str, body: str, template: str, lang: str
    ) -> CouncilOutcome:
        sid = self._open("reply", job_id)
        out = CouncilOutcome(session_id=sid, meeting="reply", reply=template)
        mail = f"From: {sender}\nSubject: {subject}\nBody:\n{body[:2500]}"
        self._post(sid, job_id, 0, "captain", "brief", f"議題：回覆「{subject[:60]}」，語言 {lang}。")
        try:
            draft, provider = self._ask(
                "writer",
                f"Inbound mail:\n{mail}\n\nTemplate reply:\n{template}\n\nWrite the reply in {lang} with "
                "proper business etiquette. Keep placeholders like 【...】 or [...] for things only the "
                "candidate knows (dates, numbers). Do not invent facts.",
                ReplyDraft,
            )
            out.llm_calls += 1
            self._post(sid, job_id, 1, "writer", "draft", draft.change_note_zh or "完成回信草稿", provider=provider, payload=draft)
            review, provider = self._ask(
                "critic",
                f"Inbound mail:\n{mail}\n\nReply draft:\n{draft.reply}\nReview tone, etiquette and accuracy (1-10).",
                StyleReview,
            )
            out.llm_calls += 1
            self._post(sid, job_id, 1, "critic", "review", review.comment_zh, provider=provider, payload=review)
            final = draft
            if review.quality < self.min_quality and review.issues:
                final, provider = self._ask(
                    "writer",
                    f"Inbound mail:\n{mail}\n\nYour draft:\n{draft.reply}\nFix these issues:\n"
                    + "\n".join(f"- {i}" for i in review.issues),
                    ReplyDraft,
                )
                out.llm_calls += 1
                self._post(sid, job_id, 2, "writer", "draft", final.change_note_zh or "依審稿修訂", provider=provider, payload=final)
            out.reply = final.reply
            out.verdict = "approve"
            out.summary = "回信草稿已由反方審過，仍需你確認後寄出。"
        except ProviderUnavailableError as exc:
            out.errors.append(str(exc))
            out.status = "degraded"
            out.verdict = "needs_human"
            out.summary = "會議無法完成，保留範本回信。"
        self._post(sid, job_id, 3, "captain", "verdict", out.summary, provider="council")
        self._close(sid, out, rounds=2)
        return out


# ============================== batch helpers ==============================
def council_settings(rubric: dict[str, Any]) -> tuple[float, int]:
    """(min rule score to convene an evaluation meeting, max meetings per run) from scoring_rubric.yaml."""
    t = rubric.get("thresholds", {}) or {}
    return float(t.get("council_min_baseline", 60)), int(t.get("council_max_jobs_per_run", 8))


def evaluate_pending_with_council(
    council: Council,
    *,
    qualify_min_score: float,
    min_baseline: float = 60.0,
    limit: int = 8,
    job_id: int | None = None,
) -> list[CouncilOutcome]:
    """Convene evaluation meetings for the most promising jobs not yet discussed by the council."""
    from job_factory.core.state_machine import JobStatus  # local: keep module import light

    with council.db.session() as session:
        discussed = {
            jid
            for (jid,) in session.query(CouncilSessionRecord.job_id)
            .filter(CouncilSessionRecord.meeting == "evaluate")
            .all()
        }
        query = session.query(JobRecord)
        if job_id is not None:
            query = query.filter(JobRecord.id == job_id)
        else:
            query = query.filter(
                JobRecord.status.in_([JobStatus.QUALIFIED.value, JobStatus.FILTERED_OUT.value]),
                JobRecord.stealth_blocked_reason == "",
                JobRecord.score >= min_baseline,
            ).order_by(JobRecord.score.desc())
        candidates = [j for j in query.all() if job_id is not None or j.id not in discussed][:limit]

    outcomes: list[CouncilOutcome] = []
    for job in candidates:
        baseline = job.score
        outcome = council.evaluate_job(job, baseline_score=baseline)
        outcomes.append(outcome)
        if outcome.score is None:
            continue
        with council.db.session() as session:
            rec = session.get(JobRecord, job.id)
            if rec is None:
                continue
            rec.score = outcome.score
            rec.score_rationale = f"[Agent 會議 {outcome.verdict}] {outcome.summary}"
            target = (
                JobStatus.QUALIFIED
                if outcome.score >= qualify_min_score and outcome.verdict != "skip"
                else JobStatus.FILTERED_OUT
            )
            if rec.status in (JobStatus.QUALIFIED.value, JobStatus.FILTERED_OUT.value) and rec.status != target.value:
                council.db.transition_job(
                    session,
                    rec,
                    target,
                    actor="agent_council",
                    action="council_evaluate",
                    comment=f"score {baseline} -> {outcome.score}; {outcome.summary}",
                )
            session.commit()
    return outcomes
