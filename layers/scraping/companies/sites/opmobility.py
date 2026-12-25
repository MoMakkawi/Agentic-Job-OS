"""OPmobility direct career-site scraper (https://careers.opmobility.com/, SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class OpmobilityScraper(SuccessFactorsCompanyScraper):
    """OPmobility careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="opmobility",
        name="OPmobility",
        careers_url="https://careers.opmobility.com/",
        adapter="successfactors",
        base_url="https://careers.opmobility.com",
        domain="opmobility.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "fr_FR"
