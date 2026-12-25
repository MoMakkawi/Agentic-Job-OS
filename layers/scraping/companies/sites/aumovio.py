"""AUMOVIO (formerly Continental Automotive) direct career-site scraper (SmartRecruiters)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.smartrecruiters import SmartRecruitersCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class AumovioScraper(SmartRecruitersCompanyScraper):
    """AUMOVIO careers scraper inheriting the reusable SmartRecruiters adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="aumovio",
        name="AUMOVIO",
        careers_url="https://www.aumovio.com/en/career/job-openings.html",
        adapter="smartrecruiters",
        base_url="https://jobs.smartrecruiters.com/Aumovio",
        domain="aumovio.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    sr_slug: str = "Aumovio"
    page_size: int = 100

    def build_job_id(self, listing: RawListing) -> str:
        ref = str(listing.extra.get("ref_number") or "").strip()
        suffix = ref or listing.external_id
        return f"aumovio-{suffix}" if suffix else ""
