"""Shared text helpers (accent folding, requirement segmentation, optional markers, hashing)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Iterable
from urllib.parse import urlparse

_WS_RE = re.compile(r"[ \t\r\f\v]+")
# Split into "requirement-sized" clauses: newlines, bullets, semicolons, sentence ends.
_SEGMENT_SPLIT_RE = re.compile(r"(?:\n+|[•·▪●◦►✓✔]|;|(?<=[a-z0-9\)])\.\s+|\s-\s|\s\*\s)")

_COMPANY_LEGAL_SUFFIXES: frozenset[str] = frozenset(
    {
        "sas",
        "sasu",
        "sarl",
        "eurl",
        "sa",
        "sca",
        "snc",
        "se",
        "inc",
        "incorporated",
        "ltd",
        "limited",
        "llc",
        "llp",
        "corp",
        "corporation",
        "plc",
        "gmbh",
        "ag",
        "bv",
        "nv",
        "srl",
        "spa",
        "sl",
        "group",
        "groupe",
        "holding",
        "holdings",
        "france",
        "fr",
    }
)
_COMPANY_LEGAL_PREFIXES: frozenset[str] = frozenset({"group", "groupe"})
_MULTI_PART_TLDS: frozenset[str] = frozenset(
    {
        "co.uk",
        "org.uk",
        "ac.uk",
        "gov.uk",
        "com.fr",
        "asso.fr",
        "gouv.fr",
        "co.jp",
        "com.au",
        "com.br",
        "com.sg",
        "co.in",
        "co.il",
        "com.cn",
        "com.mx",
        "com.es",
        "com.de",
        "co.za",
        "co.nz",
        "com.tr",
        "com.sa",
        "com.ae",
        "eu.com",
        "uk.com",
    }
)
_SHARED_NON_COMPANY_DOMAINS: frozenset[str] = frozenset(
    {
        # Free webmail providers
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "outlook.fr",
        "hotmail.com",
        "hotmail.fr",
        "live.com",
        "live.fr",
        "yahoo.com",
        "yahoo.fr",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "orange.fr",
        "wanadoo.fr",
        "free.fr",
        "sfr.fr",
        "laposte.net",
        "gmx.com",
        "gmx.fr",
        # Shared ATS, job boards, social, and press hosts
        "linkedin.com",
        "welcometothejungle.com",
        "wttj.co",
        "lever.co",
        "greenhouse.io",
        "ashbyhq.com",
        "workable.com",
        "smartrecruiters.com",
        "teamtailor.com",
        "recruitee.com",
        "breezy.hr",
        "jobvite.com",
        "icims.com",
        "myworkdayjobs.com",
        "taleo.net",
        "bamboohr.com",
        "personio.de",
        "personio.com",
        "flatchr.io",
        "hellowork.com",
        "indeed.com",
        "indeed.fr",
        "glassdoor.com",
        "glassdoor.fr",
        "github.com",
        "gitlab.com",
        "medium.com",
        "substack.com",
        "x.com",
        "twitter.com",
        "youtube.com",
        "crunchbase.com",
        "maddyness.com",
        "frenchweb.fr",
        "lesechos.fr",
        "usinedigitale.fr",
        "techcrunch.com",
        "prnewswire.com",
        "businesswire.com",
        "globenewswire.com",
        "wikipedia.org",
    }
)
_DOTTED_ABBR_RE = re.compile(r"\b(?:[a-z]\.){2,}")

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


def canonicalize_company_name(name: str) -> str:
    """Normalize a company name by lowercasing, folding accents, removing punctuation, and stripping legal suffixes."""
    folded = norm(name or "").strip()
    if not folded:
        return ""
    folded = _DOTTED_ABBR_RE.sub(lambda m: m.group(0).replace(".", ""), folded)
    tokens = [tok for tok in re.sub(r"[^a-z0-9]+", " ", folded).split() if tok]
    if not tokens:
        return ""
    original = list(tokens)
    while len(tokens) > 1 and tokens[-1] in _COMPANY_LEGAL_SUFFIXES:
        tokens.pop()
    while len(tokens) > 1 and tokens[0] in _COMPANY_LEGAL_PREFIXES:
        tokens.pop(0)
    return " ".join(tokens if tokens else original)


def extract_root_domain(value: str, *, ignore_shared: bool = False) -> str:
    """Extract a normalized root domain from an email address, URL, or hostname."""
    raw = (value or "").strip().lower()
    if not raw:
        return ""
    if raw.startswith("mailto:"):
        raw = raw[7:].strip()

    host = ""
    if "@" in raw and "://" not in raw:
        host = raw.rsplit("@", 1)[-1].split("/", 1)[0].split("?", 1)[0].strip()
    else:
        parsed = urlparse(raw if "://" in raw else f"//{raw}")
        host = (parsed.hostname or "").strip().lower()
        if not host:
            host = raw.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0].strip()

    host = host.strip(".").lstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host:
        return ""

    labels = [lbl for lbl in host.split(".") if lbl]
    if len(labels) < 2:
        return ""
    last_two = ".".join(labels[-2:])
    if len(labels) >= 3 and last_two in _MULTI_PART_TLDS:
        root = ".".join(labels[-3:])
    else:
        root = last_two

    if ignore_shared and root in _SHARED_NON_COMPANY_DOMAINS:
        return ""
    return root


def extract_candidate_domains(
    *,
    source_url: str = "",
    recipient_emails: Iterable[str] = (),
) -> list[str]:
    """Return deduplicated non-shared root domains from recipient emails first, then source_url."""
    out: list[str] = []
    seen: set[str] = set()
    for addr in recipient_emails or ():
        dom = extract_root_domain(str(addr or ""), ignore_shared=True)
        if dom and dom not in seen:
            seen.add(dom)
            out.append(dom)
    src_dom = extract_root_domain(source_url or "", ignore_shared=True)
    if src_dom and src_dom not in seen:
        seen.add(src_dom)
        out.append(src_dom)
    return out
