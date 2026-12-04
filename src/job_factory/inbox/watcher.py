"""Inbox Watcher Bot & Follow-up Scheduler: syncs inbound emails into Job CRM."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from job_factory.core.config import FactorySettings
from job_factory.core.db import ApplicationRecord, Database, EmailRecord, JobRecord
from job_factory.core.persona import SignerNames
from job_factory.core.state_machine import InvalidStateTransitionError, JobStatus
from job_factory.execution.gmail_client import GmailClient
from job_factory.inbox.comms_agent import CommsAgent

REPLYABLE_STATUSES = (
    JobStatus.READY_TO_SUBMIT,
    JobStatus.APPLIED,
    JobStatus.REPLIED,
    JobStatus.INTERVIEWING,
    JobStatus.GHOSTED,
)

GENERIC_MAIL_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "yahoo.com",
    "yahoo.co.jp",
    "icloud.com",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "myworkday.com",
    "linkedin.com",
}


def _email_domain(value: str) -> str:
    match = re.search(r"@([A-Za-z0-9.-]+)", value or "")
    return match.group(1).lower().rstrip(".>") if match else ""


@dataclass
class InboxSyncSummary:
    scanned: int = 0
    new_emails: int = 0
    matched_jobs: int = 0
    replies_drafted: int = 0


@dataclass(frozen=True)
class FollowUpItem:
    job_id: int
    company: str
    title: str
    market: str
    days_since_applied: int
    suggested_message: str


class InboxWatcher:
    """Monitors Gmail/inbound messages, matches to Job CRM, and generates reply drafts."""

    def __init__(
        self,
        db: Database,
        gmail_client: GmailClient | None = None,
        comms_agent: CommsAgent | None = None,
    ) -> None:
        self.db = db
        self.gmail_client = gmail_client or GmailClient()
        self.comms_agent = comms_agent or CommsAgent()

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> InboxWatcher:
        cfg = settings or FactorySettings()
        db = Database(cfg.factory_db_path)
        db.init_db()
        return cls(
            db=db,
            gmail_client=GmailClient(cfg),
            comms_agent=CommsAgent.from_settings(cfg),
        )

    def ingest_messages(
        self,
        messages: list[dict[str, str]],
        *,
        use_llm: bool = False,
    ) -> InboxSyncSummary:
        summary = InboxSyncSummary(scanned=len(messages))
        with self.db.session() as session:
            # Only jobs you actually pursued can receive replies; never touch discovered/qualified ones.
            all_jobs = (
                session.query(JobRecord)
                .filter(JobRecord.status.in_([s.value for s in REPLYABLE_STATUSES]))
                .all()
            )
            for msg in messages:
                msg_id = msg.get("gmail_message_id", "").strip()
                if not msg_id:
                    continue
                if session.query(EmailRecord.id).filter_by(gmail_message_id=msg_id).first():
                    continue

                sender = msg.get("sender", "")
                subject = msg.get("subject", "")
                body = msg.get("body_snippet", "")
                thread_id = msg.get("gmail_thread_id", "")

                matched_job = self._job_from_thread(session, thread_id) or self._match_job(
                    all_jobs, sender, subject, body
                )
                triage = self.comms_agent.triage(
                    sender=sender,
                    subject=subject,
                    body=body,
                    company=matched_job.company if matched_job else "",
                    use_llm=use_llm,
                    job_id=matched_job.id if matched_job else None,
                )

                rec = EmailRecord(
                    job_id=matched_job.id if matched_job else None,
                    gmail_message_id=msg_id,
                    gmail_thread_id=thread_id,
                    direction="inbound",
                    sender=sender,
                    recipient=msg.get("recipient", ""),
                    subject=subject,
                    body_snippet=body[:2000],
                    classification=triage.category,
                    draft_reply=triage.draft_reply,
                )
                session.add(rec)
                summary.new_emails += 1
                if triage.draft_reply:
                    summary.replies_drafted += 1

                if matched_job is not None:
                    summary.matched_jobs += 1
                    if triage.suggested_job_status is not None:
                        try:
                            self.db.transition_job(
                                session,
                                matched_job,
                                triage.suggested_job_status,
                                actor="inbox_watcher",
                                action=f"email_{triage.category}",
                                comment=f"Subject: {subject[:120]}",
                            )
                        except InvalidStateTransitionError:
                            pass
            session.commit()
        return summary

    def sync_from_gmail(
        self,
        *,
        query: str = "in:inbox newer_than:14d",
        max_results: int = 20,
        use_llm: bool = False,
    ) -> InboxSyncSummary:
        messages = self.gmail_client.list_recent_messages(query=query, max_results=max_results)
        return self.ingest_messages(messages, use_llm=use_llm)

    def find_due_followups(self, *, days: int = 7) -> list[FollowUpItem]:
        """Find APPLIED jobs with no response after `days` days and draft polite follow-ups."""
        cutoff = datetime.now(UTC) - timedelta(days=days)
        items: list[FollowUpItem] = []
        with self.db.session() as session:
            rows = (
                session.query(JobRecord, ApplicationRecord)
                .join(ApplicationRecord, ApplicationRecord.job_id == JobRecord.id)
                .filter(JobRecord.status == JobStatus.APPLIED.value)
                .all()
            )
            for job, app_rec in rows:
                sub_time = app_rec.submitted_at
                if sub_time is None:
                    continue
                if sub_time.tzinfo is None:
                    sub_time = sub_time.replace(tzinfo=UTC)
                if sub_time <= cutoff:
                    elapsed = (datetime.now(UTC) - sub_time).days
                    msg = self._followup_template(job, elapsed, self.comms_agent.signer)
                    items.append(
                        FollowUpItem(
                            job_id=job.id,
                            company=job.company,
                            title=job.title,
                            market=job.market,
                            days_since_applied=elapsed,
                            suggested_message=msg,
                        )
                    )
        return items

    @staticmethod
    def _job_from_thread(session: Session, thread_id: str) -> JobRecord | None:
        """Reuse the job already linked to this Gmail thread, if any."""
        if not thread_id:
            return None
        prior = (
            session.query(EmailRecord)
            .filter(EmailRecord.gmail_thread_id == thread_id, EmailRecord.job_id.is_not(None))
            .first()
        )
        return session.get(JobRecord, prior.job_id) if prior else None

    @staticmethod
    def _match_job(
        jobs: list[JobRecord], sender: str, subject: str, body: str
    ) -> JobRecord | None:
        """Match by recruiter email domain first, then by whole-word company name.

        Header text (sender + subject) wins over body text so that newsletters merely
        mentioning a company do not hijack the match.
        """
        sender_domain = _email_domain(sender)
        if sender_domain and sender_domain not in GENERIC_MAIL_DOMAINS:
            for job in jobs:
                if _email_domain(job.contact_email) == sender_domain:
                    return job

        for haystack in (f"{sender} {subject}".lower(), body.lower()):
            for job in jobs:
                comp = job.company.strip().lower()
                if len(comp) < 3:
                    continue
                if re.search(rf"(?<![\w]){re.escape(comp)}(?![\w])", haystack):
                    return job
        return None

    @staticmethod
    def _followup_template(job: JobRecord, elapsed_days: int, signer: SignerNames) -> str:
        if job.market == "jp" and job.language_requirement != "english":
            return (
                f"{job.company} 採用ご担当者様\n\n"
                "お世話になっております。先日「"
                f"{job.title}」へ応募いたしました{signer.for_lang('ja')}と申します。\n"
                f"ご応募から約{elapsed_days}日が経過いたしましたため、選考状況の確認でご連絡いたしました。\n"
                "お忙しいところ恐れ入りますが、ご確認のほど何卒よろしくお願い申し上げます。"
            )
        if job.market == "tw":
            return (
                f"{job.company} 招募團隊 您好：\n\n"
                f"日前已投遞貴公司「{job.title}」職缺（約 {elapsed_days} 天前），"
                f"想禮貌詢問目前審閱進度，若需補充作品或資料歡迎隨時告知，感謝您！\n{signer.for_lang('zh_tw')}"
            )
        return (
            f"Dear {job.company} Hiring Team,\n\n"
            f"I hope you're doing well. I applied for the {job.title} role {elapsed_days} days ago "
            "and wanted to politely follow up on the status of my application. "
            "I remain very excited about the opportunity and would be happy to share any additional details.\n\n"
            f"Best regards,\n{signer.en}"
        )
