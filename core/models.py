"""Data models, status constants, and configuration loading."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import yaml


class JobStatus(str, Enum):
    NEW = "NEW"
    DUPLICATE = "DUPLICATE"
    REJECTED = "REJECTED"
    SHORTLISTED = "SHORTLISTED"
    DRAFTED = "DRAFTED"
    APPLIED = "APPLIED"
    EXPIRED = "EXPIRED"


@dataclass
class JobOffer:
    job_id: str
    source: str
    title: str
    company: str
    location: str
    contract_type: str
    posted_date: str
    url: str
    description: str
    language: str
    fetched_at: str
    content_hash: str
    status: str = JobStatus.NEW.value
    match_score: Optional[int] = None
    match_reason: str = ""
    letter_path: str = ""
    easy_apply: str = ""
    years_required: str = ""
    required_languages: str = ""
    language_levels: str = ""
    last_seen_at: str = ""
    times_seen: int = 1
    updated_at: str = ""
    evaluated_at: str = ""
    duplicate_of: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ScraperSettings:
    listing_only: bool = True
    min_delay_sec: float = 1.5
    max_delay_sec: float = 3.0
    max_pages: int = 0
    max_jobs_per_run: int = 0
    timeout_ms: int = 25000
    concurrency: int | str = "auto"
    parallel_sources: bool = True
    active_sources_count: int = 1


@dataclass
class DedupSettings:
    fuzzy_threshold: float = 0.85


@dataclass
class StorageSettings:
    db_path: str = "jobs.db"
    excel_path: str = "jobs_tracker.xlsx"
    csv_path: str = "jobs_tracker.csv"
    letters_dir: str = "output/letters"
    expire_stale_days: Optional[int] = None


@dataclass
class LLMSettings:
    provider: str = "auto"
    models: dict[str, str] = field(
        default_factory=lambda: {
            "gemini": "gemini-2.5-flash",
            "openai": "gpt-4o-mini",
            "anthropic": "claude-3-5-sonnet-latest",
            "ollama": "llama3.2",
        }
    )


@dataclass
class ATSBoardConfig:
    provider: str  # "ashby" | "lever" | "greenhouse" | "smartrecruiters"
    slug: str
    company: str
    eu: bool = False


@dataclass
class SearchConfig:
    sources: list[str] = field(
        default_factory=lambda: [
            "hellowork",
            "ats_boards",
            "jobteaser",
            "welcometothejungle",
        ]
    )
    ats_boards: list[ATSBoardConfig] = field(default_factory=list)
    jobteaser_sitemap_url: str = "https://assets-cf.jobteaser.com/sitemaps/sitemap.xml"
    wttj_sitemap_url: str = "https://www.welcometothejungle.com/sitemaps/index.xml.gz"
    hellowork_url: str = "https://www.hellowork.com/fr-fr/emploi/recherche.html"
    hellowork_fetch_details: bool = True
    jobteaser_fetch_details: bool = True
    wttj_fetch_details: bool = True
    filters_path: str = ""
    keywords: list[str] = field(
        default_factory=lambda: [
            "Product Manager",
            "Chef de produit",
            "Product Owner",
            "Digital Transformation",
            "Transformation digitale",
            "Transformation numérique",
            "AI Transformation",
            "Transformation IA",
            "Operations",
            "Opérations",
            "Project Manager",
            "Chef de projet",
            "Chargé de projet",
            "PMO",
        ]
    )
    contract_types: list[str] = field(default_factory=lambda: ["CDI", "CDD"])
    locations: list[str] = field(
        default_factory=lambda: ["France", "Remote", "Paris", "Lyon"]
    )
    required_locations: list[str] = field(default_factory=list)
    france_only: bool = True
    entry_level_only: bool = True
    max_years_required: Optional[int] = 4
    exclude_title_terms: list[str] = field(default_factory=list)
    exclude_description_terms: list[str] = field(default_factory=list)
    include_companies: list[str] = field(default_factory=list)
    exclude_companies: list[str] = field(default_factory=list)
    experience_levels: list[str] = field(
        default_factory=lambda: ["Entry-level", "Junior", "Graduate", "Non-senior"]
    )
    languages_accepted: list[str] = field(default_factory=lambda: ["en", "fr"])
    max_age_days: Optional[int] = None
    easy_apply_only: bool = False
    cv_path: str = "./cv/my_cv.md"
    min_match_score: int = 70
    scraper: ScraperSettings = field(default_factory=ScraperSettings)
    dedup: DedupSettings = field(default_factory=DedupSettings)
    storage: StorageSettings = field(default_factory=StorageSettings)
    llm: LLMSettings = field(default_factory=LLMSettings)


@dataclass
class RunStats:
    fetched: int = 0
    new: int = 0
    duplicates_url: int = 0
    duplicates_composite: int = 0
    duplicates_fuzzy: int = 0
    shortlisted: int = 0
    rejected: int = 0
    drafted: int = 0
    stopped_reason: str = ""

    @property
    def total_duplicates(self) -> int:
        return (
            self.duplicates_url
            + self.duplicates_composite
            + self.duplicates_fuzzy
        )


def load_config(
    path: str | Path = "config.yaml",
    filters_path_override: Optional[str | Path] = None,
) -> SearchConfig:
    """Load SearchConfig from a YAML file and merge shared filters from filters.yaml."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")

    with cfg_path.open("r", encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh) or {}

    scraper_raw = raw.get("scraper") or {}
    dedup_raw = raw.get("dedup") or {}
    storage_raw = raw.get("storage") or {}
    llm_raw = raw.get("llm") or {}

    default_models = LLMSettings().models
    merged_models = {**default_models, **(llm_raw.get("models") or {})}

    from core.concurrency import parse_concurrency_setting
    from core.filters import FILTER_FIELD_NAMES, parse_filters_dict

    merged_filter_raw: dict[str, Any] = {k: raw[k] for k in FILTER_FIELD_NAMES if k in raw}

    resolved_filters_path = ""
    ext_filters_path: Optional[Path] = None
    if filters_path_override is not None and str(filters_path_override).strip():
        ext_filters_path = Path(filters_path_override)
    elif raw.get("filters_path"):
        candidate = Path(str(raw["filters_path"]).strip())
        ext_filters_path = candidate if candidate.is_absolute() else (cfg_path.parent / candidate)

    if ext_filters_path is not None:
        if not ext_filters_path.exists():
            raise FileNotFoundError(f"Filters file not found: {ext_filters_path}")
        with ext_filters_path.open("r", encoding="utf-8") as fh:
            ext_raw = yaml.safe_load(fh) or {}
        if not isinstance(ext_raw, dict):
            raise ValueError(f"Filters file must contain a YAML mapping: {ext_filters_path}")
        for k, v in ext_raw.items():
            if k in FILTER_FIELD_NAMES:
                merged_filter_raw[k] = v
        resolved_filters_path = str(ext_filters_path)

    parsed_filters = parse_filters_dict(merged_filter_raw)

    ats_raw = raw.get("ats_boards") or []
    ats_boards: list[ATSBoardConfig] = []
    for item in ats_raw:
        if isinstance(item, dict) and item.get("provider") and item.get("slug"):
            ats_boards.append(
                ATSBoardConfig(
                    provider=str(item["provider"]).strip().lower(),
                    slug=str(item["slug"]).strip(),
                    company=str(item.get("company") or item["slug"]).strip(),
                    eu=bool(item.get("eu", False)),
                )
            )

    return SearchConfig(
        sources=[
            str(s).strip().lower()
            for s in (
                raw.get("sources")
                or ["hellowork", "ats_boards", "jobteaser", "welcometothejungle"]
            )
        ],
        ats_boards=ats_boards,
        jobteaser_sitemap_url=str(
            raw.get("jobteaser_sitemap_url", SearchConfig.jobteaser_sitemap_url)
        ),
        wttj_sitemap_url=str(raw.get("wttj_sitemap_url", SearchConfig.wttj_sitemap_url)),
        hellowork_url=str(raw.get("hellowork_url", SearchConfig.hellowork_url)),
        hellowork_fetch_details=bool(raw.get("hellowork_fetch_details", True)),
        jobteaser_fetch_details=bool(raw.get("jobteaser_fetch_details", True)),
        wttj_fetch_details=bool(raw.get("wttj_fetch_details", True)),
        filters_path=resolved_filters_path,
        keywords=parsed_filters.keywords,
        contract_types=parsed_filters.contract_types,
        locations=parsed_filters.locations,
        required_locations=parsed_filters.required_locations,
        france_only=parsed_filters.france_only,
        entry_level_only=parsed_filters.entry_level_only,
        max_years_required=parsed_filters.max_years_required,
        exclude_title_terms=parsed_filters.exclude_title_terms,
        exclude_description_terms=parsed_filters.exclude_description_terms,
        include_companies=parsed_filters.include_companies,
        exclude_companies=parsed_filters.exclude_companies,
        experience_levels=parsed_filters.experience_levels,
        languages_accepted=parsed_filters.languages_accepted,
        max_age_days=parsed_filters.max_age_days,
        easy_apply_only=parsed_filters.easy_apply_only,
        cv_path=str(raw.get("cv_path", "./cv/my_cv.md")),
        min_match_score=int(raw.get("min_match_score", 70)),
        scraper=ScraperSettings(
            listing_only=bool(scraper_raw.get("listing_only", True)),
            min_delay_sec=float(scraper_raw.get("min_delay_sec", 1.5)),
            max_delay_sec=float(scraper_raw.get("max_delay_sec", 3.0)),
            max_pages=int(scraper_raw.get("max_pages", 0)),
            max_jobs_per_run=int(scraper_raw.get("max_jobs_per_run", 0)),
            timeout_ms=int(scraper_raw.get("timeout_ms", 25000)),
            concurrency=parse_concurrency_setting(scraper_raw.get("concurrency", "auto")),
            parallel_sources=bool(scraper_raw.get("parallel_sources", True)),
        ),
        dedup=DedupSettings(
            fuzzy_threshold=float(dedup_raw.get("fuzzy_threshold", 0.85)),
        ),
        storage=StorageSettings(
            db_path=str(storage_raw.get("db_path", "jobs.db")),
            excel_path=str(storage_raw.get("excel_path", "jobs_tracker.xlsx")),
            csv_path=str(storage_raw.get("csv_path", "jobs_tracker.csv")),
            letters_dir=str(storage_raw.get("letters_dir", "output/letters")),
            expire_stale_days=(
                int(storage_raw["expire_stale_days"])
                if storage_raw.get("expire_stale_days") is not None
                and not isinstance(storage_raw.get("expire_stale_days"), bool)
                else None
            ),
        ),
        llm=LLMSettings(
            provider=str(llm_raw.get("provider", "auto")).strip().lower(),
            models=merged_models,
        ),
    )
