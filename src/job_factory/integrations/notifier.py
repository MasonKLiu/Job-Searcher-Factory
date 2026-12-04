"""Discord Webhook & Telegram Push Notifiers for daily digests and interview alerts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx

from job_factory.core.config import FactorySettings
from job_factory.core.db import JobRecord


@dataclass(frozen=True)
class NotificationResult:
    channel: str
    sent: bool
    detail: str


class DiscordNotifier:
    """Sends rich Embed digests to a private Discord Webhook."""

    def __init__(self, webhook_url: str, timeout: float = 15.0) -> None:
        self.webhook_url = webhook_url.strip()
        self.timeout = timeout

    def is_configured(self) -> bool:
        return bool(self.webhook_url)

    def send_digest(
        self,
        *,
        title: str,
        summary_text: str,
        top_jobs: list[JobRecord],
        dry_run: bool = False,
    ) -> NotificationResult:
        if not self.is_configured():
            return NotificationResult(channel="discord", sent=False, detail="DISCORD_WEBHOOK_URL not set")

        fields = []
        for job in top_jobs[:6]:
            fields.append(
                {
                    "name": f"[{job.market.upper()} · {job.score or 0:.1f}] {job.company} — {job.title}",
                    "value": f"ID `#{job.id}` | {job.salary_raw or '薪資未標'} | [查看職缺]({job.url})",
                    "inline": False,
                }
            )

        payload = {
            "username": "Job-Searcher-Factory",
            "embeds": [
                {
                    "title": title,
                    "description": summary_text,
                    "color": 0x0071E3,
                    "fields": fields,
                }
            ],
        }
        if dry_run:
            return NotificationResult(channel="discord", sent=True, detail=f"dry_run ({len(fields)} jobs)")

        resp = httpx.post(self.webhook_url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        return NotificationResult(channel="discord", sent=True, detail=f"HTTP {resp.status_code}")


class TelegramNotifier:
    """Sends Telegram messages and interactive inline approval cards to your private chat."""

    def __init__(self, bot_token: str, chat_id: str, timeout: float = 15.0) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> TelegramNotifier:
        cfg = settings or FactorySettings()
        return cls(bot_token=cfg.telegram_bot_token, chat_id=cfg.telegram_allowed_chat_id)

    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def _api_url(self, method: str) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}/{method}"

    def send_message(
        self,
        text: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> NotificationResult:
        if not self.is_configured():
            return NotificationResult(
                channel="telegram",
                sent=False,
                detail="TELEGRAM_BOT_TOKEN or TELEGRAM_ALLOWED_CHAT_ID not set",
            )
        if dry_run:
            return NotificationResult(channel="telegram", sent=True, detail="dry_run")

        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        resp = httpx.post(self._api_url("sendMessage"), json=payload, timeout=self.timeout)
        resp.raise_for_status()
        return NotificationResult(channel="telegram", sent=True, detail="sent")

    def send_job_card(self, job: JobRecord, *, dry_run: bool = False) -> NotificationResult:
        """Send a single job recommendation with one-tap Draft / Approve / Skip buttons."""
        text = (
            f"[{job.market.upper()} · {job.score or 0:.1f}] #{job.id} {job.company}\n"
            f"{job.title}\n"
            f"Salary: {job.salary_raw or '-'} | Visa/Lang: {job.visa_sponsorship}/{job.language_requirement}\n"
            f"{job.score_rationale or ''}\n"
            f"{job.url}"
        )
        buttons: list[list[dict[str, str]]] = [
            [
                {"text": "Draft EN", "callback_data": f"draft:{job.id}:en"},
                {"text": "Draft JP", "callback_data": f"draft:{job.id}:ja"},
            ],
            [
                {"text": "Approve", "callback_data": f"approve:{job.id}"},
                {"text": "Skip", "callback_data": f"skip:{job.id}"},
            ],
        ]
        return self.send_message(text, reply_markup={"inline_keyboard": buttons}, dry_run=dry_run)
