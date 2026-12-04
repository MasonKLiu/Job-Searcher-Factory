"""Base models, deduplication hashing, and adapter interface for job discovery."""

from __future__ import annotations

import hashlib
import re
from abc import ABC, abstractmethod

from pydantic import BaseModel, Field


def _normalize_text(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+", " ", value.lower()).strip()
    return re.sub(r"\s+", " ", cleaned)


def compute_dedup_hash(market: str, company: str, title: str, url: str = "") -> str:
    """Compute a stable cross-platform deduplication hash."""
    norm_company = _normalize_text(company)
    norm_title = _normalize_text(title)
    if norm_company and norm_title:
        key = f"{market.lower()}|{norm_company}|{norm_title}"
    else:
        key = f"{market.lower()}|{url.strip().lower()}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class RawJob(BaseModel):
    """Normalized job listing produced by any regional source adapter."""

    source: str
    market: str  # jp | tw | uk
    company: str
    title: str
    url: str
    location: str = ""
    work_mode: str = "unknown"  # remote | hybrid | onsite | unknown
    salary_raw: str = ""
    visa_sponsorship: str = "unknown"  # yes | no | unknown
    language_requirement: str = "unknown"  # english | ja_n2 | ja_native | zh_tw | unknown
    description: str = ""
    apply_channel: str = "unknown"  # email | ats | assisted | unknown
    contact_email: str = ""
    tags: list[str] = Field(default_factory=list)

    @property
    def dedup_hash(self) -> str:
        return compute_dedup_hash(self.market, self.company, self.title, self.url)


class BaseJobSourceAdapter(ABC):
    """Unified interface for all JP/TW/UK job board scrapers."""

    name: str
    market: str

    @abstractmethod
    def fetch(self, queries: list[str], limit: int = 20) -> list[RawJob]:
        """Fetch raw job postings matching the configured queries."""
