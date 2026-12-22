"""Single shared filter engine used across all scrapers and maintenance CLI commands."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional

import yaml

from core.geo import (
    DEFAULT_SENIOR_EXCLUDE_TERMS,
    fold_and_slugify,
    infer_contract_from_text,
    is_entry_level_title,
    is_in_france,
    keyword_matches_text,
)

if TYPE_CHECKING:
    from core.models import JobOffer, SearchConfig

_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_MIN_YEARS_RE = re.compile(
    r"(?:^|\b)(?:exp\.?\s*)?(\d{1,2})(?:\.\d+)?\s*(?:\+|-|–|—|\s+to\s+|\s+a\s+|\s+à\s+|\s*(?:ans?|years?|yrs?)\b)",
    re.IGNORECASE,
)
_REMOTE_SYNONYMS = {"remote", "teletravail", "full-remote", "distanciel"}

FILTER_FIELD_NAMES: tuple[str, ...] = (
    "keywords",
    "contract_types",
    "france_only",
    "locations",
    "required_locations",
    "entry_level_only",
    "max_years_required",
    "experience_levels",
    "exclude_title_terms",
    "exclude_description_terms",
    "include_companies",
    "exclude_companies",
    "languages_accepted",
    "max_age_days",
    "easy_apply_only",
)


@dataclass
class JobFilters:
    """Normalized filter rules shared by every scraper and maintenance command."""

    keywords: list[str] = field(
        default_factory=lambda: [
            "Product Manager",
            "Chef de produit",
            "Product Owner",
            "Digital Transformation",
            "Transformation digitale",
            "Transformation numérique",
            "AI Transformation",
            "Transformation IA",
            "Operations",
            "Opérations",
            "Project Manager",
            "Chef de projet",
            "Chargé de projet",
            "PMO",
        ]
    )
    contract_types: list[str] = field(default_factory=lambda: ["CDI", "CDD"])
    france_only: bool = True
    locations: list[str] = field(
        default_factory=lambda: ["France", "Remote", "Paris", "Lyon"]
    )
    required_locations: list[str] = field(default_factory=list)
    entry_level_only: bool = True
    max_years_required: Optional[int] = 4
    experience_levels: list[str] = field(
        default_factory=lambda: ["Entry-level", "Junior", "Graduate", "Non-senior"]
    )
    exclude_title_terms: list[str] = field(
        default_factory=lambda: list(DEFAULT_SENIOR_EXCLUDE_TERMS)
    )
    exclude_description_terms: list[str] = field(default_factory=list)
    include_companies: list[str] = field(default_factory=list)
    exclude_companies: list[str] = field(default_factory=list)
    languages_accepted: list[str] = field(default_factory=lambda: ["en", "fr"])
    max_age_days: Optional[int] = None
    easy_apply_only: bool = False


@dataclass
class FilterDecision:
    """Result of evaluating a candidate or stored offer against JobFilters."""

    keep: bool
    location: str = ""
    reason: str = ""


def _parse_str_list(raw: Any, *, lowercase: bool = False) -> list[str]:
    if not raw:
        return []
    items = [raw] if isinstance(raw, str) else list(raw)
    out: list[str] = []
    for item in items:
        s = str(item or "").strip()
        if not s:
            continue
        out.append(s.lower() if lowercase else s)
    return out


def _parse_optional_int(raw: Any) -> Optional[int]:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return None
    val = int(raw)
    return val if val >= 0 else None


def parse_filters_dict(raw: dict[str, Any], base: Optional[JobFilters] = None) -> JobFilters:
    """Build a JobFilters object from a raw YAML dict, preserving `base` for omitted keys."""
    ref = base or JobFilters()

    exclude_raw = raw.get("exclude_title_terms")
    exclude_terms = (
        list(ref.exclude_title_terms)
        if exclude_raw is None
        else _parse_str_list(exclude_raw)
    )

    max_years = (
        _parse_optional_int(raw["max_years_required"])
        if "max_years_required" in raw
        else ref.max_years_required
    )
    max_age = (
        _parse_optional_int(raw["max_age_days"])
        if "max_age_days" in raw
        else ref.max_age_days
    )

    return JobFilters(
        keywords=_parse_str_list(raw["keywords"]) if "keywords" in raw else list(ref.keywords),
        contract_types=(
            _parse_str_list(raw["contract_types"])
            if "contract_types" in raw
            else list(ref.contract_types)
        ),
        france_only=bool(raw["france_only"]) if "france_only" in raw else ref.france_only,
        locations=_parse_str_list(raw["locations"]) if "locations" in raw else list(ref.locations),
        required_locations=(
            _parse_str_list(raw["required_locations"])
            if "required_locations" in raw
            else list(ref.required_locations)
        ),
        entry_level_only=(
            bool(raw["entry_level_only"]) if "entry_level_only" in raw else ref.entry_level_only
        ),
        max_years_required=max_years,
        experience_levels=(
            _parse_str_list(raw["experience_levels"])
            if "experience_levels" in raw
            else list(ref.experience_levels)
        ),
        exclude_title_terms=exclude_terms,
        exclude_description_terms=(
            _parse_str_list(raw["exclude_description_terms"])
            if "exclude_description_terms" in raw
            else list(ref.exclude_description_terms)
        ),
        include_companies=(
            _parse_str_list(raw["include_companies"])
            if "include_companies" in raw
            else list(ref.include_companies)
        ),
        exclude_companies=(
            _parse_str_list(raw["exclude_companies"])
            if "exclude_companies" in raw
            else list(ref.exclude_companies)
        ),
        languages_accepted=(
            _parse_str_list(raw["languages_accepted"], lowercase=True)
            if "languages_accepted" in raw
            else list(ref.languages_accepted)
        ),
        max_age_days=max_age,
        easy_apply_only=(
            bool(raw["easy_apply_only"]) if "easy_apply_only" in raw else ref.easy_apply_only
        ),
    )


def load_filters(path: str | Path = "filters.yaml") -> JobFilters:
    """Load shared JobFilters from a YAML file."""
    f_path = Path(path)
    if not f_path.exists():
        raise FileNotFoundError(f"Filters file not found: {f_path}")
    with f_path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Filters file must contain a YAML mapping: {f_path}")
    return parse_filters_dict(raw)


def filters_from_config(config: SearchConfig) -> JobFilters:
    """Construct JobFilters from a SearchConfig instance."""
    return JobFilters(
        keywords=list(config.keywords or []),
        contract_types=list(config.contract_types or []),
        france_only=bool(config.france_only),
        locations=list(config.locations or []),
        required_locations=list(config.required_locations or []),
        entry_level_only=bool(config.entry_level_only),
        max_years_required=config.max_years_required,
        experience_levels=list(config.experience_levels or []),
        exclude_title_terms=list(config.exclude_title_terms),
        exclude_description_terms=list(config.exclude_description_terms or []),
        include_companies=list(config.include_companies or []),
        exclude_companies=list(config.exclude_companies or []),
        languages_accepted=[str(l).strip().lower() for l in (config.languages_accepted or []) if str(l).strip()],
        max_age_days=config.max_age_days,
        easy_apply_only=bool(config.easy_apply_only),
    )


def is_france_country(country: str) -> bool:
    """Return True for ISO/full-name representations of France."""
    return (country or "").strip().upper() in {"FR", "FRA", "FRANCE"}


def extract_min_years(text: str) -> Optional[int]:
    """Extract the stated minimum years of experience from a hint or years_required string."""
    raw = (text or "").strip()
    if not raw or raw.lower() == "not specified":
        return None
    norm = fold_and_slugify(raw).replace("-", " ")
    if not norm:
        return None
    if any(
        phrase in norm
        for phrase in ("debutant", "sans experience", "moins d 1 an", "no experience", "entry level")
    ):
        return 0
    m = _MIN_YEARS_RE.search(raw)
    if not m:
        return None
    val = int(m.group(1))
    return val if 0 <= val <= 30 else None


def exceeds_max_years(
    years_required: str,
    max_years: Optional[int],
    experience_hint: str = "",
) -> bool:
    """Return True when the stated minimum experience requirement exceeds `max_years`."""
    if max_years is None:
        return False
    for text in (experience_hint or "", years_required or ""):
        min_yrs = extract_min_years(text)
        if min_yrs is not None:
            return min_yrs > max_years
    return False


def _matches_company(company: str, filters: JobFilters) -> tuple[bool, str]:
    raw_company = (company or "").strip()
    if not raw_company:
        return True, ""
    comp_norm = fold_and_slugify(raw_company).replace("-", " ")
    if not comp_norm:
        return True, ""

    for blocked in filters.exclude_companies:
        b_norm = fold_and_slugify(blocked).replace("-", " ")
        if b_norm and b_norm in comp_norm:
            return False, f"excluded company ({blocked})"

    if filters.include_companies:
        for allowed in filters.include_companies:
            a_norm = fold_and_slugify(allowed).replace("-", " ")
            if a_norm and a_norm in comp_norm:
                return True, ""
        return False, f"company not in include_companies ({raw_company})"

    return True, ""


def _matches_required_locations(
    location: str,
    extra_text: str,
    filters: JobFilters,
) -> bool:
    if not filters.required_locations:
        return True
    haystack_slugs = [
        slug
        for slug in (fold_and_slugify(location), fold_and_slugify(extra_text))
        if slug
    ]
    if not haystack_slugs:
        return False
    haystack_tokens: set[str] = set()
    for slug in haystack_slugs:
        haystack_tokens.update(slug.split("-"))

    for req in filters.required_locations:
        req_slug = fold_and_slugify(req)
        if not req_slug:
            continue
        if req_slug in _REMOTE_SYNONYMS:
            if haystack_tokens.intersection(_REMOTE_SYNONYMS):
                return True
            continue
        for slug in haystack_slugs:
            if f"-{req_slug}-" in f"-{slug}-":
                return True
    return False


def _matches_posted_date(
    posted_date: str,
    max_age_days: Optional[int],
    now: Optional[datetime] = None,
) -> bool:
    if max_age_days is None:
        return True
    raw = (posted_date or "").strip()
    if not raw:
        return True
    m = _DATE_PREFIX_RE.match(raw)
    if not m:
        return True
    try:
        posted_dt = datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    ref = now or datetime.now(timezone.utc)
    age_days = (ref.date() - posted_dt.date()).days
    return age_days <= max_age_days


def _matches_description(description: str, filters: JobFilters) -> tuple[bool, str]:
    if not filters.exclude_description_terms or not (description or "").strip():
        return True, ""
    desc_norm = fold_and_slugify(description).replace("-", " ")
    for term in filters.exclude_description_terms:
        t_norm = fold_and_slugify(term).replace("-", " ")
        if t_norm and t_norm in desc_norm:
            return False, f"excluded description term ({term})"
    return True, ""


def filter_listing_candidate(
    *,
    title: str,
    location: str = "",
    contract_type: str = "",
    company: str = "",
    posted_date: str = "",
    language: str = "",
    keyword_text: str = "",
    extra_location_text: str = "",
    filters: JobFilters,
    keyword_override: Optional[str] = None,
    now: Optional[datetime] = None,
) -> FilterDecision:
    """Evaluate a listing card / sitemap entry / ATS summary against shared JobFilters."""
    accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or []) if l.strip()}
    if language and accepted_langs and language.strip().lower() not in accepted_langs:
        return FilterDecision(keep=False, reason=f"language not accepted ({language})")

    active_keywords = (
        [keyword_override]
        if keyword_override is not None and keyword_override.strip()
        else [k for k in (filters.keywords or []) if k.strip()]
    )
    kw_target = keyword_text or title
    if active_keywords and not any(keyword_matches_text(kw, kw_target) for kw in active_keywords):
        return FilterDecision(keep=False, reason="keyword mismatch")

    accepted_contracts = {c.strip().upper() for c in (filters.contract_types or []) if c.strip()}
    ct = (contract_type or infer_contract_from_text(kw_target or title)).upper()
    if accepted_contracts and ct and ct not in accepted_contracts:
        return FilterDecision(keep=False, reason=f"contract not accepted ({ct})")

    if filters.entry_level_only and not is_entry_level_title(title, filters.exclude_title_terms):
        return FilterDecision(keep=False, reason="senior/excluded title term")

    comp_ok, comp_reason = _matches_company(company, filters)
    if not comp_ok:
        return FilterDecision(keep=False, reason=comp_reason)

    if not _matches_posted_date(posted_date, filters.max_age_days, now=now):
        return FilterDecision(keep=False, reason=f"older than max_age_days ({posted_date})")

    final_loc = (location or "").strip()
    if filters.france_only:
        in_fr, fr_loc = is_in_france(final_loc, extra_text=extra_location_text)
        if not in_fr:
            return FilterDecision(keep=False, reason=f"outside France ({final_loc})")
        final_loc = fr_loc or final_loc

    if not _matches_required_locations(final_loc, extra_location_text, filters):
        return FilterDecision(keep=False, reason=f"location not in required_locations ({final_loc})")

    return FilterDecision(keep=True, location=final_loc)


def filter_detailed_offer(
    *,
    title: str,
    location: str = "",
    address_country: str = "",
    contract_type: str = "",
    company: str = "",
    posted_date: str = "",
    description: str = "",
    language: str = "",
    easy_apply: str = "",
    years_required: str = "",
    experience_hint: str = "",
    filters: JobFilters,
    check_keywords: bool = False,
    keyword_override: Optional[str] = None,
    check_location: bool = True,
    now: Optional[datetime] = None,
) -> FilterDecision:
    """Evaluate a fully parsed job offer against all shared JobFilters."""
    if check_keywords:
        active_keywords = (
            [keyword_override]
            if keyword_override is not None and keyword_override.strip()
            else [k for k in (filters.keywords or []) if k.strip()]
        )
        if active_keywords and not any(keyword_matches_text(kw, title) for kw in active_keywords):
            return FilterDecision(keep=False, reason="keyword mismatch")

    accepted_contracts = {c.strip().upper() for c in (filters.contract_types or []) if c.strip()}
    ct = (contract_type or infer_contract_from_text(title)).upper()
    if accepted_contracts and ct and ct not in accepted_contracts:
        return FilterDecision(keep=False, reason=f"contract not accepted ({ct})")

    final_loc = (location or "").strip()
    if check_location:
        if filters.france_only:
            country = (address_country or "").strip().upper()
            if country and not is_france_country(country):
                return FilterDecision(keep=False, reason=f"country not France ({country})")
            in_fr, fr_loc = is_in_france(final_loc)
            if not in_fr and not is_france_country(country):
                return FilterDecision(keep=False, reason=f"outside France ({final_loc})")
            if fr_loc:
                final_loc = fr_loc
        if not _matches_required_locations(final_loc, "", filters):
            return FilterDecision(keep=False, reason=f"location not in required_locations ({final_loc})")

    if filters.entry_level_only and not is_entry_level_title(title, filters.exclude_title_terms):
        return FilterDecision(keep=False, reason="senior/excluded title term")

    if exceeds_max_years(years_required, filters.max_years_required, experience_hint=experience_hint):
        detail = experience_hint or years_required
        return FilterDecision(keep=False, reason=f"experience exceeds max_years_required ({detail})")

    comp_ok, comp_reason = _matches_company(company, filters)
    if not comp_ok:
        return FilterDecision(keep=False, reason=comp_reason)

    desc_ok, desc_reason = _matches_description(description, filters)
    if not desc_ok:
        return FilterDecision(keep=False, reason=desc_reason)

    accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or []) if l.strip()}
    if language and accepted_langs and language.strip().lower() not in accepted_langs:
        return FilterDecision(keep=False, reason=f"language not accepted ({language})")

    if not _matches_posted_date(posted_date, filters.max_age_days, now=now):
        return FilterDecision(keep=False, reason=f"older than max_age_days ({posted_date})")

    if filters.easy_apply_only and (easy_apply or "").strip().lower() != "yes":
        return FilterDecision(keep=False, reason="easy_apply_only is enabled")

    return FilterDecision(keep=True, location=final_loc)


def matches_stored_job(
    job: JobOffer,
    filters: JobFilters,
    *,
    now: Optional[datetime] = None,
) -> FilterDecision:
    """Evaluate a stored DB JobOffer for `--prune-non-matching`."""
    if filters.entry_level_only and not is_entry_level_title(job.title, filters.exclude_title_terms):
        return FilterDecision(keep=False, reason="senior/excluded title term")

    if exceeds_max_years(job.years_required, filters.max_years_required):
        return FilterDecision(
            keep=False,
            reason=f"experience exceeds max_years_required ({job.years_required})",
        )

    accepted_contracts = {c.strip().upper() for c in (filters.contract_types or []) if c.strip()}
    ct = (job.contract_type or infer_contract_from_text(job.title)).upper()
    if accepted_contracts and ct and ct not in accepted_contracts:
        return FilterDecision(keep=False, reason=f"contract not accepted ({ct})")

    final_loc = (job.location or "").strip()
    if filters.france_only:
        in_fr, fr_loc = is_in_france(final_loc, extra_text=job.url)
        if not in_fr:
            return FilterDecision(keep=False, reason=f"outside France ({final_loc})")
        final_loc = fr_loc or final_loc

    if not _matches_required_locations(final_loc, job.url, filters):
        return FilterDecision(keep=False, reason=f"location not in required_locations ({final_loc})")

    comp_ok, comp_reason = _matches_company(job.company, filters)
    if not comp_ok:
        return FilterDecision(keep=False, reason=comp_reason)

    desc_ok, desc_reason = _matches_description(job.description, filters)
    if not desc_ok:
        return FilterDecision(keep=False, reason=desc_reason)

    accepted_langs = {l.strip().lower() for l in (filters.languages_accepted or []) if l.strip()}
    if job.language and accepted_langs and job.language.strip().lower() not in accepted_langs:
        return FilterDecision(keep=False, reason=f"language not accepted ({job.language})")

    if not _matches_posted_date(job.posted_date, filters.max_age_days, now=now):
        return FilterDecision(keep=False, reason=f"older than max_age_days ({job.posted_date})")

    if filters.easy_apply_only and (job.easy_apply or "").strip().lower() != "yes":
        return FilterDecision(keep=False, reason="easy_apply_only is enabled")

    return FilterDecision(keep=True, location=final_loc)
