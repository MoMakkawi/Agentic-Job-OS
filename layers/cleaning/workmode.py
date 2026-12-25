"""Work-mode detection: distinguishes full_remote, hybrid, onsite, and unspecified."""

from __future__ import annotations

import re
from dataclasses import dataclass

from shared.text import norm

# Negations or temporary-perk clauses that mention "full remote" without making the contract 100% remote.
_NEGATED_FULL_REMOTE_RE = re.compile(
    r"\b(?:pas|non|no|not|aucun|sans|jamais|ni|excluding|except|hors)\s+"
    r"(?:de\s+|d['’]|en\s+)?"
    r"(?:full[\s-]?remote|100\s*%\s*(?:remote|teletravail|distanciel)|"
    r"teletravail\s+(?:total|complet|integral|a\s*100\s*%)|remote\s+only|fully\s+remote)\b"
    r"|\b\d{1,2}\s*(?:semaines?|weeks?|jours?|days?)\s+(?:de\s+|of\s+)?(?:full[\s-]?remote|100\s*%\s*remote|teletravail)\b"
)

_FULL_REMOTE_RE = re.compile(
    r"\b(?:"
    r"100\s*%\s*(?:remote|teletravail|distanciel|en\s+teletravail|en\s+distanciel)"
    r"|full[\s-]+remote"
    r"|fully[\s-]+remote"
    r"|remote[\s-]+only"
    r"|remote[\s-]+first"
    r"|total\s+remote"
    r"|full[\s-]+teletravail"
    r"|teletravail\s+(?:total|complet|integral|permanent|a\s*100\s*%|100\s*%|exclusif)"
    r"|distanciel\s+(?:total|complet|100\s*%)"
    r"|travail\s+a\s+distance\s+(?:exclusif|total|100\s*%)"
    r"|exclusivement\s+(?:en\s+)?(?:teletravail|distanciel|remote)"
    r"|poste\s+(?:en\s+)?(?:full[\s-]?remote|100\s*%\s*remote)"
    r"|work\s+from\s+(?:home|anywhere)\s+(?:100\s*%|permanently|exclusively)"
    r")\b"
)

_HYBRID_RE = re.compile(
    r"\b(?:"
    r"hybride?s?"
    r"|hybrid"
    r"|teletravail\s+(?:partiel|possible|autorise|encadre|flexible|occasio\w*)"
    r"|partial\s+remote"
    r"|flexible\s+remote"
    r"|remote\s+friendly"
    r"|[1-4]\s*(?:a|-|to|ou)?\s*[1-4]?\s*(?:jours?|j)\s*(?:de\s+|d['’]|en\s+)?(?:teletravail|remote|tt|home\s+office)\b"
    r"|[1-4]\s*j\s*/\s*sem(?:aine)?\s*(?:de\s+)?(?:teletravail|tt|remote)"
    r"|partiellement\s+(?:en\s+)?(?:teletravail|distanciel|remote)"
    r"|mix\s+presentiel"
    r")\b"
)

_ONSITE_RE = re.compile(
    r"\b(?:"
    r"pas\s+de\s+teletravail"
    r"|sans\s+teletravail"
    r"|aucun\s+teletravail"
    r"|no\s+remote"
    r"|100\s*%\s*(?:presentiel|sur\s+site|on[\s-]?site)"
    r"|presentiel\s+(?:exclusif|total|uniquement|obligatoire|100\s*%)"
    r"|exclusivement\s+(?:sur\s+site|en\s+presentiel)"
    r"|on[\s-]+site\s+(?:only|role|position)"
    r"|fully\s+on[\s-]+site"
    r"|sur\s+site\s+uniquement"
    r"|sur\s+site"
    r"|presentiel"
    r"|on[\s-]+site"
    r"|onsite"
    r")\b"
)


@dataclass
class WorkModeResult:
    mode: str  # "full_remote" | "hybrid" | "onsite" | "unspecified"
    evidence: str = ""


def _snippet(text: str, match: re.Match[str], pad: int = 30) -> str:
    s = max(0, match.start() - pad)
    e = min(len(text), match.end() + pad)
    return text[s:e].replace("\n", " ").strip()


def _is_negated(text: str, match: re.Match[str]) -> bool:
    before = text[max(0, match.start() - 25) : match.start()]
    return bool(re.search(r"\b(?:pas|non|no|not|aucun|sans|jamais|ni)\s+(?:de\s+|d['’]|en\s+)?$", before))


def detect_work_mode(title: str = "", location: str = "", description: str = "") -> WorkModeResult:
    """Detect whether a posting is full_remote, hybrid, onsite, or unspecified.

    Precedence protects hybrid roles from false full_remote rejection:
      1. Explicit hybrid marker anywhere in title/location wins over generic remote text.
      2. Negated full-remote statements ("pas de full remote") do not trigger full_remote.
      3. Full-remote check runs on title/location first, then non-negated description.
      4. Hybrid check on description, then onsite check.
    """
    header = norm(f"{title}\n{location}")
    body = norm(description)

    # 1. Explicit hybrid in title/location immediately resolves ambiguity.
    m = _HYBRID_RE.search(header)
    if m:
        return WorkModeResult(mode="hybrid", evidence=_snippet(header, m))

    # 2. Explicit full-remote in title/location (if not negated).
    for m in _FULL_REMOTE_RE.finditer(header):
        if not _is_negated(header, m):
            # Guard: e.g. "Full remote or hybrid" -> treat as hybrid
            if _HYBRID_RE.search(header):
                hm = _HYBRID_RE.search(header)
                assert hm is not None
                return WorkModeResult(mode="hybrid", evidence=_snippet(header, hm))
            return WorkModeResult(mode="full_remote", evidence=_snippet(header, m))

    # 3. Check description for negated full-remote before positive match.
    cleaned_body = _NEGATED_FULL_REMOTE_RE.sub(" ", body)

    # If the description clearly states hybrid ("hybride - 2 jours télétravail"), trust hybrid.
    hm_body = _HYBRID_RE.search(cleaned_body)
    fm_body = None
    for m in _FULL_REMOTE_RE.finditer(cleaned_body):
        if not _is_negated(cleaned_body, m):
            fm_body = m
            break

    if fm_body is not None:
        # "hybride" / "2 jours télétravail" in the same offer means remote is optional/partial,
        # unless title/location specifically says full remote (already handled above).
        if hm_body is not None:
            return WorkModeResult(mode="hybrid", evidence=_snippet(cleaned_body, hm_body))
        return WorkModeResult(mode="full_remote", evidence=_snippet(cleaned_body, fm_body))

    if hm_body is not None:
        return WorkModeResult(mode="hybrid", evidence=_snippet(cleaned_body, hm_body))

    om = _ONSITE_RE.search(header) or _ONSITE_RE.search(cleaned_body)
    if om is not None:
        src = header if _ONSITE_RE.search(header) else cleaned_body
        return WorkModeResult(mode="onsite", evidence=_snippet(src, om))

    # Bare "teletravail" / "remote" in header alone (without "hybrid" or "100%") is ambiguous.
    return WorkModeResult(mode="unspecified", evidence="")
