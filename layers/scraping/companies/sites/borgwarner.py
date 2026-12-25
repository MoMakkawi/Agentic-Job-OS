"""BorgWarner direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class BorgWarnerScraper(WorkdayCompanyScraper):
    """BorgWarner careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="borgwarner",
        name="BorgWarner",
        careers_url="https://www.borgwarner.com/careers",
        adapter="workday",
        base_url="https://borgwarner.wd5.myworkdayjobs.com",
        domain="borgwarner.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "borgwarner"
    site: str = "BorgWarner_Careers"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"borgwarner-{listing.external_id}" if listing.external_id else ""
