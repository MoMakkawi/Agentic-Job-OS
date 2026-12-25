"""Orange direct career-site scraper (https://orange.jobs/fr/fr, Phenom People)."""

from __future__ import annotations

import re
from typing import ClassVar

from layers.scraping.utils.geo import fold_accents
from layers.scraping.companies.adapters.phenom import PhenomCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_DEPT_PARENS_RE = re.compile(r"\s*\(\s*(?:0[1-9]|[1-8]\d|9[0-5]|2[AB]|97[1-6])\s*\)\s*$", re.IGNORECASE)
_FRENCH_ORDINAL_RE = re.compile(r"^(\d+)(ER|E|ERE|EME)$", re.IGNORECASE)
_FRENCH_CONNECTORS = {"de", "du", "des", "la", "le", "les", "en", "et", "sur", "sous", "aux", "au"}
_UNSPECIFIED_PARTS = {"non specifie", "not specified", "unspecified"}


def _title_case_segment(segment: str, *, is_first: bool) -> str:
    low = segment.lower()
    m_ord = _FRENCH_ORDINAL_RE.match(segment)
    if m_ord:
        return f"{m_ord.group(1)}{m_ord.group(2).lower()}"
    if not is_first and low in _FRENCH_CONNECTORS:
        return low
    for prefix in ("d'", "l'"):
        if low.startswith(prefix) and len(segment) > 2:
            rest = segment[2:]
            return f"{prefix}{rest[:1].upper()}{rest[1:].lower()}"
    return f"{segment[:1].upper()}{segment[1:].lower()}" if segment else ""


def _title_case_french_city(raw: str) -> str:
    words = raw.strip().split()
    out_words: list[str] = []
    for wi, word in enumerate(words):
        hy_parts = word.split("-")
        formatted_parts = [
            _title_case_segment(part, is_first=(wi == 0 and hi == 0))
            for hi, part in enumerate(hy_parts)
        ]
        out_words.append("-".join(formatted_parts))
    return " ".join(out_words)


def clean_orange_location(raw_location: str) -> str:
    """Clean Orange Phenom location strings.

    Examples:
        'PARIS 13E ARRONDISSEMENT,FRANCE' -> 'Paris 13e Arrondissement, France'
        'DRAGUIGNAN (83), PROVENCE-COTE D'AZUR, FRANCE' -> 'Draguignan, France'
        'NON SPÉCIFIÉ,FRANCE' -> 'France'
        'COPENHAGEN,DENMARK' -> 'Copenhagen, Denmark'
    """
    raw = (raw_location or "").strip()
    if not raw:
        return ""

    parts: list[str] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if not cleaned:
            continue
        norm = " ".join(fold_accents(cleaned.lower()).split())
        if norm in _UNSPECIFIED_PARTS:
            continue
        parts.append(cleaned)

    if not parts:
        return ""

    city_raw = _DEPT_PARENS_RE.sub("", parts[0]).strip(" -")
    city = _title_case_french_city(city_raw) if city_raw else _title_case_french_city(parts[0])

    if len(parts) == 1:
        return "France" if city.lower() == "france" else city

    country_raw = parts[-1].strip()
    if country_raw.lower() == "france":
        return "France" if city.lower() == "france" else f"{city}, France"
    country = country_raw.title() if country_raw.isupper() else country_raw
    return f"{city}, {country}"


class OrangeScraper(PhenomCompanyScraper):
    """Orange careers scraper inheriting the reusable Phenom People adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="orange",
        name="Orange",
        careers_url="https://orange.jobs/fr/fr",
        adapter="phenom",
        base_url="https://orange.jobs",
        domain="orange.jobs",
        default_location="FRANCE",
        detail_profile="single_host_api",
        request_headers="json",
    )

    locale: str = "fr_fr"
    country_code: str = "fr"
    site_type: str = "external"
    page_size: int = 100
    country_facet_uppercase: bool = True

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_orange_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_orange_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        req_id = str(listing.extra.get("req_id") or "").strip()
        suffix = req_id or listing.external_id
        return f"orange-{suffix}" if suffix else ""
