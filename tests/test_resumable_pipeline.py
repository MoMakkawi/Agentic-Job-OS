"""Tests for crash-proof resumable pipeline, URL outcome cache, and NetworkGuard."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from conftest import make_job as _make_job
from layers.scraping.utils.checkpoint import NetworkGuard, RunCheckpoint, is_network_exception
from shared.models import ATSBoardConfig, ScraperSettings, SearchConfig
from shared.db import JobStorage
from layers.scraping.base import NetworkOfflineError, ScraplingHttpClient


def test_url_cache_ttl_and_outcome_filtering(tmp_path: Path):
    storage = JobStorage(tmp_path / "jobs.db")
    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

    storage.record_url_outcome(
        "https://example.com/filtered-fresh",
        "jobteaser",
        "FILTERED",
        reason="senior",
        checked_at=(now - timedelta(days=3)).isoformat(),
    )
    storage.record_url_outcome(
        "https://example.com/not-found-fresh",
        "wttj",
        "NOT_FOUND",
        reason="HTTP 404",
        checked_at=(now - timedelta(days=1)).isoformat(),
    )
    storage.record_url_outcome(
        "https://example.com/filtered-expired",
        "jobteaser",
        "FILTERED",
        reason="old",
        checked_at=(now - timedelta(days=20)).isoformat(),
    )
    storage.record_url_outcome(
        "https://example.com/error-retry",
        "hellowork",
        "ERROR",
        reason="timeout",
        checked_at=now.isoformat(),
    )
    # Re-recording increments hits
    storage.record_url_outcome(
        "https://example.com/filtered-fresh",
        "jobteaser",
        "FILTERED",
        reason="senior",
        checked_at=(now - timedelta(days=1)).isoformat(),
    )

    skip = storage.get_cached_skip_urls(ttl_days=14, now=now)
    assert skip == {
        "https://example.com/filtered-fresh",
        "https://example.com/not-found-fresh",
    }
    assert storage.get_cached_skip_urls(ttl_days=0, now=now) == set()
    counts = storage.get_url_cache_counts()
    assert counts["FILTERED"] == 2
    assert counts["NOT_FOUND"] == 1
    assert counts["ERROR"] == 1


def test_network_guard_site_error_vs_outage_recovery_and_timeout():
    assert is_network_exception(ConnectionError("RemoteDisconnected")) is True
    assert is_network_exception(RuntimeError("curl: (6) Could not resolve host")) is True
    assert is_network_exception(ValueError("bad json")) is False

    # 1. Single-site error (internet probe returns True) -> "site_error"
    logs: list[str] = []
    guard_up = NetworkGuard(
        offline_wait_sec=1.0,
        poll_interval_sec=0.02,
        probe_fn=lambda: True,
        log_fn=logs.append,
    )
    assert guard_up.handle_connection_error(ConnectionError("reset"), "hw") == "site_error"
    assert guard_up.outage_events == 0

    # 2. Real outage that recovers on 3rd probe -> "recovered"
    probes = {"n": 0}

    def _flaky_probe() -> bool:
        probes["n"] += 1
        return probes["n"] >= 3

    guard_recover = NetworkGuard(
        offline_wait_sec=2.0,
        poll_interval_sec=0.02,
        probe_fn=_flaky_probe,
        log_fn=logs.append,
    )
    assert guard_recover.handle_connection_error(ConnectionError("no network"), "jt") == "recovered"
    assert guard_recover.outage_events == 1
    assert guard_recover.offline_aborted is False

    # 3. Real outage that stays offline -> "offline_timeout"
    guard_down = NetworkGuard(
        offline_wait_sec=0.06,
        poll_interval_sec=0.02,
        probe_fn=lambda: False,
        log_fn=logs.append,
    )
    assert guard_down.handle_connection_error(ConnectionError("no network"), "sf") == "offline_timeout"
    assert guard_down.offline_aborted is True
    assert guard_down.wait_if_offline() is False


def test_scrapling_client_recovers_after_internet_drop():
    class _Resp:
        status = 200
        html_content = "<html><body>ok</body></html>"
        body = b"<html><body>ok</body></html>"

    attempts = {"n": 0}

    class _Session:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise ConnectionError("Could not resolve host")
            return _Resp()

    probes = {"n": 0}

    def _probe():
        probes["n"] += 1
        return probes["n"] >= 2

    guard = NetworkGuard(
        offline_wait_sec=2.0,
        poll_interval_sec=0.01,
        probe_fn=_probe,
        log_fn=lambda _: None,
    )
    with ScraplingHttpClient(
        session_factory=_Session,
        headers={},
        timeout_sec=5.0,
        delay_fn=lambda *a: 0.0,
        log_fn=lambda _: None,
        source_label="test",
        network_guard=guard,
    ) as client:
        assert "ok" in client.get("https://example.com/1")
    assert attempts["n"] == 2
    assert guard.outage_events == 1


def test_scrapling_client_raises_network_offline_error_when_timeout():
    class _DeadSession:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            raise ConnectionError("Network is unreachable")

    guard = NetworkGuard(
        offline_wait_sec=0.0,
        poll_interval_sec=0.01,
        probe_fn=lambda: False,
        log_fn=lambda _: None,
    )
    with ScraplingHttpClient(
        session_factory=_DeadSession,
        headers={},
        timeout_sec=5.0,
        delay_fn=lambda *a: 0.0,
        log_fn=lambda _: None,
        source_label="test",
        network_guard=guard,
    ) as client:
        with pytest.raises(NetworkOfflineError):
            client.get("https://example.com/1")


def test_jobteaser_resume_skips_stage_a_and_uses_url_cache(tmp_path: Path, monkeypatch):
    import layers.scraping.boards.jobteaser as jt_mod
    from layers.scraping.boards.jobteaser import JobTeaserScraper

    storage = JobStorage(tmp_path / "jobs.db")
    storage.create_scrape_session("sess-jt", ["jobteaser"])
    cp = RunCheckpoint(storage, "sess-jt")

    sitemap_index = b"""<?xml version="1.0" encoding="UTF-8"?>
    <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <sitemap><loc>https://assets-cf.jobteaser.com/sitemaps/job_ads_sitemap_1.xml.gz</loc></sitemap>
    </sitemapindex>"""
    sitemap_shard = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-co1-product-manager-cdi-paris</loc>
        <lastmod>2026-12-20T10:00:00+01:00</lastmod>
      </url>
      <url>
        <loc>https://www.jobteaser.com/fr/job-offers/22222222-2222-2222-2222-222222222222-co2-product-manager-cdi-lyon</loc>
        <lastmod>2026-12-19T10:00:00+01:00</lastmod>
      </url>
    </urlset>"""
    senior_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"Product Manager",
      "hiringOrganization":{"name":"Co1"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris"}},
      "employmentType":"CDI",
      "description":"<p>Requires 8+ years of leadership experience.</p>"
    }</script></head><body></body></html>"""
    good_html = """<html><head><script type="application/ld+json">{
      "@type":"JobPosting","title":"Junior Product Manager",
      "hiringOrganization":{"name":"Co2"},
      "jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Lyon"}},
      "employmentType":"CDI",
      "description":"<p>Great junior Product Manager role in Lyon (1-2 years).</p>"
    }</script></head><body></body></html>"""

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self.body = body
            self.html_content = body.decode("utf-8", errors="replace")

    sitemap_calls = {"n": 0}

    class _FakeFetcher:
        @staticmethod
        def get(u, **kwargs):
            sitemap_calls["n"] += 1
            return _Resp(200, sitemap_index if u.endswith("sitemap.xml") else sitemap_shard)

    detail_calls: list[str] = []

    class _Run1Session:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u):
            detail_calls.append(u)
            if "11111111" in u:
                return _Resp(200, senior_html.encode("utf-8"))
            raise ConnectionError("Internet dropped")

    guard1 = NetworkGuard(offline_wait_sec=0.0, probe_fn=lambda: False, log_fn=lambda _: None)
    monkeypatch.setattr(jt_mod, "Fetcher", _FakeFetcher)
    monkeypatch.setattr(jt_mod, "FetcherSession", _Run1Session)
    monkeypatch.setattr(JobTeaserScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    cfg = SearchConfig(
        keywords=["Product Manager"],
        contract_types=["CDI"],
        france_only=True,
        entry_level_only=True,
        max_years_required=3,
        scraper=ScraperSettings(concurrency=1, network_guard=guard1),
    )

    s1 = JobTeaserScraper(logger=lambda _: None)
    s1.configure_incremental(checkpoint=cp)
    with pytest.raises(NetworkOfflineError):
        s1.scrape(cfg, max_pages=1)

    assert sitemap_calls["n"] == 2
    assert storage.get_url_cache_counts().get("FILTERED") == 1
    assert len(cp.load_pending_candidates("jobteaser")) == 1

    # Run 2 resumes: 0 sitemap calls, only fetches 22222222!
    sitemap_calls["n"] = 0
    detail_calls.clear()

    class _Run2Session:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u):
            detail_calls.append(u)
            return _Resp(200, good_html.encode("utf-8"))

    cfg.scraper.network_guard = None
    monkeypatch.setattr(jt_mod, "FetcherSession", _Run2Session)
    s2 = JobTeaserScraper(logger=lambda _: None)
    s2.configure_incremental(
        cached_skip_urls=storage.get_cached_skip_urls(14),
        checkpoint=cp,
    )
    offers = s2.scrape(cfg, max_pages=1)
    assert sitemap_calls["n"] == 0
    assert len(detail_calls) == 1
    assert "22222222" in detail_calls[0]
    assert len(offers) == 1
    assert offers[0].company == "Co2"
    assert cp.load_pending_candidates("jobteaser") == []


def test_hellowork_keyword_level_resume(tmp_path: Path, monkeypatch):
    import layers.scraping.boards.hellowork as hw_mod
    from layers.scraping.boards.hellowork import HelloWorkScraper

    storage = JobStorage(tmp_path / "jobs.db")
    storage.create_scrape_session("sess-hw", ["hellowork"])
    cp = RunCheckpoint(storage, "sess-hw")
    cp.mark_unit_done("hellowork", "kw:PMO")

    searched_urls: list[str] = []

    class _Resp:
        def __init__(self, status: int, body: str):
            self.status = status
            self.html_content = body
            self.body = body.encode("utf-8")

    class _Session:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, u):
            searched_urls.append(u)
            if "recherche.html" in u:
                return _Resp(
                    200,
                    '<ul><li data-id-storage-target="item" data-id-storage-item-id="55">'
                    '<a data-cy="offerTitle" href="/fr-fr/emplois/55.html" title="Junior Product Manager - Beta">'
                    '<h3><span>Junior Product Manager</span><span>Beta</span></h3></a>'
                    '<div data-cy="localisationCard">Paris - 75</div>'
                    '<div data-cy="contractCard">CDI</div></li></ul>',
                )
            return _Resp(
                200,
                '<html><head><script type="application/ld+json">{'
                '"@type":"JobPosting","title":"Junior Product Manager","directApply":true,'
                '"hiringOrganization":{"name":"Beta"},'
                '"jobLocation":{"address":{"addressCountry":"FR","addressLocality":"Paris"}},'
                '"description":"<p>Mission junior produit à Paris.</p>"'
                '}</script></head><body><ul><li>Exp. 0 à 1 an</li></ul></body></html>',
            )

    monkeypatch.setattr(hw_mod, "FetcherSession", _Session)
    monkeypatch.setattr(HelloWorkScraper, "polite_delay", staticmethod(lambda *a, **kw: 0.0))

    scraper = HelloWorkScraper(logger=lambda _: None)
    scraper.configure_incremental(checkpoint=cp)
    offers = scraper.scrape(
        SearchConfig(
            keywords=["PMO", "Product Manager"],
            contract_types=["CDI"],
            france_only=True,
            entry_level_only=True,
            scraper=ScraperSettings(concurrency=1),
        ),
        max_pages=1,
    )
    assert len(offers) == 1
    assert not any("k=PMO" in u for u in searched_urls)
    assert any("k=Product+Manager" in u for u in searched_urls)
    assert cp.is_unit_done("hellowork", "kw:Product Manager")


def test_ats_and_companies_unit_level_resume(tmp_path: Path, monkeypatch):
    from layers.scraping.boards.ats_boards import ATSBoardsScraper
    from layers.scraping.companies import BaseCompanyScraper, CompanyMeta, CompanyRunResult, CompanySitesScraper
    import layers.scraping.companies.runner as runner_mod

    storage = JobStorage(tmp_path / "jobs.db")
    storage.create_scrape_session("sess-units", ["ats_boards", "companies"])
    cp = RunCheckpoint(storage, "sess-units")
    cp.mark_unit_done("ats_boards", "board:greenhouse:co1")
    cp.mark_unit_done("companies", "company:forvia")

    ats_calls: list[str] = []

    def _fake_ats(self, url, timeout_sec):
        ats_calls.append(url)
        return {"jobs": []}

    monkeypatch.setattr(ATSBoardsScraper, "_fetch_json", _fake_ats)
    ats = ATSBoardsScraper(logger=lambda _: None)
    ats.configure_incremental(checkpoint=cp)
    ats.scrape(
        SearchConfig(
            ats_boards=[
                ATSBoardConfig(provider="greenhouse", slug="co1", company="Co1"),
                ATSBoardConfig(provider="greenhouse", slug="co2", company="Co2"),
            ],
            scraper=ScraperSettings(concurrency=1),
        )
    )
    assert len(ats_calls) == 1
    assert "/co2/" in ats_calls[0]
    assert cp.is_unit_done("ats_boards", "board:greenhouse:co2")

    comp_called: list[str] = []

    class _DoneSite(BaseCompanyScraper):
        meta = CompanyMeta(slug="forvia", name="Forvia", careers_url="https://f.example", adapter="eightfold")

        def iter_listings(self, client, config, **kw):
            return iter(())

        def scrape_company(self, config, **kw):
            comp_called.append("forvia")
            return [], CompanyRunResult(slug="forvia", company="Forvia", adapter="eightfold", status="ok")

    class _TodoSite(BaseCompanyScraper):
        meta = CompanyMeta(slug="orange", name="Orange", careers_url="https://o.example", adapter="custom")

        def iter_listings(self, client, config, **kw):
            return iter(())

        def scrape_company(self, config, **kw):
            comp_called.append("orange")
            return [], CompanyRunResult(slug="orange", company="Orange", adapter="custom", status="ok")

    monkeypatch.setattr(runner_mod, "discover_companies", lambda: {"forvia": _DoneSite, "orange": _TodoSite})
    runner = CompanySitesScraper(logger=lambda _: None)
    runner.configure_incremental(checkpoint=cp)
    runner.scrape(SearchConfig(scraper=ScraperSettings(concurrency=1)))
    assert comp_called == ["orange"]
    assert cp.is_unit_done("companies", "company:orange")


def test_cli_resume_status_and_fresh_flow(tmp_path: Path, monkeypatch, capsys):
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork", "jobteaser"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "tracker.xlsx"),
                    "csv_path": str(tmp_path / "tracker.csv"),
                    "export_tracker": False,
                },
                "scraper": {"concurrency": 1, "parallel_sources": False, "offline_wait_sec": 0},
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    calls: list[str] = []

    class _DoneHW:
        def scrape(self, config, **kw):
            calls.append("hellowork")
            return [
                _make_job(
                    url="https://www.hellowork.com/fr-fr/emplois/1.html",
                    job_id="hw-1",
                    title="Junior PM",
                )
            ]

    jt_fail = {"flag": True}

    class _FlakyJT:
        def scrape(self, config, **kw):
            calls.append("jobteaser")
            if jt_fail["flag"]:
                raise NetworkOfflineError(reason="offline during JT")
            return [
                _make_job(
                    url="https://www.jobteaser.com/fr/job-offers/2",
                    job_id="jt-2",
                    title="Junior PM JT",
                    company="JTCo",
                )
            ]

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _DoneHW)
    monkeypatch.setitem(main_mod.SCRAPERS, "jobteaser", _FlakyJT)

    # Run 1: hellowork succeeds (marked done), jobteaser goes offline -> session PAUSED
    assert main_mod.main(["--config", str(cfg_path), "--catch-only"]) == 0
    assert calls == ["hellowork", "jobteaser"]
    storage = JobStorage(db_path)
    sess = storage.get_latest_session()
    assert sess is not None and sess["status"] == "PAUSED"

    # --status prints session progress cleanly
    capsys.readouterr()
    assert main_mod.main(["--config", str(cfg_path), "--status"]) == 0
    out = capsys.readouterr().out
    assert "PAUSED" in out
    assert "hellowork" in out and "DONE" in out
    assert "jobteaser" in out and "PENDING" in out

    # Run 2: --resume skips hellowork and finishes jobteaser -> session COMPLETED
    calls.clear()
    jt_fail["flag"] = False
    assert main_mod.main(["--config", str(cfg_path), "--resume", "--catch-only"]) == 0
    assert calls == ["jobteaser"]
    sess2 = storage.get_latest_session()
    assert sess2 is not None and sess2["status"] == "COMPLETED"
    assert len(storage.get_all_jobs()) == 2


def test_cli_export_excel_standalone_and_post_scrape(tmp_path: Path, monkeypatch, capsys):
    from openpyxl import load_workbook
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    default_xlsx = tmp_path / "jobs_tracker.xlsx"
    default_csv = tmp_path / "jobs_tracker.csv"
    custom_xlsx = tmp_path / "exports" / "my_jobs.xlsx"
    post_xlsx = tmp_path / "exports" / "after_scrape.xlsx"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(default_xlsx),
                    "csv_path": str(default_csv),
                    "export_tracker": False,
                },
                "scraper": {"concurrency": 1, "parallel_sources": False},
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    storage = JobStorage(db_path)
    storage.insert_job(
        _make_job(
            url="https://www.hellowork.com/fr-fr/emplois/10.html",
            job_id="hw-10",
            title="Junior Product Manager",
            company="ExcelCo",
        )
    )

    class _FailIfCalled:
        def scrape(self, config, **kw):
            raise AssertionError("Standalone --export-excel must not run scrapers")

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _FailIfCalled)

    # 1. Standalone default path (Excel only, no CSV, no scraper run)
    capsys.readouterr()
    assert main_mod.main(["--config", str(cfg_path), "--export-excel"]) == 0
    assert default_xlsx.exists()
    assert not default_csv.exists()
    assert "Exported 1 job(s)" in capsys.readouterr().out

    # 2. Standalone custom path
    assert main_mod.main(["--config", str(cfg_path), "--export-excel", str(custom_xlsx)]) == 0
    assert custom_xlsx.exists()
    assert not default_csv.exists()
    wb = load_workbook(custom_xlsx)
    ws = wb["Jobs Tracker"]
    assert ws.cell(row=2, column=3).value == "ExcelCo"
    wb.close()

    # 3. Post-scrape --catch-only --export-excel <path>
    class _OneJobScraper:
        def scrape(self, config, **kw):
            return [
                _make_job(
                    url="https://www.hellowork.com/fr-fr/emplois/11.html",
                    job_id="hw-11",
                    title="Associate PM",
                    company="PostScrapeCo",
                )
            ]

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _OneJobScraper)
    assert (
        main_mod.main(
            ["--config", str(cfg_path), "--catch-only", "--export-excel", str(post_xlsx)]
        )
        == 0
    )
    assert post_xlsx.exists()
    assert not default_csv.exists()
    wb2 = load_workbook(post_xlsx)
    ws2 = wb2["Jobs Tracker"]
    companies = {ws2.cell(row=r, column=3).value for r in range(2, ws2.max_row + 1)}
    wb2.close()
    assert companies == {"ExcelCo", "PostScrapeCo"}

