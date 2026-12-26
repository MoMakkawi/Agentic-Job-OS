"""IMAP drafts-only provider appending RFC 822 drafts to the configured Drafts folder."""

from __future__ import annotations

import imaplib
import os
import time

from layers.application.draft_providers.base import (
    DraftProviderError,
    EmailDraft,
    build_rfc822_draft,
)


class ImapDraftProvider:
    """Appends outreach emails to an IMAP `Drafts` folder using env-var credentials."""

    name = "imap"

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 993,
        username_env: str = "IMAP_USERNAME",
        password_env: str = "IMAP_PASSWORD",
        drafts_folder: str = "Drafts",
        from_address: str = "",
        timeout_sec: float = 30.0,
    ) -> None:
        self.host = (host or "").strip()
        self.port = int(port or 993)
        self.username_env = username_env or "IMAP_USERNAME"
        self.password_env = password_env or "IMAP_PASSWORD"
        self.drafts_folder = (drafts_folder or "Drafts").strip()
        self.from_address = (from_address or "").strip()
        self.timeout_sec = float(timeout_sec)

    def _resolve_credentials(self) -> tuple[str, str, str]:
        host = (self.host or os.getenv("IMAP_HOST") or "").strip()
        username = (os.getenv(self.username_env) or "").strip()
        password = (os.getenv(self.password_env) or "").strip()

        if not host:
            raise DraftProviderError(
                "Missing IMAP host (configure `imap_host` on the account or set IMAP_HOST in .env)."
            )
        if not username:
            raise DraftProviderError(
                f"Missing IMAP username (set {self.username_env} in .env)."
            )
        if not password:
            raise DraftProviderError(
                f"Missing IMAP password (set {self.password_env} in .env)."
            )
        return host, username, password

    def preflight(self) -> None:
        """Fail fast before invoking `/swarm` if IMAP credentials are missing."""
        self._resolve_credentials()

    def save_draft(self, draft: EmailDraft) -> str:
        host, username, password = self._resolve_credentials()

        raw_bytes, message_id = build_rfc822_draft(
            draft,
            default_from=self.from_address or username,
        )

        conn = None
        try:
            conn = imaplib.IMAP4_SSL(host, self.port)
            conn.login(username, password)
            typ, _ = conn.append(
                self.drafts_folder,
                r"(\Draft)",
                imaplib.Time2Internaldate(time.time()),
                raw_bytes,
            )
            if typ != "OK":
                raise DraftProviderError(
                    f"IMAP APPEND to '{self.drafts_folder}' returned status '{typ}'."
                )
        except DraftProviderError:
            raise
        except Exception as exc:
            raise DraftProviderError(f"IMAP draft save failed on {host}: {exc}") from exc
        finally:
            if conn is not None:
                try:
                    conn.logout()
                except Exception:
                    pass

        return f"imap:{self.drafts_folder}:{message_id}"
