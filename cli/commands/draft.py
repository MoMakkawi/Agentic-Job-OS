"""CLI command: `python main.py draft` (Application prep)."""

from __future__ import annotations

import argparse

from cli.common import add_common_config_args, load_cli_config, open_existing_db
from layers.application.service import ApplicationService
from shared.logging import get_logger, log_event

logger = get_logger("application")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("draft", help="Draft tailored motivation letters for SHORTLISTED offers.")
    add_common_config_args(p)
    p.add_argument("--cv", default=None, help="Override cv_path for this run.")
    p.add_argument("--llm-model", default=None, help="Override Ollama model.")
    p.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    storage = open_existing_db(config, label="draft")
    if storage is None:
        return 1
    stats = ApplicationService(config, storage).draft_letters()
    log_event(logger, 20, f"Done — drafted {stats.drafted} letter(s)", drafted=stats.drafted)
    return 0
