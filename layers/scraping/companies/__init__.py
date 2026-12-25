"""Part 2: Direct company career-site scrapers (Template Method + auto-discovered sites)."""

from layers.scraping.companies.base import BaseCompanyScraper
from layers.scraping.companies.models import (
    CompanyMeta,
    CompanyRunResult,
    RawJobDetail,
    RawListing,
)
from layers.scraping.companies.registry import (
    CompanyRegistry,
    discover_companies,
    get_company_class,
    list_company_classes,
    register_company,
)
from layers.scraping.companies.runner import (
    CompanySitesScraper,
    format_company_health_table,
)

__all__ = [
    "BaseCompanyScraper",
    "CompanyMeta",
    "CompanyRegistry",
    "CompanyRunResult",
    "CompanySitesScraper",
    "RawJobDetail",
    "RawListing",
    "discover_companies",
    "format_company_health_table",
    "get_company_class",
    "list_company_classes",
    "register_company",
]
