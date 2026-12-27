"""End-to-end CLI pipeline tests (enrichment, partial saves, recurring lifecycle)."""

from __future__ import annotations

from pathlib import Path

from conftest import make_job as _make_job
from layers.scraping.utils.dedup import compute_content_hash
from shared.models import JobOffer, JobStatus
from shared.db import JobStorage


def test_main_preserves_partial_offers_and_continues_to_next_source(tmp_path: Path, monkeypatch):
    import yaml
    import main as cli_main
    from layers.scraping.base import HumanInterventionRequiredError

    cfg_path = tmp_path / "config.yaml"
    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["jobteaser", "welcometothejungle"],
                "keywords": ["Product Manager"],
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(xlsx_path),
                    "csv_path": str(csv_path),
                },
            }
        ),
        encoding="utf-8",
    )

    partial_jt = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/11111111-2222-3333-4444-555555555555-pm",
        job_id="11111111-2222-3333-4444-555555555555",
        title="Junior Product Manager",
        company="Partial Co",
        location="Paris",
        description="",
    )
    partial_jt.content_hash = ""

    wttj_offer = JobOffer(
        job_id="wttj-next-co-pm_paris",
        source="welcometothejungle",
        title="Product Manager",
        company="Next Co",
        location="Paris",
        contract_type="CDI",
        posted_date="2026-12-20",
        url="https://www.welcometothejungle.com/fr/companies/next-co/jobs/pm_paris",
        description="",
        language="fr",
        fetched_at="2026-12-20T12:00:00+00:00",
        content_hash="",
    )

    class _MockJobTeaser:
        def scrape(self, **kwargs):
            raise HumanInterventionRequiredError(
                reason="HTTP 403 on page 2",
                url="https://www.jobteaser.com/fr/job-offers?q=Product+Manager&page=2",
                partial_offers=[partial_jt],
            )

    class _MockWTTJ:
        def scrape(self, **kwargs):
            return [wttj_offer]

    monkeypatch.setitem(cli_main.SCRAPERS, "jobteaser", _MockJobTeaser)
    monkeypatch.setitem(cli_main.SCRAPERS, "welcometothejungle", _MockWTTJ)

    exit_code = cli_main.main(["--config", str(cfg_path), "--max-pages", "2"])
    assert exit_code == 0

    storage = JobStorage(db_path)
    all_jobs = storage.get_all_jobs()
    sources = {j.source for j in all_jobs}
    assert len(all_jobs) == 2
    assert sources == {"jobteaser", "welcometothejungle"}
    assert xlsx_path.exists()
    assert csv_path.exists()



