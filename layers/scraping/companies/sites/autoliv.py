"""Autoliv France direct career-site scraper (https://careerfrance.autoliv.com/jobs, Teamtailor)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.utils.geo import has_foreign_marker
from layers.scraping.companies.adapters.teamtailor import TeamtailorCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class AutolivScraper(TeamtailorCompanyScraper):
    """Autoliv France careers scraper inheriting the reusable Teamtailor adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="autoliv",
        name="Autoliv",
        careers_url="https://careerfrance.autoliv.com/jobs",
        adapter="teamtailor",
        base_url="https://careerfrance.autoliv.com",
        domain="autoliv.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    def normalize_location(
        self,
        raw_location: str,
        all_locations: tuple[str, ...] = (),
    ) -> str:
        raw = (raw_location or "").strip()
        if not raw:
            return "France"
        # Listing cards on careerfrance.autoliv.com display entity codes like "Autoliv LIVB" / "Autoliv NCS".
        # Return "France" so Stage A passes and Stage B upgrades to the exact city from JSON-LD.
        if raw.lower().startswith("autoliv ") and "france" not in raw.lower():
            if not has_foreign_marker(raw, strict_short_codes=True):
                return "France"
        return raw
