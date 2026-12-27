"""Deterministic extraction of easy_apply, years_required, required_languages, and language_levels."""

from __future__ import annotations

import re
from typing import Any, Optional

from scrapling.parser import Selector

from layers.scraping.utils.geo import fold_accents

_EXTERNAL_ATS_DOMAINS = (
    "myworkdayjobs.com",
    "workday.com",
    "greenhouse.io",
    "lever.co",
    "smartrecruiters.com",
    "taleo.net",
    "successfactors.com",
    "successfactors.eu",
    "ashbyhq.com",
    "workable.com",
    "icims.com",
    "breezy.hr",
    "recruitee.com",
    "teamtailor.com",
    "bamboohr.com",
    "jobvite.com",
    "csod.com",
    "avature.net",
    "brassring.com",
    "softgarden.io",
    "personio.de",
    "personio.com",
    "applytojob.com",
    "join.com",
    "freshteam.com",
    "pinpointhq.com",
    "hibob.com",
)

_EXTERNAL_APPLY_TEXT_RE = re.compile(
    r"(postuler\s+sur\s+le\s+site|postulez\s+sur\s+le\s+site|candidater\s+sur\s+le\s+site|"
    r"sur\s+le\s+site\s+du\s+recruteur|apply\s+on\s+company|"
    r"apply\s+externally|site\s+carri[eè]re|site\s+de\s+l'entreprise|external\s+application)",
    re.IGNORECASE,
)

_EASY_APPLY_TEXT_RE = re.compile(
    r"(candidature\s+simplifi[eé]e|postuler\s+en\s+1\s*clic|easy\s+apply|quick\s+apply|"
    r"candidature\s+rapide|one[- ]click\s+apply)",
    re.IGNORECASE,
)

# Years of experience patterns (accent-folded lowercase text)
_YEARS_RANGE_RE = re.compile(
    r"\b(?:entre\s+)?(\d{1,2})\s*(?:a|et|-|–|—|to)\s*(\d{1,2})\s*\+?\s*(?:ans?|years?|yrs?)\b"
    r"(?:\s*(?:d['’ ]?\s*exp[eé]?rience|of\s+experience|exp\.?|minimum|min\.?|recommand[eé]s?))?",
    re.IGNORECASE,
)
_YEARS_MIN_PREFIX_RE = re.compile(
    r"\b(?:minimum|min\.?|au\s+moins|at\s+least|des|a\s+partir\s+de|plus\s+de|more\s+than)\s*"
    r"(\d{1,2})\s*\+?\s*(?:ans?|years?|yrs?)\b",
    re.IGNORECASE,
)
_YEARS_PLUS_RE = re.compile(
    r"\b(\d{1,2})\s*\+\s*(?:ans?|years?|yrs?)\b|\b(\d{1,2})\s*(?:ans?|years?|yrs?)\s*(?:et\s+plus|\+|minimum|min\.?)\b",
    re.IGNORECASE,
)
_YEARS_EXACT_EXP_RE = re.compile(
    r"\b(\d{1,2})\s*(?:ans?|years?|yrs?)\s*(?:d['’ ]?\s*(?:exp[eé]?rience|experience)|of\s+(?:relevant\s+|professional\s+)?experience)\b",
    re.IGNORECASE,
)
_ENTRY_LEVEL_NO_NUM_RE = re.compile(
    r"\b(?:jeune\s+diplome|premiere\s+experience|debutant\s+accepte|debutants?\s+bienvenus?|"
    r"sans\s+experience|moins\s+d['’ ]?\s*1\s*an|entry[- ]level|recent\s+graduate|"
    r"fresh\s+graduate|no\s+experience\s+required|0\s+experience|junior\s+accepte)\b"
    r"|<\s*1\s*an\b",
    re.IGNORECASE,
)