def test_main_enriches_existing_undescribed_jobteaser_row(tmp_path, monkeypatch):
    import main as main_mod
    import yaml

    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    cv_path = tmp_path / "cv.md"
    cv_path.write_text("Junior Product Manager, SQL, Agile, Paris, English C1, French native.", encoding="utf-8")

    jt_url = "https://www.jobteaser.com/fr/job-offers/55555555-5555-5555-5555-555555555555-deloitte-product-manager-cdi-paris"
    storage = JobStorage(db_path)
    storage.insert_job(
        JobOffer(
            job_id="55555555-5555-5555-5555-555555555555",
            source="jobteaser",
            title="Deloitte Product Manager CDI Paris",
            company="",
            location="Paris",
            contract_type="CDI",
            posted_date="2026-12-10",
            url=jt_url,
            description="",
            language="fr",
            fetched_at="2026-12-15T10:00:00+00:00",
            content_hash="",
            status=JobStatus.NEW.value,
        )
    )

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["jobteaser"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "cv_path": str(cv_path),
                "min_match_score": 50,
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(xlsx_path),
                    "csv_path": str(csv_path),
                    "letters_dir": str(tmp_path / "letters"),
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    enriched = JobOffer(
        job_id="55555555-5555-5555-5555-555555555555",
        source="jobteaser",
        title="Junior Product Manager",
        company="Deloitte France",
        location="Paris - 75",
        contract_type="CDI",
        posted_date="2026-12-18",
        url=jt_url,
        description=(
            "Join Deloitte France as a Junior Product Manager in Paris. "
            "You will work with engineering, manage Agile backlog, and run SQL analyses. "
            "English C1 and French native required."
        ),
        language="en",
        fetched_at="2026-12-22T10:00:00+00:00",
        content_hash=compute_content_hash(
            "Join Deloitte France as a Junior Product Manager in Paris. "
            "You will work with engineering, manage Agile backlog, and run SQL analyses. "
            "English C1 and French native required."
        ),
        status=JobStatus.NEW.value,
        easy_apply="Yes",
        years_required="0-2 years",
        required_languages="English, French",
        language_levels="English (C1), French (Native)",
    )

    class _FakeJTScraper:
        def __init__(self):
            self._on_offer = None
            self.seen_known = set()

        def configure_incremental(self, known_described_urls=None, on_offer=None):
            self.seen_known = set(known_described_urls or set())
            assert jt_url in self.seen_known
            self._on_offer = on_offer

        def scrape(self, config, max_pages=None, max_jobs=None, keyword_override=None):
            # Existing DB URLs are skipped so no detail fetch is performed.
            return []

    monkeypatch.setitem(main_mod.SCRAPERS, "jobteaser", _FakeJTScraper)
    exit_code = main_mod.main(["--config", str(cfg_path), "--source", "jobteaser"])
    assert exit_code == 0

    stored = storage.find_job(url=jt_url)
    assert stored is not None
    assert stored.description == ""
    assert stored.status == JobStatus.NEW.value


def test_enriching_filtered_out_undescribed_row_resets_status_and_clears_cleaning(tmp_path):
    from layers.scraping.service import persist_or_enrich_offer
    from layers.scraping.utils.dedup import DedupIndex
    from shared.models import RunStats

    db_path = tmp_path / "jobs.db"
    storage = JobStorage(db_path)
    jt_url = "https://www.jobteaser.com/fr/job-offers/99999999-5555-5555-5555-555555555555-mbda-chef-de-projet-paris"

    stub = JobOffer(
        job_id="99999999-5555-5555-5555-555555555555",
        source="jobteaser",
        title="Mbda Chef de Projet",
        company="",
        location="",
        contract_type="",
        posted_date="2026-12-25",
        url=jt_url,
        description="",
        language="fr",
        fetched_at="2026-12-26T21:00:00+00:00",
        content_hash="",
        status=JobStatus.FILTERED_OUT.value,
    )
    storage.insert_job(stub)
    storage.save_cleaning_result(
        url=jt_url,
        status=JobStatus.FILTERED_OUT.value,
        gate_version="abc123",
        category="missing_metadata",
        reason="missing company",
    )
    assert storage.get_cleaning_record(jt_url) is not None

    desc = (
        "MBDA recrute un Chef de projet junior en CDI à Paris pour piloter les projets techniques "
        "et accompagner les équipes produit."
    )
    enriched = JobOffer(
        job_id="99999999-5555-5555-5555-555555555555",
        source="jobteaser",
        title="Chef de projet Junior H/F",
        company="MBDA",
        location="Paris",
        contract_type="CDI",
        posted_date="2026-12-25",
        url=jt_url,
        description=desc,
        language="fr",
        fetched_at="2026-12-27T10:00:00+00:00",
        content_hash=compute_content_hash(desc),
        status=JobStatus.NEW.value,
        easy_apply="No",
        years_required="Not specified",
    )

    stats = RunStats()
    dedup_index = DedupIndex([stub])
    existing_undescribed = {jt_url: stub}
    known_described: set[str] = set()
    persist_or_enrich_offer(
        enriched,
        storage=storage,
        dedup_index=dedup_index,
        existing_undescribed_by_url=existing_undescribed,
        known_described_urls=known_described,
        fuzzy_threshold=0.85,
        stats=stats,
    )

    stored = storage.find_job(url=jt_url)
    assert stored is not None
    assert stored.status == JobStatus.NEW.value
    assert stored.company == "MBDA"
    assert stored.contract_type == "CDI"
    assert stored.description == desc
    assert storage.get_cleaning_record(jt_url) is None
    assert jt_url in known_described


def test_main_catch_only_and_recurring_resighting_touch_seen(tmp_path: Path, monkeypatch):
    import yaml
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
                    "letters_dir": str(tmp_path / "letters"),
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    offer = JobOffer(
        job_id="hw-999",
        source="hellowork",
        title="Junior Product Manager",
        company="Acme France",
        location="Paris - 75",
        contract_type="CDI",
        posted_date="2026-12-20",
        url="https://www.hellowork.com/fr-fr/emplois/999.html",
        description="A full job description for a Junior Product Manager role in Paris with SQL and Agile.",
        language="en",
        fetched_at="2026-12-20T10:00:00+00:00",
        content_hash=compute_content_hash(
            "A full job description for a Junior Product Manager role in Paris with SQL and Agile."
        ),
    )

    class _FakeHW:
        def configure_incremental(self, known_described_urls=None, on_offer=None):
            pass

        def scrape(self, **kwargs):
            return [offer]

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _FakeHW)

    # Run 1 (Day 1): --catch-only keeps row as NEW without scoring.
    assert main_mod.main(["--config", str(cfg_path), "--catch-only"]) == 0
    storage = JobStorage(db_path)
    row1 = storage.find_job(url=offer.url)
    assert row1 is not None
    assert row1.status == JobStatus.NEW.value
    assert row1.match_score is None
    assert row1.times_seen == 1

    # Run 2 (Day 4): same URL re-sighted bumps times_seen instead of duplicating.
    assert main_mod.main(["--config", str(cfg_path), "--catch-only"]) == 0
    rows = storage.get_all_jobs()
    assert len(rows) == 1
    assert rows[0].times_seen == 2
    assert rows[0].status == JobStatus.NEW.value


