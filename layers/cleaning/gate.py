"""Layer 2a hard-filter gate: source-aware geo, experience policy, work mode, languages, versioning."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

from layers.cleaning.filters import JobFilters, filter_detailed_offer
from layers.scraping.utils.extractor import _is_non_experience_years_match
from layers.scraping.utils.geo import has_foreign_marker, is_in_france
from layers.scoring.config import GateConfig
from layers.cleaning.languages import assess_languages, detect_language_requirements
from layers.scoring.profile import CandidateProfile
from shared.text import norm, sha1_of
from layers.cleaning.workmode import detect_work_mode
from shared.models import JobOffer, JobStatus

_RANGE_RE = re.compile(
    r"\b(\d{1,2})\s*(?:-|–|—|\ba\b|\bto\b|\bet\b)\s*(\d{1,2})\s*\+?\s*(?:ans?|years?|yrs?)\b",
    re.IGNORECASE,
)
_PLUS_OR_MIN_RE = re.compile(
    r"\b(?:minimum|min\.?|au\s+moins|at\s+least|plus\s+de|more\s+than)\s*(\d{1,2})\s*\+?\s*(?:ans?|years?|yrs?)\b"
    r"|\b(\d{1,2})\s*\+\s*(?:ans?|years?|yrs?)\b"
    r"|\b(\d{1,2})\s*(?:ans?|years?|yrs?)\s*(?:et\s+plus|minimum|min\.?)\b",
    re.IGNORECASE,
)
_SINGLE_YEARS_RE = re.compile(
    r"\b(\d{1,2})\s*(?:ans?|years?|yrs?)(?:\s*(?:d['’ ]?\s*experience|of\s+(?:relevant\s+)?experience))?\b",
    re.IGNORECASE,
)
_ENTRY_RE = re.compile(
    r"\b(?:debutant|sans\s+experience|moins\s+d['’ ]?1\s*an|entry[- ]level|no\s+experience|fresh\s+graduate|0\s+experience)\b"
)


@dataclass
class GateDecision:
    keep: bool
    status: str  # CLEANED | FILTERED_OUT
    reason: str = ""
    category: str = ""
    normalized_location: str = ""
    work_mode: str = "unspecified"
    language_summary: str = ""
    min_years: Optional[int] = None
    max_years: Optional[int] = None


def extract_years_bounds(years_required: str, description: str = "") -> tuple[Optional[int], Optional[int]]:
    """Extract (min_years, max_years) from structured years_required or fallback description text.

    Examples:
        "3-5 years"             -> (3, 5)
        "1-7 years"             -> (1, 7)
        "3 à 5 ans d'expérience"-> (3, 5)
        "5+ years"              -> (5, None)
        "0-1 year (Entry-level)"-> (0, 1)
        "2 years"               -> (2, 2)
    """
    candidates = [years_required or ""]
    if not (years_required or "").strip() or (years_required or "").strip().lower() == "not specified":
        if description:
            candidates.append(description[:2500])

    for idx, raw in enumerate(candidates):
        is_desc_fallback = idx > 0
        txt = norm(raw)
        if not txt or txt.strip() == "not specified":
            continue
        for m in _RANGE_RE.finditer(txt):
            lo, hi = int(m.group(1)), int(m.group(2))
            if 0 <= lo <= hi <= 25 and (
                not is_desc_fallback
                or not _is_non_experience_years_match(txt, m.start(), m.end(), m.group(0), lo)
            ):
                return lo, hi
        for m in _PLUS_OR_MIN_RE.finditer(txt):
            n = int(m.group(1) or m.group(2) or m.group(3))
            if 0 <= n <= 25 and (
                not is_desc_fallback
                or not _is_non_experience_years_match(txt, m.start(), m.end(), m.group(0), n)
            ):
                return n, None
        if _ENTRY_RE.search(txt):
            return 0, 1
        for m in _SINGLE_YEARS_RE.finditer(txt):
            n = int(m.group(1))
            if 0 <= n <= 25 and (
                not is_desc_fallback
                or not _is_non_experience_years_match(txt, m.start(), m.end(), m.group(0), n)
            ):
                return n, n
    return None, None


def experience_exceeds_policy(
    min_years: Optional[int],
    max_years: Optional[int],
    max_allowed: Optional[int],
    policy: str = "min",
) -> bool:
    """Compare extracted (min_years, max_years) against max_allowed using policy (min|mid|max)."""
    if max_allowed is None or min_years is None:
        return False
    pol = (policy or "min").strip().lower()
    if pol == "max":
        effective = float(max_years if max_years is not None else min_years)
    elif pol == "mid":
        effective = (float(min_years) + float(max_years)) / 2.0 if max_years is not None else float(min_years)
    else:
        effective = float(min_years)
    return effective > float(max_allowed)


def is_france_only_source(source: str, gate_cfg: GateConfig) -> bool:
    src = (source or "").strip().lower()
    if src.startswith("company:"):
        return True
    return src in {s.lower() for s in gate_cfg.france_only_sources}


def compute_gate_version(
    filters_path: str | Path,
    scoring_path: str | Path,
    profile: CandidateProfile,
    gate_cfg: GateConfig,
) -> str:
    """Stable hash of every input that can change a gate decision."""
    fp = Path(filters_path) if filters_path else None
    f_bytes = fp.read_bytes() if fp and fp.exists() else b""
    sp = Path(scoring_path) if scoring_path else None
    s_bytes = sp.read_bytes() if sp and sp.exists() else b""
    lang_str = ",".join(f"{k}:{v}" for k, v in sorted(profile.languages.items()))
    modes_str = ",".join(sorted(m.lower() for m in profile.work_modes_accepted))
    cfg_str = (
        f"{gate_cfg.min_description_chars}|{gate_cfg.normalized_policy()}|"
        f"{gate_cfg.normalized_lang_policy()}|{gate_cfg.known_language_hard_reject_gap}|"
        f"{gate_cfg.reject_full_remote}|{','.join(sorted(gate_cfg.france_only_sources))}"
    )
    return sha1_of(f_bytes, s_bytes, lang_str, modes_str, cfg_str)


def _categorize_filter_reason(reason: str) -> str:
    low = (reason or "").lower()
    if "keyword" in low:
        return "keyword_mismatch"
    if "contract" in low:
        return "contract_type"
    if "country" in low or "outside france" in low or "required_locations" in low:
        return "location"
    if "senior" in low or "excluded title" in low:
        return "senior_title"
    if "experience" in low:
        return "experience"
    if "company" in low:
        return "company"
    if "excluded description" in low:
        return "excluded_description_term"
    if "language" in low:
        return "language_requirement"
    if "max_age_days" in low:
        return "stale_age"
    if "easy_apply" in low:
        return "easy_apply"
    return "filter_rule"


def evaluate_offer_gate(
    job: JobOffer,
    filters: JobFilters,
    profile: CandidateProfile,
    gate_cfg: GateConfig,
    now: Optional[datetime] = None,
) -> GateDecision:
    """Run all deterministic Layer 2a hard-filter checks on a stored JobOffer."""
    title = (job.title or "").strip()
    company = (job.company or "").strip()
    desc = (job.description or "").strip()
    loc = (job.location or "").strip()

    min_yrs, max_yrs = extract_years_bounds(job.years_required or "", desc)
    wm = detect_work_mode(title=title, location=loc, description=desc)
    lang_reqs = detect_language_requirements(desc, job.language or "")
    lang_assessment = assess_languages(
        lang_reqs,
        profile,
        hard_reject_gap=gate_cfg.known_language_hard_reject_gap,
        unknown_required_policy=gate_cfg.normalized_lang_policy(),
    )
    lang_summary = lang_assessment.summary()

    def _reject(category: str, reason: str, norm_loc: str = "") -> GateDecision:
        return GateDecision(
            keep=False,
            status=JobStatus.FILTERED_OUT.value,
            reason=reason,
            category=category,
            normalized_location=norm_loc or loc,
            work_mode=wm.mode,
            language_summary=lang_summary,
            min_years=min_yrs,
            max_years=max_yrs,
        )

    # 1. Quality / completeness checks
    if not title or not company:
        missing = "title" if not title else "company"
        return _reject("missing_metadata", f"missing {missing}")

    if len(desc) < gate_cfg.min_description_chars:
        return _reject(
            "short_description",
            f"description too short ({len(desc)} < {gate_cfg.min_description_chars} chars)",
        )

    # 2. Source-aware geography check
    norm_loc = loc
    if filters.france_only:
        if is_france_only_source(job.source, gate_cfg):
            # Trust French source unless location explicitly names a foreign country/city.
            if loc and has_foreign_marker(loc, strict_short_codes=True):
                return _reject("location", f"outside France ({loc})")
        else:
            in_fr, fr_loc = is_in_france(loc)
            if not in_fr:
                return _reject("location", f"outside France ({loc})")
            if fr_loc:
                norm_loc = fr_loc

    # 3. Shared filters.yaml rules (location already checked source-aware; experience handled with policy below)
    det = filter_detailed_offer(
        title=title,
        location=norm_loc,
        contract_type=job.contract_type or "",
        company=company,
        posted_date=job.posted_date or "",
        description=desc,
        language=job.language or "",
        easy_apply=job.easy_apply or "",
        years_required="",  # checked via policy right after
        filters=filters,
        check_keywords=True,
        check_location=False,
        now=now,
    )
    if not det.keep:
        return _reject(_categorize_filter_reason(det.reason), det.reason, norm_loc)

    # Enforce required_locations explicitly when configured.
    if filters.required_locations:
        loc_det = filter_detailed_offer(
            title=title,
            location=norm_loc,
            filters=JobFilters(
                keywords=filters.keywords,
                contract_types=[],
                france_only=False,
                required_locations=filters.required_locations,
                entry_level_only=False,
                max_years_required=None,
                exclude_title_terms=[],
                exclude_description_terms=[],
                include_companies=[],
                exclude_companies=[],
                languages_accepted=[],
            ),
            check_keywords=False,
            check_location=True,
            now=now,
        )
        if not loc_det.keep:
            return _reject("location", loc_det.reason, norm_loc)

    # 4. Experience range check using configurable policy (min | mid | max)
    if experience_exceeds_policy(
        min_yrs, max_yrs, filters.max_years_required, policy=gate_cfg.normalized_policy()
    ):
        span = f"{min_yrs}-{max_yrs} years" if max_yrs is not None and max_yrs != min_yrs else (
            f"{min_yrs}+ years" if max_yrs is None else f"{min_yrs} years"
        )
        return _reject(
            "experience",
            f"experience exceeds max_years_required={filters.max_years_required} "
            f"({span}, policy={gate_cfg.normalized_policy()})",
            norm_loc,
        )

    # 5. Work-mode check (reject 100% remote if candidate accepts only hybrid/onsite)
    if gate_cfg.reject_full_remote and profile.rejects_full_remote and wm.mode == "full_remote":
        ev = f" [{wm.evidence}]" if wm.evidence else ""
        return _reject("full_remote", f"100% remote role (not accepted){ev}", norm_loc)

    # 6. Language requirement check against candidate profile
    if lang_assessment.blocked:
        return _reject("language_requirement", "; ".join(lang_assessment.blockers), norm_loc)

    return GateDecision(
        keep=True,
        status=JobStatus.CLEANED.value,
        reason="",
        category="",
        normalized_location=norm_loc,
        work_mode=wm.mode,
        language_summary=lang_summary,
        min_years=min_yrs,
        max_years=max_yrs,
    )
