"""Michelin direct career-site scraper (Workday CXS)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.workday import WorkdayCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class MichelinScraper(WorkdayCompanyScraper):
    """Michelin careers scraper inheriting the reusable Workday CXS adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="michelin",
        name="Michelin",
        careers_url="https://recrutement.michelin.fr/en/find-your-jobs-with-michelin",
        adapter="workday",
        base_url="https://michelinhr.wd3.myworkdayjobs.com",
        domain="michelin.fr",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    tenant: str = "michelinhr"
    site: str = "Michelin"
    page_size: int = 20

    def build_job_id(self, listing: RawListing) -> str:
        return f"michelin-{listing.external_id}" if listing.external_id else ""
