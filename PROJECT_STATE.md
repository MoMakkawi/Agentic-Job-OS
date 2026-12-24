# Agentic Job OS — Project State & Continuity Log

> **Living handoff document.** Updated after every milestone so work can resume seamlessly after internet drops, restarts, or new chat sessions.

## Current Status

- **Branch:** `main`
- **Last updated:** 2026-12-24
- **Test baseline:** All 183 unit/integration tests passing (`python -m pytest -q`)
- **Runtime:** Python 3.12.5, 12 CPUs, `rapidfuzz 4.0.1` installed, SQLite WAL (`jobs.db`)

## Architecture Snapshot

- **Sources (7):**
  - Part 1 (Job Boards): `hellowork`, `jobteaser`, `welcometothejungle`, `startupmap`, `stationf`
  - Shared ATS APIs: `ats_boards` (Ashby, Greenhouse, Lever, SmartRecruiters)
  - Part 2 (Direct Companies): `companies` (37 auto-discovered under `scrapers/companies/sites/`; reusable `adapters/`: `eightfold`, `lever`, `oracle_cloud`, `phenom`, `smartrecruiters`, `successfactors`, `teamtailor`, `workday`)
- **Concurrency & Rate Limiting (`core/concurrency.py`, `scrapers/base.py`):**
  - Auto AIMD concurrency measuring **pure HTTP RTT** (`last_http_latency_sec`, never `polite_delay`).
  - Rolling latency baseline (`deque(maxlen=30)`), faster ramp-up, `latency_backoff=False` for heterogeneous `multi_host_api` pools.
  - Shared `HostRateLimiter` + `HostRateLimiterRegistry` (jittered slot reservation per `(host, profile)`, interruptible `stop_event`).
  - Keep-alive `FetcherSession` reuse across sitemaps, ATS APIs, and Station F Algolia; flat SmartRecruiters detail pool; HelloWork Stage A→B streaming overlap; parallel Algolia & Eightfold pagination.
- **Filtering & Dedup (`core/filters.py`, `core/geo.py`, `core/dedup.py`):**
  - Compiled inverted keyword index + combined exclusion regexes (~126k URLs/sec vs 137 keywords).
  - 3-layer `DedupIndex` (canonical URL, composite key, pre-normalized `rapidfuzz` SIMD fuzzy ratio with `score_cutoff`).
- **Storage & Async Writer (`core/storage.py`, `main.py`):**
  - `JobStorage.session()` (persistent WAL connection, `synchronous=NORMAL`, `temp_store=MEMORY`, 16 MB cache, cleanly closed on exit for Windows safety) + `batch_transaction()`.
  - Background `db-writer` thread batching up to 64 offers per commit; CSV/XLSX export **disabled by default** in `config.yaml` (`export_tracker: false`; override with `--export-tracker`).
- **Crash-Proof Resumability & Outage Recovery (`core/checkpoint.py`, `core/storage.py`, `main.py`):**
  - SQLite tables: `url_cache` (caches `FILTERED` / `NOT_FOUND` URLs with `url_cache_ttl_days: 14`), `scrape_sessions`, `checkpoint_units`, `pending_candidates`.
  - `NetworkGuard` distinguishes single-site errors from local internet outages via TCP probe (`1.1.1.1:443` / `8.8.8.8:443`), pauses all workers during outages, auto-resumes if connectivity returns within `offline_wait_sec` (default `300s`), or saves a `PAUSED` session cleanly (`NetworkOfflineError`) for `--resume`.
  - Unit-level resume across every scraper: completed sources, Stage A bypass (`stage_a_done` + `pending_candidates`) on sitemap/Algolia sources, per-keyword resume on HelloWork, per-board resume on ATS (plus pending SmartRecruiters seeds), and per-company resume on direct companies.
- **LLM Stage (`core/matcher.py`, `main.py`):**
  - Cached SDK clients per `(provider, api_key)`, exponential backoff retries, parallel `llm_api` scoring/drafting (capped at 2 for `ollama`).

## Completed Milestones

1. **Performance & Parallelism Overhaul**
   - Fixed AIMD bug where `polite_delay` triggered permanent backoff to 1 worker.
   - Added `HostRateLimiterRegistry`, compiled `JobFilters`, `rapidfuzz` dedup, `JobStorage.session()`/`batch_transaction()`, async `db-writer`, keep-alive sessions, flat SmartRecruiters pool, HelloWork streaming, parallel Algolia/Eightfold pagination, and parallel LLM scoring/drafting.
   - Disabled CSV/XLSX exports by default (`export_tracker: false` in `config.yaml`).
