"""Shared protocol, models, and RFC 822 builder for drafts-only email providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import format_datetime, make_msgid
import mimetypes
from pathlib import Path
from typing import Protocol, runtime_checkable

_EXT_MIME_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".txt": "text/plain",
}


class DraftProviderError(RuntimeError):
    """Raised when saving an email draft fails."""


@dataclass
class EmailDraft:
    to: str
    subject: str
    body: str
    from_address: str = ""
    language: str = "fr"
    company: str = ""
    target_role: str = ""
    source_url: str = ""
    hook: str = ""
    to_addresses: list[str] = field(default_factory=list)
    attachments: list[Path] = field(default_factory=list)

    @property
    def all_recipients(self) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for raw in (self.to, *self.to_addresses):
            addr = (raw or "").strip()
            key = addr.lower()
            if addr and key not in seen:
                seen.add(key)
                out.append(addr)
        return out


def read_attachment_file(path: str | Path) -> tuple[str, str, bytes]:
    """Validate and read an attachment file returning `(filename, mime_type, raw_bytes)`."""
    p = Path(path)
    if not p.exists() or not p.is_file():
        raise DraftProviderError(f"Attachment file not found: {p}")
    content_type = _EXT_MIME_TYPES.get(p.suffix.lower())
    if not content_type:
        guessed, _ = mimetypes.guess_type(p.name)
        content_type = guessed or "application/octet-stream"
    return p.name, content_type, p.read_bytes()


@runtime_checkable
class BaseDraftProvider(Protocol):
    """Minimal drafts-only contract. Implementations MUST NEVER send email."""

    name: str

    def save_draft(self, draft: EmailDraft) -> str:
        """Persist `draft` in the target mailbox/folder and return its reference ID or path."""
        ...


def build_rfc822_draft(draft: EmailDraft, *, default_from: str = "") -> tuple[bytes, str]:
    """Build RFC 822 bytes marked `X-Unsent: 1` for EML and IMAP draft storage."""
    msg = EmailMessage(policy=SMTP)
    sender = (draft.from_address or default_from or "").strip()
    if sender:
        msg["From"] = sender
    recipients = draft.all_recipients
    msg["To"] = ", ".join(recipients) if recipients else draft.to.strip()
    msg["Subject"] = draft.subject.strip()
    msg["Date"] = format_datetime(datetime.now(timezone.utc))
    message_id = make_msgid()
    msg["Message-ID"] = message_id
    msg["X-Unsent"] = "1"
    if draft.company.strip():
        msg["X-Outreach-Company"] = draft.company.strip()
    if draft.source_url.strip():
        msg["X-Outreach-Source-URL"] = draft.source_url.strip()
    msg.set_content(draft.body, subtype="plain", charset="utf-8")
    for att_path in draft.attachments:
        filename, content_type, data = read_attachment_file(att_path)
        maintype, _, subtype = content_type.partition("/")
        msg.add_attachment(
            data,
            maintype=maintype or "application",
            subtype=subtype or "octet-stream",
            filename=filename,
        )
    return msg.as_bytes(), message_id
