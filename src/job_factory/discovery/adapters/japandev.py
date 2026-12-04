"""Japan Dev adapter (vetted Japan tech jobs with transparent salary & language info)."""

from __future__ import annotations

import re
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from job_factory.discovery.base import BaseJobSourceAdapter, RawJob

JAPANDEV_BASE = "https://japan-dev.com"
JAPANDEV_JOBS_URL = f"{JAPANDEV_BASE}/jobs"


def parse_japandev_html(
    html: str,
    queries: list[str] | None = None,
    limit: int = 20,
) -> list[RawJob]:
    """Parse Japan Dev /jobs HTML into normalized RawJob items."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[RawJob] = []
    seen_urls: set[str] = set()

    for anchor in soup.select("a[href*='/jobs/']"):
        href = str(anchor.get("href", "")).strip()
        if not href or href in ("/jobs", "/jobs/") or href.startswith("/jobs?"):
            continue
        parts = [p for p in href.strip("/").split("/") if p]
        # Expect /jobs/<company>/<role>
        if len(parts) < 3 or parts[0] != "jobs":
            continue
        full_url = urljoin(JAPANDEV_BASE, href)
        if full_url in seen_urls:
            continue

        title = anchor.get_text(" ", strip=True)
        if not title or len(title) < 3:
            continue

        company = parts[1].replace("-", " ").title()
        container = anchor.find_parent(["li", "article", "div"])
        card_text = container.get_text(" ", strip=True) if container else title
        card_lower = card_text.lower()

        work_mode = "unknown"
        if "remote" in card_lower:
            work_mode = "remote"
        elif "hybrid" in card_lower:
            work_mode = "hybrid"

        visa = "yes" if ("visa" in card_lower or "overseas" in card_lower) else "unknown"
        lang = "english" if ("no japanese" in card_lower or "english" in card_lower) else "ja_n2"
        salary_match = re.search(r"¥[\d.,]+[MmKk]?\s*[~–-]\s*¥?[\d.,]+[MmKk]?", card_text)
        salary_raw = salary_match.group(0) if salary_match else ""

        if queries:
            q_tokens = {
                tok.lower()
                for q in queries
                for tok in re.split(r"[\s/,]+", q)
                if len(tok) >= 2
            }
            searchable = f"{title} {card_text}".lower()
            if q_tokens and not any(tok in searchable for tok in q_tokens):
                continue

        seen_urls.add(full_url)
        jobs.append(
            RawJob(
                source="japandev",
                market="jp",
                company=company,
                title=title,
                url=full_url,
                location="Tokyo, Japan",
                work_mode=work_mode,
                salary_raw=salary_raw,
                visa_sponsorship=visa,
                language_requirement=lang,
                description=card_text[:1500],
                apply_channel="assisted",
            )
        )
        if len(jobs) >= limit:
            break

    return jobs


class JapanDevAdapter(BaseJobSourceAdapter):
    name = "japandev"
    market = "jp"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        headers = {"User-Agent": "JobSearcherFactory/0.1 (+personal-career-ops)"}
        resp = httpx.get(
            JAPANDEV_JOBS_URL, headers=headers, timeout=self.timeout, follow_redirects=True
        )
        resp.raise_for_status()
        return parse_japandev_html(resp.text, queries=queries, limit=limit)
