"""Tests for deduplication, DedupIndex, SQLite storage, migrations, and exports."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from conftest import make_job as _make_job
from layers.scraping.utils.dedup import (
    DedupIndex,
    canonicalize_url,
    check_duplicate,
    compute_content_hash,
    deduplicate_batch,
    detect_language,
    extract_city,
)
from layers.scraping.utils.geo import is_entry_level_title, is_in_france
from layers.application.letters import sanitize_filename
from shared.models import JobOffer, JobStatus, RunStats
from shared.db import JobStorage


def test_canonicalize_url_strips_tracking_and_fragments():
    dirty = "http://www.jobteaser.com/fr/job-offers/abc-123-pm/?utm_source=linkedin&utm_medium=social&position=2#top"
    clean = canonicalize_url(dirty)
    assert clean == "https://www.jobteaser.com/fr/job-offers/abc-123-pm"



def test_extract_city_handles_french_formats():
    assert extract_city("Paris, Île-de-France, France") == "paris"
    assert extract_city("Lyon (69)") == "lyon"
    assert extract_city("75008 Paris") == "paris"
    assert extract_city("Télétravail / Remote") == "remote"



def test_dedup_layer1_exact_url():
    existing = [_make_job()]
    candidate = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-product-manager?utm_source=homepage",
        title="Completely Different Title",
        company="Other Co",
    )
    res = check_duplicate(candidate, existing)
    assert res.is_duplicate is True
    assert res.layer == "url"



def test_dedup_layer2_composite_key():
    existing = [_make_job(location="Paris, Île-de-France")]
    candidate = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/22222222-2222-2222-2222-222222222222-pm",
        title="  junior product manager ",
        company="ACME CORP",
        location="75009 Paris",
    )
    res = check_duplicate(candidate, existing)
    assert res.is_duplicate is True
    assert res.layer == "composite"



def test_dedup_layer3_fuzzy_same_company_only():
    desc = (
        "Join our supply chain transformation team in Lyon. You will analyze warehouse lead times, "
        "build Python forecasting tools, coordinate cross-functional stakeholders, and monitor KPIs "
        "across European distribution centers every week."
    )
    existing = [_make_job(title="Supply Chain Analyst", company="Beta Logistics", location="Lyon", description=desc)]

    # Same company, slightly edited description (>= 85% similar) -> DUPLICATE
    near_copy = desc.replace("every week", "weekly").replace("transformation", "operations")
    cand_same = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/33333333-3333-3333-3333-333333333333-sc",
        title="Supply Chain Project Specialist",
        company="Beta Logistics",
        location="Marseille",
        description=near_copy,
    )
    res_same = check_duplicate(cand_same, existing, fuzzy_threshold=0.85)
    assert res_same.is_duplicate is True
    assert res_same.layer == "fuzzy"
    assert res_same.similarity is not None and res_same.similarity >= 0.85

    # Different company, identical boilerplate -> NOT DUPLICATE
    cand_other = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/44444444-4444-4444-4444-444444444444-sc",
        title="Supply Chain Project Specialist",
        company="Gamma Retail",
        location="Marseille",
        description=desc,
    )
    res_other = check_duplicate(cand_other, existing, fuzzy_threshold=0.85)
    assert res_other.is_duplicate is False



def test_deduplicate_batch_catches_within_run_duplicates():
    j1 = _make_job(url="https://www.jobteaser.com/fr/job-offers/aaaa-pm")
    j2 = _make_job(url="https://www.jobteaser.com/fr/job-offers/aaaa-pm?utm_source=test")
    results = deduplicate_batch([j1, j2], [])
    assert results[0][0].status == JobStatus.NEW.value
    assert results[1][0].status == JobStatus.DUPLICATE.value
    assert results[1][1].layer == "url"



def test_detect_language_fr_and_en():
    fr_text = (
        "Nous recherchons un Product Manager junior pour rejoindre notre équipe produit à Paris. "
        "Vos missions incluent la gestion du backlog, la coordination avec les développeurs et le suivi des KPIs."
    )
    en_text = (
        "We are seeking a junior Product Manager to join our product team in Paris. "
        "Your responsibilities include managing the backlog, collaborating with engineers, and tracking KPIs."
    )
    assert detect_language(fr_text) == "fr"
    assert detect_language(en_text) == "en"



def test_storage_sqlite_and_excel_csv_export(tmp_path: Path):
    db = tmp_path / "jobs.db"
    xlsx = tmp_path / "jobs_tracker.xlsx"
    csv_file = tmp_path / "jobs_tracker.csv"

    storage = JobStorage(db)
    job = _make_job()
    assert storage.insert_job(job) is True
    assert storage.insert_job(job) is False  # unique URL enforced

    storage.update_score(job.url, 82, "Strong match on product skills. Minor gap in French fluency.", JobStatus.SHORTLISTED.value)
    storage.update_letter(job.url, "output/letters/2026-12-20_Acme_Corp_Junior_Product_Manager.md", JobStatus.DRAFTED.value)
    storage.log_run(RunStats(fetched=1, new=1, shortlisted=1, drafted=1), source="jobteaser")

    rows = storage.get_all_jobs()
    assert len(rows) == 1
    assert rows[0].status == JobStatus.DRAFTED.value
    assert rows[0].match_score == 82

    out_xlsx, out_csv = storage.export_tracker(xlsx, csv_file)
    assert out_xlsx.exists()
    assert out_csv is not None and out_csv.exists()

    wb = load_workbook(out_xlsx)
    ws = wb["Jobs Tracker"]
    assert ws.cell(row=1, column=1).value == "status"
    assert ws.cell(row=2, column=1).value == "DRAFTED"
    assert ws.cell(row=2, column=2).value == 82
    assert "DRAFTED" in out_csv.read_text(encoding="utf-8-sig")



def test_sanitize_filename_windows_safe():
    name = sanitize_filename("Société Générale: Lab/AI*", "Product Manager <Junior>?", date_str="2026-12-20")
    assert name.startswith("2026-12-20_")
    assert name.endswith(".md")
    for ch in '<>:"/\\|?*':
        assert ch not in name

    reserved = sanitize_filename("CON", "NUL", date_str="2026-12-20")
    assert reserved.startswith("2026-12-20_CON_role_")



def test_cross_source_layer2_deduplication():
    jt = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-pm",
        title="Product Manager",
        company="Ask Mona",
        location="Paris, France",
    )
    wttj = JobOffer(
        job_id="wttj-ask-mona-product-manager_paris",
        source="welcometothejungle",
        title="product manager",
        company="ask mona",
        location="Paris",
        contract_type="CDI",
        posted_date="2026-12-18",
        url="https://www.welcometothejungle.com/fr/companies/ask-mona/jobs/product-manager_paris",
        description="",
        language="fr",
        fetched_at="2026-12-20T12:00:00+00:00",
        content_hash="",
    )
    res = check_duplicate(wttj, [jt])
    assert res.is_duplicate is True
    assert res.layer == "composite"



def test_sqlite_migration_and_enrichment_exports_all_fields(tmp_path: Path):
    import sqlite3
    from layers.scraping.utils.extractor import extract_offer_metadata

    db_path = tmp_path / "legacy.db"
    # Simulate an older DB created before the 4 new columns existed.
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL DEFAULT '',
                company TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL DEFAULT '',
                contract_type TEXT NOT NULL DEFAULT '',
                posted_date TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                language TEXT NOT NULL DEFAULT '',
                fetched_at TEXT NOT NULL DEFAULT '',
                content_hash TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'NEW',
                match_score INTEGER,
                match_reason TEXT NOT NULL DEFAULT '',
                letter_path TEXT NOT NULL DEFAULT '',
                dedup_reason TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            INSERT INTO jobs (job_id, source, title, company, location, url, status)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "wttj-acme-pm_paris",
                "welcometothejungle",
                "Junior Product Manager",
                "Acme",
                "Paris",
                "https://www.welcometothejungle.com/fr/companies/acme/jobs/pm_paris",
                "NEW",
            ),
        )

    storage = JobStorage(db_path)
    desc = "Rejoignez Acme à Paris. Profil avec 1 à 2 ans d'expérience produit. Français courant (C1) et anglais professionnel (B2)."
    html = '<html><body><button data-testid="job_header-button-apply">Postuler</button></body></html>'
    meta = extract_offer_metadata(description=desc, title="Junior Product Manager", html=html, source="welcometothejungle")
    storage.update_job_enrichment(
        url="https://www.welcometothejungle.com/fr/companies/acme/jobs/pm_paris",
        description=desc,
        language="fr",
        content_hash=compute_content_hash(desc),
        easy_apply=meta["easy_apply"],
        years_required=meta["years_required"],
        required_languages=meta["required_languages"],
        language_levels=meta["language_levels"],
    )

    updated = storage.find_job(url="https://www.welcometothejungle.com/fr/companies/acme/jobs/pm_paris")
    assert updated is not None
    assert updated.easy_apply == "Yes"
    assert updated.years_required == "1-2 years"
    assert updated.required_languages == "French, English"
    assert "French (C1 / Fluent)" in updated.language_levels
    assert "English (B2 / Professional)" in updated.language_levels

    xlsx, _ = storage.export_tracker(tmp_path / "tracker.xlsx", tmp_path / "tracker.csv")
    wb = load_workbook(xlsx)
    ws = wb["Jobs Tracker"]
    headers = [ws.cell(row=1, column=c).value for c in range(1, ws.max_column + 1)]
    assert "easy_apply" in headers
    assert "years_required" in headers
    assert "required_languages" in headers
    assert "language_levels" in headers



def test_dedup_index_url_composite_fuzzy_and_remove_url():
    from layers.scraping.utils.dedup import DedupIndex

    base_desc = (
        "We are seeking a Junior Product Manager in Paris to lead discovery, write user stories, "
        "collaborate with engineering teams, analyze SQL dashboards, and drive product delivery."
    )
    existing = _make_job(
        url="https://www.jobteaser.com/fr/job-offers/11111111-base",
        title="Junior Product Manager",
        company="Acme Corp",
        location="Paris, France",
        description=base_desc,
    )
    idx = DedupIndex([existing])

    # Layer 1 exact URL
    r1 = idx.check(_make_job(url="https://www.jobteaser.com/fr/job-offers/11111111-base?utm_source=x"))
    assert r1.is_duplicate and r1.layer == "url"

    # Layer 2 composite key
    r2 = idx.check(
        _make_job(
            url="https://www.hellowork.com/fr-fr/emplois/999.html",
            title="junior product manager",
            company="ACME CORP",
            location="75008 Paris",
        )
    )
    assert r2.is_duplicate and r2.layer == "composite"

    # Layer 3 same-company fuzzy match
    r3 = idx.check(
        _make_job(
            url="https://www.hellowork.com/fr-fr/emplois/888.html",
            title="Associate Product Manager",
            company="Acme Corp",
            location="Lyon",
            description=base_desc.replace("product delivery", "roadmap delivery"),
        ),
        fuzzy_threshold=0.85,
    )
    assert r3.is_duplicate and r3.layer == "fuzzy"

    # remove_url removes from all three maps cleanly
    idx.remove_url(existing.url)
    assert idx.check(existing).is_duplicate is False


def test_storage_touch_seen(tmp_path: Path):
    storage = JobStorage(tmp_path / "jobs.db")
    old_new = _make_job(url="https://www.jobteaser.com/fr/job-offers/old-new", title="Old New PM")
    old_new.fetched_at = "2026-11-01T10:00:00+00:00"

    old_short = _make_job(url="https://www.jobteaser.com/fr/job-offers/old-short", title="Old Shortlisted PM")
    old_short.fetched_at = "2026-11-01T10:00:00+00:00"
    old_short.status = JobStatus.SHORTLISTED.value

    old_applied = _make_job(url="https://www.jobteaser.com/fr/job-offers/old-applied", title="Applied PM")
    old_applied.fetched_at = "2026-10-01T10:00:00+00:00"
    old_applied.status = JobStatus.APPLIED.value

    fresh_new = _make_job(url="https://www.jobteaser.com/fr/job-offers/fresh-new", title="Fresh PM")
    fresh_new.fetched_at = "2026-12-20T10:00:00+00:00"

    for j in (old_new, old_short, old_applied, fresh_new):
        assert storage.insert_job(j) is True

    # Re-sighting old_new bumps times_seen and last_seen_at without changing status.
    assert storage.touch_seen(old_new.url, seen_at="2026-12-19T09:00:00+00:00") is True
    refreshed = storage.find_job(url=old_new.url)
    assert refreshed is not None
    assert refreshed.times_seen == 2
    assert refreshed.last_seen_at == "2026-12-19T09:00:00+00:00"
    assert refreshed.status == JobStatus.NEW.value

    counts = storage.get_status_counts()
    assert counts["SHORTLISTED"] == 1
    assert counts["NEW"] == 2
    assert counts["APPLIED"] == 1


def test_storage_export_tracker_atomic_lock_fallback(tmp_path: Path, monkeypatch):
    import shared.db as storage_mod

    storage = JobStorage(tmp_path / "jobs.db")
    storage.insert_job(_make_job())
    xlsx = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"

    real_replace = storage_mod.os.replace

    def _fake_replace(src, dst):
        if str(dst) == str(xlsx):
            raise PermissionError("file locked by Excel")
        return real_replace(src, dst)

    monkeypatch.setattr(storage_mod.os, "replace", _fake_replace)
    saved_xlsx, saved_csv = storage.export_tracker(xlsx, csv_path)
    assert saved_xlsx == tmp_path / "jobs_tracker.pending.xlsx"
    assert saved_xlsx.exists()
    assert saved_csv is not None and saved_csv.exists()
    assert not (tmp_path / ".jobs_tracker.tmp.xlsx").exists()


def test_storage_migrates_legacy_db_with_lifecycle_columns(tmp_path: Path):
    import sqlite3

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            company TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            contract_type TEXT NOT NULL DEFAULT '',
            posted_date TEXT NOT NULL DEFAULT '',
            url TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT '',
            fetched_at TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'NEW',
            match_score INTEGER,
            match_reason TEXT NOT NULL DEFAULT '',
            letter_path TEXT NOT NULL DEFAULT '',
            dedup_reason TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO jobs (job_id, source, title, url, fetched_at, status) VALUES (?, ?, ?, ?, ?, ?)",
        ("j1", "hellowork", "PM", "https://www.hellowork.com/fr-fr/emplois/1.html", "2026-12-01T10:00:00+00:00", "NEW"),
    )
    conn.commit()
    conn.close()

    storage = JobStorage(db_path)
    row = storage.find_job(url="https://www.hellowork.com/fr-fr/emplois/1.html")
    assert row is not None
    assert row.last_seen_at == "2026-12-01T10:00:00+00:00"
    assert row.times_seen == 1
    assert row.updated_at == "2026-12-01T10:00:00+00:00"


def test_storage_reset_database_backs_up_and_clears_files(tmp_path: Path):
    db_path = tmp_path / "jobs.db"
    xlsx_path = tmp_path / "jobs_tracker.xlsx"
    csv_path = tmp_path / "jobs_tracker.csv"
    backup_dir = tmp_path / "output" / "backups"

    storage = JobStorage(db_path)
    original = _make_job(url="https://www.jobteaser.com/fr/job-offers/keep-in-backup")
    storage.insert_job(original)
    storage.export_tracker(xlsx_path, csv_path)
    assert db_path.exists()
    assert xlsx_path.exists()
    assert csv_path.exists()

    backup_path = JobStorage.reset_database(
        db_path,
        excel_path=xlsx_path,
        csv_path=csv_path,
        backup_dir=backup_dir,
    )
    assert backup_path is not None and backup_path.exists()
    assert not db_path.exists()
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()
    assert not xlsx_path.exists()
    assert not csv_path.exists()

    # Backup preserves the full original data.
    restored = JobStorage(backup_path)
    assert restored.find_job(url=original.url) is not None


def test_url_dedup_aliases_smartrecruiters_slug_and_case():
    from layers.scraping.utils.dedup import url_dedup_aliases

    slugged = "https://jobs.smartrecruiters.com/Ubisoft2/744000165234384-data-steward-financial-planning-h-f-nb-"
    bare = "https://jobs.smartrecruiters.com/Ubisoft2/744000165234384"
    lower_bare = "https://jobs.smartrecruiters.com/ubisoft2/744000165234384"

    a_slugged = url_dedup_aliases(slugged)
    a_bare = url_dedup_aliases(bare)

    assert slugged in a_slugged
    assert lower_bare in a_slugged
    assert bare in a_bare
    assert lower_bare in a_bare
    assert a_slugged.intersection(a_bare) == {lower_bare}
    assert url_dedup_aliases("") == set()
    non_sr = "https://www.hellowork.com/fr-fr/emplois/123456.html?utm_source=x"
    assert url_dedup_aliases(non_sr) == {"https://www.hellowork.com/fr-fr/emplois/123456.html"}


def test_glassdoor_canonicalize_url_and_cross_tld_aliases():
    from layers.scraping.utils.dedup import url_dedup_aliases

    fr_dirty = (
        "http://www.glassdoor.fr/job-listing/product-manager-acme-JV_IC3069667_KO0,15.htm"
        "?jl=1010353792598&utm_source=google&src=GD_JOB_AD&cs=abc#top"
    )
    com_clean = "https://www.glassdoor.com/job-listing/product-manager-acme-JV_IC3069667_KO0,15.htm?jl=1010353792598"

    canon_fr = canonicalize_url(fr_dirty)
    assert canon_fr == "https://www.glassdoor.fr/job-listing/product-manager-acme-JV_IC3069667_KO0,15.htm?jl=1010353792598"
    assert canonicalize_url(com_clean) == com_clean

    a_fr = url_dedup_aliases(fr_dirty)
    a_com = url_dedup_aliases(com_clean)
    alias_key = "https://www.glassdoor.com/job-listing/?jl=1010353792598"
    assert alias_key in a_fr
    assert alias_key in a_com
    assert alias_key in a_fr.intersection(a_com)