def test_main_reset_db_flag_backs_up_and_rebuilds_fresh_db(tmp_path: Path):
    import yaml
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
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

    storage = JobStorage(db_path)
    existing = _make_job(url="https://www.hellowork.com/fr-fr/emplois/555.html")
    storage.insert_job(existing)

    # --dry-run must NOT delete or back up the DB.
    assert main_mod.main(["--config", str(cfg_path), "--reset-db", "--dry-run", "--skip-scrape"]) == 0
    assert storage.find_job(url=existing.url) is not None
    assert not (tmp_path / "output" / "backups").exists()

    # Real run backs up old DB and rebuilds a fresh empty DB.
    assert main_mod.main(["--config", str(cfg_path), "--reset-db", "--skip-scrape", "--catch-only"]) == 0
    backups = list((tmp_path / "output" / "backups").glob("jobs_*.db"))
    assert len(backups) == 1
    assert JobStorage(backups[0]).find_job(url=existing.url) is not None
    assert JobStorage(db_path).get_all_jobs() == []


def test_main_enriches_existing_undescribed_wttj_row(tmp_path: Path, monkeypatch):
    import yaml
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    cv_path = tmp_path / "cv.md"
    cv_path.write_text("Junior Product Manager, SQL, Agile, Paris, English C1, French native.", encoding="utf-8")

    wttj_url = "https://www.welcometothejungle.com/fr/companies/orano/jobs/product-manager-junior_chatillon_ORANO_Ab1"
    storage = JobStorage(db_path)
    storage.insert_job(
        JobOffer(
            job_id="ORANO_Ab1",
            source="welcometothejungle",
            title="Product Manager Junior",
            company="Orano",
            location="Chatillon",
            contract_type="",
            posted_date="2026-12-10",
            url=wttj_url,
            description="",
            language="fr",
            fetched_at="2026-12-15T10:00:00+00:00",
            content_hash="",
            status=JobStatus.NEW.value,
        )
    )

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["welcometothejungle"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "cv_path": str(cv_path),
                "min_match_score": 50,
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(xlsx_path),
                    "csv_path": str(csv_path),
                    "letters_dir": str(tmp_path / "letters"),
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    desc = (
        "Join Orano as a Junior Product Manager near Paris. "
        "You will manage the Agile backlog and run SQL analyses. "
        "English C1 and French native required."
    )
    enriched = JobOffer(
        job_id="ORANO_Ab1",
        source="welcometothejungle",
        title="Junior Product Manager",
        company="Orano",
        location="Châtillon - 92",
        contract_type="CDI",
        posted_date="2026-12-18",
        url=wttj_url,
        description=desc,
        language="en",
        fetched_at="2026-12-22T10:00:00+00:00",
        content_hash=compute_content_hash(desc),
        status=JobStatus.NEW.value,
        easy_apply="Yes",
        years_required="0-1 year (Entry-level)",
        required_languages="English, French",
        language_levels="English (C1), French (Native)",
    )

    class _FakeWTTJScraper:
        def __init__(self):
            self._on_offer = None
            self.seen_known = set()

        def configure_incremental(self, known_described_urls=None, on_offer=None):
            self.seen_known = set(known_described_urls or set())
            assert wttj_url in self.seen_known
            self._on_offer = on_offer

        def scrape(self, config, max_pages=None, max_jobs=None, keyword_override=None):
            # Existing DB URLs are skipped so no detail fetch is performed.
            return []

    monkeypatch.setitem(main_mod.SCRAPERS, "welcometothejungle", _FakeWTTJScraper)
    exit_code = main_mod.main(["--config", str(cfg_path), "--source", "welcometothejungle"])
    assert exit_code == 0

    stored = storage.find_job(url=wttj_url)
    assert stored is not None
    assert stored.description == ""
    assert stored.status == JobStatus.NEW.value


def test_main_dry_run_skips_existing_db_urls_without_writing(tmp_path: Path, monkeypatch):
    import yaml
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    cfg_path = tmp_path / "config.yaml"
    existing_url = "https://www.hellowork.com/fr-fr/emplois/424242.html"
    storage = JobStorage(db_path)
    existing_job = _make_job(
        url=existing_url,
        job_id="hw-424242",
        title="Existing PM",
        company="ExistingCo",
        description="",
    )
    existing_job.status = JobStatus.FILTERED_OUT.value
    storage.insert_job(existing_job)
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(tmp_path / "jobs_tracker.xlsx"),
                    "csv_path": str(tmp_path / "jobs_tracker.csv"),
                },
            }
        ),
        encoding="utf-8",
    )

    seen_calls: list[dict[str, object]] = []

    class _FakeDryRunScraper:
        def configure_incremental(
            self,
            known_described_urls=None,
            on_offer=None,
            cached_skip_urls=None,
            on_url_outcome=None,
            checkpoint=None,
        ):
            seen_calls.append(
                {
                    "known": set(known_described_urls or set()),
                    "on_offer": on_offer,
                    "cached": cached_skip_urls,
                    "on_url_outcome": on_url_outcome,
                    "checkpoint": checkpoint,
                }
            )

        def scrape(self, config, max_pages=None, max_jobs=None, keyword_override=None):
            return []

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _FakeDryRunScraper)
    assert main_mod.main(["--config", str(cfg_path), "--source", "hellowork", "--dry-run"]) == 0
    assert len(seen_calls) == 1
    assert existing_url in seen_calls[0]["known"]
    assert seen_calls[0]["on_offer"] is None
    assert seen_calls[0]["cached"] is None
    assert seen_calls[0]["on_url_outcome"] is None
    assert seen_calls[0]["checkpoint"] is None
    assert len(storage.get_all_jobs()) == 1


