"""Aptiv direct career-site scraper (https://www.aptiv.com/en/jobs, Workday CXS)."""

from __future__ import annotations

import re
from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing

_FRA_PREFIX_RE = re.compile(r"^FRA\s+", re.IGNORECASE)
_FACILITY_SUFFIX_RE = re.compile(
    r"\s*-\s*(?:WR|MFG|HQ|R&D|ENG|TECH)\s*$",
    re.IGNORECASE,
)


def clean_aptiv_location(raw_location: str) -> str:
    """Clean Aptiv Workday location strings.

    Examples:
        'Epernon, France' -> 'Epernon, France'
        'FRA France Home Office - WR' -> 'France (Home Office)'
        'FRA Epernon - MFG' -> 'Epernon, France'
        'Bangalore, India' -> 'Bangalore, India'
    """
    raw = (raw_location or "").strip()
    if not raw:
        return ""

    had_fra_prefix = bool(_FRA_PREFIX_RE.match(raw))
    cleaned = _FRA_PREFIX_RE.sub("", raw) if had_fra_prefix else raw
    cleaned = _FACILITY_SUFFIX_RE.sub("", cleaned).strip(" -,")
    if not cleaned:
        return "France" if had_fra_prefix else raw

    if had_fra_prefix:
        if cleaned.lower() == "france home office":
            return "France (Home Office)"
        if "france" not in cleaned.lower():
            return f"{cleaned}, France"
    return cleaned


class AptivScraper(WorkdayCompanyScraper):
    """Aptiv careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="aptiv",
        name="Aptiv",
        careers_url="https://www.aptiv.com/en/jobs",
        adapter="workday",
        base_url="https://aptiv.wd5.myworkdayjobs.com",
        domain="aptiv.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "aptiv"
    site: str = "APTIV_CAREERS"
    page_size: int = 20

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        cleaned = clean_aptiv_location(raw_location)
        if cleaned:
            return cleaned
        for alt in all_locations:
            alt_clean = clean_aptiv_location(alt)
            if alt_clean:
                return alt_clean
        return ""

    def build_job_id(self, listing: RawListing) -> str:
        return f"aptiv-{listing.external_id}" if listing.external_id else ""
