"""Robert Bosch France direct career-site scraper (https://jobs.bosch.com/en-gb/, SmartRecruiters)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.smartrecruiters import SmartRecruitersCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class BoschScraper(SmartRecruitersCompanyScraper):
    """Bosch careers scraper inheriting the reusable SmartRecruiters adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="bosch",
        name="Bosch",
        careers_url="https://jobs.bosch.com/en-gb/",
        adapter="smartrecruiters",
        base_url="https://jobs.smartrecruiters.com/BoschGroup",
        domain="bosch.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    sr_slug: str = "BoschGroup"
    page_size: int = 100

    def build_job_id(self, listing: RawListing) -> str:
        ref = str(listing.extra.get("ref_number") or "").strip()
        suffix = ref or listing.external_id
        return f"bosch-{suffix}" if suffix else ""
