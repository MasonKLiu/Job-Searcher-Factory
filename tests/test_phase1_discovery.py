"""Phase 1 tests: regional parsers, dedup/stealth ingestion, hybrid scoring, and shortlist export."""

from __future__ import annotations

from pathlib import Path

from job_factory.agents.evaluator import (
    EvaluatorAgent,
    parse_annual_salary,
    score_job_deterministic,
)
from job_factory.core.config import load_yaml_file
from job_factory.core.db import Database, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.core.stealth import StealthGuard
from job_factory.discovery.adapters.japandev import parse_japandev_html
from job_factory.discovery.adapters.tokyodev import parse_tokyodev_html
from job_factory.discovery.adapters.tw_104 import parse_104_json
from job_factory.discovery.base import RawJob, compute_dedup_hash
from job_factory.discovery.pipeline import DiscoveryPipeline
from job_factory.discovery.reporter import export_shortlist

EXAMPLE_PROFILE = Path("config/examples/master_profile.example.yaml")
EXAMPLE_BLOCKLIST = Path("config/examples/stealth_blocklist.example.yaml")


def test_parsers_tokyodev_japandev_and_104() -> None:
    tokyodev_html = """
    <ul>
      <li>
        <a href="/companies/mercari/jobs/senior-ai-engineer">Senior AI / Full-Stack Engineer</a>
        <span>¥9M ~ ¥13M · Apply from abroad · No Japanese required · Hybrid</span>
      </li>
    </ul>
    """
    td_jobs = parse_tokyodev_html(tokyodev_html, queries=["AI Engineer"], limit=10)
    assert len(td_jobs) == 1
    assert td_jobs[0].company == "Mercari"
    assert td_jobs[0].visa_sponsorship == "yes"
    assert td_jobs[0].language_requirement == "english"
    assert "¥9M" in td_jobs[0].salary_raw

    japandev_html = """
    <article>
      <a href="/jobs/smartnews/backend-go-engineer">Senior Go / LLM Engineer</a>
      <div>¥8.5M - ¥12M · Visa Sponsorship · Remote · English</div>
    </article>
    """
    jd_jobs = parse_japandev_html(japandev_html, queries=["Go"], limit=10)
    assert len(jd_jobs) == 1
    assert jd_jobs[0].company == "Smartnews"
    assert jd_jobs[0].work_mode == "remote"

    payload_104 = {
        "data": {
            "list": [
                {
                    "custName": "趨勢科技股份有限公司",
                    "jobName": "Senior AI / Full-Stack Engineer (Next.js / Go)",
                    "link": {"job": "//www.104.com.tw/job/8abcd"},
                    "jobAddrNoDesc": "台北市大安區",
                    "salaryDesc": "年薪 1,600,000 ~ 2,200,000元",
                    "description": "使用 Next.js, Go, Python 打造 LLM Agent 平台，支援部分遠端",
                }
            ]
        }
    }
    tw_jobs = parse_104_json(payload_104, limit=10)
    assert len(tw_jobs) == 1
    assert tw_jobs[0].url == "https://www.104.com.tw/job/8abcd"
    assert tw_jobs[0].work_mode == "hybrid"


def test_dedup_hash_normalizes_cross_board_duplicates() -> None:
    h1 = compute_dedup_hash("jp", "Mercari, Inc.", "Senior AI Engineer!")
    h2 = compute_dedup_hash("jp", "mercari inc", "senior ai engineer")
    assert h1 == h2


def test_pipeline_ingest_scoring_and_shortlist(tmp_path: Path) -> None:
    db = Database(Path(":memory:"))
    db.init_db()
    guard = StealthGuard(load_yaml_file(EXAMPLE_BLOCKLIST))
    pipeline = DiscoveryPipeline(db=db, stealth_guard=guard)

    raw_jobs = [
        # 1. High-fit Tokyo AI/Full-Stack role with visa sponsorship
        RawJob(
            source="tokyodev",
            market="jp",
            company="Mercari",
            title="Senior Full-Stack & AI Engineer",
            url="https://www.tokyodev.com/companies/mercari/jobs/ai-fullstack",
            location="Tokyo",
            work_mode="hybrid",
            salary_raw="¥9M ~ ¥12M",
            visa_sponsorship="yes",
            language_requirement="english",
            description="Next.js, TypeScript, Go, Python, LLM, RAG, MCP, Docker, global platform.",
        ),
        # 2. Duplicate of #1 from another source
        RawJob(
            source="japandev",
            market="jp",
            company="Mercari",
            title="Senior Full-Stack & AI Engineer",
            url="https://japan-dev.com/jobs/mercari/ai-fullstack",
            location="Tokyo",
        ),
        # 3. Current employer MUST be stealth-blocked
        RawJob(
            source="104",
            market="tw",
            company="Your Current Employer",
            title="Full-Stack Tech Lead",
            url="https://www.104.com.tw/job/blocked1",
            location="Taipei",
        ),
        # 4. Tokyo role with NO visa sponsorship -> should be filtered out by scorer
        RawJob(
            source="japandev",
            market="jp",
            company="LocalOnly Corp",
            title="Full-Stack Engineer",
            url="https://japan-dev.com/jobs/localonly/fs",
            location="Tokyo",
            work_mode="onsite",
            visa_sponsorship="no",
            language_requirement="ja_native",
            description="No visa sponsorship. Native Japanese required (JLPT N1 required).",
        ),
        # 5. Strong Taiwan backup role
        RawJob(
            source="104",
            market="tw",
            company="Trend Micro",
            title="Senior Full-Stack / AI Engineer",
            url="https://www.104.com.tw/job/trend1",
            location="Taipei",
            work_mode="hybrid",
            salary_raw="年薪 180 萬",
            visa_sponsorship="not_needed",
            language_requirement="zh_tw",
            description="TypeScript, Next.js, Go, Python, LLM Agents, Docker, enterprise SaaS.",
        ),
    ]

    ingest = pipeline.ingest_raw_jobs(raw_jobs)
    assert ingest.fetched == 5
    assert ingest.duplicates_skipped == 1
    assert ingest.stealth_blocked == 1
    assert ingest.new_discovered == 3

    rubric = load_yaml_file(Path("config/scoring_rubric.yaml"))
    agent = EvaluatorAgent(db=db, profile=load_yaml_file(EXAMPLE_PROFILE), rubric=rubric, llm_client=None)
    scored = agent.score_pending_jobs(limit=20, use_llm=False)
    assert scored.evaluated == 3
    assert scored.qualified == 2
    assert scored.filtered_out == 1

    out_path, shortlist_jobs = export_shortlist(db, min_score=70.0, output_dir=tmp_path)
    assert out_path.exists()
    assert len(shortlist_jobs) == 2
    md = out_path.read_text(encoding="utf-8")
    assert "Japan — Primary Market" in md
    assert "Taiwan — Backup Market" in md
    assert "Mercari" in md
    assert "Trend Micro" in md
    assert "Your Current Employer" not in md


