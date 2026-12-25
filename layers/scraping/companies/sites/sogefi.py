"""SOGEFI Group direct career-site scraper (https://talents.sogefigroup.com/en/jobs, Teamtailor)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.teamtailor import TeamtailorCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class SogefiScraper(TeamtailorCompanyScraper):
    """SOGEFI Group careers scraper inheriting the reusable Teamtailor adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="sogefi",
        name="SOGEFI",
        careers_url="https://talents.sogefigroup.com/en/jobs",
        adapter="teamtailor",
        base_url="https://talents.sogefigroup.com/en",
        domain="sogefigroup.com",
        default_location="",
        detail_profile="single_host_html",
        request_headers="browser",
    )
