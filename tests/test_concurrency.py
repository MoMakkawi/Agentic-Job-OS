"""Unit and integration tests for multi-factor auto-concurrency and AIMD adaptation."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
import yaml

from conftest import make_job as _make_job
from layers.scraping.utils.concurrency import (
    AdaptiveConcurrencyController,
    compute_concurrency_plan,
    parse_concurrency_setting,
)
from shared.models import JobStatus, load_config
from shared.db import JobStorage
from layers.scraping.base import run_parallel_detail_fetch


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
    assert multi.max_workers == 16
    assert multi.initial_workers < multi.max_workers

    html_low_cpu = compute_concurrency_plan(
        "auto",
        source_profile="single_host_html",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        active_sources=1,
        cpu_count=2,
    )
    assert html_low_cpu.max_workers == 3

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

    # Co-running sources share process thread budget (I/O-bound: 6 * cpus)
    single_src = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=1,
        cpu_count=4,
    )
    many_srcs = compute_concurrency_plan(
        "auto",
        source_profile="multi_host_api",
        min_delay_sec=0.0,
        max_delay_sec=0.0,
        active_sources=8,
        cpu_count=4,
    )
    assert many_srcs.max_workers <= single_src.max_workers
    assert many_srcs.max_workers == 3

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
    assert fixed_search.max_workers == 6
    assert fixed_search.initial_workers == 6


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

    repo_cfg = load_config(Path(__file__).resolve().parent.parent / "config" / "app.yaml")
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


def test_aimd_ignores_polite_delay_and_scales_up():
    """Regression test: ScraplingHttpClient polite sleep must NOT trigger latency-spike backoff."""
    from layers.scraping.base import ScraplingHttpClient

    class _Resp:
        status = 200
        html_content = "<html><body>ok</body></html>"
        body = b"<html><body>ok</body></html>"

    class _FastSessionCM:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            time.sleep(0.01)
            return _Resp()

    plan = compute_concurrency_plan(
        "auto",
        source_profile="single_host_html",
        min_delay_sec=1.5,
        max_delay_sec=3.0,
        cpu_count=12,
        item_count=10,
    )
    logs: list[str] = []
    ctrl = AdaptiveConcurrencyController(
        plan, log_fn=logs.append, source_label="delay-test", ewma_alpha=0.5
    )
    initial = ctrl.current_limit

    def _sleep_delay(low, high):
        time.sleep(0.06)
        return 0.06

    def _client_factory():
        return ScraplingHttpClient(
            session_factory=_FastSessionCM,
            headers={},
            timeout_sec=5.0,
            min_delay_sec=1.5,
            max_delay_sec=3.0,
            delay_fn=_sleep_delay,
            log_fn=lambda _: None,
            source_label="delay-test",
        )

    items = [f"item-{i}" for i in range(10)]

    def _process(client, idx, total, item):
        client.get(f"https://example.com/{item}")
        return _make_job(
            url=f"https://www.jobteaser.com/fr/job-offers/{item}",
            job_id=item,
            title=f"PM {item}",
        )

    offers = run_parallel_detail_fetch(
        items,
        concurrency="auto",
        jobs_limit=0,
        client_factory=_client_factory,
        process_item=_process,
        controller=ctrl,
        log_fn=lambda _: None,
        source_label="delay-test",
    )
    assert len(offers) == 10
    assert not any("latency spike" in m for m in logs)
    assert ctrl.current_limit >= initial
    assert ctrl.ewma_latency is not None and ctrl.ewma_latency < 0.05


def test_host_rate_limiter_and_registry():
    from layers.scraping.utils.concurrency import HostRateLimiter, HostRateLimiterRegistry

    # Zero interval returns immediately
    noop = HostRateLimiter(0.0)
    assert noop.wait() == 0.0

    # Slot reservation staggers concurrent callers
    limiter = HostRateLimiter(0.05, jitter_ratio=0.0)
    timestamps: list[float] = []
    lock = threading.Lock()

    def _caller():
        limiter.wait()
        with lock:
            timestamps.append(time.monotonic())

    threads = [threading.Thread(target=_caller) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    timestamps.sort()
    assert timestamps[-1] - timestamps[0] >= 0.08

    # Interruptible wait wakes promptly on stop_event
    ev = threading.Event()
    slow = HostRateLimiter(5.0, jitter_ratio=0.0)
    slow.wait()  # consumes immediate slot
    timer = threading.Timer(0.05, ev.set)
    timer.start()
    t0 = time.perf_counter()
    try:
        slow.wait(stop_event=ev)
    finally:
        timer.cancel()
    assert (time.perf_counter() - t0) < 0.3

    # Backoff raises interval and sustained successes decay it
    limiter.backoff(factor=2.0)
    assert limiter.current_interval == pytest.approx(0.10)
    for _ in range(5):
        limiter.on_success()
    assert limiter.current_interval < 0.10

    # Registry keys by (host, profile)
    reg = HostRateLimiterRegistry()
    l1 = reg.for_url(
        "https://example.com/a", profile="single_host_html", min_delay_sec=1.0, max_delay_sec=2.0
    )
    l2 = reg.for_url(
        "https://example.com/b", profile="single_host_html", min_delay_sec=1.0, max_delay_sec=2.0
    )
    l3 = reg.for_url(
        "https://other.com/a", profile="single_host_html", min_delay_sec=1.0, max_delay_sec=2.0
    )
    assert l1 is l2
    assert l1 is not l3
    assert l1.current_interval >= 1.5


def test_compiled_filters_parity_and_mutation_safety():
    from layers.cleaning.filters import JobFilters, filter_listing_candidate
    from layers.scraping.utils.geo import is_entry_level_title, keyword_matches_text

    filters = JobFilters(
        keywords=["Product Manager", "Chef de projet", "PMO", "Transformation digitale"],
        contract_types=["CDI", "CDD"],
        france_only=True,
        exclude_title_terms=["senior", "lead", "directeur"],
        exclude_description_terms=["clearance required", "allemand courant"],
        exclude_companies=["BlockedCo"],
        required_locations=["Paris", "Lyon"],
    )

    samples = [
        ("Junior Product Manager", "Paris"),
        ("Chef de projet Transformation Digitale", "Lyon"),
        ("Senior Product Manager", "Paris"),
        ("PMO Analyst", "Marseille"),
        ("Backend Engineer", "Paris"),
    ]
    for title, loc in samples:
        expected_kw = any(keyword_matches_text(kw, title) for kw in filters.keywords)
        assert filters.matches_keywords(title) is expected_kw
        assert filters.is_entry_level_title(title) is is_entry_level_title(
            title, filters.exclude_title_terms
        )
        d = filter_listing_candidate(title=title, location=loc, contract_type="CDI", filters=filters)
        if title == "Junior Product Manager":
            assert d.keep is True
        elif title == "Senior Product Manager":
            assert d.keep is False

    # Mutating list in-place invalidates cache automatically
    filters.keywords.append("BizOps")
    assert filters.matches_keywords("Associate BizOps Paris") is True
    assert filters.matches_keywords("Unrelated Role") is False


def test_dedup_index_uses_rapidfuzz_and_prenormalized_storage():
    from layers.scraping.utils.dedup import DedupIndex, _rapidfuzz_fuzz

    assert _rapidfuzz_fuzz is not None
    desc = "Join our Paris Product team to own roadmap discovery, SQL metrics, and Agile sprints."
    idx = DedupIndex([_make_job(url="https://example.com/1", company="Acme", description=desc)])
    stored_desc = idx._by_company["acme"][0][1]
    assert stored_desc == stored_desc.lower()
    assert "," not in stored_desc

    res = idx.check(
        _make_job(
            url="https://example.com/2",
            company="Acme",
            title="Different Title",
            location="Lyon",
            description=desc.replace("Agile sprints", "scrum sprints"),
        ),
        fuzzy_threshold=0.85,
    )
    assert res.is_duplicate is True
    assert res.layer == "fuzzy"


def test_storage_session_batch_and_reset_safety(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    storage = JobStorage(db_path)

    with storage.session():
        with storage.batch_transaction():
            for i in range(10):
                assert storage.insert_job(
                    _make_job(url=f"https://example.com/job/{i}", job_id=f"j-{i}")
                )
        assert len(storage.get_all_jobs()) == 10

    # After session exit, DB handle is closed so reset_database can unlink cleanly on Windows.
    backup = JobStorage.reset_database(db_path, backup_dir=tmp_path / "backups")
    assert backup is not None and backup.exists()
    assert not db_path.exists()
    assert len(JobStorage(backup).get_all_jobs()) == 10


def test_main_async_writer_and_optional_export_flags(tmp_path: Path, monkeypatch):
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(xlsx_path),
                    "csv_path": str(csv_path),
                    "export_tracker": False,
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    class _FakeStreamScraper:
        def __init__(self):
            self._on_offer = None

        def configure_incremental(self, known_described_urls=None, on_offer=None):
            self._on_offer = on_offer

        def scrape(self, config, **kwargs):
            out = []
            for i in range(15):
                j = _make_job(
                    url=f"https://example.com/hw/{i}",
                    job_id=f"hw-{i}",
                    title=f"Junior PM {i}",
                    company=f"StreamCo {i}",
                )
                out.append(j)
                if self._on_offer is not None:
                    self._on_offer(j)
            return out

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _FakeStreamScraper)

    # export_tracker: false skips .xlsx/.csv creation
    assert main_mod.main(["--config", str(cfg_path), "--catch-only"]) == 0
    assert len(JobStorage(db_path).get_all_jobs()) == 15
    assert not xlsx_path.exists()
    assert not csv_path.exists()

    # --export-tracker overrides config and creates both files
    assert main_mod.main(["--config", str(cfg_path), "--skip-scrape", "--catch-only", "--export-tracker"]) == 0
    assert xlsx_path.exists()
    assert csv_path.exists()


def test_hellowork_streaming_stops_stage_a_early_on_max_jobs(monkeypatch):
    import layers.scraping.boards.hellowork as hw_mod
    from shared.models import ScraperSettings, SearchConfig
    from layers.scraping.boards.hellowork import HelloWorkScraper

    class _Resp:
        def __init__(self, status: int, body: str):
            self.status = status
            self.html_content = body
            self.body = body.encode("utf-8")

    search_calls = {"n": 0}
    lock = threading.Lock()

    class _FakeSession:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            if "recherche.html" in url:
                with lock:
                    search_calls["n"] += 1
                    idx = search_calls["n"]
                return _Resp(
                    200,
                    f'<ul><li data-id-storage-target="item" data-id-storage-item-id="{idx}">'
                    f'<a data-cy="offerTitle" href="/fr-fr/emplois/{idx}.html" title="Junior PM {idx} - Co{idx}">'
                    f'<h3><span>Junior PM {idx}</span><span>Co{idx}</span></h3></a>'
                    f'<div data-cy="localisationCard">Paris - 75</div>'
                    f'<div data-cy="contractCard">CDI</div></li></ul>',
                )
            return _Resp(
                200,
                '<html><head><script type="application/ld+json">{'
                '"@type":"JobPosting","title":"Junior PM","directApply":true,'
                '"hiringOrganization":{"name":"Co"},'
                '"jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris","postalCode":"75001"}},'
                '"description":"<p>Mission junior produit à Paris.</p>"'
                '}</script></head><body><ul><li>Exp. 0 à 1 an</li></ul></body></html>',
            )

    monkeypatch.setattr(hw_mod, "FetcherSession", _FakeSession)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=[f"PM {i}" for i in range(20)],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
        scraper=ScraperSettings(concurrency=2),
    )
    offers = HelloWorkScraper(logger=lambda _: None).scrape(cfg, max_pages=1, max_jobs=2)
    assert len(offers) == 2
    assert search_calls["n"] < 20


def test_parallel_stationf_algolia_and_eightfold_pagination(monkeypatch):
    import json
    import layers.scraping.boards.stationf as sf_mod
    from shared.models import ScraperSettings, SearchConfig
    from layers.scraping.companies.adapters.eightfold import EightfoldCompanyScraper
    from layers.scraping.companies.models import CompanyMeta
    from layers.scraping.boards.stationf import StationFScraper

    # 1. Station F parallel Algolia pagination across 4 pages
    search_html = (
        '<input id="algolia_api_key" value="k" />'
        '<script>algoliaAppId: "SFAPP"; algoliaIndexSuffix: "prod";</script>'
    )
    sf_active = {"cur": 0, "max": 0}
    sf_lock = threading.Lock()

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    class _FakeSfFetcher:
        @staticmethod
        def get(url, **kwargs):
            return _Resp(200, search_html.encode("utf-8"))

        @staticmethod
        def post(url, json=None, **kwargs):
            import json as _json

            p = (json or {}).get("page", 0)
            if p > 0:
                with sf_lock:
                    sf_active["cur"] += 1
                    sf_active["max"] = max(sf_active["max"], sf_active["cur"])
                time.sleep(0.05)
                with sf_lock:
                    sf_active["cur"] -= 1
            payload = {
                "nbPages": 4,
                "hits": [
                    {
                        "objectID": str(p),
                        "reference": f"REF{p}",
                        "name": f"Product Manager {p}",
                        "slug": f"pm-{p}",
                        "language": "en",
                        "contract_type": "FULL_TIME",
                        "published_at": "2026-12-22T09:00:00Z",
                        "experience_level_minimum": 1,
                        "office": {"city": "Paris", "country_code": "FR", "country": "France"},
                        "organization": {"name": f"Co{p}", "slug": f"co{p}"},
                    }
                ],
            }
            return _Resp(200, _json.dumps(payload).encode("utf-8"))

    class _FakeSfSession:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            html = (
                '<html><head><script type="application/ld+json">'
                '{"@type":"JobPosting","title":"Product Manager","employmentType":"FULL_TIME",'
                '"hiringOrganization":{"name":"Co"},"jobLocation":{"address":{"addressLocality":"Paris","addressCountry":"FR"}},'
                '"description":"<p>Product Manager role in Paris, France. Full description with SQL and Agile.</p>"}'
                '</script></head><body><div class="job-description">'
                'Product Manager role in Paris, France. Full description with SQL and Agile.'
                '</div></body></html>'
            )
            return _Resp(200, html.encode("utf-8"))

    monkeypatch.setattr(sf_mod, "Fetcher", _FakeSfFetcher)
    monkeypatch.setattr(sf_mod, "FetcherSession", _FakeSfSession)
    monkeypatch.setattr(StationFScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    sf_offers = StationFScraper(logger=lambda _: None).scrape(
        SearchConfig(
            keywords=["Product Manager"],
            contract_types=["CDI"],
            france_only=True,
            entry_level_only=True,
            scraper=ScraperSettings(concurrency=4, min_delay_sec=0.0, max_delay_sec=0.0),
        ),
        max_pages=4,
    )
    assert len(sf_offers) == 4
    assert sf_active["max"] >= 2

    # 2. Eightfold parallel pagination across 4 pages (total=4, step=1)
    ef_active = {"cur": 0, "max": 0}
    ef_lock = threading.Lock()

    class _FakeEfClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get_json(self, url):
            start_val = int(url.split("start=")[1].split("&")[0])
            if start_val > 0:
                with ef_lock:
                    ef_active["cur"] += 1
                    ef_active["max"] = max(ef_active["max"], ef_active["cur"])
                time.sleep(0.05)
                with ef_lock:
                    ef_active["cur"] -= 1
            return {
                "count": 4,
                "positions": [
                    {
                        "id": 100 + start_val,
                        "name": f"Product Manager {start_val}",
                        "location": "Paris,France",
                        "canonicalPositionUrl": f"https://ef.example/careers/job/{100 + start_val}",
                    }
                ],
            }

    class _TestEightfold(EightfoldCompanyScraper):
        meta = CompanyMeta(
            slug="ef",
            name="EF",
            careers_url="https://ef.example/careers",
            adapter="eightfold",
            base_url="https://ef.example",
            domain="ef.example",
        )

        def _create_http_client(self, config, *, log_fn, stop_event=None):
            return _FakeEfClient()

    ef_cfg = SearchConfig(
        scraper=ScraperSettings(concurrency=4, min_delay_sec=0.0, max_delay_sec=0.0)
    )
    listings = list(_TestEightfold().iter_listings(_FakeEfClient(), ef_cfg, log_fn=lambda _: None))
    assert [l.external_id for l in listings] == ["100", "101", "102", "103"]
    assert ef_active["max"] >= 2


def test_parallel_run_scoring(tmp_path: Path, monkeypatch):
    import main as main_mod
    from shared.models import RunStats, SearchConfig, ScraperSettings

    db_path = tmp_path / "jobs.db"
    cv_path = tmp_path / "cv.md"
    cv_path.write_text("Junior Product Manager, SQL, Paris.", encoding="utf-8")
    storage = JobStorage(db_path)
    for i in range(6):
        storage.insert_job(
            _make_job(
                url=f"https://example.com/score/{i}",
                job_id=f"s-{i}",
                title=f"Junior PM {i}",
                description="A detailed job description for a Junior Product Manager role in Paris.",
            )
        )

    active = {"cur": 0, "max": 0}
    lock = threading.Lock()

    def _fake_score(job, cv_text, config):
        with lock:
            active["cur"] += 1
            active["max"] = max(active["max"], active["cur"])
        time.sleep(0.04)
        with lock:
            active["cur"] -= 1
        return 80, "Strong match. Minor gap."

    import layers.scoring.service as scoring_svc_mod

    monkeypatch.setattr(scoring_svc_mod, "resolve_llm_provider", lambda cfg: "gemini")
    monkeypatch.setattr(main_mod, "score_job", _fake_score)

    cfg = SearchConfig(
        cv_path=str(cv_path),
        min_match_score=70,
        scraper=ScraperSettings(concurrency=4),
    )
    stats = RunStats()
    with storage.session():
        main_mod._run_scoring(cfg, storage, stats)

    assert stats.shortlisted == 6
    assert active["max"] >= 2
    assert all(j.status == JobStatus.SHORTLISTED.value for j in storage.get_all_jobs())