2. **Crash-Proof Resumable Pipeline & Internet-Outage Guard**
   - Added `url_cache`, `scrape_sessions`, `checkpoint_units`, and `pending_candidates` tables to `jobs.db`.
   - Added `core/checkpoint.py` (`NetworkGuard`, `RunCheckpoint`, `is_network_exception`, `check_internet_connectivity`).
   - Added `NetworkOfflineError` and wired checkpoint resume + URL outcome caching into all 7 scrapers.
   - Added `--resume`, `--status`, `--fresh`, `--ignore-cache`, and `--offline-wait` CLI flags.
3. **Persistent Engineering Session Memory**
   - Created `PROJECT_STATE.md` and always-on workspace rule `AGENTS.md`.
4. **On-Demand Excel Export (`--export-excel [PATH]`)**
   - Added `--export-excel [PATH]` to `main.py` for standalone post-scrape extraction or end-of-run Excel-only export (`csv_path=None`), keeping `storage.export_tracker: false` in `config.yaml`.
5. **Removed Unused Features & Dead Code**
   - Removed listing-only / card-only mode (`--listing-only`, `--fetch-details`, `ScraperSettings.listing_only`, `CompanyOverrideConfig.listing_only`, `*_fetch_details`, and listing-only branches in all scrapers).
   - Removed stale-job soft expiration (`--expire-stale-days`, `StorageSettings.expire_stale_days`, `JobStorage.expire_stale_jobs`, `JobStatus.EXPIRED`) while keeping `touch_seen` and all existing `jobs.db` columns intact for backwards compatibility.
   - Removed DB maintenance CLI flags (`--prune-non-matching`, `--remove-duplicates`, `--backfill-extract`, `_run_maintenance`) and their backing helpers (`prune_non_matching_new`, `delete_duplicates`, `matches_stored_job`).
   - Removed unreferenced helpers (`RunCheckpoint.get_progress`, `description_similarity`, `load_filters`).
   - Kept LLM/CV scoring, motivation letters, and Excel/CSV export support (`export_tracker: false` in `config.yaml`).
6. **Added Orange Direct Company Scraper & Reusable Phenom People Adapter**
   - Added `ScraplingHttpClient.post_json(...)` (refactored via `_request_response` and `_decode_json_response`) while keeping existing `GET` 1-arg `_session.get(url)` compatibility.
   - Created reusable Phenom People adapter `scrapers/companies/adapters/phenom.py` (`PhenomCompanyScraper`, `refineSearch` pagination with parallel fan-out, and `jobDetail` fetch keyed by `jobSeqNo`).
   - Created `scrapers/companies/sites/orange.py` (`OrangeScraper`, tenant `OYVOCZGB`, `https://orange.jobs/fr/fr`, French location cleanup, `orange-<reqId>` job IDs) and enabled `orange` in `companies.yaml`.
   - Added 14 new unit/integration tests in `tests/test_company_scrapers.py` (140 total passing) and verified live dry-run (`scanned=375, matched=23, kept=3` in `2.6s`).
7. **Added Aptiv Direct Company Scraper & Reusable Workday CXS Adapter**
   - Created reusable Workday CXS adapter `scrapers/companies/adapters/workday.py` (`WorkdayCompanyScraper`: dynamic country/location facet resolution including nested `locationHierarchy`, `limit<=20` clamping, page-1-only `total` capture because Workday returns `total: 0` on `offset > 0`, parallel pagination fan-out, relative `postedOn` parsing, multi-location `externalPath` fallback, and CXS `GET` detail fetch).
   - Created `scrapers/companies/sites/aptiv.py` (`AptivScraper`, `aptiv.wd5.myworkdayjobs.com`, tenant `aptiv`, site `APTIV_CAREERS`, location normalization for `FRA ... - WR/MFG` formats, `aptiv-<jobReqId>` job IDs) and enabled `aptiv` in `companies.yaml`.
   - Added 9 new unit/integration tests in `tests/test_company_scrapers.py` (149 total passing) and verified live dry-run (`scanned=13, matched=1, kept=0` in `2.9s` — the single matched role *Responsable de la transformation numérique (H/F)* requires `5 years`, filtered out by `max_years_required: 3`).
