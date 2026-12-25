"""CLI command: `python main.py stop` (graceful/forced stop & active run inspection)."""

from __future__ import annotations

import argparse
from pathlib import Path

from shared.control import list_active_runs, send_stop_command


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    p = subparsers.add_parser(
        "stop",
        help="Stop any currently running Agentic Job OS command cleanly (or with --force).",
    )
    p.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Force-terminate active run(s) if they do not exit cleanly.",
    )
    p.add_argument(
        "--list",
        "--status",
        dest="list_runs",
        action="store_true",
        help="List currently running commands without stopping them.",
    )
    p.add_argument(
        "--wait",
        type=float,
        default=5.0,
        help="Seconds to wait for active run(s) to exit cleanly (default: 5.0).",
    )
    p.add_argument(
        "--no-wait",
        action="store_true",
        help="Send the stop signal and return immediately (alias for --wait 0).",
    )
    p.add_argument(
        "--runtime-dir",
        default=None,
        help=argparse.SUPPRESS,
    )
    p.set_defaults(handler=handle)


def handle(args: argparse.Namespace) -> int:
    rt_dir = Path(args.runtime_dir) if args.runtime_dir else None
    if args.list_runs:
        runs = list_active_runs(rt_dir, prune_stale=True)
        if not runs:
            print("[stop] No active Agentic Job OS runs found.")
            return 0
        print(f"\n=== ACTIVE RUNS ({len(runs)}) ===")
        for run in runs:
            print(f"  - PID {run.pid:<7} | {run.command:<22} | started={run.started_at}")
        print("============================\n")
        return 0

    wait_sec = 0.0 if args.no_wait else max(0.0, float(args.wait))
    reason = "terminal command (python main.py stop --force)" if args.force else "terminal command (python main.py stop)"
    res = send_stop_command(
        runtime_dir=rt_dir,
        force=bool(args.force),
        wait_sec=wait_sec,
        reason=reason,
    )
    signaled = res["signaled"]
    if not signaled:
        print("[stop] No active Agentic Job OS runs found.")
        return 0

    for item in signaled:
        print(f"[stop] Sent {'FORCE ' if args.force else ''}stop signal to PID {item['pid']} ({item['command']}).")
    for item in res["stopped"]:
        print(f"[stop] PID {item['pid']} ({item['command']}) stopped cleanly.")
    for item in res["terminated"]:
        print(f"[stop] PID {item['pid']} ({item['command']}) force-terminated.")
    for item in res["still_running"]:
        print(
            f"[stop] PID {item['pid']} ({item['command']}) is still shutting down. "
            "Re-run with `python main.py stop --force` if it is stuck."
        )
    return 0
