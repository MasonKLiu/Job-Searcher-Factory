"""python-jobspy adapter wrapping LinkedIn, Indeed, Glassdoor for JP / TW / UK."""

from __future__ import annotations

import math
from typing import Any

from job_factory.discovery.base import BaseJobSourceAdapter, RawJob


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and math.isnan(val):
        return ""
    text = str(val).strip()
    return "" if text.lower() == "nan" else text


class JobSpyAdapter(BaseJobSourceAdapter):
    """Multi-board scraper backed by python-jobspy."""

    def __init__(
        self,
        *,
        name: str,
        market: str,
        sites: list[str],
        country_indeed: str,
        location: str,
        hours_old: int = 168,
    ) -> None:
        self.name = name
        self.market = market
        self.sites = sites
        self.country_indeed = country_indeed
        self.location = location
        self.hours_old = hours_old

    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        try:
            from jobspy import scrape_jobs
        except ImportError as exc:
            raise RuntimeError(
                "python-jobspy is not installed. Run `uv sync --extra discovery`."
            ) from exc

        collected: list[RawJob] = []
        seen: set[str] = set()
        per_query = max(5, limit // max(1, len(queries)))

        for query in queries:
            df = scrape_jobs(
                site_name=self.sites,
                search_term=query,
                location=self.location,
                results_wanted=per_query,
                hours_old=self.hours_old,
                country_indeed=self.country_indeed,
            )
            if df is None or df.empty:
                continue

            for row in df.to_dict(orient="records"):
                company = _clean_str(row.get("company"))
                title = _clean_str(row.get("title"))
                url = _clean_str(row.get("job_url")) or _clean_str(row.get("job_url_direct"))
                if not company or not title or not url:
                    continue

                min_amt = _clean_str(row.get("min_amount"))
                max_amt = _clean_str(row.get("max_amount"))
                currency = _clean_str(row.get("currency"))
                salary_raw = f"{currency} {min_amt}-{max_amt}".strip() if (min_amt or max_amt) else ""

                is_remote = bool(row.get("is_remote"))
                job = RawJob(
                    source=f"{self.name}:{_clean_str(row.get('site')) or 'jobspy'}",
                    market=self.market,
                    company=company,
                    title=title,
                    url=url,
                    location=_clean_str(row.get("location")) or self.location,
                    work_mode="remote" if is_remote else "unknown",
                    salary_raw=salary_raw,
                    description=_clean_str(row.get("description"))[:3000],
                    apply_channel="assisted",
                )
                if job.dedup_hash not in seen:
                    seen.add(job.dedup_hash)
                    collected.append(job)
                if len(collected) >= limit:
                    return collected
        return collected
