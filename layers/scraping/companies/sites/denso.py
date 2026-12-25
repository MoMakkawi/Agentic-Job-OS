"""DENSO Automotive France direct career-site scraper (SmartRecruiters)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.smartrecruiters import SmartRecruitersCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class DensoScraper(SmartRecruitersCompanyScraper):
    """DENSO careers scraper inheriting the reusable SmartRecruiters adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="denso",
        name="DENSO",
        careers_url="https://www.denso.com/fr/fr/careers/policy/",
        adapter="smartrecruiters",
        base_url="https://jobs.smartrecruiters.com/DENSOINTERNATIONALEUROPE",
        domain="denso.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    sr_slug: str = "DENSOINTERNATIONALEUROPE"
    page_size: int = 100

    def build_job_id(self, listing: RawListing) -> str:
        ref = str(listing.extra.get("ref_number") or "").strip()
        suffix = ref or listing.external_id
        return f"denso-{suffix}" if suffix else ""