8. **Added AUMOVIO (Continental SCR) Direct Company Scraper & Reusable SmartRecruiters Company Adapter**
   - Created reusable SmartRecruiters company adapter `scrapers/companies/adapters/smartrecruiters.py` (`SmartRecruitersCompanyScraper`: `country` query filter, `limit<=100`, parallel pagination fan-out, title-first contract inference so `Stage`/`Alternance` postings labeled `Full-time` are not misclassified as `CDI`, multi-section `jobAd.sections` detail extraction).
   - Created `scrapers/companies/sites/aumovio.py` (`AumovioScraper`, `sr_slug="Aumovio"`, `aumovio-<refNumber>` job IDs) and enabled `aumovio` in `companies.yaml` (not duplicated in `config.yaml` `ats_boards`).
   - Added 4 new unit/integration tests in `tests/test_company_scrapers.py` (153 total passing) and verified live dry-run (`scanned=14, matched=0, kept=0` in `0.4s` — 12 of 14 live France postings are `Stage`/`Alternance`, and the remaining 2 are `Control Export Coordinator` and `Business Development & Sales Manager - Defense & Security`).
9. **Added Adient Direct Company Scraper (Reused Workday CXS Adapter)**
   - Created `scrapers/companies/sites/adient.py` (`AdientScraper`, `adient.wd3.myworkdayjobs.com`, tenant `adient`, site `External`, location cleanup for `Country,City` and `Adient ...` strings, `adient-<jobReqId>` job IDs) reusing `WorkdayCompanyScraper` with zero adapter changes.
   - Enabled `adient` in `companies.yaml`.
   - Added 8 new unit tests in `tests/test_company_scrapers.py` (161 total passing) and verified live dry-run (`scanned=0, matched=0, kept=0` in `0.8s` — `Location_Country` has 187 global jobs across 17 countries and currently 0 open roles in France; will automatically pick up France openings once posted).
