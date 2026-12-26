"""Microsoft Graph drafts-only provider (Hotmail / Outlook personal accounts).

Uses `POST /me/messages` with `isDraft: true` and `Mail.ReadWrite` scope ONLY.
Never requests `Mail.Send` and never calls `/sendMail` or `/messages/{id}/send`.
"""

from __future__ import annotations

import base64
import os
import uuid
from pathlib import Path
from typing import Optional

from layers.application.draft_providers.base import (
    DraftProviderError,
    EmailDraft,
    read_attachment_file,
)

AUTHORITY = "https://login.microsoftonline.com/consumers"
GRAPH_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"
DEFAULT_SCOPES = ["Mail.ReadWrite"]
_MAX_INLINE_ATTACHMENT_BYTES = 3 * 1024 * 1024  # 3 MB inline fileAttachment limit


class GraphDraftProvider:
    """Saves outreach emails as Drafts via Microsoft Graph using MSAL token caching."""

    name = "graph"

    def __init__(
        self,
        *,
        client_id: Optional[str] = None,
        client_id_env: str = "MS_CLIENT_ID",
        token_cache_path: str | Path = "data/runtime/ms_token_cache.bin",
        authority: str = AUTHORITY,
        scopes: Optional[list[str]] = None,
        account_address: str = "",
        allow_device_flow: bool = False,
        timeout_sec: float = 30.0,
    ) -> None:
        self.client_id = client_id
        self.client_id_env = client_id_env or "MS_CLIENT_ID"
        self.token_cache_path = Path(token_cache_path)
        self.authority = authority or AUTHORITY
        requested_scopes = list(scopes) if scopes else list(DEFAULT_SCOPES)
        # Hard guard: never request mail-sending scopes.
        self.scopes = [s for s in requested_scopes if "send" not in s.lower()] or list(DEFAULT_SCOPES)
        self.account_address = (account_address or "").strip()
        self.allow_device_flow = bool(allow_device_flow)
        self.timeout_sec = float(timeout_sec)

    def preflight(self) -> None:
        """Fail fast before invoking `/swarm` if Graph credentials/cache are missing."""
        cid = (self.client_id or os.getenv(self.client_id_env) or "").strip()
        if not cid:
            raise DraftProviderError(
                f"Missing Microsoft Graph client ID (set {self.client_id_env} in .env)."
            )
        if not self.allow_device_flow and not self.token_cache_path.exists():
            raise DraftProviderError(
                f"No cached Microsoft Graph token found at {self.token_cache_path}. "
                "Run `python main.py swarm` interactively once to authorize device sign-in."
            )

    def _persist_cache(self, cache) -> None:
        if not getattr(cache, "has_state_changed", False):
            return
        self.token_cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.token_cache_path.with_suffix(f"{self.token_cache_path.suffix}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_text(cache.serialize(), encoding="utf-8")
        os.replace(tmp, self.token_cache_path)

    def _acquire_access_token(self) -> str:
        cid = (self.client_id or os.getenv(self.client_id_env) or "").strip()
        if not cid:
            raise DraftProviderError(
                f"Missing Microsoft Graph client ID (set {self.client_id_env} in .env)."
            )

        try:
            import msal
        except ImportError as exc:
            raise DraftProviderError("Missing dependency 'msal'. Install with `pip install msal`.") from exc

        cache = msal.SerializableTokenCache()
        if self.token_cache_path.exists():
            try:
                cache.deserialize(self.token_cache_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise DraftProviderError(
                    f"Failed to read MSAL token cache at {self.token_cache_path}: {exc}"
                ) from exc

        app = msal.PublicClientApplication(
            cid,
            authority=self.authority,
            token_cache=cache,
        )

        accounts = []
        if self.account_address:
            accounts = app.get_accounts(username=self.account_address) or []
        if not accounts:
            accounts = app.get_accounts() or []

        result = None
        if accounts:
            result = app.acquire_token_silent(self.scopes, account=accounts[0])

        if (not result or "access_token" not in result) and self.allow_device_flow:
            flow = app.initiate_device_flow(scopes=self.scopes)
            if "user_code" not in flow:
                err_desc = flow.get("error_description") or flow.get("error") or "unknown error"
                raise DraftProviderError(f"Failed to initiate Microsoft device flow: {err_desc}")
            print(flow.get("message") or f"Sign in with code: {flow['user_code']}", flush=True)
            result = app.acquire_token_by_device_flow(flow)

        if result and "access_token" in result:
            self._persist_cache(cache)
            return str(result["access_token"])

        err_hint = ""
        if isinstance(result, dict):
            err_hint = str(result.get("error_description") or result.get("error") or "").strip()
        if err_hint:
            raise DraftProviderError(f"Microsoft Graph token acquisition failed: {err_hint}")
        raise DraftProviderError(
            f"No cached Microsoft Graph token found at {self.token_cache_path}. "
            "Run `python main.py swarm` interactively once to authorize device sign-in."
        )

    def save_draft(self, draft: EmailDraft) -> str:
        # Validate & read attachments before creating the draft so missing/oversized files
        # never leave an attachmentless draft behind in Hotmail.
        prepared_attachments: list[tuple[str, str, bytes]] = []
        for att_path in draft.attachments:
            filename, content_type, data = read_attachment_file(att_path)
            if len(data) > _MAX_INLINE_ATTACHMENT_BYTES:
                raise DraftProviderError(
                    f"Attachment '{filename}' ({len(data)} bytes) exceeds Graph inline limit (3 MB)."
                )
            prepared_attachments.append((filename, content_type, data))

        token = self._acquire_access_token()
        try:
            import requests
        except ImportError as exc:
            raise DraftProviderError("Missing dependency 'requests'. Install with `pip install requests`.") from exc

        payload = {
            "subject": draft.subject,
            "isDraft": True,
            "body": {
                "contentType": "Text",
                "content": draft.body,
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": addr,
                    }
                }
                for addr in draft.all_recipients
            ],
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(
                GRAPH_MESSAGES_URL,
                headers=headers,
                json=payload,
                timeout=self.timeout_sec,
            )
        except Exception as exc:
            raise DraftProviderError(f"Microsoft Graph request failed: {exc}") from exc

        if not (200 <= int(getattr(resp, "status_code", 0)) < 300):
            detail = ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    err = body.get("error") or {}
                    detail = str(err.get("message") or err.get("code") or "") if isinstance(err, dict) else str(err)
            except Exception:
                detail = str(getattr(resp, "text", "") or "")[:200]
            raise DraftProviderError(
                f"Microsoft Graph draft creation failed (HTTP {resp.status_code}): {detail or 'unknown error'}"
            )

        try:
            data = resp.json()
        except Exception as exc:
            raise DraftProviderError(f"Microsoft Graph returned invalid JSON: {exc}") from exc

        draft_id = str(data.get("id") or "").strip() if isinstance(data, dict) else ""
        if not draft_id:
            raise DraftProviderError("Microsoft Graph response did not include a draft message id.")

        att_url = f"{GRAPH_MESSAGES_URL}/{draft_id}/attachments"
        for filename, content_type, raw_bytes in prepared_attachments:
            att_payload = {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": filename,
                "contentType": content_type,
                "contentBytes": base64.b64encode(raw_bytes).decode("ascii"),
            }
            try:
                att_resp = requests.post(
                    att_url,
                    headers=headers,
                    json=att_payload,
                    timeout=self.timeout_sec,
                )
            except Exception as exc:
                raise DraftProviderError(
                    f"Microsoft Graph attachment upload failed for '{filename}': {exc}"
                ) from exc
            if not (200 <= int(getattr(att_resp, "status_code", 0)) < 300):
                detail = ""
                try:
                    err_body = att_resp.json()
                    if isinstance(err_body, dict):
                        err = err_body.get("error") or {}
                        detail = str(err.get("message") or err.get("code") or "") if isinstance(err, dict) else str(err)
                except Exception:
                    detail = str(getattr(att_resp, "text", "") or "")[:200]
                raise DraftProviderError(
                    f"Microsoft Graph attachment upload failed for '{filename}' (HTTP {att_resp.status_code}): {detail or 'unknown error'}"
                )

        return draft_id
