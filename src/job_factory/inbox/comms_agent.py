"""CommsAgent: classifies inbound recruiter emails and drafts multilingual replies."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Literal

from job_factory.core.config import FactorySettings, load_master_profile
from job_factory.core.llm import LLMClient
from job_factory.core.persona import SignerNames, signer_names
from job_factory.core.state_machine import JobStatus

logger = logging.getLogger(__name__)

EmailCategory = Literal[
    "interview_invite",
    "technical_test",
    "info_request",
    "recruiter_scout",
    "application_ack",
    "rejection",
    "other",
]


@dataclass(frozen=True)
class TriageResult:
    category: EmailCategory
    language: str  # ja | en | zh_tw
    suggested_job_status: JobStatus | None
    needs_reply: bool
    draft_reply: str


def detect_language(text: str) -> str:
    """Detect whether an email is primarily Japanese, Traditional Chinese, or English."""
    hiragana_katakana = sum(1 for ch in text if "\u3040" <= ch <= "\u30ff")
    if hiragana_katakana >= 3:
        return "ja"
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk >= 5:
        return "zh_tw"
    return "en"


def classify_email(subject: str, body: str) -> tuple[EmailCategory, JobStatus | None, bool]:
    """Deterministic intent classifier for inbound career emails."""
    text = f"{subject} {body}".lower()

    rejection_kw = (
        "unfortunately",
        "not moving forward",
        "other candidates",
        "お見送り",
        "ご期待に添えず",
        "残念ですが",
        "遺珠",
        "未錄取",
        "感謝您的應徵，經評估",
    )
    if any(k in text for k in rejection_kw):
        return "rejection", JobStatus.REJECTED, False

    interview_kw = (
        "interview",
        "schedule a call",
        "availability",
        "casual chat",
        "面接",
        "面談",
        "カジュアル面談",
        "日程調整",
        "面試邀約",
        "安排面試",
    )
    if any(k in text for k in interview_kw):
        return "interview_invite", JobStatus.INTERVIEWING, True

    test_kw = (
        "coding test",
        "take-home",
        "technical assessment",
        "hackerrank",
        "codility",
        "コーディング試験",
        "技術課題",
        "線上測驗",
    )
    if any(k in text for k in test_kw):
        return "technical_test", JobStatus.INTERVIEWING, True

    info_kw = (
        "additional information",
        "visa status",
        "expected salary",
        "notice period",
        "履歴書",
        "職務経歴書",
        "希望年収",
        "補件",
        "期望薪資",
    )
    if any(k in text for k in info_kw):
        return "info_request", JobStatus.REPLIED, True

    scout_kw = ("scout", "スカウト", "headhunter", "獵頭", "reach out regarding")
    if any(k in text for k in scout_kw):
        return "recruiter_scout", None, True

    ack_kw = (
        "application received",
        "thank you for applying",
        "応募を受け付けました",
        "ご応募ありがとう",
        "已收到您的履歷",
    )
    if any(k in text for k in ack_kw):
        return "application_ack", JobStatus.REPLIED, False

    return "other", None, False


def build_reply_template(
    category: EmailCategory,
    lang: str,
    sender: str,
    company: str = "",
    signer: SignerNames | None = None,
) -> str:
    """Generate a respectful, region-compliant reply draft (human reviews before sending)."""
    if category in ("rejection", "application_ack", "other"):
        return ""
    signer = signer or signer_names(None)
    sig_ja, sig_zh, sig_en = signer.for_lang("ja"), signer.for_lang("zh_tw"), signer.en

    if lang == "ja":
        if category == "interview_invite":
            return (
                f"{company or sender} 採用ご担当者様\n\n"
                f"お世話になっております。{sig_ja}と申します。\n"
                "このたびは面談・面接のご案内をいただき、誠にありがとうございます。\n\n"
                "現在在職中のため、以下の候補日時（日本時間 JST）にて調整可能です。\n"
                "・候補1：【YYYY/MM/DD（曜）HH:MM〜HH:MM】\n"
                "・候補2：【YYYY/MM/DD（曜）HH:MM〜HH:MM】\n"
                "・候補3：【YYYY/MM/DD（曜）HH:MM〜HH:MM】\n\n"
                "ご都合のよろしい日時をお知らせいただけますと幸いです。\n"
                "何卒よろしくお願い申し上げます。\n\n"
                f"{sig_ja}"
            )
        if category == "technical_test":
            return (
                f"{company or sender} 採用ご担当者様\n\n"
                f"お世話になっております。{sig_ja}です。\n"
                "技術課題のご案内をいただきありがとうございます。内容を確認のうえ、期限内に提出いたします。\n"
                "不明点が出ましたらご連絡させていただきます。何卒よろしくお願い申し上げます。"
            )
        return (
            f"{company or sender} ご担当者様\n\n"
            f"お世話になっております。{sig_ja}です。\n"
            "ご連絡いただきありがとうございます。ご照会いただいた件につきまして、以下に回答いたします。\n"
            "・【回答内容をご記入ください】\n\n"
            "引き続き何卒よろしくお願い申し上げます。"
        )

    if lang == "zh_tw":
        if category == "interview_invite":
            return (
                f"{company or sender} 您好：\n\n"
                "非常感謝您的來信與面試邀約！目前仍在職中，以下是我近期方便面試的時段（台北時間）：\n"
                "- 時段 1：【YYYY/MM/DD (週X) HH:MM–HH:MM】\n"
                "- 時段 2：【YYYY/MM/DD (週X) HH:MM–HH:MM】\n\n"
                "再麻煩您確認哪個時段方便，期待與團隊進一步交流！\n\n"
                f"{sig_zh}"
            )
        return (
            f"{company or sender} 您好：\n\n"
            "感謝您的來信，關於您詢問的資訊回覆如下：\n"
            "- 【請填寫回覆內容】\n\n"
            "如有需要補充之處歡迎隨時告知，謝謝！\n"
            f"{sig_zh}"
        )

    # English
    if category == "interview_invite":
        return (
            f"Dear {company or sender} Team,\n\n"
            "Thank you very much for reaching out and inviting me to interview. "
            "As I am currently employed, here are a few time slots (JST / UTC+9) that work well for me:\n"
            "- Option 1: [YYYY-MM-DD HH:MM–HH:MM JST]\n"
            "- Option 2: [YYYY-MM-DD HH:MM–HH:MM JST]\n"
            "- Option 3: [YYYY-MM-DD HH:MM–HH:MM JST]\n\n"
            "Please let me know which slot works best for the team. Looking forward to speaking with you!\n\n"
            f"Best regards,\n{sig_en}"
        )
    return (
        f"Dear {company or sender} Team,\n\n"
        "Thank you for your message. Regarding your question:\n"
        "- [Fill details here]\n\n"
        "Please let me know if you need any additional information.\n\n"
        f"Best regards,\n{sig_en}"
    )


class CommsAgent:
    """Classifies inbound recruiter messages and prepares human-reviewable reply drafts."""

    def __init__(
        self,
        llm_client: LLMClient | None = None,
        profile: dict[str, Any] | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.profile = profile or {}
        self.signer = signer_names(self.profile)
        self.council: Any | None = None  # agents.council.Council, set by from_settings

    @classmethod
    def from_settings(cls, settings: FactorySettings | None = None) -> CommsAgent:
        cfg = settings or FactorySettings()
        llm = LLMClient.for_role(cfg, "comms")
        try:
            profile = load_master_profile(cfg)
        except FileNotFoundError:
            profile = {}
        agent = cls(llm_client=llm, profile=profile)
        from job_factory.agents.council import Council  # local: avoid import cycle
        from job_factory.core.db import Database
        from job_factory.core.providers import LLMRouter

        db = Database(cfg.factory_db_path)
        db.init_db()
        agent.council = Council(db=db, profile=profile, router=LLMRouter(cfg))
        return agent

    def triage(
        self,
        *,
        sender: str,
        subject: str,
        body: str,
        company: str = "",
        use_llm: bool = False,
        job_id: int | None = None,
    ) -> TriageResult:
        lang = detect_language(f"{subject} {body}")
        category, next_status, needs_reply = classify_email(subject, body)
        draft = build_reply_template(
            category, lang, sender=sender, company=company, signer=self.signer
        )

        if use_llm and needs_reply and self.council is not None and self.council.is_available("reply"):
            outcome = self.council.draft_reply(
                job_id=job_id, sender=sender, subject=subject, body=body, template=draft, lang=lang
            )
            draft = outcome.reply or draft
        elif use_llm and needs_reply and self.llm_client is not None:
            try:
                resp = self.llm_client.generate(
                    f"Inbound Email:\nFrom: {sender}\nSubject: {subject}\nBody: {body[:1200]}\n\nDraft:\n{draft}",
                    system_prompt=(
                        f"Polish this reply draft in language='{lang}' keeping polite business etiquette "
                        "(proper Japanese Keigo if ja). Keep placeholder time slots intact."
                    ),
                    tier="strong",
                    temperature=0.2,
                )
                if resp.content.strip():
                    draft = resp.content.strip()
            except Exception as exc:  # noqa: BLE001
                logger.debug("LLM reply polish fallback to template: %s", exc)

        return TriageResult(
            category=category,
            language=lang,
            suggested_job_status=next_status,
            needs_reply=needs_reply,
            draft_reply=draft,
        )