10. **Added Antolin Direct Company Scraper & Reusable SAP SuccessFactors RMK Adapter**
    - Created reusable SAP SuccessFactors RMK adapter `scrapers/companies/adapters/successfactors.py` (`SuccessFactorsCompanyScraper`: `/search/` HTML pagination with parallel fan-out, `.paginationLabel` total parsing, `optionsFacetsDD_country=FR`, `, FR` -> `, France` normalization, `tr.data-row` parsing, `.jobdescription` / JSON-LD detail extraction, `datePosted` parsing, and apply URL extraction).
    - Created `scrapers/companies/sites/antolin.py` (`AntolinScraper`, `https://careers.antolin.com`, `locale="en_US"`) and enabled `antolin` in `companies.yaml`.
    - Added 4 new unit/integration tests in `tests/test_company_scrapers.py` (165 total passing) and verified live dry-run (`scanned=8, matched=0, kept=0` in `0.6s` — currently 0 France roles on Antolin's portal; non-French rows are filtered out cleanly).
11. **Added Marelli Direct Company Scraper & SuccessFactors RMK Tile View Support**
    - Extended `scrapers/companies/adapters/successfactors.py` to support **Tile View** (`li.job-tile` scoped to `div.sub-section-desktop`, `#tile-search-results-label` including `"Showing 1 Job"` single-result label) and `, FR, <postal>` -> `, France` location cleanup.
    - Created `scrapers/companies/sites/marelli.py` (`MarelliScraper`, `https://jobs.marelli.com`, `page_size=15`, `locale="en_US"`) and enabled `marelli` in `companies.yaml`.
    - Added 3 new unit/integration tests in `tests/test_company_scrapers.py` (168 total passing) and verified live dry-run (`scanned=1, matched=0, kept=0` in `5.2s` — Tile View parsed the single `optionsFacetsDD_country=FR` hit and filtered out the London/GB job cleanly).
12. **Added Robert Bosch France & ZF Direct Company Scrapers (Reused SmartRecruiters & SuccessFactors Adapters)**
    - Promoted Bosch from `config.yaml`'s `ats_boards` to `scrapers/companies/sites/bosch.py` (`BoschScraper`, `sr_slug="BoschGroup"`, `bosch-<refNumber>` job IDs) to avoid duplicate scraping during `--source all`.
    - Created `scrapers/companies/sites/zf.py` (`ZfScraper`, `https://jobs.zf.com`, Table View, `locale="en_US"`).
    - Enabled `bosch` and `zf` in `companies.yaml`, added 2 end-to-end tests in `tests/test_company_scrapers.py` (170 total passing), and verified live concurrent dry-run (`bosch: scanned=24, matched=1, kept=0, 1.1s`; `zf: scanned=7, matched=0, kept=0, 1.2s`).
13. **Added Autoliv, Garrett Motion, PHINIA & Valeo Direct Company Scrapers + Teamtailor & Oracle Cloud Adapters**
    - Updated `BaseCompanyScraper._build_offer` in `scrapers/companies/base.py` to upgrade generic `"France"` location when Stage B returns a specific city.
    - Created reusable `scrapers/companies/adapters/teamtailor.py` (`TeamtailorCompanyScraper`: `/jobs` HTML pagination + JSON-LD `JobPosting` detail parsing) and `scrapers/companies/adapters/oracle_cloud.py` (`OracleCloudCompanyScraper`: `recruitingCEJobRequisitions` parallel REST pagination + `recruitingCEJobRequisitionDetails` detail fetch).
    - Created `autoliv.py` (Teamtailor), `garrett.py` (Oracle Cloud `CX_2001`), `phinia.py` (Workday `PHINIA_Careers`), and `valeo.py` (Workday `valeo_jobs`) under `scrapers/companies/sites/` and enabled all 4 in `companies.yaml`.
    - Added 4 unit/integration tests in `tests/test_company_scrapers.py` (174 total passing) and verified live concurrent dry-run (`autoliv: 5/1/1, 3.0s`; `garrett: 75/0/0, 5.0s`; `phinia: 6/1/0, 2.4s`; `valeo: 128/7/3, 10.3s`).
14. **Added 12 Automotive Direct Company Scrapers (25 Total Enabled)**
    - Minor adapter fixes: reset partial SuccessFactors `total_count < len(rows)` to `0` (`successfactors.py`), added `div.jobDisplay` fallback for custom SuccessFactors detail templates (`successfactors.py`), and added parent `<li>` lookup in `teamtailor.py` for SOGEFI's card layout.
    - Added 10 adapter-backed scrapers (`opmobility`, `novares`, `lear`, `schaeffler`, `mahle`, `tenneco`, `te_connectivity`, `magna`, `borgwarner`, `sogefi`) and 2 bespoke HTML scrapers (`purflux` on Layan, `treves` on `treves-group.com`), all enabled in `companies.yaml`.
    - Skipped **TESCA France** (`tescagroup.com/en/nous-rejoindre/`) — only hosts a spontaneous application form with no public job listings.
    - Fixed TE Connectivity sitemap parsing (`te_connectivity.py`) to strip numeric postal codes before French-city matching (eliminating foreign postal-code false positives from `87` down to `2` genuine French roles) and parsed `Posting Start Date`.
    - Added 3 unit/integration tests in `tests/test_company_scrapers.py` (177 total passing) and verified live dry-runs for all 12 scrapers (`status=ok` across the board).
15. **Added 12 More Automotive/Industrial Direct Company Scrapers (37 Total Enabled) + Lever Adapter**
    - Created reusable `scrapers/companies/adapters/lever.py` (`LeverCompanyScraper`: Lever JSON API with inline descriptions and title-first contract inference).
    - Added 10 adapter-backed scrapers (`michelin`, `renault`, `delfingen`, `nxp` on Workday; `skf`, `knorr_bremse`, `constellium` on SuccessFactors; `denso`, `saint_gobain` on SmartRecruiters; `verkor` on Lever) and 2 bespoke scrapers (`astemo` HTML+JSON-LD, `motherson` Next.js `__NEXT_DATA__`), all enabled in `companies.yaml`.
    - Skipped 4 portals that cannot be scraped cleanly without auth/TLS/WAF workarounds: **STMicroelectronics** (`403 Not authorized for PCSX` on Eightfold), **ACC** (`401 Unauthorized` on Taleez), **Harman** (TLS `curl (60)` missing local issuer cert), and **JTEKT** (no public job board).
    - Added 3 unit/integration tests in `tests/test_company_scrapers.py` (180 total passing) and verified live dry-runs for all 12 new scrapers (`michelin`, `renault`, `delfingen`, `nxp`, `skf`, `knorr_bremse`, `constellium`, `denso`, `saint_gobain`, `verkor`, `astemo`, `motherson` — all clean `ok`).
16. **Fixed JobTeaser Stage A Recall Bug & City-vs-Region Location Overwrite**
    - In `scrapers/jobteaser.py` (`filter_jobteaser_sitemap_entries`), unlocated `/fr/` sitemap slugs with no foreign marker now defer `france_only` validation to Stage B JSON-LD (`addressCountry` + `jobLocation`), while still dropping foreign `/fr/` slugs and unlocated `/en/` slugs. Explicit-city slugs are sorted ahead of unlocated `/fr/` slugs.
    - Added `_preserve_city_over_region` in `scrapers/jobteaser.py` so Stage B keeps `Lille`, `Bordeaux`, `Laval`, `Puteaux`, etc. instead of replacing them with multi-word region names (`Hauts-de-France`, `Nouvelle-Aquitaine`, `Pays-de-la-Loire`).
    - Added 2 regression tests in `tests/test_scrapers.py` (182 total passing) and verified live dry-run: Stage A matches jumped **143 → 510 (+257%)** with clean city names.
17. **Hardened Sitemap Shard Timeout & Retry Handling (`scrapers/base.py`)**
    - Increased sitemap session timeout floor to `max(timeout_sec, 45.0)` inside `load_sitemap_entries`.
    - Added 3 retries with interruptible backoff and fresh `_REAL_FETCHER_SESSION` handles in `_fetch_xml_with`, plus graceful per-shard skip logging if a single shard still fails after retries (preserving `HumanInterventionRequiredError`, `NetworkOfflineError`, and `ScrapingCancelledError` propagation).
    - Added `test_load_sitemap_entries_retries_transient_timeout` in `tests/test_scrapers.py` (183 total passing).

## Key Decisions & Gotchas

- **CSV/XLSX exports:** User does not want `.csv`/`.xlsx` files generated during normal runs; `config.yaml` sets `export_tracker: false`. Code default in `StorageSettings` remains `True` so existing CLI tests stay compatible.
- **Windows SQLite handles:** Never leave a `sqlite3.Connection` open outside `with storage.session():`, or `reset_database()` / `unlink()` raises `PermissionError`.
- **Test monkeypatch contracts:**
  - Keep `ATSBoardsScraper._fetch_json(self, url, timeout_sec)` exact 2-arg signature.
  - Use `FetcherSession` in `load_sitemap_entries` / Station F / ATS only when `Fetcher is _REAL_FETCHER`.
  - In `main.py`, inspect `scraper.configure_incremental` signature before passing optional kwargs (`cached_skip_urls`, `on_url_outcome`, `checkpoint`) so legacy/mock scrapers keep working.
  - Only use `HostRateLimiter` in `ScraplingHttpClient` when `delay_fn is BaseScraper.polite_delay`.

## Common Commands

```powershell
# Inspect DB totals, URL cache, and paused session progress
python main.py --status

# Start/run fast scraping (no CSV/XLSX, caches rejected/404 URLs)
python main.py --catch-only

# Resume a paused or interrupted session exactly where it stopped
python main.py --resume --catch-only

# Start a fresh session (abandoning any previous paused session)
python main.py --fresh --catch-only

# Pause immediately if internet drops instead of waiting 300s
python main.py --catch-only --offline-wait 0

# Force re-checking cached FILTERED/404 URLs
python main.py --catch-only --ignore-cache

# Export jobs.db to Excel (.xlsx) only — standalone after scraping (default path or custom)
python main.py --export-excel
python main.py --export-excel my_jobs.xlsx

# Or scrape and export Excel once at the end
python main.py --catch-only --export-excel

# Opt-in Excel/CSV export
python main.py --skip-scrape --catch-only --export-tracker

# Run tests
python -m pytest -q
```

## Next Steps / Ideas

- Optional: Add more direct company scrapers under `scrapers/companies/sites/`.
- Optional: Commit pending changes cleanly in small atomic git commits (`git status` / `git diff`).
- Optional: Run a live `python main.py --catch-only` followed by `python main.py --status` to confirm `url_cache` savings in practice.
