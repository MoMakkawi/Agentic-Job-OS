"""NXP Semiconductors direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class NxpScraper(WorkdayCompanyScraper):
    """NXP Semiconductors careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="nxp",
        name="NXP Semiconductors",
        careers_url="https://nxp.myworkdayjobs.com/en-US/careers",
        adapter="workday",
        base_url="https://nxp.myworkdayjobs.com",
        domain="nxp.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "nxp"
    site: str = "careers"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"nxp-{listing.external_id}" if listing.external_id else ""
