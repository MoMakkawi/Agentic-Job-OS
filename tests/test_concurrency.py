"""Unit and integration tests for multi-factor auto-concurrency and AIMD adaptation."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml

from conftest import make_job as _make_job
from core.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
    parse_concurrency_setting,
)
from core.models import JobStatus, load_config
from core.storage import JobStorage
from scrapers.base import run_parallel_detail_fetch


def test_parse_concurrency_setting():
    assert parse_concurrency_setting(None) == "auto"
    assert parse_concurrency_setting("") == "auto"
    assert parse_concurrency_setting("auto") == "auto"
    assert parse_concurrency_setting("  AUTO  ") == "auto"
    assert parse_concurrency_setting(4) == 4
    assert parse_concurrency_setting("6") == 6

    for bad in (0, -2, "0", "fast", True, False):
        with pytest.raises(ValueError):
            parse_concurrency_setting(bad)


def test_compute_concurrency_plan_factors():
    # CPU count & host profile caps
    multi = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=1,
        cpu_count=16,
    )
    assert multi.mode == "auto"
    assert multi.adaptive is True
    assert multi.max_workers == 10
    assert multi.initial_workers < multi.max_workers

    html_low_cpu = compute_concurrency_plan(
        "auto",
        source_profile="single_host_html",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        active_sources=1,
        cpu_count=2,
    )
    assert html_low_cpu.max_workers == 2

    # Polite delay (Little's Law) rate cap reduces max workers when delay is tiny
    api_fast_delay = compute_concurrency_plan(
        "auto",
        source_profile="single_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=1,
        cpu_count=16,
    )
    api_normal_delay = compute_concurrency_plan(
        "auto",
        source_profile="single_host_api",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        active_sources=1,
        cpu_count=16,
    )
    assert api_fast_delay.max_workers < api_normal_delay.max_workers

    # Co-running sources share process thread budget
    single_src = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=1,
        cpu_count=4,
    )
    four_srcs = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=4,
        cpu_count=4,
    )
    assert four_srcs.max_workers <= single_src.max_workers
    assert four_srcs.max_workers == 2

    # Workload & jobs_limit clamping
    clamped = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        item_count=3,
        jobs_limit=2,
        cpu_count=16,
    )
    assert clamped.max_workers == 2
    assert clamped.initial_workers == 2

    # Fixed mode disables adaptive scaling and honors safety caps
    fixed_search = compute_concurrency_plan(
        10,
        source_profile="search_html",
        cpu_count=16,
    )
    assert fixed_search.mode == "fixed"
    assert fixed_search.adaptive is False
    assert fixed_search.max_workers == 3
    assert fixed_search.initial_workers == 3


def test_adaptive_controller_aimd_scale_up_error_and_latency_backoff():
    plan = compute_concurrency_plan(
        "auto",
        source_profile="single_host_api",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        cpu_count=16,
    )
    logs: list[str] = []
    ctrl = AdaptiveConcurrencyController(
        plan, log_fn=logs.append, source_label="test", ewma_alpha=0.5
    )
    start = ctrl.current_limit
    assert start < ctrl.max_limit

    # Additive increase on healthy streak
    for _ in range(max(4, start * 2)):
        assert ctrl.acquire() is True
        ctrl.release(0.2, success=True)
    assert ctrl.current_limit == start + 1
    assert any("scaling up" in m for m in logs)

    # Multiplicative decrease on transient error
    before_err = ctrl.current_limit
    assert ctrl.acquire() is True
    ctrl.release(0.2, success=False)
    assert ctrl.current_limit == max(1, before_err // 2)
    assert any("transient error" in m for m in logs)

    # Scale back up so latency spike can back off
    while ctrl.current_limit < 2:
        assert ctrl.acquire() is True
        ctrl.release(0.2, success=True)
    before_lat = ctrl.current_limit
    # Push EWMA well above baseline 0.2s
    for _ in range(4):
        assert ctrl.acquire() is True
        ctrl.release(3.0, success=True)
    assert ctrl.current_limit < before_lat
    assert any("latency spike" in m for m in logs)

    # acquire() wakes immediately on stop_event
    held = []
    for _ in range(ctrl.current_limit):
        assert ctrl.acquire() is True
        held.append(1)
    ev = threading.Event()
    timer = threading.Timer(0.05, ev.set)
    timer.start()
    t0 = time.perf_counter()
    try:
        assert ctrl.acquire(stop_event=ev) is False
    finally:
        timer.cancel()
        for _ in held:
            ctrl.release_cancelled()
    assert (time.perf_counter() - t0) < 0.3


def test_run_parallel_detail_fetch_with_adaptive_controller():
    plan = compute_concurrency_plan(
        "auto",
        source_profile="single_host_api",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        cpu_count=12,
        item_count=10,
    )
    ctrl = AdaptiveConcurrencyController(plan, log_fn=lambda _: None, source_label="test")

    class _DummyClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    items = [f"job-{i}" for i in range(10)]
    calls = {"n": 0}
    lock = threading.Lock()

    def _process(client, idx, total, item):
        with lock:
            calls["n"] += 1
            n = calls["n"]
        if n == 2:
            raise RuntimeError("transient glitch")
        return _make_job(
            url=f"https://www.jobteaser.com/fr/job-offers/{item}",
            job_id=item,
            title=f"PM {item}",
        )

    offers = run_parallel_detail_fetch(
        items,
        concurrency="auto",
        jobs_limit=0,
        client_factory=_DummyClient,
        process_item=_process,
        controller=ctrl,
        log_fn=lambda _: None,
        source_label="test",
    )
    assert len(offers) == 9
    assert ctrl.ewma_latency is not None


def test_load_config_and_cli_auto_concurrency(tmp_path: Path, monkeypatch):
    import main as main_mod

    repo_cfg = load_config(Path(__file__).resolve().parent.parent / "config.yaml")
    assert repo_cfg.scraper.concurrency == "auto"

    db_path = tmp_path / "jobs.db"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork", "jobteaser"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "scraper": {"concurrency": "auto", "parallel_sources": True},
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "jobs_tracker.xlsx"),
                    "csv_path": str(tmp_path / "jobs_tracker.csv"),
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    observed: list[tuple[int | str, int, bool]] = []

    def _make_fake(src_name: str):
        class _Fake:
            def configure_incremental(self, known_described_urls=None, on_offer=None):
                pass

            def scrape(self, config, **kwargs):
                observed.append(
                    (
                        config.scraper.concurrency,
                        config.scraper.active_sources_count,
                        config.scraper.parallel_sources,
                    )
                )
                return []

        return _Fake

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _make_fake("hellowork"))
    monkeypatch.setitem(main_mod.SCRAPERS, "jobteaser", _make_fake("jobteaser"))

    assert main_mod.main(["--config", str(cfg_path), "--catch-only"]) == 0
    assert observed == [("auto", 2, True), ("auto", 2, True)]

    observed.clear()
    assert main_mod.main(["--config", str(cfg_path), "--catch-only", "--workers", "3"]) == 0
    assert observed == [(3, 2, True), (3, 2, True)]

    observed.clear()
    assert main_mod.main(["--config", str(cfg_path), "--catch-only", "--sequential"]) == 0
    assert observed == [(1, 1, False), (1, 1, False)]

    assert main_mod.main(["--config", str(cfg_path), "--catch-only", "--workers", "invalid"]) == 2
