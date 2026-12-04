"""Opportunity Evaluator Agent: hybrid deterministic + LLM scoring for JP/TW/UK jobs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from job_factory.core.config import (
    FactorySettings,
    load_master_profile,
    load_yaml_file,
)
from job_factory.core.db import Database, JobRecord
from job_factory.core.llm import LLMClient
from job_factory.core.persona import candidate_brief
from job_factory.core.state_machine import JobStatus


@dataclass(frozen=True)
class EvaluationResult:
    score: float
    qualified: bool
    visa_sponsorship: str
    language_requirement: str
    rationale: str
    used_llm: bool = False


class LLMEvaluation(BaseModel):
    """Structured output contract for LLM job scoring."""

    score: float = Field(ge=0, le=100)
    visa_sponsorship: Literal["yes", "no", "not_needed", "unknown"] = "unknown"
    language_requirement: Literal["english", "ja_n2", "ja_native", "zh_tw", "unknown"] = "unknown"
    rationale: str = Field(default="", max_length=400)


@dataclass
class ScoringBatchSummary:
    evaluated: int = 0
    qualified: int = 0
    filtered_out: int = 0
    llm_calls: int = 0


CORE_TECH_KEYWORDS = [
    "next.js",
    "nextjs",
    "typescript",
    "react",
    "vue",
    "go",
    "golang",
    "python",
    "rust",
    ".net",
    "c#",
    "graphql",
    "llm",
    "ai",
    "rag",
    "mcp",
    "agent",
    "multi-agent",
    "ollama",
    "langgraph",
    "docker",
    "postgresql",
    "oracle",
    "sql server",
    "redis",
]

ROLE_KEYWORDS = [
    "full-stack",
    "full stack",
    "fullstack",
    "ai engineer",
    "llm engineer",
    "machine learning",
    "software engineer",
    "backend",
    "tech lead",
    "team lead",
    "senior",
    "フルスタック",
    "aiエンジニア",
    "生成ai",
    "全端",
    "工程師",
]

DOMAIN_KEYWORDS = [
    "erp",
    "mes",
    "manufacturing",
    "global",
    "saas",
    "enterprise",
    "devtools",
    "platform",
    "b2b",
]


NON_TARGET_TITLE_KEYWORDS = [
    "product manager",
    "project manager",
    "ui/ux",
    "ux designer",
    "ui designer",
    "qa engineer",
    "quality assurance",
    "robotics",
    "motion planning",
    "perception",
    "field services",
    "hardware",
    "sales",
    "marketing",
    "recruiter",
    "human resources",
    "data entry",
]


def parse_annual_salary(salary_raw: str, market: str) -> tuple[int | None, int | None]:
    """Parse raw JPY/TWD salary strings into annualized (min_amount, max_amount).

    Handles:
      - JP: '¥6.5M ~ ¥10.5M', '¥10,000,000 - ¥15,000,000', '年収 1000万〜1400万円', '月給 70万円'
      - TW: 'TWD 40000.0-', '月薪 50,000~70,000元', '年薪 1,600,000 ~ 2,200,000元', '年薪 180 萬'
    """
    if not salary_raw or not salary_raw.strip():
        return None, None
    text = salary_raw.strip()
    lower = text.lower()

    # Detect monthly vs annual hints
    is_monthly = any(tok in lower for tok in ("月薪", "月給", "/mo", "per month", "monthly"))
    is_annual = any(tok in lower for tok in ("年薪", "年収", "/yr", "per year", "annual"))

    # Match numbers with optional M / K / 萬 / 万 suffixes
    matches = re.findall(r"(\d[\d,]*(?:\.\d+)?)\s*([mMkK萬万])?", text)
    if not matches:
        return None, None

    values: list[int] = []
    for num_str, suffix in matches:
        try:
            val = float(num_str.replace(",", ""))
        except ValueError:
            continue
        suf = (suffix or "").lower()
        if suf == "m":
            val *= 1_000_000
        elif suf == "k":
            val *= 1_000
        elif suf in ("萬", "万"):
            val *= 10_000

        # Heuristic annualization when period isn't explicit:
        # In TW, values between 20,000 and 250,000 are almost always monthly salary (e.g. TWD 40000)
        # In JP, values between 150,000 and 1,500,000 are almost always monthly salary
        if is_monthly or (
            not is_annual
            and (
                (market == "tw" and 20_000 <= val <= 250_000)
                or (market == "jp" and 150_000 <= val <= 1_500_000)
            )
        ):
            val *= 12

        if val >= 100_000:
            values.append(round(val))

    if not values:
        return None, None
    return min(values), max(values)


def _extract_json_object(raw: str) -> dict[str, Any] | None:
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def score_job_deterministic(
    job: JobRecord,
    rubric: dict[str, Any],
    profile: dict[str, Any] | None = None,
) -> EvaluationResult:
    """Fast, zero-cost, 100% deterministic baseline scorer calibrated to the candidate's SSOT."""
    weights = rubric.get("weights", {})
    penalties = rubric.get("hard_penalties", {})
    threshold = float(rubric.get("thresholds", {}).get("qualify_min_score", 70))

    title_lower = job.title.lower()
    text = f"{job.title} {job.description} {job.location} {job.salary_raw}".lower()

    # 1. Technical stack match (default 35 pts)
    w_tech = float(weights.get("technical_match", 0.35)) * 100.0
    matched_tech = [kw for kw in CORE_TECH_KEYWORDS if re.search(rf"(?<!\w){re.escape(kw)}(?!\w)", text)]
    tech_ratio = min(1.0, len(matched_tech) / 4.0) if matched_tech else 0.15
    tech_score = w_tech * tech_ratio

    # 2. Role & seniority fit (default 20 pts) + non-target title guard
    w_role = float(weights.get("role_seniority_fit", 0.20)) * 100.0
    matched_roles = [kw for kw in ROLE_KEYWORDS if kw in title_lower]
    role_ratio = min(1.0, 0.4 + 0.3 * len(matched_roles)) if matched_roles else 0.2
    role_score = w_role * role_ratio

    penalty = 0.0
    notes: list[str] = []

    matched_non_target = [bad for bad in NON_TARGET_TITLE_KEYWORDS if bad in title_lower]
    if matched_non_target:
        role_score = 0.0
        penalty -= 40.0
        notes.append(f"非目標職稱({matched_non_target[0]})")

    # 3. Visa & language fit (default 25 pts)
    w_visa = float(weights.get("visa_and_language_fit", 0.25)) * 100.0
    visa_status = job.visa_sponsorship or "unknown"
    lang_req = job.language_requirement or "unknown"

    if job.market == "tw":
        visa_score = w_visa
        visa_status = "not_needed"
    else:
        # Japan / UK
        no_visa_signals = (
            "no visa sponsorship",
            "must reside in japan",
            "cannot sponsor",
            "日本在住のみ",
            "ビザサポートなし",
        )
        yes_visa_signals = (
            "visa sponsorship",
            "apply from abroad",
            "overseas applicants",
            "ビザサポート",
            "relocation support",
        )
        if visa_status == "no" or any(sig in text for sig in no_visa_signals):
            visa_status = "no"
            visa_score = 0.0
            penalty += float(penalties.get("no_visa_sponsorship_in_jp", -50))
            notes.append("無簽證贊助")
        elif visa_status == "yes" or any(sig in text for sig in yes_visa_signals):
            visa_status = "yes"
            visa_score = w_visa
            notes.append("支援簽證")
        else:
            visa_score = w_visa * 0.65

        native_ja_signals = ("native japanese", "ネイティブレベル必須", "日本語ネイティブ", "jlpt n1 required")
        if any(sig in text for sig in native_ja_signals):
            lang_req = "ja_native"
            penalty += float(penalties.get("requires_native_japanese_only", -35))
            notes.append("要求母語級/N1日文")
        elif lang_req == "english" or "no japanese" in text or "english" in text:
            lang_req = "english"
            notes.append("英語工作環境")
        elif "n2" in text or "ビジネスレベル" in text:
            lang_req = "ja_n2"
            notes.append("日文N2相符")

    # 4. Compensation & work mode (default 15 pts) + numeric salary floor check
    w_comp = float(weights.get("compensation_and_mode", 0.15)) * 100.0
    comp_score = w_comp * 0.7
    if job.work_mode in ("remote", "hybrid"):
        comp_score = w_comp * 0.9

    _min_sal, max_sal = parse_annual_salary(job.salary_raw, job.market)
    markets_cfg = (profile or {}).get("targeting", {}).get("markets", {})
    m_cfg = markets_cfg.get(job.market, {})
    floor_val = int(m_cfg.get(f"min_salary_{'jpy' if job.market == 'jp' else 'twd'}", 0) or 0)
    target_val = int(m_cfg.get(f"target_salary_{'jpy' if job.market == 'jp' else 'twd'}", 0) or 0)

    if max_sal is None:
        penalty += float(penalties.get("missing_salary_info", -5))
    elif floor_val > 0:
        if max_sal < floor_val:
            comp_score = 0.0
            ratio = max_sal / floor_val
            base_pen = float(penalties.get("below_min_salary", -25))
            penalty += base_pen - (15.0 if ratio < 0.65 else 0.0)
            notes.append(f"低於年薪底線({max_sal:,} < {floor_val:,})")
        elif target_val > 0 and max_sal >= target_val:
            comp_score = w_comp
            notes.append("薪資達理想目標")
        else:
            comp_score = w_comp * 0.9
            notes.append("薪資達底線")

    # 5. Domain bonus (default 5 pts)
    w_dom = float(weights.get("domain_bonus", 0.05)) * 100.0
    dom_hits = [kw for kw in DOMAIN_KEYWORDS if kw in text]
    dom_score = w_dom if dom_hits else w_dom * 0.3

    total = max(0.0, min(100.0, round(tech_score + role_score + visa_score + comp_score + dom_score + penalty, 1)))
    tech_str = ", ".join(matched_tech[:6]) if matched_tech else "一般軟體開發"
    note_str = f"；{' / '.join(notes)}" if notes else ""
    rationale = f"技術命中: {tech_str}{note_str}"

    return EvaluationResult(
        score=total,
        qualified=total >= threshold,
        visa_sponsorship=visa_status,
        language_requirement=lang_req,
        rationale=rationale,
        used_llm=False,
    )


