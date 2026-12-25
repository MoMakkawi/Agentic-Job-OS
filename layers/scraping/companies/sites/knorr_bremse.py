"""Knorr-Bremse France direct career-site scraper (SuccessFactors RMK)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.successfactors import SuccessFactorsCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class KnorrBremseScraper(SuccessFactorsCompanyScraper):
    """Knorr-Bremse careers scraper inheriting the reusable SAP SuccessFactors RMK adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="knorr_bremse",
        name="Knorr-Bremse",
        careers_url="https://careers.knorr-bremse.com/",
        adapter="successfactors",
        base_url="https://careers.knorr-bremse.com",
        domain="knorr-bremse.com",
        default_location="France",
        detail_profile="single_host_html",
        request_headers="browser",
    )

    page_size: int = 25
    locale: str = "en_US"
