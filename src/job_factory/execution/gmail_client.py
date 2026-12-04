"""Gmail API transport bot for creating drafts, sending approved emails, and reading replies."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any

from job_factory.core.config import FactorySettings

GMAIL_SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
]


@dataclass(frozen=True)
class GmailActionResult:
    mode: str  # dry_run | draft | sent
    message_id: str
    thread_id: str
    to: str
    subject: str
    attachments: list[str]


def build_mime_message(
    *,
    to: str,
    subject: str,
    body: str,
    attachments: list[Path] | None = None,
) -> MIMEMultipart:
    """Build a standards-compliant MIME multipart email with optional PDF attachments."""
    msg = MIMEMultipart()
    msg["To"] = to
    msg["Subject"] = subject
    msg.attach(MIMEText(body, "plain", "utf-8"))

    for path in attachments or []:
        if not path.exists():
            continue
        part = MIMEApplication(path.read_bytes(), Name=path.name)
        part["Content-Disposition"] = f'attachment; filename="{path.name}"'
        msg.attach(part)
    return msg


class GmailClient:
    """Thin Gmail API wrapper with built-in dry-run mode when credentials are absent."""

    def __init__(self, settings: FactorySettings | None = None) -> None:
        self.settings = settings or FactorySettings()

    def is_configured(self) -> bool:
        return (
            self.settings.gmail_credentials_path.exists()
            or self.settings.gmail_token_path.exists()
        )

    def _get_service(self) -> Any:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from google_auth_oauthlib.flow import InstalledAppFlow
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise RuntimeError(
                "Gmail dependencies not installed. Run `uv sync --extra execution`."
            ) from exc

        creds = None
        token_path = self.settings.gmail_token_path
        cred_path = self.settings.gmail_credentials_path

        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not cred_path.exists():
                    raise FileNotFoundError(
                        f"Gmail OAuth credentials not found at {cred_path}. "
                        "Download OAuth Desktop Client JSON from Google Cloud Console."
                    )
                flow = InstalledAppFlow.from_client_secrets_file(str(cred_path), GMAIL_SCOPES)
                creds = flow.run_local_server(port=0)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            token_path.write_text(creds.to_json(), encoding="utf-8")

        return build("gmail", "v1", credentials=creds)

    def create_draft(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        attachments: list[Path] | None = None,
        dry_run: bool = False,
    ) -> GmailActionResult:
        msg = build_mime_message(to=to, subject=subject, body=body, attachments=attachments)
        att_names = [p.name for p in (attachments or []) if p.exists()]
        if dry_run or not self.is_configured():
            return GmailActionResult(
                mode="dry_run",
                message_id="dryrun-draft",
                thread_id="dryrun-thread",
                to=to,
                subject=subject,
                attachments=att_names,
            )
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        service = self._get_service()
        res = service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
        m_obj = res.get("message", {})
        return GmailActionResult(
            mode="draft",
            message_id=str(m_obj.get("id", res.get("id", ""))),
            thread_id=str(m_obj.get("threadId", "")),
            to=to,
            subject=subject,
            attachments=att_names,
        )

    def send_message(
        self,
        *,
        to: str,
        subject: str,
        body: str,
        attachments: list[Path] | None = None,
        dry_run: bool = False,
    ) -> GmailActionResult:
        msg = build_mime_message(to=to, subject=subject, body=body, attachments=attachments)
        att_names = [p.name for p in (attachments or []) if p.exists()]
        if dry_run or not self.is_configured():
            return GmailActionResult(
                mode="dry_run",
                message_id="dryrun-sent",
                thread_id="dryrun-thread",
                to=to,
                subject=subject,
                attachments=att_names,
            )
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode("ascii")
        service = self._get_service()
        res = service.users().messages().send(userId="me", body={"raw": raw}).execute()
        return GmailActionResult(
            mode="sent",
            message_id=str(res.get("id", "")),
            thread_id=str(res.get("threadId", "")),
            to=to,
            subject=subject,
            attachments=att_names,
        )

    def list_recent_messages(
        self,
        *,
        query: str = "in:inbox newer_than:14d",
        max_results: int = 20,
    ) -> list[dict[str, str]]:
        """Fetch recent inbound email metadata + snippets from Gmail."""
        if not self.is_configured():
            return []
        service = self._get_service()
        resp = (
            service.users()
            .messages()
            .list(userId="me", q=query, maxResults=max_results)
            .execute()
        )
        items = resp.get("messages", [])
        results: list[dict[str, str]] = []
        for item in items:
            full = (
                service.users()
                .messages()
                .get(userId="me", id=item["id"], format="metadata", metadataHeaders=["From", "To", "Subject", "Date"])
                .execute()
            )
            headers = {
                h["name"].lower(): h["value"]
                for h in full.get("payload", {}).get("headers", [])
            }
            results.append(
                {
                    "gmail_message_id": str(full.get("id", "")),
                    "gmail_thread_id": str(full.get("threadId", "")),
                    "sender": headers.get("from", ""),
                    "recipient": headers.get("to", ""),
                    "subject": headers.get("subject", ""),
                    "body_snippet": str(full.get("snippet", "")),
                }
            )
        return results
