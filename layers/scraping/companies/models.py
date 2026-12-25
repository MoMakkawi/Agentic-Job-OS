"""Typed intermediate contracts for direct company career-site scrapers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class CompanyMeta:
    """Static technical contract owned by each company scraper module."""

    slug: str
    name: str
    careers_url: str
    adapter: str
    base_url: str = ""
    domain: str = ""
    default_location: str = "France"
    detail_profile: str = "single_host_api"  # "single_host_api" | "single_host_html"
    request_headers: str = "json"  # "json" | "browser"


@dataclass(frozen=True)
class RawListing:
    """Raw job summary yielded by a company scraper's listing pass."""

    external_id: str
    title: str
    url: str
    location: str = ""
    all_locations: tuple[str, ...] = ()
    contract_type: str = ""
    posted_date: str = ""
    department: str = ""
    business_unit: str = ""
    work_mode: str = ""
    description: str = ""
    apply_url: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RawJobDetail:
    """Raw job detail payload returned by a company scraper's detail fetch."""

    description: str = ""
    html: str = ""
    contract_type: str = ""
    location: str = ""
    posted_date: str = ""
    apply_url: str = ""
    work_mode: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CompanyRunResult:
    """Per-company scrape execution telemetry and health status."""

    slug: str
    company: str
    adapter: str
    scanned: int = 0
    matched_listings: int = 0
    skipped_known: int = 0
    collected: int = 0
    filtered_after_detail: int = 0
    elapsed_sec: float = 0.0
    status: str = "ok"  # "ok" | "stopped" | "blocked" | "error"
    error: str = ""