# Language patterns (label, regex matching language noun without false positives like "France")
_LANGUAGE_SPECS: list[tuple[str, re.Pattern[str]]] = [
    ("French", re.compile(r"\b(?:francais|french)\b", re.IGNORECASE)),
    ("English", re.compile(r"\b(?:anglais|english)\b", re.IGNORECASE)),
    ("German", re.compile(r"\b(?:allemand|german)\b", re.IGNORECASE)),
    ("Spanish", re.compile(r"\b(?:espagnol|spanish)\b", re.IGNORECASE)),
    ("Italian", re.compile(r"\b(?:italien|italian)\b", re.IGNORECASE)),
    ("Portuguese", re.compile(r"\b(?:portugais|portuguese)\b", re.IGNORECASE)),
    ("Dutch", re.compile(r"\b(?:neerlandais|dutch)\b", re.IGNORECASE)),
    ("Arabic", re.compile(r"\b(?:arabe|arabic)\b", re.IGNORECASE)),
    ("Chinese/Mandarin", re.compile(r"\b(?:chinois|mandarin|chinese)\b", re.IGNORECASE)),
    ("Japanese", re.compile(r"\b(?:japonais|japanese)\b", re.IGNORECASE)),
]

_CEFR_RE = re.compile(r"\b(C2|C1|B2|B1|A2|A1)\b")
_TEST_SCORE_RE = re.compile(
    r"\b(TOEIC\s*\d{3,4}|IELTS\s*\d(?:\.\d)?|TOEFL\s*\d{2,3})\b",
    re.IGNORECASE,
)

_LEVEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Native", re.compile(r"\b(?:langue\s+maternelle|natif|native|mother\s+tongue)\b", re.IGNORECASE)),
    ("Bilingual", re.compile(r"\b(?:bilingue|bilingual)\b", re.IGNORECASE)),
    ("Fluent", re.compile(r"\b(?:courant|courante|fluent|fluency|tres\s+bon\s+niveau|maitrise|maitrisee|parfaite\s+maitrise|parle\s+et\s+ecrit|lu\s+ecrit\s+parle|written\s+and\s+spoken|full\s+professional)\b", re.IGNORECASE)),
    ("Professional", re.compile(r"\b(?:professionnel|professionnelle|professional|working\s+proficiency|operationnel|operationnelle|bon\s+niveau|business\s+level)\b", re.IGNORECASE)),
    ("Intermediate", re.compile(r"\b(?:intermediaire|intermediate|niveau\s+moyen)\b", re.IGNORECASE)),
    ("Basic", re.compile(r"\b(?:notions|basic|debutant|elementaire|beginner|elementary)\b", re.IGNORECASE)),
]

_SAME_HOST_ALLOWLIST = (
    "jobteaser.com",
    "welcometothejungle.com",
    "welcomekit.co",
    "hellowork.com",
    "jobs.stationf.co",
    "glassdoor.com",
    "glassdoor.fr",
)


def _is_external_href(href: str) -> bool:
    low = (href or "").strip().lower()
    if not low:
        return False
    if "apply_to_extern_url" in low:
        return True
    if any(ats in low for ats in _EXTERNAL_ATS_DOMAINS):
        return True
    if low.startswith("http") and not any(host in low for host in _SAME_HOST_ALLOWLIST):
        return True
    return False


def extract_easy_apply(
    html: str = "",
    description: str = "",
    source: str = "",
    jsonld: Optional[dict[str, Any]] = None,
) -> str:
    """Detect whether an offer supports native/easy apply ('Yes'), external ATS ('No'), or unknown ('')."""
    if isinstance(jsonld, dict) and isinstance(jsonld.get("directApply"), bool):
        return "Yes" if jsonld["directApply"] else "No"

    if html:
        if "apply_to_extern_url" in html.lower():
            return "No"
        doc = Selector(html)

        # Check links/buttons associated with applying.
        apply_nodes = list(doc.css("a")) + list(doc.css("button"))
        saw_native_apply_btn = False
        for node in apply_nodes:
            attrib = node.attrib or {}
            testid = str(attrib.get("data-testid") or "").lower()
            classes = str(attrib.get("class") or "").lower()
            text = str(node.get_all_text(separator=" ", strip=True) or node.text or "").strip()
            href = str(attrib.get("href") or "")
            is_apply_el = (
                "apply" in testid
                or "postuler" in testid
                or "apply" in classes
                or bool(re.search(r"\b(postuler|candidater|apply)\b", text, re.IGNORECASE))
            )
            if not is_apply_el:
                continue

            if _EXTERNAL_APPLY_TEXT_RE.search(text):
                return "No"
            if href and _is_external_href(href):
                return "No"
            if _EASY_APPLY_TEXT_RE.search(text):
                return "Yes"
            if testid in ("job_header-button-apply", "apply-button", "job-apply-button") and not _is_external_href(href):
                saw_native_apply_btn = True
            elif str(node.tag or "").lower() == "button" and re.search(r"\b(postuler|apply)\b", text, re.IGNORECASE):
                saw_native_apply_btn = True

        # Check plain page text for explicit phrasing if buttons weren't definitive.
        page_text = str(doc.get_all_text(separator=" ", strip=True, ignore_tags=("script", "style", "noscript", "svg")) or "")
        if _EXTERNAL_APPLY_TEXT_RE.search(page_text):
            return "No"
        if _EASY_APPLY_TEXT_RE.search(page_text) or saw_native_apply_btn:
            return "Yes"

    if description:
        if _EXTERNAL_APPLY_TEXT_RE.search(description):
            return "No"
        if _EASY_APPLY_TEXT_RE.search(description):
            return "Yes"

    return ""


