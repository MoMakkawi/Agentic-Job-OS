"""Microsoft Graph drafts-only provider (Hotmail / Outlook personal accounts).

Uses `POST /me/messages` with `isDraft: true` and `Mail.ReadWrite` scope ONLY.
Never requests `Mail.Send` and never calls `/sendMail` or `/messages/{id}/send`.
"""

from __future__ import annotations

import base64
import html
import os
import re
import urllib.parse
import uuid
from pathlib import Path
from typing import Optional, Sequence

from layers.application.draft_providers.base import (
    DraftProviderError,
    EmailDraft,
    read_attachment_file,
)

AUTHORITY = "https://login.microsoftonline.com/consumers"
GRAPH_MESSAGES_URL = "https://graph.microsoft.com/v1.0/me/messages"
GRAPH_BATCH_URL = "https://graph.microsoft.com/v1.0/$batch"
DEFAULT_SCOPES = ["Mail.ReadWrite"]
_MAX_INLINE_ATTACHMENT_BYTES = 3 * 1024 * 1024  # 3 MB inline fileAttachment limit
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_HTML_BR_RE = re.compile(r"<\s*(?:br|/p|/div)\s*/?\s*>", flags=re.IGNORECASE)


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

    def fetch_draft_bodies(self, draft_ids: Sequence[str]) -> dict[str, str]:
        """Fetch plain-text email bodies for existing draft IDs via Microsoft Graph `$batch`."""
        unique_ids: list[str] = []
        seen: set[str] = set()
        for raw_id in draft_ids:
            did = str(raw_id or "").strip()
            if did and did not in seen:
                seen.add(did)
                unique_ids.append(did)
        if not unique_ids:
            return {}

        token = self._acquire_access_token()
        try:
            import requests
        except ImportError as exc:
            raise DraftProviderError("Missing dependency 'requests'. Install with `pip install requests`.") from exc

        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        bodies: dict[str, str] = {}

        # Graph $batch supports at most 20 sub-requests per call.
        for start in range(0, len(unique_ids), 20):
            chunk = unique_ids[start : start + 20]
            id_map: dict[str, str] = {}
            requests_payload = []
            for idx, draft_id in enumerate(chunk):
                req_id = str(idx)
                id_map[req_id] = draft_id
                encoded_id = urllib.parse.quote(draft_id, safe="")
                requests_payload.append(
                    {
                        "id": req_id,
                        "method": "GET",
                        "url": f"/me/messages/{encoded_id}?$select=body",
                        "headers": {"Prefer": 'outlook.body-content-type="text"'},
                    }
                )

            try:
                resp = requests.post(
                    GRAPH_BATCH_URL,
                    headers=headers,
                    json={"requests": requests_payload},
                    timeout=self.timeout_sec,
                )
            except Exception as exc:
                raise DraftProviderError(f"Microsoft Graph batch request failed: {exc}") from exc

            if not (200 <= int(getattr(resp, "status_code", 0)) < 300):
                detail = ""
                try:
                    err_body = resp.json()
                    if isinstance(err_body, dict):
                        err = err_body.get("error") or {}
                        detail = (
                            str(err.get("message") or err.get("code") or "")
                            if isinstance(err, dict)
                            else str(err)
                        )
                except Exception:
                    detail = str(getattr(resp, "text", "") or "")[:200]
                raise DraftProviderError(
                    f"Microsoft Graph batch read failed (HTTP {resp.status_code}): {detail or 'unknown error'}"
                )

            try:
                data = resp.json()
            except Exception as exc:
                raise DraftProviderError(f"Microsoft Graph batch returned invalid JSON: {exc}") from exc

            for sub in (data.get("responses") or []) if isinstance(data, dict) else []:
                if not isinstance(sub, dict) or int(sub.get("status") or 0) != 200:
                    continue
                draft_id = id_map.get(str(sub.get("id") or ""))
                if not draft_id:
                    continue
                msg_body = (sub.get("body") or {}).get("body") if isinstance(sub.get("body"), dict) else None
                if not isinstance(msg_body, dict):
                    continue
                content = str(msg_body.get("content") or "")
                content_type = str(msg_body.get("contentType") or "").lower()
                if content_type == "html":
                    content = _HTML_BR_RE.sub("\n", content)
                    content = _HTML_TAG_RE.sub("", content)
                    content = html.unescape(content)
                text = content.replace("\r\n", "\n").replace("\r", "\n").strip()
                if text:
                    bodies[draft_id] = text

        return bodies


GRAPH_SEND_MAIL_URL = "https://graph.microsoft.com/v1.0/me/sendMail"


