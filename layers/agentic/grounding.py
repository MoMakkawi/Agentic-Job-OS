"""Candidate contact extraction and deterministic grounding/quality verification."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable, Optional

from layers.agentic.config import ContactOverrideConfig, MotivationLetterConfig
from layers.agentic.models import (
    AgentContext,
    CandidateContact,
    GroundingReport,
    LayoutMetrics,
    LetterDraft,
)
from layers.scoring.profile import CandidateProfile
from shared.text import fold_accents

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_HREF_MAILTO_RE = re.compile(r"\\href\{mailto:([^}]+)\}")
_LINKEDIN_HREF_DISPLAY_RE = re.compile(r"\\href\{https?://[^}]*linkedin\.com/in/[^}]+\}\{([^}]+)\}", re.IGNORECASE)
_GITHUB_HREF_DISPLAY_RE = re.compile(r"\\href\{https?://[^}]*github\.com/[^}]+\}\{([^}]+)\}", re.IGNORECASE)
_LINKEDIN_RE = re.compile(r"(?:https?://)?(?:www\.)?(linkedin\.com/in/[A-Za-z0-9\-_%]+)", re.IGNORECASE)
_GITHUB_RE = re.compile(r"(?:https?://)?(?:www\.)?(github\.com/[A-Za-z0-9\-_%]+)", re.IGNORECASE)
_PHONE_FR_RE = re.compile(r"(?:\+33[\s.\-]?\(0\)?[\s.\-]?|\+33[\s.\-]?|0)[1-9](?:[\s.\-]?\d{2}){4}")
_PHONE_INTL_RE = re.compile(r"\+\d{1,3}[\s.\-]?\d{1,4}(?:[\s.\-]?\d{2,4}){2,4}")
_TEX_LOCATION_RE = re.compile(r"\\href\{mailto:[^}]+\}\{[^}]+\}\s*\\\s*\|\s*\\\s*\{([^{}\n]{2,40})\}")

_PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("bracket placeholder", re.compile(r"\[(?:your name|votre nom|company|entreprise|date|title|poste|name|nom|insert|todo|xxx|address|adresse|phone|téléphone|email)[^\]]*\]", re.IGNORECASE)),
    ("angle placeholder", re.compile(r"<(?:your name|company|date|insert|todo|think)[^>]*>", re.IGNORECASE)),
    ("thinking tag", re.compile(r"</?think>", re.IGNORECASE)),
    ("TODO/TBD marker", re.compile(r"\b(?:TODO|TBD|FIXME|INSERT_HERE|LOREM IPSUM)\b", re.IGNORECASE)),
    ("markdown syntax", re.compile(r"\*\*|__|```|^#{1,4}\s", re.MULTILINE)),
)

_FR_STOPWORDS = frozenset({
    "le", "la", "les", "de", "du", "des", "un", "une", "et", "en", "dans",
    "pour", "par", "sur", "avec", "est", "sont", "vous", "votre", "vos",
    "je", "mon", "ma", "mes", "nous", "notre", "ce", "cette", "ces", "qui",
    "que", "aux", "au", "plus", "chez", "comme", "ainsi", "être", "avoir",
    "madame", "monsieur", "candidature", "poste", "entreprise", "équipe",
    "expérience", "projet", "cordialement", "salutations", "distinguées",
})

_EN_STOPWORDS = frozenset({
    "the", "and", "for", "that", "this", "with", "from", "your", "you",
    "our", "their", "will", "would", "have", "has", "been", "into", "across",
    "about", "which", "while", "where", "when", "also", "dear", "hiring",
    "manager", "team", "role", "position", "company", "experience", "project",
    "sincerely", "regards", "excited", "opportunity", "skills", "contribute",
})

_CLICHE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bi am writing to express my (?:keen |strong )?interest\b", re.IGNORECASE),
    re.compile(r"\bje me permets de vous (?:adresser|soumettre) ma candidature\b", re.IGNORECASE),
    re.compile(r"\bpassionate self[- ]starter\b", re.IGNORECASE),
    re.compile(r"\bdynamic and results[- ]driven\b", re.IGNORECASE),
    re.compile(r"\bdynamique et motiv[ée]\b", re.IGNORECASE),
)

_FR_SALUTATION_MARKER_RE = re.compile(r"\b(?:madame|monsieur|cordialement|salutations)\b", re.IGNORECASE)
_EN_SALUTATION_MARKER_RE = re.compile(r"\b(?:dear|best regards|kind regards|sincerely|yours truly|yours faithfully)\b", re.IGNORECASE)

_NUMERIC_CLAIM_RE = re.compile(
    r"(?:"
    r"€\s*\d+(?:[.,]\d+)?\s*(?:[kKmMbB]|Md|millions?|milliards?|bn)?"
    r"|\$\s*\d+(?:[.,]\d+)?\s*(?:[kKmMbB]|millions?|billions?|bn)?"
    r"|\d+(?:[.,]\d+)?\s*(?:€|EUR|USD|\$|Md€?|M€|k€|milliards?|millions?)"
    r"|\d+(?:[.,]\d+)?\s*%"
    r"|\+\s*\d+(?:[.,]\d+)?\s*[kKmMbB]?\b"
    r"|\b\d+(?:[.,]\d+)?\s*\+"
    r"|\b\d+(?:[.,]\d+)?\s*[kKmMbB]\b(?=\s+(?:parts?|pi[èe]ces?|users?|utilisateurs?|rows?|clients?|customers?|usd|eur|€|\$|spend|d[ée]penses?|achats?))"
    r"|\b\d+(?:[.,]\d+)?\s*(?:years?|ans?|months?|mois|weeks?|semaines?|cohorts?|promotions?|plants?|usines?|agents?|business groups?|bgs?|teams?|[ée]quipes?|countries|pays|clients?|customers?|users?|utilisateurs?|parts?|pi[èe]ces?|projects?|projets?)\b"
    r")",
    re.IGNORECASE,
)

_DIGIT_NUM_RE = re.compile(r"\d+(?:[.,]\d+)?")
_PLAIN_NUMBER_WITH_SUFFIX_RE = re.compile(r"\d+(?:[.,]\d+)?\s*([kKmMbB]|Md)?", re.IGNORECASE)


def _first_match(patterns: Iterable[re.Pattern[str]], text: str) -> str:
    for pat in patterns:
        m = pat.search(text)
        if m:
            return (m.group(1) if m.lastindex else m.group(0)).strip()
    return ""


def extract_candidate_contact(
    profile: CandidateProfile,
    cv_raw_paths: Optional[Iterable[str | Path]] = None,
    overrides: Optional[ContactOverrideConfig] = None,
) -> CandidateContact:
    """Extract candidate contact info: overrides > cv_profile.yaml > raw CV files."""
    ov = overrides or ContactOverrideConfig()
    raw_texts: list[str] = []
    for p in cv_raw_paths or ():
        if not p:
            continue
        path = Path(p)
        if path.exists():
            try:
                raw_texts.append(path.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    combined = "\n\n".join(raw_texts)
    # Limit header extraction to the top chunk of the CV document body to avoid body noise.
    header_slice = combined
    if "\\begin{document}" in header_slice:
        header_slice = header_slice.split("\\begin{document}", 1)[1]
    header_slice = header_slice[:2200]

    email = ov.email or _first_match([_HREF_MAILTO_RE, _EMAIL_RE], header_slice) or _first_match([_EMAIL_RE], combined)
    phone = ov.phone or _first_match([_PHONE_FR_RE, _PHONE_INTL_RE], header_slice)
    linkedin = (
        ov.linkedin
        or _first_match([_LINKEDIN_HREF_DISPLAY_RE, _LINKEDIN_RE], header_slice)
        or _first_match([_LINKEDIN_HREF_DISPLAY_RE, _LINKEDIN_RE], combined)
    )
    github = (
        ov.github
        or _first_match([_GITHUB_HREF_DISPLAY_RE, _GITHUB_RE], header_slice)
        or _first_match([_GITHUB_HREF_DISPLAY_RE, _GITHUB_RE], combined)
    )
    location = ov.location or _first_match([_TEX_LOCATION_RE], header_slice)
    if not location:
        # Clean fallback: look for standalone "France" or city in header line
        m_loc = re.search(r"\{\s*(France|[A-Z][a-zA-Zéèêëàâîïôûùç\-]+,\s*France)\s*\}", header_slice)
        if m_loc:
            location = m_loc.group(1).strip()

    full_name = ov.full_name or (profile.name or "").strip()
    headline = (profile.headline or "").strip()
    # Keep header headline crisp on a single line.
    if len(headline) > 95:
        headline = headline.split("—")[0].strip()

    return CandidateContact(
        full_name=full_name,
        headline=headline,
        email=email,
        phone=phone,
        location=location,
        linkedin=linkedin,
        github=github,
    )


def detect_text_language(text: str) -> str:
    """Deterministic EN/FR language detector for generated letters."""
    folded_words = re.findall(r"[a-zA-ZÀ-ÿ']+", (text or "").lower())
    if not folded_words:
        return "en"
    fr_hits = sum(1 for w in folded_words if w in _FR_STOPWORDS)
    en_hits = sum(1 for w in folded_words if w in _EN_STOPWORDS)
    # Strong bonus for French-specific diacritics.
    accent_count = len(re.findall(r"[éèêëàâçîïôûùœ]", text or "", flags=re.IGNORECASE))
    if accent_count >= 5:
        fr_hits += 3
    elif accent_count >= 2:
        fr_hits += 1
    if fr_hits > en_hits:
        return "fr"
    return "en"


def extract_numeric_claims(text: str) -> list[str]:
    """Extract quantitative claims worth verifying against CV/JD evidence."""
    claims: list[str] = []
    seen: set[str] = set()
    for m in _NUMERIC_CLAIM_RE.finditer(text or ""):
        raw = m.group(0).strip()
        # Ignore standalone 4-digit calendar years
        if re.fullmatch(r"(?:19|20)\d{2}", raw):
            continue
        key = raw.lower()
        if key not in seen:
            seen.add(key)
            claims.append(raw)
    return claims


def _normalize_number_variants(token: str) -> set[str]:
    """Return canonical numeric strings handling EN/FR decimals and k/M/B/Md suffixes."""
    variants: set[str] = set()
    m = _PLAIN_NUMBER_WITH_SUFFIX_RE.search(token)
    if not m:
        return variants
    num_match = _DIGIT_NUM_RE.search(m.group(0))
    if not num_match:
        return variants
    raw_num = num_match.group(0).replace(",", ".")
    suffix = (m.group(1) or "").lower()
    try:
        val = float(raw_num)
    except ValueError:
        return variants

    def _fmt(v: float) -> str:
        if abs(v - round(v)) < 1e-6:
            return str(int(round(v)))
        return f"{v:.3f}".rstrip("0").rstrip(".")

    variants.add(_fmt(val))
    mult = 1.0
    if suffix == "k":
        mult = 1_000.0
    elif suffix == "m":
        mult = 1_000_000.0
    elif suffix in ("b", "md"):
        mult = 1_000_000_000.0
    if mult > 1.0:
        variants.add(_fmt(val * mult))
        variants.add(f"{_fmt(val)}x{int(mult)}")
    return variants


def _build_evidence_number_set(evidence_text: str) -> set[str]:
    nums: set[str] = set()
    # Direct digits (both comma & dot decimals normalized)
    for m in re.finditer(r"\d+(?:[.,]\d+)?\s*(?:[kKmMbB]|Md)?", evidence_text or "", flags=re.IGNORECASE):
        nums.update(_normalize_number_variants(m.group(0)))
    # Also support thousands-separated integers like "2 000" or "2,000"
    for m in re.finditer(r"\b\d{1,3}(?:[\s\u00a0,]\d{3})+\b", evidence_text or ""):
        compact = re.sub(r"[\s\u00a0,]", "", m.group(0))
        nums.add(compact)
    return nums


def _is_claim_grounded(claim: str, evidence_nums: set[str], evidence_text_norm: str) -> bool:
    claim_norm = re.sub(r"\s+", " ", claim.lower().replace(",", "."))
    if claim_norm in evidence_text_norm:
        return True
    variants = _normalize_number_variants(claim)
    if not variants:
        return True
    # Small generic numbers (1, 2, 3, 4, 5) are often structural phrasing ("2 teams", "3 priorities").
    for v in variants:
        if v in {"0", "1", "2", "3"}:
            return True
    if variants & evidence_nums:
        return True
    return False


def verify_letter_draft(
    draft: LetterDraft,
    ctx: AgentContext,
    cfg: MotivationLetterConfig,
    layout: LayoutMetrics,
) -> GroundingReport:
    """Verify structure, language, length, one-page fit, company mention, and numeric grounding."""
    report = GroundingReport()
    body_text = draft.body_text()
    full_text = draft.to_plain_text()

    # 1. Structural completeness
    if not draft.opening.strip():
        report.violations.append("Missing opening paragraph.")
    if not [p for p in draft.body_paragraphs if p.strip()]:
        report.violations.append("Missing body paragraphs.")
    if not draft.closing.strip():
        report.violations.append("Missing closing paragraph.")
    if len([p for p in draft.body_paragraphs if p.strip()]) > cfg.max_body_paragraphs + 1:
        report.violations.append(
            f"Too many body paragraphs ({len(draft.body_paragraphs)} > {cfg.max_body_paragraphs + 1})."
        )

    # 2. Placeholders / leaked thinking / markdown syntax
    for label, pat in _PLACEHOLDER_PATTERNS:
        m = pat.search(full_text)
        if m:
            report.violations.append(f"Forbidden {label} found: '{m.group(0)[:40]}'.")

    # 3. Language verification
    detected = detect_text_language(body_text)
    report.detected_language = detected
    target_lang = "fr" if (ctx.target_language or "").lower() == "fr" else "en"
    if body_text and detected != target_lang:
        report.violations.append(
            f"Wrong language detected: expected '{target_lang}' but draft reads as '{detected}'."
        )
    sal_sign_text = f"{draft.salutation}\n{draft.sign_off}"
    if target_lang == "en" and _FR_SALUTATION_MARKER_RE.search(sal_sign_text):
        report.violations.append(
            "Salutation or sign-off contains French phrasing on an English letter "
            "(use 'Dear Hiring Team,' and 'Best regards,')."
        )
    elif target_lang == "fr" and _EN_SALUTATION_MARKER_RE.search(sal_sign_text):
        report.violations.append(
            "Salutation or sign-off contains English phrasing on a French letter "
            "(use 'Madame, Monsieur,' and 'Cordialement,')."
        )

    # 4. Word count & one-page fit
    wc = draft.word_count()
    min_floor = max(80, cfg.target_min_words - 25)
    if wc < min_floor:
        report.violations.append(
            f"Draft is too short ({wc} words; target {cfg.target_min_words}-{cfg.target_max_words})."
        )
    elif wc > cfg.hard_max_words:
        report.violations.append(
            f"Draft is too long ({wc} words; hard max {cfg.hard_max_words} for 1 A4 page)."
        )
    elif wc < cfg.target_min_words or wc > cfg.target_max_words:
        report.warnings.append(
            f"Word count {wc} is slightly outside target {cfg.target_min_words}-{cfg.target_max_words}."
        )

    if not layout.fits_one_page:
        report.violations.append(
            f"Estimated layout exceeds 1 A4 page ({layout.estimated_pages} pages, "
            f"height_ratio={layout.height_ratio:.2f}). Condense text."
        )

    # 5. Company name mention
    company = (ctx.job.company or "").strip()
    if len(company) >= 2 and company.lower() not in {"unknown", "n/a", "confidential", "entreprise"}:
        folded_text = fold_accents(full_text).lower()
        folded_company = fold_accents(company).lower()
        company_tokens = [t for t in re.split(r"[\s\-/,()]+", folded_company) if len(t) >= 3]
        if folded_company not in folded_text and not any(tok in folded_text for tok in company_tokens):
            report.violations.append(f"Company name '{company}' is not mentioned in the letter.")

    # 6. Numeric grounding check against CV + profile + JD (+ outreach company context)
    combined_evidence = "\n\n".join(
        part
        for part in (
            ctx.evidence_text,
            ctx.job.description or "",
            ctx.company_overview or "",
            ctx.alignment_rationale or "",
            ctx.outreach_hook or "",
        )
        if part
    )
    evidence_nums = _build_evidence_number_set(combined_evidence)
    evidence_norm = re.sub(r"\s+", " ", combined_evidence.lower().replace(",", "."))
    for claim in extract_numeric_claims(body_text):
        if not _is_claim_grounded(claim, evidence_nums, evidence_norm):
            report.ungrounded_numbers.append(claim)
            report.violations.append(
                f"Potentially ungrounded numeric claim '{claim}' not found in CV or job description."
            )

    # 7. Soft cliché warnings
    for pat in _CLICHE_PATTERNS:
        m = pat.search(body_text)
        if m:
            report.warnings.append(f"Generic cliché phrase detected: '{m.group(0)}'.")

    return report
