"""Saint-Gobain direct career-site scraper (SmartRecruiters)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.smartrecruiters import SmartRecruitersCompanyScraper
from layers.scraping.companies.models import CompanyMeta, RawListing


class SaintGobainScraper(SmartRecruitersCompanyScraper):
    """Saint-Gobain careers scraper inheriting the reusable SmartRecruiters adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="saint_gobain",
        name="Saint-Gobain",
        careers_url="https://www.saint-gobain.com/en/careers",
        adapter="smartrecruiters",
        base_url="https://jobs.smartrecruiters.com/SaintGobain",
        domain="saint-gobain.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    sr_slug: str = "SaintGobain"
    page_size: int = 100

    def build_job_id(self, listing: RawListing) -> str:
        ref = str(listing.extra.get("ref_number") or "").strip()
        suffix = ref or listing.external_id
        return f"saint_gobain-{suffix}" if suffix else ""
