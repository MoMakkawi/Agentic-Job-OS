"""Thin CLI router supporting clean subcommands and backwards-compatible flat flags."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, Optional

from dotenv import load_dotenv

from cli.commands import agent as agent_cmd
from cli.commands import clean as clean_cmd
from cli.commands import draft as draft_cmd
from cli.commands import score as score_cmd
from cli.commands import scrape as scrape_cmd
from cli.commands import stop as stop_cmd
from cli.commands import swarm as swarm_cmd
from cli.commands import track as track_cmd
from cli.common import load_cli_config, open_existing_db
from layers.cleaning.service import CleaningService
from layers.scoring.service import ScoringService
from layers.tracking.service import TrackingService, run_standalone_excel_export
from shared.control import RunCancelledError, RunController, send_stop_command
from shared.db import JobStorage
from shared.logging import configure_logging
from shared.models import RunStats, SearchConfig

SUBCOMMANDS = frozenset({"scrape", "clean", "score", "profile", "draft", "track", "agent", "swarm", "stop"})

# Ensure French accents and symbols print cleanly in Windows PowerShell/cmd.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def build_subcommand_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Agentic Job OS — modular layered local job search pipeline.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    scrape_cmd.register_parser(sub)
    clean_cmd.register_parser(sub)
    score_cmd.register_parser(sub)
    draft_cmd.register_parser(sub)
    track_cmd.register_parser(sub)
    agent_cmd.register_parser(sub)
    swarm_cmd.register_parser(sub)
    stop_cmd.register_parser(sub)
    return parser


def build_legacy_parser() -> argparse.ArgumentParser:
    """Flat-flag parser preserving older `python main.py --...` commands."""
    p = argparse.ArgumentParser(description="Agentic Job OS (legacy flag mode).")
    p.add_argument("--config", default="config/app.yaml")
    p.add_argument("--filters", default=None)
    p.add_argument("--companies", default=None)
    p.add_argument("--company", action="append", default=None)
    p.add_argument("--list-companies", action="store_true")
    p.add_argument(
        "--source",
        choices=[
            "all", "boards", "hellowork", "glassdoor", "ats_boards", "jobteaser",
            "welcometothejungle", "startupmap", "stationf", "companies",
        ],
        default=None,
    )
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max-pages", type=int, default=None)
    p.add_argument("--max-jobs", type=int, default=None)
    p.add_argument("--keyword", default=None)
    p.add_argument("--skip-scrape", action="store_true")
    p.add_argument("--catch-only", "--skip-score", dest="skip_score", action="store_true")
    p.add_argument("--reset-db", action="store_true")
    p.add_argument("--generate-letters", action="store_true")
    p.add_argument("--workers", "--concurrency", dest="workers", type=str, default=None)
    p.add_argument("--sequential", action="store_true")
    p.add_argument("--export-tracker", action="store_true")
    p.add_argument("--export-excel", nargs="?", const="__DEFAULT__", default=None, metavar="PATH")
    p.add_argument("--no-export", action="store_true")
    p.add_argument("--resume", action="store_true")
    p.add_argument("--status", action="store_true")
    p.add_argument("--stop", action="store_true")
    p.add_argument("--fresh", action="store_true")
    p.add_argument("--ignore-cache", action="store_true")
    p.add_argument("--offline-wait", type=float, default=None)
    # Layer 2 flat flags
    p.add_argument("--clean", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--restore-filtered", nargs="?", const="__ALL__", default=None, metavar="CATEGORY")
    p.add_argument("--init-profile", action="store_true")
    p.add_argument("--with-llm", action="store_true")
    p.add_argument("--cv", default=None)
    p.add_argument("--score", action="store_true")
    p.add_argument("--prescore-only", action="store_true")
    p.add_argument("--top", type=int, default=None)
    p.add_argument("--show-top", nargs="?", const=20, type=int, default=None, metavar="N")
    p.add_argument("--explain", default=None, metavar="ID")
    p.add_argument("--llm-model", default=None)
    return p


def _is_long_running_subcommand(args: argparse.Namespace) -> bool:
    cmd = getattr(args, "command", "")
    if cmd == "scrape":
        return not bool(getattr(args, "list_companies", False))
    if cmd in ("clean", "draft"):
        return True
    if cmd == "score":
        only_read = (
            (getattr(args, "show_top", None) is not None or getattr(args, "explain", None) is not None)
            and not bool(getattr(args, "force", False))
        )
        return not only_read
    if cmd == "profile":
        return True
    if cmd == "agent":
        return getattr(args, "agent_action", "") == "letter"
    if cmd == "swarm":
        return not bool(getattr(args, "scheduled", False))
    return False


def _run_legacy(
    argv: list[str],
    *,
    scrapers_registry: Optional[dict[str, type]] = None,
    post_score_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
) -> int:
    args = build_legacy_parser().parse_args(argv)
    if args.stop:
        res = send_stop_command(force=bool(args.force))
        if not res["signaled"]:
            print("[stop] No active Agentic Job OS runs found.")
        else:
            for item in res["signaled"]:
                print(f"[stop] Sent {'FORCE ' if args.force else ''}stop signal to PID {item['pid']} ({item['command']}).")
            for item in res["stopped"]:
                print(f"[stop] PID {item['pid']} ({item['command']}) stopped cleanly.")
            for item in res["terminated"]:
                print(f"[stop] PID {item['pid']} ({item['command']}) force-terminated.")
        return 0

    config = load_cli_config(args)

    is_read_only = bool(
        args.status
        or args.list_companies
        or (
            (args.show_top is not None or args.explain is not None)
            and not (args.clean or args.score or args.prescore_only or args.force)
        )
    )
    cmd_label = "legacy"
    if args.clean:
        cmd_label = "clean"
    elif args.score or args.prescore_only:
        cmd_label = "score"
    elif args.init_profile:
        cmd_label = "profile init"
    elif args.source is not None or args.resume or args.skip_score or args.generate_letters or args.company:
        cmd_label = "scrape"

    with RunController.activate(command=cmd_label, argv=argv, show_hint=not is_read_only) as ctrl:
        try:
            if args.status:
                storage = open_existing_db(config, label="status")
                if storage is None:
                    return 0
                TrackingService(config, storage).print_status()
                return 0

            has_l2 = any((
                args.clean,
                args.restore_filtered is not None,
                args.init_profile,
                args.score,
                args.prescore_only,
                args.show_top is not None,
                args.explain is not None,
            ))
            if has_l2:
                if args.init_profile:
                    ScoringService(config, JobStorage(config.storage.db_path)).init_profile(
                        cv_path=args.cv or config.cv_path,
                        use_llm=args.with_llm,
                        llm_model=args.llm_model,
                    )
                    if not (args.clean or args.score or args.prescore_only or args.show_top is not None or args.explain is not None):
                        return 0
                storage = open_existing_db(config, label="layer2")
                if storage is None:
                    return 1
                if args.restore_filtered is not None:
                    cat = None if args.restore_filtered == "__ALL__" else args.restore_filtered
                    restored = CleaningService(config, storage).restore(cat)
                    label = f" matching '{cat}'" if cat else ""
                    print(f"[restore] Restored {restored} FILTERED_OUT offer(s){label} back to NEW.")
                    if not (args.clean or args.score or args.prescore_only or args.show_top is not None or args.explain is not None):
                        return 0
                if args.clean:
                    CleaningService(config, storage).run(dry_run=args.dry_run, force=args.force)
                if args.score or args.prescore_only:
                    ScoringService(config, storage).run(rescore=args.force)
                if args.show_top is not None:
                    ScoringService(config, storage).show_top(n=args.top if args.top is not None else args.show_top)
                if args.explain is not None:
                    print(ScoringService(config, storage).explain(args.explain))
                if args.export_excel is not None and not args.dry_run and not ctrl.stop_event.is_set():
                    target = Path(config.storage.excel_path) if args.export_excel == "__DEFAULT__" else Path(args.export_excel)
                    saved = TrackingService(config, storage).export_excel(target)
                    print(f"[export] Exported Excel tracker to {saved}")
                return 0

            has_pipeline_flags = any((
                args.source is not None,
                bool(args.company),
                args.resume,
                args.fresh,
                args.skip_score,
                args.skip_scrape,
                args.generate_letters,
                args.reset_db,
                args.dry_run,
                args.keyword is not None,
                args.max_pages is not None,
                args.max_jobs is not None,
                args.export_tracker,
                args.list_companies,
            ))
            if args.export_excel is not None and not has_pipeline_flags:
                target = Path(config.storage.excel_path) if args.export_excel == "__DEFAULT__" else Path(args.export_excel)
                return run_standalone_excel_export(Path(config.storage.db_path), target)

            return scrape_cmd.handle(
                args,
                scrapers_registry=scrapers_registry,
                post_score_hook=post_score_hook,
            )
        except RunCancelledError as exc:
            print(f"[stop] Stopped cleanly ({ctrl.stop_reason or exc}).")
            return 0
        except KeyboardInterrupt:
            print("\n[stop] Force-stopped by user.")
            return 130


def main(
    argv: list[str] | None = None,
    *,
    scrapers_registry: Optional[dict[str, type]] = None,
    post_score_hook: Optional[Callable[[SearchConfig, JobStorage, RunStats], None]] = None,
) -> int:
    load_dotenv()
    configure_logging()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] in SUBCOMMANDS:
        args = build_subcommand_parser().parse_args(raw_argv)
        if args.command == "stop":
            return int(args.handler(args))
        cmd_label = args.command
        if args.command == "agent" and getattr(args, "agent_action", None):
            cmd_label = f"agent {args.agent_action}"
        elif args.command == "profile" and getattr(args, "profile_action", None):
            cmd_label = f"profile {args.profile_action}"
        elif args.command == "track" and getattr(args, "track_action", None):
            cmd_label = f"track {args.track_action}"
        show_hint = _is_long_running_subcommand(args)
        with RunController.activate(command=cmd_label, argv=raw_argv, show_hint=show_hint) as ctrl:
            try:
                if args.command == "scrape":
                    return scrape_cmd.handle(
                        args,
                        scrapers_registry=scrapers_registry,
                        post_score_hook=post_score_hook,
                    )
                return int(args.handler(args))
            except RunCancelledError as exc:
                print(f"[stop] Stopped cleanly ({ctrl.stop_reason or exc}).")
                return 0
            except KeyboardInterrupt:
                print("\n[stop] Force-stopped by user.")
                return 130
    if not raw_argv or raw_argv[0] in ("-h", "--help"):
        build_subcommand_parser().print_help()
        return 0
    return _run_legacy(
        raw_argv,
        scrapers_registry=scrapers_registry,
        post_score_hook=post_score_hook,
    )
