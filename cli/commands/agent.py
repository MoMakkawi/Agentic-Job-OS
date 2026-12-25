"""CLI command: `python main.py agent ...` (Agentic layer — Word motivation letters)."""

from __future__ import annotations

import argparse

from cli.common import add_common_config_args, load_cli_config, open_existing_db
from layers.agentic.service import AgenticService
from shared.db import JobStorage
from shared.logging import get_logger

logger = get_logger("agentic")


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "agent",
        help="Agentic layer: generate one-page Word motivation letters (and future CV tailoring).",
    )
    sub = p.add_subparsers(dest="agent_action", required=True)

    # `python main.py agent letter`
    p_letter = sub.add_parser(
        "letter",
        help="Generate grounded, one-page A4 Word (.docx) motivation letters.",
    )
    add_common_config_args(p_letter)
    p_letter.add_argument("--agentic", default=None, help="Override config/agentic.yaml path.")
    p_letter.add_argument("--job", default=None, help="Target one job by URL, job_id, company, or title fragment.")
    p_letter.add_argument("--limit", type=int, default=None, help="Max number of offers to process.")
    p_letter.add_argument("--tier", default=None, help="Filter by tier(s), e.g. 'A' or 'A,B'.")
    p_letter.add_argument("--min-score", type=int, default=None, help="Minimum match_score filter.")
    p_letter.add_argument(
        "--status",
        default="SHORTLISTED",
        help="Source job status filter (default: SHORTLISTED; use ALL for any status).",
    )
    p_letter.add_argument("--force", action="store_true", help="Regenerate even if a letter artifact already exists.")
    p_letter.add_argument("--provider", default=None, help="Override LLM provider (ragarenn, ollama, openai, gemini, anthropic).")
    p_letter.add_argument("--model", default=None, help="Override LLM model name (or 'auto' for RAGaRenn discovery).")
    p_letter.add_argument("--workers", type=int, default=None, help="Parallel letter workers (remote providers; Ollama stays at 1).")
    p_letter.add_argument("--no-fallback", action="store_true", help="Alert and stop instead of auto-switching to fallback provider.")
    p_letter.add_argument("--auto-fallback", action="store_true", help="Automatically switch to fallback provider (e.g. Ollama) if primary fails.")
    p_letter.add_argument("--lang", choices=["en", "fr"], default=None, help="Force output language (default: match job).")
    p_letter.add_argument("--output-dir", default=None, help="Override output directory for .docx files.")
    p_letter.add_argument("--no-critic", action="store_true", help="Skip the LLM critic review pass.")
    p_letter.add_argument("--no-status-update", action="store_true", help="Do not move job status to DRAFTED.")
    p_letter.add_argument("--dry-run", action="store_true", help="Preview selected offers without calling the LLM or writing files.")
    p_letter.set_defaults(handler=handle_letter)

    # `python main.py agent status`
    p_status = sub.add_parser(
        "status",
        help="Show agentic layer configuration, providers, and artifact counts.",
    )
    add_common_config_args(p_status)
    p_status.add_argument("--agentic", default=None, help="Override config/agentic.yaml path.")
    p_status.add_argument("--check-health", action="store_true", help="Check active LLM provider connectivity.")
    p_status.set_defaults(handler=handle_status)


    # `python main.py agent models`
    p_models = sub.add_parser(
        "models",
        help="List live models from the active (or specified) LLM provider.",
    )
    add_common_config_args(p_models)
    p_models.add_argument("--agentic", default=None, help="Override config/agentic.yaml path.")
    p_models.add_argument("--provider", default=None, help="Provider to inspect (default: active provider).")
    p_models.set_defaults(handler=handle_models)


def handle_letter(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    if args.agentic:
        config.agentic_path = args.agentic
    storage = open_existing_db(config, label="agent")
    if storage is None:
        return 1
    svc = AgenticService(config, storage)
    fb_mode_override = "notify_only" if args.no_fallback else ("auto" if args.auto_fallback else None)
    report = svc.generate_motivation_letters(
        job_identifier=args.job,
        status=args.status,
        tier=args.tier,
        min_score=args.min_score,
        limit=args.limit,
        force=args.force,
        provider_override=args.provider,
        model_override=args.model,
        fallback_mode_override=fb_mode_override,
        workers=args.workers,
        lang_override=args.lang,
        output_dir=args.output_dir,
        critic_enabled=False if args.no_critic else None,
        update_status=not args.no_status_update,
        dry_run=args.dry_run,
    )
    if report.stopped:
        return 0
    if report.failed and not report.generated:
        return 1
    return 0


def handle_models(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    if args.agentic:
        config.agentic_path = args.agentic
    storage = JobStorage(config.storage.db_path)
    AgenticService(config, storage).print_models(provider_override=args.provider)
    return 0


def handle_status(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    if args.agentic:
        config.agentic_path = args.agentic
    storage = JobStorage(config.storage.db_path)
    AgenticService(config, storage).print_status(check_health=args.check_health)
    return 0
