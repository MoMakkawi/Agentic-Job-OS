"""CLI command: `python main.py swarm` (proactive French-market outreach drafts)."""

from __future__ import annotations

import argparse

from cli.common import add_common_config_args, load_cli_config
from layers.agentic.config import load_agentic_config
from layers.application.draft_providers import DraftProviderError
from layers.application.outreach import OutreachService
from shared.control import RunAlreadyActiveError
from shared.logging import get_logger, log_event

logger = get_logger("outreach")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "swarm",
        help="Proactive French-market outreach via Antigravity CLI (`/swarm`), saved as Drafts only.",
    )
    add_common_config_args(p)
    p.add_argument("--agentic", default=None, help="Override config/agentic.yaml path.")
    p.add_argument(
        "--scheduled",
        action="store_true",
        help="Non-interactive scheduled mode (disables device-code prompts and exits 0 if already running).",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print drafted emails without calling the email provider or writing to data/jobs.db.",
    )
    p.add_argument("--limit", type=int, default=None, help="Max drafts to discover and save.")
    p.add_argument(
        "--provider",
        choices=["graph", "eml", "imap"],
        default=None,
        help="Override draft provider (graph, eml, imap).",
    )
    p.add_argument("--account", default=None, help="Account alias from config/agentic.yaml (default: hotmail).")
    p.add_argument(
        "--lookback-days",
        type=int,
        default=None,
        help="Cooldown window in days before drafting the same company/email again.",
    )
    p.add_argument(
        "--from-json",
        nargs="?",
        const="__DEFAULT__",
        default=None,
        metavar="PATH",
        help="Reuse an existing outreach JSON file (default: outreach.output_json) without re-running agy.",
    )
    p.add_argument(
        "--prompt-file",
        default=None,
        metavar="PATH",
        help="Override outreach.prompt_template Markdown file for this run.",
    )
    p.add_argument(
        "--show-prompt",
        action="store_true",
        help="Print the rendered `/swarm` prompt and exit without running agy or touching the DB.",
    )
    p.add_argument(
        "--cv-file",
        default=None,
        metavar="PATH",
        help="Attach a specific CV file (overrides outreach.attachments.cv_files).",
    )
    p.add_argument(
        "--no-cv",
        action="store_true",
        help="Do not attach a CV file to outreach drafts.",
    )
    p.add_argument(
        "--no-letter",
        action="store_true",
        help="Do not render/attach a .docx motivation letter to outreach drafts.",
    )
    p.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="Override agy swarm timeout in seconds (0 = no timeout; default auto-scales with --limit).",
    )
    p.add_argument("--runtime-dir", default=None, help=argparse.SUPPRESS)
    p.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    if args.agentic:
        config.agentic_path = args.agentic
    agentic_cfg = load_agentic_config(config.agentic_path, app_config=config)

    svc = OutreachService(
        config,
        agentic_cfg,
        runtime_dir=args.runtime_dir,
    )
    if args.show_prompt:
        try:
            print(svc.preview_prompt(limit=args.limit, prompt_file_override=args.prompt_file))
            return 0
        except (ValueError, FileNotFoundError, RuntimeError) as exc:
            log_event(logger, 40, f"swarm_error: {exc}", event="swarm_error")
            return 1

    from_json_path = None
    if args.from_json == "__DEFAULT__":
        from_json_path = agentic_cfg.outreach.output_json
    elif args.from_json:
        from_json_path = args.from_json

    attach_cv_override = False if args.no_cv else (True if args.cv_file else None)
    attach_letter_override = False if args.no_letter else None

    try:
        report = svc.run(
            scheduled=bool(args.scheduled),
            dry_run=bool(args.dry_run),
            limit=args.limit,
            provider_override=args.provider,
            account_override=args.account,
            lookback_days_override=args.lookback_days,
            from_json=from_json_path,
            prompt_file_override=args.prompt_file,
            attach_cv=attach_cv_override,
            cv_file_override=args.cv_file,
            attach_motivation_letter=attach_letter_override,
            timeout_override=args.timeout,
        )
    except RunAlreadyActiveError as exc:
        log_event(logger, 30, f"swarm_skipped_locked: {exc}", event="swarm_skipped_locked")
        return 0 if args.scheduled else 1
    except (ValueError, FileNotFoundError, TimeoutError, RuntimeError, DraftProviderError) as exc:
        log_event(logger, 40, f"swarm_error: {exc}", event="swarm_error")
        return 1

    if report.stopped:
        return 0
    if report.errors and report.saved == 0 and not report.dry_run:
        return 1
    return 0
