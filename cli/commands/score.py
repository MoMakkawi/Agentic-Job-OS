"""CLI commands: `python main.py score ...` and `python main.py profile init ...` (Scoring)."""

from __future__ import annotations

import argparse

from cli.common import add_common_config_args, load_cli_config, open_existing_db
from layers.scoring.service import ScoringService
from shared.db import JobStorage


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser("score", help="Fast local CV-based scoring, ranking, and offer explanations.")
    add_common_config_args(p)
    p.add_argument("-v", "--verbose", action="store_true", help="Print a log line for every scored offer.")
    p.add_argument("--force", action="store_true", help="Rescore offers even if version hashes match.")
    p.add_argument("--top", type=int, default=None, help="Number of offers to display with --show-top.")
    p.add_argument("--cv", default=None, help="Override cv_path for this run.")
    p.add_argument("--show-top", nargs="?", const=20, type=int, default=None, metavar="N", help="Print top N ranked offers.")
    p.add_argument("--explain", default=None, metavar="ID", help="Print detailed score breakdown for an offer.")
    p.set_defaults(handler=handle_score)

    prof = subparsers.add_parser("profile", help="Manage candidate CV profile (config/cv_profile.yaml).")
    prof_sub = prof.add_subparsers(dest="profile_action", required=True)
    pi = prof_sub.add_parser("init", help="Parse CV (.pdf/.tex/.md/.txt) into config/cv_profile.yaml.")
    add_common_config_args(pi)
    pi.add_argument("--cv", default=None, help="Path to CV file (.pdf, .tex, .md, .txt).")
    pi.add_argument("--with-llm", action="store_true", help="Use Ollama to enrich extracted profile fields.")
    pi.add_argument("--llm-model", default=None, help="Override Ollama model.")
    pi.set_defaults(handler=handle_profile_init)


def handle_score(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    storage = open_existing_db(config, label="score")
    if storage is None:
        return 1
    svc = ScoringService(config, storage)
    if args.show_top is not None and not args.force and args.explain is None:
        svc.show_top(n=args.top if args.top is not None else args.show_top)
        return 0
    if args.explain is not None and not args.force and args.show_top is None:
        print(svc.explain(args.explain))
        return 0
    svc.run(rescore=args.force, verbose=args.verbose)
    if args.show_top is not None:
        svc.show_top(n=args.top if args.top is not None else args.show_top)
    if args.explain is not None:
        print(svc.explain(args.explain))
    return 0


def handle_profile_init(args: argparse.Namespace) -> int:
    config = load_cli_config(args)
    svc = ScoringService(config, JobStorage(config.storage.db_path))
    svc.init_profile(
        cv_path=args.cv or config.cv_path,
        use_llm=args.with_llm,
        llm_model=args.llm_model,
    )
    return 0