class GraphMailSender:
    """Sends a human-reviewed outreach email via Microsoft Graph (`Mail.Send`) or SMTP fallback.

    Kept strictly separate from `GraphDraftProvider` so automated `/swarm` runs remain drafts-only.
    """

    def __init__(
        self,
        *,
        client_id: Optional[str] = None,
        client_id_env: str = "MS_CLIENT_ID",
        token_cache_path: str | Path = "data/runtime/ms_token_cache.bin",
        authority: str = AUTHORITY,
        account_address: str = "",
        timeout_sec: float = 30.0,
    ) -> None:
        self.client_id = client_id
        self.client_id_env = client_id_env or "MS_CLIENT_ID"
        self.token_cache_path = Path(token_cache_path)
        self.authority = authority or AUTHORITY
        self.scopes = ["Mail.Send", "Mail.ReadWrite"]
        self.account_address = (account_address or "").strip()
        self.timeout_sec = float(timeout_sec)

    def _acquire_send_token(self) -> str:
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

        app = msal.PublicClientApplication(cid, authority=self.authority, token_cache=cache)
        accounts = app.get_accounts(username=self.account_address) if self.account_address else []
        if not accounts:
            accounts = app.get_accounts() or []
        if not accounts:
            raise DraftProviderError(
                f"No cached Microsoft account found at {self.token_cache_path}. "
                "Authorize Microsoft Graph first or configure SMTP_* variables in .env."
            )
        result = app.acquire_token_silent(self.scopes, account=accounts[0])
        if result and "access_token" in result:
            if getattr(cache, "has_state_changed", False):
                self.token_cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.token_cache_path.with_suffix(
                    f"{self.token_cache_path.suffix}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
                )
                tmp.write_text(cache.serialize(), encoding="utf-8")
                os.replace(tmp, self.token_cache_path)
            return str(result["access_token"])

        hint = ""
        if isinstance(result, dict):
            hint = str(result.get("error_description") or result.get("error") or "").strip()
        raise DraftProviderError(
            "Microsoft Graph token lacks Mail.Send permission"
            + (f" ({hint})" if hint else "")
            + ". Re-authorize with Mail.Send scope or configure SMTP_HOST / SMTP_USERNAME / SMTP_PASSWORD in .env."
        )

    def _send_via_smtp(self, draft: EmailDraft) -> str:
        import smtplib
        from email.message import EmailMessage
        from email.policy import SMTP

        smtp_host = (os.getenv("SMTP_HOST") or "").strip()
        smtp_user = (os.getenv("SMTP_USERNAME") or os.getenv("IMAP_USERNAME") or "").strip()
        smtp_pass = (os.getenv("SMTP_PASSWORD") or os.getenv("IMAP_PASSWORD") or "").strip()
        smtp_port = int((os.getenv("SMTP_PORT") or "587").strip() or "587")
        if not smtp_host or not smtp_user or not smtp_pass:
            raise DraftProviderError("SMTP fallback is not configured (SMTP_HOST/SMTP_USERNAME/SMTP_PASSWORD).")

        msg = EmailMessage(policy=SMTP)
        msg["From"] = (draft.from_address or smtp_user).strip()
        msg["To"] = ", ".join(draft.all_recipients)
        msg["Subject"] = draft.subject.strip()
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

        with smtplib.SMTP(smtp_host, smtp_port, timeout=self.timeout_sec) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(smtp_user, smtp_pass)
            server.send_message(msg)
        return f"smtp:{uuid.uuid4().hex[:12]}"

    def send_mail(self, draft: EmailDraft) -> tuple[str, str]:
        """Send `draft` and return `(provider_used, message_ref)`."""
        prepared_attachments: list[dict[str, str]] = []
        for att_path in draft.attachments:
            filename, content_type, data = read_attachment_file(att_path)
            if len(data) > _MAX_INLINE_ATTACHMENT_BYTES:
                raise DraftProviderError(
                    f"Attachment '{filename}' ({len(data)} bytes) exceeds Graph inline limit (3 MB)."
                )
            prepared_attachments.append(
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": filename,
                    "contentType": content_type,
                    "contentBytes": base64.b64encode(data).decode("ascii"),
                }
            )

        smtp_host = (os.getenv("SMTP_HOST") or "").strip()
        graph_err: Optional[Exception] = None
        try:
            token = self._acquire_send_token()
            import requests

            message_obj: dict[str, object] = {
                "subject": draft.subject,
                "body": {"contentType": "Text", "content": draft.body},
                "toRecipients": [
                    {"emailAddress": {"address": addr}} for addr in draft.all_recipients
                ],
            }
            if prepared_attachments:
                message_obj["attachments"] = prepared_attachments

            resp = requests.post(
                GRAPH_SEND_MAIL_URL,
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"message": message_obj, "saveToSentItems": True},
                timeout=self.timeout_sec,
            )
            if 200 <= int(getattr(resp, "status_code", 0)) < 300:
                return "graph", f"graph-sent:{uuid.uuid4().hex[:12]}"

            detail = ""
            try:
                body = resp.json()
                if isinstance(body, dict):
                    err = body.get("error") or {}
                    detail = (
                        str(err.get("message") or err.get("code") or "")
                        if isinstance(err, dict)
                        else str(err)
                    )
            except Exception:
                detail = str(getattr(resp, "text", "") or "")[:200]
            raise DraftProviderError(
                f"Microsoft Graph sendMail failed (HTTP {resp.status_code}): {detail or 'unknown error'}"
            )
        except Exception as exc:
            graph_err = exc
            if smtp_host:
                return "smtp", self._send_via_smtp(draft)
            if isinstance(exc, DraftProviderError):
                raise
            raise DraftProviderError(f"Microsoft Graph sendMail failed: {exc}") from exc

        raise DraftProviderError(str(graph_err or "Failed to send email."))