def _format_months(months: int) -> str:
    if months <= 0:
        return "0 years (Entry-level)"
    years = months / 12.0
    if abs(years - round(years)) < 0.05:
        y = int(round(years))
        return "1 year" if y == 1 else f"{y} years"
    return f"{years:.1f} years"


_NON_EXP_BEFORE_RE = re.compile(
    r"(?:depuis|il\s+y\s+a|for|during|pendant|fondee?s?|creee?s?|presente?s?|agee?s?\s+de|garantie|validite)"
    r"\s*(?:(?:plus\s+de|moins\s+de|more\s+than|over|nearly|pres\s+de|environ|almost)\s+)?"
    r"(?:de\s+|d['’ ]?)?$",
    re.IGNORECASE,
)
_NON_EXP_AFTER_RE = re.compile(
    r"^\s*(?:d['’ ]?\s*(?:histoire|existence|innovation)|of\s+(?:history|innovation|heritage)|in\s+business)\b",
    re.IGNORECASE,
)
_PLUS_PREFIX_RE = re.compile(r"^(?:plus\s+de|more\s+than)\b", re.IGNORECASE)


def _is_non_experience_years_match(
    folded: str,
    start: int,
    end: int,
    match_text: str,
    years_value: Optional[int] = None,
) -> bool:
    """Return True when a matched '<N> ans/years' phrase refers to company longevity or non-experience."""
    before = folded[max(0, start - 40) : start]
    after = folded[end : min(len(folded), end + 45)]
    if _NON_EXP_BEFORE_RE.search(before):
        return True
    if _NON_EXP_AFTER_RE.search(after):
        return True
    if (
        years_value is not None
        and years_value >= 15
        and _PLUS_PREFIX_RE.search(match_text or "")
        and "exp" not in after.lower()
    ):
        return True
    return False


def extract_years_required(
    description: str,
    title: str = "",
    jsonld: Optional[dict[str, Any]] = None,
    experience_hint: str = "",
) -> str:
    """Extract required years of experience from experience_hint, JSON-LD, description, or title."""
    # 0. Explicit structured badge/pill hint (preferred over possibly-generic JSON-LD)
    if experience_hint and experience_hint.strip():
        hint_res = extract_years_required(experience_hint, title="", jsonld=None, experience_hint="")
        if hint_res and hint_res != "Not specified":
            return hint_res

    # 1. JSON-LD experienceRequirements (cleanest when provided)
    if isinstance(jsonld, dict):
        exp = jsonld.get("experienceRequirements")
        if isinstance(exp, dict) and exp.get("monthsOfExperience") is not None:
            try:
                months = int(float(exp["monthsOfExperience"]))
                return _format_months(months)
            except (TypeError, ValueError):
                pass
        elif isinstance(exp, str) and exp.strip():
            extracted = extract_years_required(exp, title="", jsonld=None)
            if extracted and extracted != "Not specified":
                return extracted

    for text in (description or "", title or ""):
        if not text.strip():
            continue
        folded = fold_accents(text)

        # Range match (e.g. "0 à 2 ans", "1-3 years")
        for m in _YEARS_RANGE_RE.finditer(folded):
            lo, hi = int(m.group(1)), int(m.group(2))
            if 0 <= lo <= hi <= 20 and not _is_non_experience_years_match(
                folded, m.start(), m.end(), m.group(0), lo
            ):
                return f"{lo}-{hi} years"

        # Minimum prefix (e.g. "minimum 2 ans", "at least 3 years")
        for m in _YEARS_MIN_PREFIX_RE.finditer(folded):
            n = int(m.group(1))
            if 0 <= n <= 20 and not _is_non_experience_years_match(
                folded, m.start(), m.end(), m.group(0), n
            ):
                return f"{n}+ years"

        # Plus suffix (e.g. "2+ ans", "3 years minimum")
        for m in _YEARS_PLUS_RE.finditer(folded):
            n = int(m.group(1) or m.group(2))
            if 0 <= n <= 20 and not _is_non_experience_years_match(
                folded, m.start(), m.end(), m.group(0), n
            ):
                return f"{n}+ years"

        # Exact experience phrase (e.g. "2 ans d'expérience")
        for m in _YEARS_EXACT_EXP_RE.finditer(folded):
            n = int(m.group(1))
            if 0 <= n <= 20 and not _is_non_experience_years_match(
                folded, m.start(), m.end(), m.group(0), n
            ):
                if n == 0:
                    return "0 years (Entry-level)"
                return "1 year" if n == 1 else f"{n} years"

        # Entry-level phrasing with no number
        if _ENTRY_LEVEL_NO_NUM_RE.search(folded):
            return "0-1 year (Entry-level)"

    if len((description or "").strip()) >= 40:
        return "Not specified"
    return ""


