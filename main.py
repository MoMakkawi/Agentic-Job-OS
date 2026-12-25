"""Agentic Job OS — thin CLI entrypoint.

Preferred subcommand usage:
    python main.py scrape --source all
    python main.py clean --dry-run
    python main.py profile init --cv data/cv/MAKKAWI_Mohamad_CV_.pdf
    python main.py score --prescore-only
    python main.py score --top 40
    python main.py draft
    python main.py track status
    python main.py track export
"""

from __future__ import annotations

from cli.app import main as _cli_main
from layers.scoring.heuristic import score_job
from layers.scoring.service import run_legacy_scoring
from layers.scraping.service import SCRAPERS
from shared.db import JobStorage
from shared.models import RunStats, SearchConfig


def _run_scoring(config: SearchConfig, storage: JobStorage, stats: RunStats) -> None:
    """Thin compatibility hook delegating to Layer 2b scoring service."""
    run_legacy_scoring(config, storage, stats, scorer=score_job)


def main(argv: list[str] | None = None) -> int:
    return _cli_main(argv, scrapers_registry=SCRAPERS, post_score_hook=_run_scoring)


if __name__ == "__main__":
    raise SystemExit(main())
