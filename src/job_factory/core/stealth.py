"""Stealth Mode privacy guardrails for in-job transitions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from job_factory.core.config import load_yaml_file


@dataclass(frozen=True)
class StealthCheckResult:
    allowed: bool
    reason: str = ""


class StealthGuard:
    """Hard-blocks current employer, affiliates, blocked recruiters, and excluded titles."""

    def __init__(self, blocklist: dict[str, Any]) -> None:
        self.blocked_companies = [
            c.strip().lower() for c in blocklist.get("blocked_companies", []) if c and c.strip()
        ]
        self.blocked_domains = [
            d.strip().lower() for d in blocklist.get("blocked_domains", []) if d and d.strip()
        ]
        self.blocked_recruiter_emails = [
            e.strip().lower()
            for e in blocklist.get("blocked_recruiter_emails", [])
            if e and e.strip()
        ]
        self.blocked_title_keywords = [
            k.strip().lower()
            for k in blocklist.get("blocked_title_keywords", [])
            if k and k.strip()
        ]

    @classmethod
    def from_yaml(cls, path: Path) -> StealthGuard:
        return cls(load_yaml_file(path))

    def check_job(
        self,
        company: str,
        title: str = "",
        url: str = "",
        contact_email: str = "",
    ) -> StealthCheckResult:
        company_norm = company.strip().lower()
        for blocked in self.blocked_companies:
            if blocked and blocked in company_norm:
                return StealthCheckResult(
                    allowed=False,
                    reason=f"Blocked company match: '{blocked}' in '{company}'",
                )

        if url:
            host = (urlparse(url).hostname or "").lower()
            for domain in self.blocked_domains:
                if host == domain or host.endswith(f".{domain}"):
                    return StealthCheckResult(
                        allowed=False,
                        reason=f"Blocked URL domain match: '{domain}' in '{url}'",
                    )

        if contact_email:
            email_norm = contact_email.strip().lower()
            if email_norm in self.blocked_recruiter_emails:
                return StealthCheckResult(
                    allowed=False,
                    reason=f"Blocked recruiter email: '{contact_email}'",
                )
            if "@" in email_norm:
                email_domain = email_norm.split("@", 1)[1]
                for domain in self.blocked_domains:
                    if email_domain == domain or email_domain.endswith(f".{domain}"):
                        return StealthCheckResult(
                            allowed=False,
                            reason=f"Blocked email domain match: '{domain}' in '{contact_email}'",
                        )

        title_norm = title.strip().lower()
        for keyword in self.blocked_title_keywords:
            if keyword and keyword in title_norm:
                return StealthCheckResult(
                    allowed=False,
                    reason=f"Blocked title keyword: '{keyword}' in '{title}'",
                )

        return StealthCheckResult(allowed=True)