def _extract_level_from_window(raw_window: str) -> str:
    folded = fold_accents(raw_window)
    parts: list[str] = []

    cefr_match = _CEFR_RE.search(raw_window)
    if cefr_match:
        parts.append(cefr_match.group(1).upper())

    test_match = _TEST_SCORE_RE.search(raw_window)
    if test_match:
        parts.append(re.sub(r"\s+", " ", test_match.group(1).upper()))

    for label, rx in _LEVEL_PATTERNS:
        if rx.search(folded):
            parts.append(label)
            break

    return " / ".join(parts) if parts else "Unspecified"


def extract_languages_and_levels(description: str) -> tuple[str, str]:
    """Extract required languages and their stated proficiency levels from job description text."""
    if not description or not description.strip():
        return "", ""

    folded_desc = fold_accents(description)
    found_langs: list[str] = []
    found_levels: list[str] = []

    # Split into compact clauses so "Français courant (C1) et anglais professionnel (B2)"
    # keeps each language's own level tightly scoped.
    for lang_label, rx in _LANGUAGE_SPECS:
        matches = list(rx.finditer(folded_desc))
        if not matches:
            continue

        best_level = "Unspecified"
        for m in matches:
            # Prefer text immediately following the language name up to punctuation/conjunction.
            after_raw = description[m.end() : min(len(description), m.end() + 75)]
            after_clause = re.split(r"(?:\n|;|(?:\.\s)|\bet\b|\band\b|,)", after_raw, maxsplit=1)[0]
            level = _extract_level_from_window(after_clause)

            if level == "Unspecified":
                # Check slightly wider text after (e.g., "anglais : niveau B2 / TOEIC 850")
                wider_after = re.split(r"(?:\n|;|(?:\.\s)|\b(?:et|and)\s+(?:francais|french|anglais|english|allemand|german|espagnol|spanish|italien|italian)\b)", after_raw, maxsplit=1, flags=re.IGNORECASE)[0]
                level = _extract_level_from_window(wider_after)

            if level == "Unspecified":
                # Check short window immediately before (e.g., "Fluent English", "Bilingual French")
                before_raw = description[max(0, m.start() - 45) : m.start()]
                before_clause = re.split(r"(?:\n|;|(?:\.\s)|,|\bet\b|\band\b)", before_raw)[-1]
                level = _extract_level_from_window(before_clause)

            if level != "Unspecified":
                best_level = level
                break

        found_langs.append(lang_label)
        found_levels.append(f"{lang_label} ({best_level})")

    return ", ".join(found_langs), ", ".join(found_levels)


def extract_offer_metadata(
    description: str,
    title: str = "",
    html: str = "",
    source: str = "",
    jsonld: Optional[dict[str, Any]] = None,
    experience_hint: str = "",
) -> dict[str, str]:
    """Unified extractor returning easy_apply, years_required, required_languages, and language_levels."""
    easy_apply = extract_easy_apply(html=html, description=description, source=source, jsonld=jsonld)
    years_required = extract_years_required(
        description=description,
        title=title,
        jsonld=jsonld,
        experience_hint=experience_hint,
    )
    req_langs, lang_levels = extract_languages_and_levels(description=description)
    return {
        "easy_apply": easy_apply,
        "years_required": years_required,
        "required_languages": req_langs,
        "language_levels": lang_levels,
    }
