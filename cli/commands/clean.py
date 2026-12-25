"""CLI command: `python main.py clean ...` (Cleaning)."""

from __future__ import annotations

import argparse

from cli.common import add_common_config_args, load_cli_config, open_existing_db
from layers.cleaning.service import CleaningService
from shared.logging import get_logger, log_event

logger = get_logger("cleaning")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("clean", help="Apply hard filters, language, work-mode, and quality gate.")
    add_common_config_args(p)
    p.add_argument("--dry-run", action="store_true", help="Preview what would be filtered without modifying DB.")
    p.add_argument("--force", action="store_true", help="Re-evaluate offers even if gate version hash matches.")
    p.add_argument(
        "--restore",
        nargs="?",
        const="__ALL__",
        default=None,
        metavar="CATEGORY",
        help="Restore FILTERED_OUT offers back to NEW (optionally filtered by category/reason substring).",
    )
    p.add_argument("--cv", default=None, help="Override cv_path for this run.")
    p.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    storage = open_existing_db(config, label="clean")
    if storage is None:
        return 1
    svc = CleaningService(config, storage)
    if args.restore is not None:
        cat = None if args.restore == "__ALL__" else args.restore
        restored = svc.restore(cat)
        label = f" matching '{cat}'" if cat else ""
        log_event(logger, 20, f"Restored {restored} FILTERED_OUT offer(s){label} back to NEW", restored=restored, filter=cat or "all")
        return 0
    svc.run(dry_run=args.dry_run, force=args.force)
    return 0
