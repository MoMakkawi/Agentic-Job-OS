"""Zero-auth fallback draft provider writing RFC 822 `.eml` files with `X-Unsent: 1`."""

from __future__ import annotations

import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from layers.application.draft_providers.base import EmailDraft, build_rfc822_draft
from shared.text import fold_accents, sha1_of

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9]+")


def _safe_slug(text: str, fallback: str = "company") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", fold_accents(text or "")).strip("_")
    return (cleaned[:40] or fallback).lower()


class EmlDraftProvider:
    """Saves drafts as standalone `.eml` files (`X-Unsent: 1`) into `data/drafts/`."""

    name = "eml"

    def __init__(
        self,
        output_dir: str | Path = "data/drafts",
        *,
        from_address: str = "",
    ) -> None:
        self.output_dir = Path(output_dir)
        self.from_address = (from_address or "").strip()

    def preflight(self) -> None:
        """Zero-auth local provider requires no credentials."""
        return None

    def save_draft(self, draft: EmailDraft) -> str:
        raw_bytes, _ = build_rfc822_draft(draft, default_from=self.from_address)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        slug = _safe_slug(draft.company or draft.to)
        digest = sha1_of(draft.to.lower(), draft.subject, draft.company.lower())[:6]
        target = self.output_dir / f"{stamp}_{slug}_{digest}.eml"
        tmp = target.with_suffix(f".eml.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp")
        tmp.write_bytes(raw_bytes)
        os.replace(tmp, target)
        return str(target)
