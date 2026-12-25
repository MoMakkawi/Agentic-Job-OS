"""Garrett Motion direct career-site scraper (Oracle Recruiting Cloud)."""

from __future__ import annotations

from typing import ClassVar

from layers.scraping.companies.adapters.oracle_cloud import OracleCloudCompanyScraper
from layers.scraping.companies.models import CompanyMeta


class GarrettScraper(OracleCloudCompanyScraper):
    """Garrett Motion careers scraper inheriting the reusable Oracle Recruiting Cloud adapter."""

    meta: ClassVar[CompanyMeta] = CompanyMeta(
        slug="garrett",
        name="Garrett Motion",
        careers_url="https://www.garrettmotion.com/careers/",
        adapter="oracle_cloud",
        base_url="https://ehth.fa.em2.oraclecloud.com",
        domain="garrettmotion.com",
        default_location="France",
        detail_profile="single_host_api",
        request_headers="json",
    )

    site: str = "CX_2001"
    lang: str = "en"
    page_size: int = 25
