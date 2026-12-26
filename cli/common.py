"""CLI helper: shared config flags and company filter parsing."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

from shared.cv_builder import ensure_cv_pdfs_up_to_date
from shared.db import JobStorage
from shared.logging import get_logger
from shared.models import SearchConfig, load_config

logger = get_logger("cli")


def add_common_config_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--config",
        default="config/app.yaml",
        help="Path to app YAML config (default: config/app.yaml).",
    )
    parser.add_argument(
        "--filters",
        default=None,
        help="Override filters.yaml path.",
    )
    parser.add_argument(
        "--companies",
        default=None,
        help="Override companies.yaml path.",
    )


def load_cli_config(args: argparse.Namespace) -> SearchConfig:
    cfg = load_config(
        getattr(args, "config", "config/app.yaml"),
        filters_path_override=getattr(args, "filters", None),
        companies_path_override=getattr(args, "companies", None),
    )
    if getattr(args, "cv", None):
        cfg.cv_path = args.cv
    if getattr(args, "llm_model", None):
        cfg.llm.models["ollama"] = args.llm_model
    ensure_cv_pdfs_up_to_date(cfg, strict=False)
    return cfg


def parse_company_filter(raw_items: Optional[list[str]]) -> list[str]:
    out: list[str] = []
    for raw_item in raw_items or []:
        for part in str(raw_item).split(","):
            slug = part.strip().lower()
            if slug and slug not in out:
                out.append(slug)
    return out


def open_existing_db(config: SearchConfig, label: str = "layer") -> Optional[JobStorage]:
    db_path = Path(config.storage.db_path)
    if not db_path.exists():
        logger.warning("[%s] No database found yet at %s", label, db_path)
        return None
    return JobStorage(db_path)
