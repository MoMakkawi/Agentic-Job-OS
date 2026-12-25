"""CLI command: `python main.py track ...` (Tracking & exports)."""

from __future__ import annotations

import argparse
from pathlib import Path

from cli.common import add_common_config_args, load_cli_config, open_existing_db
from layers.tracking.service import TrackingService, run_standalone_excel_export


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("track", help="Pipeline funnel status and Excel/CSV exports.")
    sub = p.add_subparsers(dest="track_action", required=True)

    ps = sub.add_parser("status", help="Show DB funnel, Layer 2 stats, URL cache, and last session.")
    add_common_config_args(ps)
    ps.set_defaults(handler=handle_status)

    pe = sub.add_parser("export", help="Export jobs.db to an Excel (.xlsx) workbook.")
    add_common_config_args(pe)
    pe.add_argument("path", nargs="?", default=None, help="Optional output .xlsx path.")
    pe.set_defaults(handler=handle_export)


def handle_status(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    storage = open_existing_db(config, label="status")
    if storage is None:
        return 0
    TrackingService(config, storage).print_status()
    return 0


def handle_export(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    target = Path(args.path) if args.path else Path(config.storage.excel_path)
    return run_standalone_excel_export(Path(config.storage.db_path), target)
