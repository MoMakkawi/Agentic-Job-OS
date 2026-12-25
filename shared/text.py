"""Shared text helpers (accent folding, requirement segmentation, optional markers, hashing)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Iterable

_WS_RE = re.compile(r"[ \t\r\f\v]+")
# Split into "requirement-sized" clauses: newlines, bullets, semicolons, sentence ends.
_SEGMENT_SPLIT_RE = re.compile(r"(?:\n+|[•·▪●◦►✓✔]|;|(?<=[a-z0-9\)])\.\s+|\s-\s|\s\*\s)")

# Words that turn a requirement into a "nice to have" (accent-folded, lowercase).
OPTIONAL_MARKERS_RE = re.compile(
    r"\b(?:un\s+(?:vrai\s+|reel\s+|sacre\s+)?(?:plus|atout|avantage)|serait\s+un\s+plus|est\s+un\s+plus|"
    r"apprecie(?:e|s|es)?|souhaite(?:e|s|es)?|souhaitable|bienvenue?s?|idealement|"
    r"(?:is|are|would\s+be)\s+(?:a\s+)?(?:plus|bonus|advantage|asset)|"
    r"a\s+plus|nice[\s-]to[\s-]have|bonus|ideally|preferred|preferably|preferable|appreciated|"
    r"advantageous|an\s+advantage|an\s+asset|desirable|optional|optionnel(?:le)?|would\s+be\s+great)\b"
)


def fold_accents(text: str) -> str:
    """Strip combining diacritical marks while preserving original case."""
    if not text:
        return ""
    if text.isascii():
        return text
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def norm(text: str) -> str:
    """Accent-fold + lowercase + collapse horizontal whitespace (keeps newlines)."""
    return _WS_RE.sub(" ", fold_accents(text or "").lower())


def segments(text: str) -> list[str]:
    """Split (already normalised) text into short requirement-like clauses."""
    parts = _SEGMENT_SPLIT_RE.split(text or "")
    return [p.strip(" -:,\t") for p in parts if p and p.strip(" -:,\t")]


def is_optional(segment_norm: str) -> bool:
    return bool(OPTIONAL_MARKERS_RE.search(segment_norm or ""))


def sha1_of(*chunks: str | bytes) -> str:
    h = hashlib.sha1()
    for c in chunks:
        h.update(c if isinstance(c, bytes) else str(c).encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


def dedupe_keep_order(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for it in items:
        key = (it or "").strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(it.strip())
    return out
