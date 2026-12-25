"""ZF Mobility France direct career-site scraper (https://jobs.zf.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class ZfScraper(SuccessFactorsCompanyScraper):
    """ZF careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="zf",
        name="ZF",
        careers_url="https://jobs.zf.com/",
        adapter="successfactors",
        base_url="https://jobs.zf.com",
        domain="zf.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "en_US"