def test_deterministic_scorer_penalizes_no_visa_in_japan() -> None:
    rubric = load_yaml_file(Path("config/scoring_rubric.yaml"))
    job = JobRecord(
        dedup_hash="x",
        source="tokyodev",
        market="jp",
        company="NoVisa Inc",
        title="Senior AI Engineer",
        url="https://example.com/1",
        visa_sponsorship="no",
        description="Next.js Go Python LLM. Must reside in Japan, no visa sponsorship.",
        status=JobStatus.DISCOVERED.value,
    )
    res = score_job_deterministic(job, rubric)
    assert res.qualified is False
    assert res.score < 70.0


def test_salary_parser_and_floor_enforcement() -> None:
    assert parse_annual_salary("¥6.5M ~ ¥10.5M", "jp") == (6_500_000, 10_500_000)
    assert parse_annual_salary("年収 1200万〜1500万円", "jp") == (12_000_000, 15_000_000)
    assert parse_annual_salary("TWD 40000.0-", "tw") == (480_000, 480_000)
    assert parse_annual_salary("年薪 180 萬", "tw") == (1_800_000, 1_800_000)

    profile = load_yaml_file(EXAMPLE_PROFILE)
    rubric = load_yaml_file(Path("config/scoring_rubric.yaml"))

    # Lowball TW role (40k/mo = 480k/yr << 1.5M TWD floor) must be filtered out
    lowball_tw = JobRecord(
        dedup_hash="low-tw",
        source="indeed",
        market="tw",
        company="Lowball Co",
        title="Full-Stack Engineer",
        url="https://example.com/low-tw",
        salary_raw="TWD 40000.0-",
        description="TypeScript, React, Next.js, Go, LLM, RAG, MCP.",
        status=JobStatus.DISCOVERED.value,
    )
    res_low = score_job_deterministic(lowball_tw, rubric, profile=profile)
    assert res_low.qualified is False
    assert "低於年薪底線" in res_low.rationale

    # High-salary Tokyo role (12M-15M JPY) qualifies with target note
    high_jp = JobRecord(
        dedup_hash="high-jp",
        source="tokyodev",
        market="jp",
        company="TopTokyo AI",
        title="Senior Full-Stack & AI Engineer",
        url="https://example.com/high-jp",
        work_mode="hybrid",
        salary_raw="¥12M ~ ¥15M",
        visa_sponsorship="yes",
        language_requirement="english",
        description="Next.js, TypeScript, Go, Python, LLM, RAG, MCP, Docker.",
        status=JobStatus.DISCOVERED.value,
    )
    res_high = score_job_deterministic(high_jp, rubric, profile=profile)
    assert res_high.qualified is True
    assert "薪資達理想目標" in res_high.rationale


def test_non_target_titles_are_filtered_out() -> None:
    profile = load_yaml_file(EXAMPLE_PROFILE)
    rubric = load_yaml_file(Path("config/scoring_rubric.yaml"))

    pm_job = JobRecord(
        dedup_hash="pm-1",
        source="tokyodev",
        market="jp",
        company="Nalalys",
        title="Product Manager",
        url="https://example.com/pm",
        salary_raw="¥10M ~ ¥12M",
        visa_sponsorship="yes",
        language_requirement="english",
        description="Go, Python, AI, TypeScript.",
        status=JobStatus.DISCOVERED.value,
    )
    res = score_job_deterministic(pm_job, rubric, profile=profile)
    assert res.qualified is False
    assert "非目標職稱" in res.rationale

    # TokyoDev parser must skip PM/Robotics roles even in the same <li>
    mixed_html = """
    <li>
      <a href="/companies/acme/jobs/pm">Product Manager</a>
      <a href="/companies/acme/jobs/robotics">Robotics Perception Engineer</a>
      <a href="/companies/acme/jobs/fullstack">FullStack Engineer</a>
      <span>Go · TypeScript · Next.js · Apply from abroad</span>
    </li>
    """
    parsed = parse_tokyodev_html(mixed_html, queries=["Full Stack Engineer", "AI Engineer"], limit=10)
    assert len(parsed) == 1
    assert parsed[0].title == "FullStack Engineer"
