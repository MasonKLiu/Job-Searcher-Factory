"""Taiwan Cake (formerly CakeResume) public jobs adapter."""

from __future__ import annotations

from urllib.parse import quote, urljoin

import httpx
from bs4 import BeautifulSoup

from job_factory.discovery.base import BaseJobSourceAdapter, RawJob

CAKE_BASE = "https://www.cake.me"


def parse_cake_html(html: str, limit: int = 20) -> list[RawJob]:
    """Parse Cake public search HTML into normalized RawJob items."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[RawJob] = []
    seen_urls: set[str] = set()

    for anchor in soup.select("a[href*='/companies/'][href*='/jobs/']"):
        href = str(anchor.get("href", "")).strip()
        if not href:
            continue
        full_url = urljoin(CAKE_BASE, href)
        if full_url in seen_urls:
            continue
        title = anchor.get_text(" ", strip=True)
        if not title or len(title) < 3:
            continue

        parts = [p for p in href.strip("/").split("/") if p]
        company = "Unknown"
        if "companies" in parts:
            idx = parts.index("companies")
            if idx + 1 < len(parts):
                company = parts[idx + 1].replace("-", " ").title()

        container = anchor.find_parent(["article", "li", "div"])
        card_text = container.get_text(" ", strip=True) if container else title
        seen_urls.add(full_url)
        jobs.append(
            RawJob(
                source="cake",
                market="tw",
                company=company,
                title=title,
                url=full_url,
                location="Taipei, Taiwan",
                work_mode="remote" if "remote" in card_text.lower() else "unknown",
                visa_sponsorship="not_needed",
                language_requirement="zh_tw",
                description=card_text[:1500],
                apply_channel="assisted",
            )
        )
        if len(jobs) >= limit:
            break

    return jobs


class TaiwanCakeAdapter(BaseJobSourceAdapter):
    name = "cake"
    market = "tw"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        headers = {"User-Agent": "JobSearcherFactory/0.1 (+personal-career-ops)"}
        collected: list[RawJob] = []
        seen: set[str] = set()
        per_query = max(5, limit // max(1, len(queries)))

        for query in queries:
            url = f"{CAKE_BASE}/jobs/{quote(query)}"
            resp = httpx.get(url, headers=headers, timeout=self.timeout, follow_redirects=True)
            resp.raise_for_status()
            for job in parse_cake_html(resp.text, limit=per_query):
                if job.dedup_hash not in seen:
                    seen.add(job.dedup_hash)
                    collected.append(job)
                if len(collected) >= limit:
                    return collected
        return collected