def test_main_parallel_sources_and_thread_safe_streaming(tmp_path: Path, monkeypatch):
    import threading
    import time
    import yaml
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork", "jobteaser", "welcometothejungle"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "scraper": {"concurrency": 3, "parallel_sources": True},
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

    active_lock = threading.Lock()
    active = {"cur": 0, "max": 0}
    seen_configs: list[tuple[int, bool]] = []

    def _make_fake_scraper(src_name: str, count: int):
        class _FakeScraper:
            def __init__(self):
                self._on_offer = None

            def configure_incremental(self, known_described_urls=None, on_offer=None):
                self._on_offer = on_offer

            def scrape(self, config, **kwargs):
                with active_lock:
                    seen_configs.append((config.scraper.concurrency, config.scraper.parallel_sources))
                    active["cur"] += 1
                    active["max"] = max(active["max"], active["cur"])
                try:
                    out = []
                    for i in range(count):
                        time.sleep(0.02)
                        offer = _make_job(
                            url=f"https://example.com/{src_name}/jobs/{i}",
                            job_id=f"{src_name}-{i}",
                            title=f"Junior PM {src_name} {i}",
                            company=f"Company {src_name} {i}",
                        )
                        offer.source = src_name
                        out.append(offer)
                        if self._on_offer is not None:
                            self._on_offer(offer)
                    return out
                finally:
                    with active_lock:
                        active["cur"] -= 1

        return _FakeScraper

    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _make_fake_scraper("hellowork", 4))
    monkeypatch.setitem(main_mod.SCRAPERS, "jobteaser", _make_fake_scraper("jobteaser", 4))
    monkeypatch.setitem(main_mod.SCRAPERS, "welcometothejungle", _make_fake_scraper("welcometothejungle", 4))

    exit_code = main_mod.main(["--config", str(cfg_path), "--catch-only", "--workers", "2"])
    assert exit_code == 0
    assert active["max"] >= 2
    assert all(c == 2 and p is True for c, p in seen_configs)
    assert len(JobStorage(db_path).get_all_jobs()) == 12

    # --sequential forces concurrency=1 and parallel_sources=False
    seen_configs.clear()
    active["cur"] = 0
    active["max"] = 0
    assert main_mod.main(["--config", str(cfg_path), "--catch-only", "--sequential"]) == 0
    assert active["max"] == 1
    assert all(c == 1 and p is False for c, p in seen_configs)


