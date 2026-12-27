"""CLI command: `python main.py scrape ...` (Scraping)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Callable, Optional

from cli.common import add_common_config_args, load_cli_config, parse_company_filter
from layers.application.service import run_letter_generation
from layers.scraping.service import SCRAPERS, print_companies_table, run_scrape_pipeline
from shared.db import JobStorage
from shared.models import JobOffer, RunStats, SearchConfig


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("scrape", help="Scrape job boards, ATS, and direct companies.")
    add_common_config_args(p)
    p.add_argument(
        "--source",
        choices=[
            "all", "boards", "hellowork", "glassdoor", "ats_boards", "jobteaser",
            "welcometothejungle", "startupmap", "stationf", "companies",
        ],
        default=None,
        help="Source to scrape (default: all).",
    )
    p.add_argument("--company", action="append", default=None, help="Limit direct company scraping to slug(s).")
    p.add_argument("--list-companies", action="store_true", help="List auto-discovered company scrapers and exit.")
    p.add_argument("--dry-run", action="store_true", help="Scrape and dedup without writing to DB.")
    p.add_argument("--max-pages", type=int, default=None, help="Max pages / sitemap shards per source (0 = ALL).")
    p.add_argument("--max-jobs", type=int, default=None, help="Max job offers per source (0 = unlimited).")
    p.add_argument("--keyword", default=None, help="Single keyword override.")
    p.add_argument("--skip-scrape", action="store_true", help="Skip scraping.")
    p.add_argument("--catch-only", "--skip-score", dest="skip_score", action="store_true", help="Store offers without scoring.")
    p.add_argument("--generate-letters", action="store_true", help="Generate letters for SHORTLISTED jobs after scraping.")
    p.add_argument("--reset-db", action="store_true", help="Back up and reset jobs.db before running.")
    p.add_argument("--workers", "--concurrency", dest="workers", type=str, default=None, help="Worker threads ('auto' or int).")
    p.add_argument("--sequential", action="store_true", help="Disable parallelism (1 worker).")
    p.add_argument("--export-tracker", action="store_true", help="Export Excel and CSV at end of run.")
    p.add_argument("--export-excel", nargs="?", const="__DEFAULT__", default=None, metavar="PATH", help="Export Excel at end of run.")
    p.add_argument("--no-export", action="store_true", help="Skip tracker exports.")
    p.add_argument("--resume", action="store_true", help="Resume latest unfinished session.")
    p.add_argument("--fresh", action="store_true", help="Abandon any paused session and start fresh.")
    p.add_argument("--ignore-cache", action="store_true", help="Ignore cached FILTERED/404 URLs.")
    p.add_argument("--offline-wait", type=float, default=None, help="Seconds to wait on internet outage before pausing.")
    p.set_defaults(handler=handle)


def handle(
    args: argparse.Namespace,
    *,
    scrapers_registry: Optional[dict[str, type]] = None,
    post_score_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
    post_letters_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
) -> int:
    config = load_cli_config(args)
    if args.list_companies:
        print_companies_table(config)
        return 0
    if config.filters_path:
        print(f"[filters] Loaded shared filters from {config.filters_path}")

    company_filter = parse_company_filter(args.company)
    db_path = Path(config.storage.db_path)

    if args.reset_db:
        if args.dry_run:
            print("[dry-run] Ignoring --reset-db in dry-run mode (no files deleted).")
        else:
            backup_path = JobStorage.reset_database(
                db_path,
                excel_path=config.storage.excel_path,
                csv_path=config.storage.csv_path,
                backup_dir=db_path.parent / "output" / "backups",
            )
            if backup_path is not None:
                print(f"[reset] Backed up previous DB to {backup_path}")
            print(f"[reset] Reset {db_path} and tracker files.")

    storage: Optional[JobStorage] = None
    existing_jobs: list[JobOffer] = []
    if args.dry_run:
        if db_path.exists():
            existing_jobs = JobStorage(db_path).get_all_jobs()
            print(f"[dry-run] Loaded {len(existing_jobs)} existing jobs from {db_path} for dedup check (no writes).")
        else:
            print(f"[dry-run] No existing {db_path} yet; checking within-run deduplication only.")
    else:
        storage = JobStorage(db_path)
        existing_jobs = storage.get_all_jobs()

    excel_override: Optional[Path] = (
        None
        if args.export_excel is None
        else (Path(config.storage.excel_path) if args.export_excel == "__DEFAULT__" else Path(args.export_excel))
    )

    return run_scrape_pipeline(
        config,
        storage=storage,
        existing_jobs=existing_jobs,
        source=args.source,
        company_filter=company_filter,
        dry_run=args.dry_run,
        skip_scrape=args.skip_scrape,
        skip_score=args.skip_score,
        generate_letters=args.generate_letters,
        resume=args.resume,
        fresh=args.fresh,
        ignore_cache=args.ignore_cache,
        offline_wait=args.offline_wait,
        max_pages=args.max_pages,
        max_jobs=args.max_jobs,
        keyword_override=args.keyword,
        sequential=args.sequential,
        workers=args.workers,
        export_tracker=args.export_tracker,
        no_export=args.no_export,
        excel_override_path=excel_override,
        scrapers_registry=scrapers_registry if scrapers_registry is not None else SCRAPERS,
        post_score_hook=post_score_hook,
        post_letters_hook=post_letters_hook or run_letter_generation,
    )
