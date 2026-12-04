"""Daily Markdown shortlist generator grouped by target market (JP primary, TW backup)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from job_factory.core.db import Database, JobRecord
from job_factory.core.state_machine import JobStatus

MARKET_HEADERS = {
    "jp": "🇯🇵 Japan — Primary Market (Tokyo / Remote JP)",
    "tw": "🇹🇼 Taiwan — Backup Market (Taipei / Remote TW)",
    "uk": "🇬🇧 UK / Global",
}


def render_shortlist_markdown(jobs: list[JobRecord], *, min_score: float = 70.0) -> str:
    """Render qualified jobs into a structured Markdown daily review list."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    lines: list[str] = [
        f"# Daily Job Shortlist — {today}",
        "",
        f"> 篩選門檻：Score ≥ **{min_score:.0f}** ｜ 總推薦職缺數：**{len(jobs)}**",
        "",
    ]

    if not jobs:
        lines.append("_今日尚無達門檻之職缺，請執行 `jobfactory discover` 與 `jobfactory score`。_")
        return "\n".join(lines) + "\n"

    grouped: dict[str, list[JobRecord]] = {}
    for job in jobs:
        grouped.setdefault(job.market, []).append(job)

    for market_key in ("jp", "tw", "uk"):
        m_jobs = grouped.get(market_key, [])
        if not m_jobs:
            continue
        m_jobs.sort(key=lambda j: j.score or 0.0, reverse=True)
        lines.append(f"## {MARKET_HEADERS.get(market_key, market_key.upper())} ({len(m_jobs)})")
        lines.append("")
        lines.append("| ID | 分數 | 公司 | 職稱 | 簽證 / 語言 | 薪資 | 推薦理由 | 連結 |")
        lines.append("|---:|---:|---|---|---|---|---|---|")
        for job in m_jobs:
            visa_lang = f"{job.visa_sponsorship} / {job.language_requirement}"
            salary = job.salary_raw or "-"
            rationale = (job.score_rationale or "-").replace("|", "/")
            title_safe = job.title.replace("|", "/")
            comp_safe = job.company.replace("|", "/")
            lines.append(
                f"| #{job.id} | **{job.score or 0:.1f}** | {comp_safe} | {title_safe} | "
                f"{visa_lang} | {salary} | {rationale} | [View]({job.url}) |"
            )
        lines.append("")

    return "\n".join(lines)


def export_shortlist(
    db: Database,
    *,
    min_score: float = 70.0,
    output_dir: Path = Path("data/outputs/shortlists"),
) -> tuple[Path, list[JobRecord]]:
    """Query qualified jobs from SQLite and write the daily Markdown shortlist."""
    with db.session() as session:
        jobs = (
            session.query(JobRecord)
            .filter(
                JobRecord.status == JobStatus.QUALIFIED.value,
                JobRecord.score >= min_score,
            )
            .order_by(JobRecord.score.desc())
            .all()
        )
    output_dir.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    out_path = output_dir / f"shortlist_{today}.md"
    out_path.write_text(render_shortlist_markdown(jobs, min_score=min_score), encoding="utf-8")
    return out_path, jobs
