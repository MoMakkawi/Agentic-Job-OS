"""Windows-safe filename helpers for agentic output documents."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from shared.text import fold_accents

_WINDOWS_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WINDOWS_RESERVED_NAMES = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def _slug(value: str, max_len: int) -> str:
    ascii_ish = fold_accents(value or "")
    cleaned = _WINDOWS_ILLEGAL_RE.sub("_", ascii_ish)
    cleaned = re.sub(r"[\s\-–—/]+", "_", cleaned)
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    if not cleaned:
        cleaned = "unknown"
    if cleaned.upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"{cleaned}_item"
    return cleaned[:max_len].strip("_.") or "unknown"


def build_letter_filename(
    company: str,
    title: str,
    *,
    language: str = "",
    date_str: Optional[str] = None,
    ext: str = ".docx",
    max_total_len: int = 120,
) -> str:
    """Return a Windows-safe filename: YYYY-MM-DD_<company>_<title>[_<lang>].docx."""
    day = (date_str or datetime.now().strftime("%Y-%m-%d")).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", day):
        day = datetime.now().strftime("%Y-%m-%d")

    suffix_ext = ext if ext.startswith(".") else f".{ext}"
    lang_tag = (language or "").strip().lower()
    lang_part = f"_{lang_tag}" if lang_tag in ("en", "fr") else ""

    comp_slug = _slug(company, max_len=34)
    title_slug = _slug(title, max_len=54)
    stem = f"{day}_{comp_slug}_{title_slug}{lang_part}"

    max_stem = max_total_len - len(suffix_ext)
    if len(stem) > max_stem:
        excess = len(stem) - max_stem
        title_slug = title_slug[: max(10, len(title_slug) - excess)].strip("_.")
        stem = f"{day}_{comp_slug}_{title_slug}{lang_part}"

    stem = stem.rstrip(". ")
    if stem.upper() in _WINDOWS_RESERVED_NAMES:
        stem = f"{stem}_file"
    return f"{stem}{suffix_ext}"
