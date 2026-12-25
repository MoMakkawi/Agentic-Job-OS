"""Magna International France direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class MagnaScraper(WorkdayCompanyScraper):
    """Magna careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="magna",
        name="Magna",
        careers_url="https://www.magna.com/careers",
        adapter="workday",
        base_url="https://wd3.myworkdaysite.com",
        domain="magna.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "magna"
    site: str = "Magna"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"magna-{listing.external_id}" if listing.external_id else ""
