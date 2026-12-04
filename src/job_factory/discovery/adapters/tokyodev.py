"""TokyoDev adapter (English-friendly Japan tech jobs with visa sponsorship)."""

from __future__ import annotations

import re
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from job_factory.discovery.base import BaseJobSourceAdapter, RawJob

TOKYODEV_BASE = "https://www.tokyodev.com"
TOKYODEV_JOBS_URL = f"{TOKYODEV_BASE}/jobs"


def _detect_channel(url: str) -> str:
    lower = url.lower()
    if any(ats in lower for ats in ("greenhouse.io", "lever.co", "ashbyhq.com", "workday")):
        return "ats"
    return "assisted"


def parse_tokyodev_html(
    html: str,
    queries: list[str] | None = None,
    limit: int = 20,
) -> list[RawJob]:
    """Parse TokyoDev /jobs HTML into normalized RawJob items."""
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[RawJob] = []
    seen_urls: set[str] = set()

    # TokyoDev job links typically follow /companies/<slug>/jobs/<job-slug>
    for anchor in soup.select("a[href*='/jobs/']"):
        href = str(anchor.get("href", "")).strip()
        if not href or href in ("/jobs", "/jobs/") or "/jobs/tag" in href:
            continue
        if "/companies/" not in href:
            continue
        full_url = urljoin(TOKYODEV_BASE, href)
        if full_url in seen_urls:
            continue

        title = anchor.get_text(" ", strip=True)
        if not title or len(title) < 3:
            continue

        # Extract company slug from /companies/<company>/jobs/<job>
        match = re.search(r"/companies/([^/]+)/jobs/", href)
        company_slug = match.group(1).replace("-", " ").title() if match else "Unknown"

        # Walk up to the full list-item / card container to capture salary, visa, and tech tags
        container = anchor.find_parent("li") or anchor.find_parent("article") or anchor.find_parent("div")
        card_text = container.get_text(" ", strip=True) if container else title
        card_lower = card_text.lower()

        work_mode = "unknown"
        if "fully remote" in card_lower or "remote" in card_lower:
            work_mode = "remote"
        elif "hybrid" in card_lower:
            work_mode = "hybrid"
        elif "on-site" in card_lower or "onsite" in card_lower:
            work_mode = "onsite"

        visa = (
            "yes"
            if ("apply from abroad" in card_lower or "visa" in card_lower or "abroad" in card_lower)
            else "unknown"
        )
        lang = (
            "ja_n2"
            if ("business japanese" in card_lower or "conversational japanese" in card_lower or "n2" in card_lower)
            else "english"
        )

        salary_match = re.search(
            r"¥\s*[\d.,]+\s*[MmKk]?\s*[~–-]\s*¥?\s*[\d.,]+\s*[MmKk]?",
            card_text,
        )
        salary_raw = salary_match.group(0) if salary_match else ""

        if queries:
            # Match against the job TITLE first so sibling jobs in the same company <li>
            # cannot pollute unrelated roles (e.g. PM / Designer / QA / Robotics Perception).
            generic_stop = {"engineer", "software", "developer", "senior", "lead", "staff"}
            excluded_title_signals = (
                "product manager",
                "ui/ux",
                "designer",
                "qa engineer",
                "quality assurance",
                "robotics",
                "motion planning",
                "perception",
                "field services",
                "hardware",
                "sales",
                "recruiter",
                "marketing",
            )
            title_low = title.lower()
            if any(bad in title_low for bad in excluded_title_signals):
                continue

            matched = False
            for q in queries:
                q_low = q.lower().strip()
                if q_low in title_low:
                    matched = True
                    break
                specific_tokens = [
                    tok
                    for tok in re.split(r"[\s/,]+", q_low)
                    if len(tok) >= 2 and tok not in generic_stop
                ]
                if specific_tokens and any(
                    re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", title_low)
                    for tok in specific_tokens
                ):
                    matched = True
                    break
            # Also allow clear target engineering titles (FullStack, Backend, Platform, EM)
            if not matched and any(
                kw in title_low
                for kw in (
                    "fullstack",
                    "full-stack",
                    "full stack",
                    "software engineer",
                    "backend",
                    "platform",
                    "engineering manager",
                    "tech lead",
                    "llm",
                    "ai ",
                    " ai",
                )
            ):
                matched = True
            if not matched:
                continue

        seen_urls.add(full_url)
        jobs.append(
            RawJob(
                source="tokyodev",
                market="jp",
                company=company_slug,
                title=title,
                url=full_url,
                location="Tokyo, Japan",
                work_mode=work_mode,
                salary_raw=salary_raw,
                visa_sponsorship=visa,
                language_requirement=lang,
                description=card_text[:1500],
                apply_channel=_detect_channel(full_url),
            )
        )
        if len(jobs) >= limit:
            break

    return jobs


class TokyoDevAdapter(BaseJobSourceAdapter):
    name = "tokyodev"
    market = "jp"

    def __init__(self, timeout: float = 20.0) -> None:
        self.timeout = timeout

    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        headers = {"User-Agent": "JobSearcherFactory/0.1 (+personal-career-ops)"}
        resp = httpx.get(TOKYODEV_JOBS_URL, headers=headers, timeout=self.timeout, follow_redirects=True)
        resp.raise_for_status()
        return parse_tokyodev_html(resp.text, queries=queries, limit=limit)