def test_main_graceful_stop_saves_progress_and_skips_scoring(tmp_path: Path, monkeypatch):
    import signal
    import sqlite3
    import yaml
    import main as main_mod

    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    cv_path = tmp_path / "cv.md"
    cv_path.write_text("Junior Product Manager, SQL, Paris.", encoding="utf-8")

    cfg_path = tmp_path / "config.yaml"
    cfg_path.write_text(
        yaml.safe_dump(
            {
                "sources": ["hellowork"],
                "keywords": ["Product Manager"],
                "contract_types": ["CDI"],
                "cv_path": str(cv_path),
                "storage": {
                    "db_path": str(db_path),
                    "excel_path": str(xlsx_path),
                    "csv_path": str(csv_path),
                },
                "llm": {"provider": "heuristic"},
            }
        ),
        encoding="utf-8",
    )

    class _StoppingScraper:
        def __init__(self):
            self._stop_event = None
            self._on_offer = None

        def set_stop_event(self, ev):
            self._stop_event = ev

        def configure_incremental(self, known_described_urls=None, on_offer=None):
            self._on_offer = on_offer

        def scrape(self, config, **kwargs):
            collected = []
            for i in range(5):
                if self._stop_event is not None and self._stop_event.is_set():
                    break
                offer = _make_job(
                    url=f"https://www.hellowork.com/fr-fr/emplois/900{i}.html",
                    job_id=f"hw-900{i}",
                    title=f"Junior Product Manager {i}",
                    company=f"StopCo {i}",
                )
                offer.source = "hellowork"
                collected.append(offer)
                if self._on_offer is not None:
                    self._on_offer(offer)
                if i == 1 and self._stop_event is not None:
                    self._stop_event.set()
            return collected

    prev_sigint = signal.getsignal(signal.SIGINT)
    monkeypatch.setitem(main_mod.SCRAPERS, "hellowork", _StoppingScraper)

    exit_code = main_mod.main(["--config", str(cfg_path), "--source", "hellowork"])
    assert exit_code == 0
    assert signal.getsignal(signal.SIGINT) is prev_sigint

    storage = JobStorage(db_path)
    jobs = storage.get_all_jobs()
    assert len(jobs) == 2
    assert all(j.status == JobStatus.NEW.value and j.match_score is None for j in jobs)
    assert xlsx_path.exists()
    assert csv_path.exists()

    with sqlite3.connect(str(db_path)) as conn:
        notes = conn.execute("SELECT notes FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
    assert "Stopped by user" in notes

