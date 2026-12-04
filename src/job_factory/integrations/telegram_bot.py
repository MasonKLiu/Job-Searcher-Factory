"""Interactive Telegram Control Bot (zero extra deps, locked to TELEGRAM_ALLOWED_CHAT_ID)."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from job_factory.core.config import FactorySettings
from job_factory.core.db import Database, JobRecord
from job_factory.core.state_machine import JobStatus
from job_factory.documents.renderer import DocumentFactory
from job_factory.execution.dispatcher import ApplicationDispatcher
from job_factory.inbox.watcher import InboxWatcher

logger = logging.getLogger(__name__)


class TelegramControlBot:
    """Secure personal Telegram Bot for remote command & HITL approval."""

    def __init__(self, settings: FactorySettings | None = None) -> None:
        self.settings = settings or FactorySettings()
        self.db = Database(self.settings.factory_db_path)
        self.db.init_db()
        self.doc_factory = DocumentFactory.from_settings(self.settings)
        self.dispatcher = ApplicationDispatcher.from_settings(self.settings)
        self.watcher = InboxWatcher.from_settings(self.settings)

    def is_authorized(self, chat_id: str | int) -> bool:
        allowed = self.settings.telegram_allowed_chat_id.strip()
        return bool(allowed) and str(chat_id).strip() == allowed

    def handle_command(self, text: str) -> str:
        """Process a slash command and return plain-text response."""
        cmd = text.strip().split()[0].lower() if text.strip() else "/help"

        if cmd == "/status":
            with self.db.session() as session:
                rows = session.query(JobRecord.status).all()
            counts: dict[str, int] = {}
            for (st,) in rows:
                counts[st] = counts.get(st, 0) + 1
            if not counts:
                return "Pipeline is empty."
            lines = ["Job-Searcher-Factory Status:"]
            for k, v in sorted(counts.items()):
                lines.append(f"- {k}: {v}")
            return "\n".join(lines)

        if cmd == "/shortlist":
            with self.db.session() as session:
                jobs = (
                    session.query(JobRecord)
                    .filter(JobRecord.status == JobStatus.QUALIFIED.value)
                    .order_by(JobRecord.score.desc())
                    .limit(8)
                    .all()
                )
            if not jobs:
                return "No qualified jobs waiting."
            lines = ["Top Qualified Jobs:"]
            for j in jobs:
                lines.append(f"#{j.id} [{j.market.upper()} {j.score or 0:.1f}] {j.company} — {j.title}")
            return "\n".join(lines)

        if cmd == "/submitted":
            parts = text.strip().split()
            if len(parts) < 2 or not parts[1].isdigit():
                return "Usage: /submitted <job_id>"
            try:
                job = self.dispatcher.mark_submitted(int(parts[1]), comment="Marked submitted via Telegram Bot")
            except Exception as exc:  # noqa: BLE001
                return f"Error: {exc}"
            return f"APPLIED #{job.id} {job.company}"

        if cmd == "/followups":
            items = self.watcher.find_due_followups(days=7)
            if not items:
                return "No overdue applications (>=7d) needing follow-up."
            return "\n".join(
                f"#{it.job_id} {it.company} — {it.title} ({it.days_since_applied}d ago)"
                for it in items[:8]
            )

        return (
            "Job-Searcher-Factory Commands:\n"
            "/status — Pipeline counts\n"
            "/shortlist — Top qualified JP/TW jobs\n"
            "/followups — Overdue applied jobs\n"
            "/submitted <id> — Confirm you sent a prepared draft/pack\n"
            "Use inline buttons on job cards to Draft / Approve / Skip / Apply."
        )

    def handle_callback(self, callback_data: str) -> str:
        """Process inline button callback (`draft:<id>:<lang>`, `approve:<id>`, `skip:<id>`, `apply:<id>`)."""
        parts = callback_data.strip().split(":")
        action = parts[0] if parts else ""
        if len(parts) < 2 or not parts[1].isdigit():
            return f"Invalid callback: {callback_data}"
        job_id = int(parts[1])

        try:
            if action == "draft":
                lang = parts[2] if len(parts) >= 3 else None
                res = self.doc_factory.generate_for_job(
                    job_id=job_id, language_override=lang, use_llm=False, render_pdf=True
                )
                return (
                    f"Drafted #{job_id} ({res.package.language.upper()}) "
                    f"audit={'PASSED' if res.audit.passed else 'FAILED'}"
                )
            if action == "approve":
                job = self.dispatcher.approve_job(job_id, comment="Approved via Telegram Bot")
                return f"APPROVED #{job.id} ({job.company})"
            if action == "skip":
                job = self.dispatcher.skip_job(job_id, comment="Skipped via Telegram Bot")
                return f"SKIPPED #{job.id} ({job.company})"
            if action == "apply":
                res = self.dispatcher.dispatch(job_id, send_email_live=False, dry_run=False)
                return f"READY #{job_id} via {res.channel} ({res.mode}); send it, then /submitted {job_id}"
            return f"Unknown action: {action}"
        except Exception as exc:  # noqa: BLE001
            return f"Action failed for #{job_id}: {exc}"

    def run_polling(self, poll_interval: float = 2.0) -> None:
        """Start long-polling Telegram getUpdates loop."""
        token = self.settings.telegram_bot_token.strip()
        if not token or not self.settings.telegram_allowed_chat_id.strip():
            raise RuntimeError("Set TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_CHAT_ID in .env first.")

        base = f"https://api.telegram.org/bot{token}"
        offset = 0
        while True:
            try:
                resp = httpx.get(
                    f"{base}/getUpdates",
                    params={"offset": offset, "timeout": 25},
                    timeout=35.0,
                )
                resp.raise_for_status()
                updates: list[dict[str, Any]] = resp.json().get("result", [])
                for upd in updates:
                    offset = int(upd["update_id"]) + 1
                    if "message" in upd:
                        msg = upd["message"]
                        chat_id = msg.get("chat", {}).get("id")
                        if not self.is_authorized(chat_id):
                            continue
                        reply = self.handle_command(str(msg.get("text", "")))
                        httpx.post(f"{base}/sendMessage", json={"chat_id": chat_id, "text": reply}, timeout=15.0)
                    elif "callback_query" in upd:
                        cb = upd["callback_query"]
                        chat_id = cb.get("message", {}).get("chat", {}).get("id")
                        if not self.is_authorized(chat_id):
                            continue
                        reply = self.handle_callback(str(cb.get("data", "")))
                        httpx.post(
                            f"{base}/answerCallbackQuery",
                            json={"callback_query_id": cb["id"], "text": reply[:180]},
                            timeout=15.0,
                        )
                        httpx.post(f"{base}/sendMessage", json={"chat_id": chat_id, "text": reply}, timeout=15.0)
            except KeyboardInterrupt:
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning("Telegram polling error: %s", exc)
                time.sleep(poll_interval)
