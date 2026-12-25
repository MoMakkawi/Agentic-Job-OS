"""Renault Group direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class RenaultScraper(WorkdayCompanyScraper):
    """Renault Group careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="renault",
        name="Renault Group",
        careers_url="https://www.renaultgroup.com/en/careers/our-international-vacancies/",
        adapter="workday",
        base_url="https://alliancewd.wd3.myworkdayjobs.com",
        domain="renaultgroup.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "alliancewd"
    site: str = "renault-group-careers"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"renault-{listing.external_id}" if listing.external_id else ""
