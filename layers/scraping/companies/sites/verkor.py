"""Verkor direct career-site scraper (https://verkor.com/en/our-offers/, Lever)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.lever import LeverCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class VerkorScraper(LeverCompanyScraper):
    """Verkor careers scraper inheriting the reusable Lever adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="verkor",
        name="Verkor",
        careers_url="https://verkor.com/en/our-offers/",
        adapter="lever",
        base_url="https://jobs.lever.co/verkor",
        domain="verkor.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    lever_slug: str = "verkor"
