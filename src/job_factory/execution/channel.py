"""Channel Evaluator: chooses the safest, highest-conversion apply channel per job."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

from job_factory.core.db import JobRecord

ApplyChannelType = Literal["email", "ats_playwright", "assisted_pack"]

STRUCTURED_ATS_DOMAINS = (
    "greenhouse.io",
    "boards.greenhouse.io",
    "lever.co",
    "jobs.lever.co",
    "ashbyhq.com",
    "jobs.ashbyhq.com",
    "myworkdayjobs.com",
    "smartrecruiters.com",
    "herp.careers",
    "hrmos.co",
)

HIGH_RISK_PORTAL_DOMAINS = (
    "linkedin.com",
    "104.com.tw",
    "cake.me",
    "indeed.com",
    "wantedly.com",
    "green-japan.com",
    "bizreach.jp",
    "tokyodev.com",
    "japan-dev.com",
)


@dataclass(frozen=True)
class ChannelDecision:
    channel: ApplyChannelType
    reason: str
    auto_submittable: bool


class ChannelEvaluator:
    """Evaluates whether a job should be applied via Direct Email, ATS form, or Assisted Pack."""

    def evaluate(self, job: JobRecord) -> ChannelDecision:
        if job.contact_email and "@" in job.contact_email:
            return ChannelDecision(
                channel="email",
                reason=f"Direct recruiter/company email available ({job.contact_email}).",
                auto_submittable=True,
            )

        url = (job.url or "").strip()
        if url.lower().startswith("mailto:"):
            return ChannelDecision(
                channel="email",
                reason="Job link is a direct mailto: address.",
                auto_submittable=True,
            )

        host = (urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith(f".{d}") for d in STRUCTURED_ATS_DOMAINS):
            return ChannelDecision(
                channel="ats_playwright",
                reason=f"Structured company ATS detected ({host}); eligible for Playwright pre-fill.",
                auto_submittable=False,
            )

        if any(host == d or host.endswith(f".{d}") for d in HIGH_RISK_PORTAL_DOMAINS):
            return ChannelDecision(
                channel="assisted_pack",
                reason=f"Closed/anti-bot portal ({host}); use Assisted Apply Pack to protect account.",
                auto_submittable=False,
            )

        return ChannelDecision(
            channel="assisted_pack",
            reason="Defaulting to Assisted Apply Pack for safe manual submission with tailored assets.",
            auto_submittable=False,
        )