class EvaluatorAgent:
    """Scores discovered jobs against Master Profile & Scoring Rubric (LLM + deterministic fallback)."""

    def __init__(
        self,
        db: Database,
        profile: dict[str, Any],
        rubric: dict[str, Any],
        llm_client: LLMClient | None = None,
    ) -> None:
        self.db = db
        self.profile = profile
        self.rubric = rubric
        self.llm_client = llm_client

    @classmethod
    def from_settings(
        cls,
        settings: FactorySettings | None = None,
        rubric_path: Path = Path("config/scoring_rubric.yaml"),
    ) -> EvaluatorAgent:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        profile = load_master_profile(cfg)
        rubric = load_yaml_file(rubric_path)
        llm = LLMClient.for_role(cfg, "evaluator")
        return cls(db=db, profile=profile, rubric=rubric, llm_client=llm)

    def evaluate_job(self, job: JobRecord, *, use_llm: bool = True) -> EvaluationResult:
        baseline = score_job_deterministic(job, self.rubric, profile=self.profile)
        if not use_llm or self.llm_client is None:
            return baseline
        # Save subscription quota: clearly irrelevant jobs keep their rule-based score.
        llm_floor = float(self.rubric.get("thresholds", {}).get("llm_rescore_min_baseline", 40))
        if baseline.score < llm_floor:
            return baseline

        threshold = float(self.rubric.get("thresholds", {}).get("qualify_min_score", 70))
        system_prompt = (
            "You are a strict technical career evaluator for this candidate: "
            f"{candidate_brief(self.profile)} "
            "Return ONLY valid JSON with keys: "
            "score (0-100 number), visa_sponsorship (yes|no|not_needed|unknown), "
            "language_requirement (english|ja_n2|ja_native|zh_tw|unknown), "
            "rationale (concise Traditional Chinese explanation <= 80 chars)."
        )
        prompt = (
            f"Market: {job.market}\nCompany: {job.company}\nTitle: {job.title}\n"
            f"Location: {job.location}\nWork Mode: {job.work_mode}\nSalary: {job.salary_raw}\n"
            f"Baseline Score: {baseline.score} ({baseline.rationale})\n"
            f"Description:\n{job.description[:1500]}"
        )
        try:
            data, _resp = self.llm_client.generate_structured(
                prompt, LLMEvaluation, system_prompt=system_prompt, tier="fast", temperature=0.1
            )
        except Exception:  # noqa: BLE001 - every provider failed: keep the rule-based score
            return baseline
        score = max(0.0, min(100.0, round(float(data.score), 1)))
        return EvaluationResult(
            score=score,
            qualified=score >= threshold,
            visa_sponsorship=data.visa_sponsorship,
            language_requirement=data.language_requirement,
            rationale=data.rationale,
            used_llm=True,
        )

    def score_pending_jobs(
        self,
        *,
        limit: int = 50,
        use_llm: bool = True,
        rescore: bool = False,
    ) -> ScoringBatchSummary:
        summary = ScoringBatchSummary()
        with self.db.session() as session:
            query = session.query(JobRecord)
            if rescore:
                query = query.filter(
                    JobRecord.stealth_blocked_reason == "",
                    JobRecord.status.in_(
                        [
                            JobStatus.DISCOVERED.value,
                            JobStatus.QUALIFIED.value,
                            JobStatus.FILTERED_OUT.value,
                        ]
                    ),
                )
            else:
                query = query.filter_by(status=JobStatus.DISCOVERED.value)
            jobs = query.order_by(JobRecord.created_at.desc()).limit(limit).all()
            for job in jobs:
                result = self.evaluate_job(job, use_llm=use_llm)
                job.score = result.score
                job.visa_sponsorship = result.visa_sponsorship
                job.language_requirement = result.language_requirement
                job.score_rationale = result.rationale

                target_state = JobStatus.QUALIFIED if result.qualified else JobStatus.FILTERED_OUT
                # Allow rescore to cleanly move between QUALIFIED and FILTERED_OUT
                if rescore and job.status != JobStatus.DISCOVERED.value:
                    job.status = target_state.value
                else:
                    self.db.transition_job(
                        session,
                        job,
                        target_state,
                        actor="evaluator_agent" if result.used_llm else "evaluator_rules",
                        action="score_job",
                        comment=f"score={result.score} | {result.rationale}",
                    )
                summary.evaluated += 1
                if result.used_llm:
                    summary.llm_calls += 1
                if result.qualified:
                    summary.qualified += 1
                else:
                    summary.filtered_out += 1
            session.commit()
        return summary
