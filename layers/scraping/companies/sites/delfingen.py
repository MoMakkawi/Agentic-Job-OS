"""DELFINGEN direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class DelfingenScraper(WorkdayCompanyScraper):
    """DELFINGEN careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="delfingen",
        name="DELFINGEN",
        careers_url="https://delfingen.wd502.myworkdayjobs.com/delfingen-careers",
        adapter="workday",
        base_url="https://delfingen.wd502.myworkdayjobs.com",
        domain="delfingen.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "delfingen"
    site: str = "delfingen-careers"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"delfingen-{listing.external_id}" if listing.external_id else ""
