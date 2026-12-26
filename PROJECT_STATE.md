# Agentic Job OS — Project State & Continuity Log

> **Living handoff document.** Updated after every milestone so work can resume seamlessly after internet drops, restarts, or new chat sessions.

## Current Status

- **Branch:** `main`
- **Last updated:** 2026-12-26
- **Test baseline:** All 286 unit/integration tests passing (`python -m pytest -q`)
- **Runtime:** Python 3.12.5, Node v22.17.0, React 18 + Vite 5 + Tailwind 3.4, `rapidfuzz 4.0.1`, `scikit-learn 1.6.1`, `ollama 0.6.0`, `python-docx 1.2.0`, SQLite WAL (`data/jobs.db`)

## Architecture Snapshot (Extensible Modular Layered Layout)

- **Root:** thin `main.py` (~33 lines), `config/` (`app.yaml`, `filters.yaml`, `companies.yaml`, `scoring.yaml`, `cv_profile.yaml`, `agentic.yaml`), `data/` (`jobs.db`, `cv/`, `exports/`, `letters/` — gitignored).
- **Shared Foundation (`shared/`):** `models.py` (data models + `load_config`), `db.py` (`JobStorage`), `logging.py` (standard `jobos.<layer>` console + JSONL logging to `data/logs/pipeline.jsonl`), `control.py` (universal `RunController`, `RunCancelledError`, Windows hotkeys `Ctrl+S`/`q`, OS signal handling `SIGINT`/`SIGTERM`/`SIGBREAK`, cancel hooks, external `python main.py stop` IPC via `data/runtime/`), `llm.py` (cached SDK clients + retries + provider resolution), `text.py` (`fold_accents`, `norm`, `segments`, `is_optional`, `sha1_of`). Strict rule: `shared/` never imports from `layers/`.
- **Layer 1 — Scraping (`layers/scraping/`):** `service.py` (`SCRAPERS`, `run_scrape_pipeline`, `persist_or_enrich_offer`, `print_companies_table`), `base.py`, `boards/` (`hellowork`, `jobteaser`, `welcometothejungle`, `startupmap`, `stationf`, `ats_boards`), `companies/` (37 auto-discovered direct company sites + adapters; registry scans `layers.scraping.companies.sites`), `utils/` (`concurrency`, `checkpoint`, `dedup`, `geo`, `extractor`).
- **Layer 2a — Cleaning (`layers/cleaning/`):** `service.py` (`CleaningService`, `run_clean`), `filters.py`, `gate.py`, `languages.py`, `workmode.py`.
- **Layer 2b — Scoring (`layers/scoring/`):** `service.py` (`ScoringService`, `run_score`, `run_init_profile`, `run_legacy_scoring`, `print_top_jobs`, `format_explain_job`), `config.py`, `profile.py`, `skills.py`, `prescore.py`, `aggregate.py`, `heuristic.py`.
- **Layer 3 — Application Prep (`layers/application/`):** `service.py` (`ApplicationService`), `letters.py` (legacy Markdown motivation letters).
- **Agentic Layer (`layers/agentic/`):** `service.py` (`AgenticService`), `config.py` (`config/agentic.yaml`), `models.py`, `grounding.py` (contact extraction + deterministic numeric/language/placeholder/company checks), `providers/` (pluggable `ragarenn` default with dynamic `/models` discovery, model-cascade failover & non-blocking parallel pacing, `FailoverProvider` auto/notify-only fallback to local `ollama` with serialized VRAM lock, plus `openai`, `gemini`, `anthropic`), `renderers/` (atomic one-page A4 Word `.docx` renderer with 3 typography tiers + Windows-safe filenames), `agents/` (`MotivationLetterAgent` Plan → Draft → Verify/Critic/Revise → Render loop; `CVTailorAgent` stub for postponed LaTeX CV tailoring).
- **Layer 4 — Tracking & Exports (`layers/tracking/`):** `service.py` (`TrackingService`, `print_status`, `run_standalone_excel_export`).
- **CLI (`cli/`):** `app.py` (subcommand router + legacy flat-flag compatibility + global `RunController`), `common.py`, `commands/` (`scrape.py`, `clean.py`, `score.py`, `draft.py`, `track.py`, `agent.py`, `stop.py`).
- **Sources (7):** `hellowork`, `jobteaser`, `welcometothejungle`, `startupmap`, `stationf`, `ats_boards`, `companies` (37 enabled under `layers/scraping/companies/sites/`).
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
- **Layer 2 Cleaning & Professional CV Scoring (`core/layer2/`, `scoring.yaml`, `cv_profile.yaml`):**
  - **2a Hard-filter gate (`gate.py`, `languages.py`, `workmode.py`)**: source-aware France geo (trusts French boards & `company:*` unless explicit foreign marker; fixed `"La Hague"` vs `"The Hague"` collision in `core/geo.py`), configurable `experience_range_policy` (`min` / `mid` / `max`), language detection vs `cv_profile.yaml` (`fr: B1`, `en: C1`, `ar: Native`) ignoring non-language context and nice-to-have mentions, work-mode detection rejecting 100% remote while protecting hybrid & negated/temporary-perk mentions, `gate_version` hash caching, soft `FILTERED_OUT` status (never hard-deletes), and `--restore-filtered`.
  - **CV Profile (`profile.py`, `skills.py`)**: supports `.pdf`, `.tex` (LaTeX stripped), `.md`, `.txt` via `--init-profile` (deterministic bilingual skill extraction + optional `--with-llm` enrichment). User-editable `cv_profile.yaml` is the ground truth.
  - **Stage 1 Fast Pre-Score (`prescore.py`, `skills.py`)**: local offline TF-IDF cosine similarity (`scikit-learn`) + must-have/nice-to-have skill coverage + fuzzy title fit + experience fit + language fit + logistics fit. Runs on all `CLEANED` offers in seconds with zero API/LLM calls.
  - **Stage 2 Deep Ollama Judge (`judge.py`, `aggregate.py`)**: local Ollama (`qwen3.8:27b`, `temperature=0`, `think=False`, `keep_alive="10m"`) grades 8 anchored 0–5 rubric dimensions with verbatim evidence quotes. Anti-hallucination validator strips quotes not found in CV/JD; pure deterministic aggregation computes weighted 0–100 score, knockout caps, Tier A/B/C/D, and recommendation. Each judged offer commits immediately (Ctrl+C safe).
  - **SQLite tables (`core/storage.py`)**: `job_cleaning` and `job_evaluations`; new statuses `CLEANED`, `FILTERED_OUT`, `SCORED`; `export_tracker` appends `tier`, `recommendation`, `pre_score`, `work_mode`, `missing_keywords`, `filter_reason` (preserving existing column positions).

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
18. **Implemented Layer 2: Cleaning Gate & Hybrid CV-Based Scoring (`core/layer2/`, `scoring.yaml`, `cv_profile.yaml`)**
    - Added `scoring.yaml` (gate rules, Stage 1 weights, Stage 2 Ollama rubric weights, knockout caps, tiers) and starter `cv_profile.yaml` (`fr: B1`, `en: C1`, `ar: Native`, `onsite`/`hybrid`, open to relocation, no visa sponsorship needed).
    - Added `core/layer2/`: `config.py`, `workmode.py`, `gate.py`, `skills.py`, `prescore.py`, `aggregate.py`, `judge.py`, `pipeline.py` (reusing existing `text.py`, `profile.py`, `languages.py`).
    - Extended `JobStatus` (`CLEANED`, `FILTERED_OUT`, `SCORED`), `SearchConfig` (`scoring_path`, `profile_path`), and `JobStorage` (`job_cleaning`, `job_evaluations`, restore/explain/stats helpers, Layer 2 columns appended to end of `TRACKER_COLUMNS`).
    - Fixed `core/geo.py` `"hague"` -> `"the-hague", "den-haag", "la-haye"` (eliminated 5 ORANO `"La Hague, Normandie"` false rejects).
    - Added CLI flags: `--clean`, `--force`, `--restore-filtered [CATEGORY]`, `--init-profile`, `--with-llm`, `--cv PATH`, `--score`, `--prescore-only`, `--top N`, `--show-top [N]`, `--explain ID`, `--llm-model NAME`, plus Layer 2 funnel in `--status`.
    - Updated `config.yaml` (`scoring_path`, `profile_path`, `llm.provider: "ollama"`, `llm.models.ollama: "qwen3.8:27b"`, keeping `export_tracker: false`).
    - Added 23 new tests in `tests/test_layer2.py` (**206 total passing**).
    - Verified read-only `python main.py --clean --dry-run` on live `jobs.db` (4,911 `NEW` → **4,760 `CLEANED`, 151 `FILTERED_OUT`**: 62 language, 45 experience, 25 keyword, 13 full_remote, 4 short_description, 2 missing_metadata, **0** false location rejects).

19. **Refactored Repository into Clean 5-Layer Architecture (`shared/`, `layers/`, `cli/`, `config/`, `data/`)**
    - Moved all YAML configs into `config/` (`app.yaml`, `filters.yaml`, `companies.yaml`, `scoring.yaml`, `cv_profile.yaml`) and runtime artifacts into `data/` (`jobs.db`, `cv/`, `exports/`, `letters/`) — verified zero data loss (`NEW=4911, DUPLICATE=956`).
    - Created `shared/` (`models.py`, `db.py`, `llm.py`, `text.py` including `fold_accents` so `shared/` has zero imports from `layers/`).
    - Reorganized all existing modules into `layers/{scraping,cleaning,scoring,application,tracking}/`, each with a clean `service.py` ready to power both CLI and a future Dashboard.
    - Updated `layers/scraping/companies/registry.py` discovery package to `layers.scraping.companies.sites` (all 37 companies auto-discovered).
    - Split the 1,385-line `main.py` into `cli/` (`app.py`, `common.py`, `commands/{scrape,clean,score,draft,track}.py`) and reduced `main.py` to 33 lines (preserving legacy flat-flag compatibility and test monkeypatch hooks).
    - Deleted old `core/` and `scrapers/` directories and root YAML files; updated all imports across 80+ files.
    - Added `tests/test_cli_subcommands.py` and verified **`python -m pytest -q`: 207 passed in 6.72s**.
20. **Wired Bilingual LaTeX CVs (`en` + `fr`) & Grounded `config/cv_profile.yaml`**
    - Pointed `config/app.yaml` to `data/latex CVs/MAKKAWI_Mohamad_CV_{en,fr}/main.tex` via `cv_path` + new `cv_paths` map; added `data/latex CVs/` to `.gitignore`.
    - Added `SearchConfig.cv_paths` in `shared/models.py`.
    - Upgraded `_latex_to_text` in `layers/scoring/profile.py` to strip layout macros (`\includegraphics`, `\color`, minipage args, `\hfill`, `\makebox`), preserve escaped symbols (`&`, `#`, `%`, `_`), and unwrap `\resumeSubheading`, `\resumeSubItem`, `\resumeItemNoTitle`, `\resumeItemSingle`, and `\href`.
    - Added bilingual `cv_texts` / `cv_for_language()` to `CandidateProfile`, wired language-matched CV selection into `prescore.py` (per-language TF-IDF similarity + skills from both CVs), `judge.py`, `scoring/service.py`, `cleaning/service.py`, and `application/service.py` (French letters use FR CV; English letters use EN CV).
    - Populated `config/cv_profile.yaml` with Mohamad's real details grounded in both LaTeX CVs (34 skills, 20 tools, 7 domains, 3 education entries, 3 experiences, 3 achievements, 3 certifications) while preserving confirmed preferences (`fr: B1`, `en: C1`, `ar: Native`, `onsite`/`hybrid`, open to relocation, no visa sponsorship).
    - Added `test_latex_resume_macros_and_bilingual_cv_loading` in `tests/test_layer2.py` (**208 total passing**) and verified clean extraction on both real `.tex` files.

21. **Promoted Fast Local Multi-Signal Scoring to Default `python main.py score` (No LLM by Default) + Live Progress Logging**
    - Renamed `prescore:` to `scoring:` in `config/scoring.yaml` (keeping `llm_judge:` as optional opt-in via `--with-llm`). `layers/scoring/config.py` reads both new `scoring:`/`llm_judge:` and legacy `prescore:`/`judge:` keys.
    - Renamed `[PreScore ...]` reasons to `[Score {tier} | {recommendation}]` in `layers/scoring/prescore.py`, added recommendation computation and bilingual TF-IDF progress log lines.
    - Updated `layers/scoring/service.py` so `python main.py score` runs local scoring directly (`stage="scored"`, `model="local-scoring"`, promotes `>= shortlist_min_score` to `SHORTLISTED`, `D` to `REJECTED`, `C` to `SCORED`), logs config/CV/pool banner, progress every 250 offers (or per-offer with `--verbose`), `=== SCORING SUMMARY ===`, and a Top 5 preview.
    - Updated `cli/commands/score.py` and `cli/app.py` (`--verbose` / `-v` added; `--with-llm` opt-in; `--prescore-only` kept hidden for backwards compat).
    - Updated `tests/test_cli_subcommands.py` and `tests/test_layer2.py` (**208 passed in 8.68s**).

22. **Removed LLM Judge Feature Completely, Fixed Scoring Calibration & Missing Title-Tool Caps, Cleaned Logging**
    - Deleted `layers/scoring/judge.py` and removed `llm_judge:` from `config/scoring.yaml`, `JudgeConfig` from `layers/scoring/config.py`, and `--with-llm` / `--prescore-only` / `--llm-model` from `cli/commands/score.py` and `layers/scoring/service.py`.
    - Removed `math.sqrt()` TF-IDF inflation (switched to linear `p98` scaling, floor `0.25`), added Bayesian smoothing + depth factor in `_skill_coverage`, tightened fuzzy title weight (`0.92` → `0.70`), and added `_SPECIALIZED_TITLE_TOOLS` missing title-tool penalty (`-35` title, `missing_title_tool` cap `58`) so specialist roles like *Salesforce Business Analyst* don't outrank CV-aligned matches.
    - Added fast pre-filter pass in `extract_skills()` (`layers/scoring/skills.py`).
    - Replaced repetitive progress logs with clean 500-offer checkpoints, `min/median/max` score range summary, and Top 10 preview with matched skills.
    - Verified real DB distribution (`min=17, median=49.0, p90=58, p95=60, p98=62, p99=64, max=75`) and calibrated tiers in `config/scoring.yaml` (`A: 65, B: 60, C: 55, shortlist_min_score: 62`).
    - Updated `tests/test_layer2.py` (added `test_missing_title_tool_cap_ranks_agentic_above_salesforce`), `README.md`, and verified **`python -m pytest -q`: 208 passed**.

23. **Standard Structured Logging & Extensible Layered Naming**
    - Created `shared/logging.py` (`configure_logging`, `get_logger`, `log_event`) with dynamic stdout handler (`HH:MM:SS | LEVEL | layer | message`, pytest `capsys`-safe) and Windows-safe JSONL handler writing `data/logs/pipeline.jsonl` (ignored in `.gitignore`) for future UI/Dashboard streaming.
    - Wired standard logging into `cli/app.py`, `cli/common.py`, `cli/commands/{clean,draft}.py`, `layers/cleaning/service.py`, `layers/scoring/{prescore,service}.py`, `layers/application/service.py`, and `layers/tracking/service.py`.
    - Removed hardcoded `"5-layer"` phrasing across `README.md`, `cli/app.py`, `cli/commands/*.py`, and `PROJECT_STATE.md` (now described as an extensible modular layered architecture).
    - Added `tests/test_logging.py` (**209 passed**).

24. **Added Extensible Agentic Layer (`layers/agentic/`) with One-Page A4 Word (`.docx`) Motivation Letters**
    - Added `python-docx>=1.1.0` to `requirements.txt` (installed `1.2.0`), created `config/agentic.yaml`, wired `agentic_path` in `config/app.yaml` and `shared/models.py`.
    - Added idempotent `agent_artifacts` table + helpers (`save_agent_artifact`, `get_agent_artifacts`, `get_agent_artifact_counts`) to `shared/db.py`, and surfaced artifact counts in `layers/tracking/service.py` when present.
    - Created `layers/agentic/`:
      - `config.py` / `models.py` / `grounding.py` (dynamic contact extraction from overrides → `cv_profile.yaml` → LaTeX CV headers, EN/FR detection, numeric grounding with EN/FR decimal normalization, placeholder/markdown/company/page-fit checks).
      - `providers/` (`BaseLLMProvider`, registry/factory, `OllamaProvider` with `think=False`, `<think>` stripping, fallback for non-thinking models, health check; plus `OpenAIProvider`, `GeminiProvider`, `AnthropicProvider`).
      - `renderers/` (atomic A4 Word `.docx` renderer matching the LaTeX CV palette, 3 adaptive typography tiers, localized EN/FR date & subject, Windows-safe filenames).
      - `agents/` (`BaseAgent`, `MotivationLetterAgent` Plan → Draft → Verify/Critic/Revise → Render loop, and `CVTailorAgent` stub for postponed LaTeX CV tailoring).
      - `service.py` (`AgenticService` with dry-run, single-job lookup, tier/score/status filtering, sequential Ollama safety, artifact persistence, `DRAFTED` status promotion).
    - Added CLI subcommand `python main.py agent {letter,status}` (`cli/commands/agent.py`, registered in `cli/app.py`), keeping legacy `layers/application/` and `draft` untouched.
    - Verified live: `agent status --check-health` confirms Ollama + `qwen3.8:27b` ready; `agent letter --limit 3 --dry-run` selects top 3 `SHORTLISTED` offers with language-matched EN/FR CVs.
    - Added `tests/test_agentic.py` (7 comprehensive tests; **216 total passing**).

25. **Added RAGaRenn LLM Provider with Dynamic Model Discovery, Parallel Execution & Ollama Failover**
    - Created `layers/agentic/providers/ragarenn.py` (`RAGaRennProvider`, OpenAI-compatible Open WebUI API at `https://sso-chat.ragarenn.univ-rennes.fr/api`): TTL-cached `GET /models` discovery, non-chat exclusion filter, ordered preference selection, mid-run `404`/`503`/`429` cascade to next live model, prompt-only JSON fallback on `response_format` `400`/`422`, fast fail on `401`/`403`/network errors, and non-blocking start-stagger pacing (`min_delay_sec=0.3`) so parallel workers run HTTP calls concurrently.
    - Created `layers/agentic/providers/failover.py` (`FailoverProvider`) wrapping primary + fallback with one-time alert banner, `"auto"` (default, records `fallback_from` provenance in SQLite `agent_artifacts`) and `"notify_only"` (`--no-fallback`) modes, and combined dual health checks.
    - Added thread-safe `_infer_lock` and `list_models()` to `OllamaProvider` so concurrent failover calls serialize cleanly without GPU VRAM thrashing.
    - Updated `config/agentic.yaml` (`provider: "ragarenn"`, `fallback_provider: "ollama"`, `fallback_mode: "notify_only"`, `max_workers: 3`), `.env.example` (`RAGARENN_API_KEY`), `layers/agentic/config.py`, `layers/agentic/agents/motivation_letter.py` (actual provider/model/`fallback_from` provenance), `layers/agentic/service.py` (parallel `ThreadPoolExecutor` for remote providers, sequential for Ollama, `print_models()`), and `cli/commands/agent.py` (`--workers`, `--no-fallback`, `--auto-fallback`, `agent models`).
    - Added 3 new tests in `tests/test_agentic.py` (**219 total passing**).

26. **Fixed Clickable Word Hyperlinks, Table-Free Executive A4 Redesign & Salutation Language Guard**
    - Fixed `layers/agentic/renderers/word_letter.py`: replaced plain blue contact text with real clickable OOXML `<w:hyperlink r:id="..." w:history="1">` external relationships (`mailto:`, `https://www.linkedin.com/in/...`, `https://github.com/...`).
    - Replaced all 3 adjacent Word tables (which caused merged-table border bugs, misaligned subject box edges, and visible table handles) with a **100% table-free** LaTeX-grade **`Cambria`** A4 executive layout matching the candidate's CV palette (`#1A365D`, `#1F2937`, `#2B6CB0`, `#4A5568`, `22mm/24mm` margins, `10.5pt`, `1.18` spacing): clean 2-line letterhead with edge-to-edge `0.75pt` navy rule, native right-aligned tab stop for recipient/formal localized date (`le 25 décembre 2026` in FR), crisp subject line with `#CBD5E1` hairline divider, zero empty spacer paragraphs, and `_sanitize_salutation_and_signoff()` guard.
    - Updated `layers/agentic/grounding.py` (clean `\href{...}{display}` casing + deterministic salutation/sign-off language leak check) and `layers/agentic/agents/motivation_letter.py` (strict EN/FR salutation/sign-off & concise subject instructions).
    - Updated `tests/test_agentic.py` (`len(doc.tables) == 0`, hyperlink targets, zero empty spacers, mixed-language salutation/sign-off guard, FR formal date).

27. **Added Universal Cooperative Stop/Cancellation Across All Pipeline Layers**
    - Created `shared/control.py`: `RunController`, `RunCancelledError`, active-controller registry (`get_stop_event`, `is_stop_requested`, `check_stop`, `interruptible_sleep`, `register_cancel_hook`), Windows TTY hotkey polling (`Ctrl+S`, `'q'`/`'Q'`, ignoring extended arrow keys), OS signal handling (`SIGINT`, `SIGTERM`, `SIGBREAK`) with exact handler restoration, cross-platform PID checks/termination, and per-run IPC files in `data/runtime/` (gitignored).
    - Created `cli/commands/stop.py` (`python main.py stop [--force] [--list] [--wait SEC] [--no-wait]`), registered `"stop"` in `cli/app.py` (plus legacy `--stop`), wrapped CLI command execution in `RunController.activate(...)`, and added non-daemon thread `os._exit(130)` fallback in `main.py`'s `__main__` block for stuck force-quit exits.
    - Wired stop checks, interruptible sleeps, future cancellation, and client-close cancel hooks into Layer 1 scraping (`layers/scraping/{base,service,utils/concurrency}.py`), Agentic layer (`layers/agentic/{models,service,agents/motivation_letter,providers/*}.py`), Layer 2a cleaning (`layers/cleaning/service.py`), Layer 2b scoring (`layers/scoring/{prescore,service}.py`), Layer 3 drafting (`layers/application/service.py`), Layer 4 tracking (`layers/tracking/service.py`), and `shared/llm.py`. `FailoverProvider` never alerts or switches to Ollama on user cancellation.
    - Added 8 tests in `tests/test_run_control.py` (**227 total passing**).

28. **Added Proactive French-Market Outreach Feature (`python main.py swarm`, Drafts Only)**
    - Added `outreach:` config block in `config/agentic.yaml` (`enabled`, `daily_limit`, `lookback_days`, `word_count_range`, `languages`, `default_provider: "graph"`, `default_account: "hotmail"`, structured `accounts:` map supporting future aliases) and matching dataclasses/loader in `layers/agentic/config.py`.
    - Added `RunAlreadyActiveError` and atomic PID-verified `single_run_lock` in `shared/control.py`, plus `outreach_ledger` table and dedup/cooldown helpers (`is_outreach_on_cooldown`, `record_outreach_draft`, `get_outreach_history`) in `shared/db.py`.
    - Added `layers/application/draft_providers/` (`BaseDraftProvider` protocol + `GraphDraftProvider` using `https://login.microsoftonline.com/consumers` & `Mail.ReadWrite` only with `msal` token cache at `data/runtime/ms_token_cache.bin`, zero-auth `EmlDraftProvider` writing `X-Unsent: 1` `.eml` files to `data/drafts/`, and `ImapDraftProvider` appending to `Drafts` via `imaplib` with env-var credentials).
    - Added `layers/application/outreach.py` (`build_swarm_prompt`, `run_agy_swarm`, `validate_outreach_payload`, `OutreachService`) and `cli/commands/swarm.py` registered in `cli/app.py` supporting `--scheduled`, `--dry-run`, `--limit`, `--provider`, `--account`, and `--lookback-days`. Logs structured events to `data/logs/pipeline.jsonl`; strictly uses `data/jobs.db` only as a dedup/cooldown ledger (untouched in `--dry-run`).
    - Added `shared/cv_builder.py` (`build_latex_cv`, `ensure_cv_pdfs_up_to_date`): compiles changed LaTeX CVs in a temp directory (zero `.aux`/`.log` junk) into `<cv_folder>/MAKKAWI_Mohamad_CV.pdf`, auto-triggered at CLI startup (`cli/common.py`) and before outreach preflight. Updated `config/agentic.yaml` & `layers/agentic/config.py` defaults to point directly to `data/latex CVs/{fr,en}/MAKKAWI_Mohamad_CV.pdf`.
    - Added `tests/test_swarm_outreach.py` and `tests/test_cv_builder.py`. Includes live `agy --output-format stream-json` progress streaming + `data/runtime/swarm_agy_last.log`, fail-fast provider & CV preflight, configurable `config/outreach_prompt.md` (`--prompt-file`, `--show-prompt`), `--from-json` reuse, and default-ON CV + `MotivationLetterAgent` one-page A4 `.docx` motivation letter attachments across Graph, EML, and IMAP. Did not modify `layers/cleaning/`, `layers/scoring/`, or `layers/agentic/renderers/`.

29. **Added Production-Quality REST API Layer (`api/`, `/api/v1/`)**
    - Added modular monolith FastAPI backend (`api/`) without modifying `shared/`, `layers/`, `cli/`, or `main.py`.
    - Reuses existing SQLite WAL `data/jobs.db` via idempotent versioned `api_*` migrations (`api_schema_migrations`, `api_executions`, `api_execution_logs`, `api_approvals`, `api_schedules`, `api_audit_logs`, `api_scheduler_locks`).
    - Implemented all 9 `/api/v1/` route groups: `system` (split liveness/readiness/health/status/metrics), `agents` (honestly reports `cv_tailor` unavailable -> `501`), `workflows`, `executions` (explicit 6-state machine, cooperative cancel via `RunController`, safe retry guarding side-effecting actions, restart recovery), `jobs` (paginated/filtered/searched/sorted read-only), `applications` (read-only, no auto-apply), `approvals` (atomic admin-only approve/reject + duplicate prevention + audit logs), `schedules` (interval & pure-Python 5-field UTC cron, overlap prevention, SQLite leader election), and `logs` (unified redacted execution/audit/JSONL feed).
    - Implemented security stack: SHA-256 constant-time Bearer/`X-API-Key` auth with `reader`/`operator`/`admin` scopes, `python -m api.security.keygen`, fail-closed production startup, docs disabled in production, strict CORS, body size limit (`413`), sliding-window rate limiting (`429` + `Retry-After`), security headers, request IDs, and regex/key-based secret redaction.
    - Added deployment & docs: updated `requirements.txt`, created `.env.example`, `Dockerfile`, `docker-compose.yml` (loopback-bound for Tailscale + optional `split-worker` profile), `docs/API.md`, and API quick-start in `README.md`.
    - Added `tests/api/` suite (26 tests; fixtures live in `tests/api/helpers.py` with no `tests/api/__init__.py` or `tests/api/conftest.py` to avoid shadowing root `api/` or `tests/conftest.py`). Verified **279 passed** (`python -m pytest -q`).

30. **Implemented Full Stitch Dashboard (`dashboard/`) & Single-Owner Backend Extensions**
    - **Single-owner auth simplification (`api/config.py`, `api/security/auth.py`, `api/security/keygen.py`, `api/dependencies/container.py`):** Replaced multi-role RBAC (`reader`/`operator`/`admin`) with a single `OWNER_PRINCIPAL` (`JOBOS_API_TOKEN`, keeping legacy role tokens as fallbacks). Development mode allows tokenless local access; production mode still fails closed without a token.
    - **Human-reviewed email sending (`layers/application/draft_providers/graph.py`):** Added `GraphMailSender` (`Mail.Send` + optional `SMTP_*` fallback) kept strictly separate from `GraphDraftProvider` (automated `/swarm` remains drafts-only).
    - **New dashboard API endpoints:**
      - Jobs: `GET /api/v1/jobs/summary`, `easy_apply`/`new_scrape`/`exclude_duplicates` filters, `ats_boards`/`companies` source groups, `sort_by=tier|location`, `PATCH /api/v1/jobs/{job_id}/status`, `GET/PUT /api/v1/jobs/{job_id}/letter`, `GET /api/v1/jobs/{job_id}/letter/download`.
      - System: `GET /api/v1/system/tech-health` (`?live=true`), `POST /api/v1/system/cv/rebuild`, `POST /api/v1/system/stop`, `GET /api/v1/system/export/download`.
      - Outreach: `GET /api/v1/outreach` (real `swarm_agy_last.log` topology + `swarm_outreach.json` + `outreach_ledger` + real PDF/DOCX attachment sizes), `POST /api/v1/outreach/send`, `POST /api/v1/outreach/discard`, `POST /api/v1/outreach/load-json` (backed by migration v2 table `api_outreach_status`).
      - Logs: `GET /api/v1/logs/stats` and `?q=` search + `SUCCESS`/`WARN` severity support.
      - Config & Secrets: `GET/PUT /api/v1/config/secrets` (`.env`) and `GET/PUT /api/v1/config/{filters,scoring,agentic,cv_profile}` with atomic writes and YAML validation.
    - **React + TypeScript + Vite + Tailwind Dashboard (`dashboard/`):** Pixel-exact dark-mode implementation of all 5 Stitch screens (`Overview`, `Job Detail` + dark-mode Word `.docx` editor, `Outreach` + live Antigravity swarm topology + email composer, `Logs`, `Settings` + Tech Health/YAML/Secrets) with persistent 196px sidebar and resizable bottom Logs drawer. Built into `dashboard/dist/` and served directly by FastAPI (`api/main.py`) with SPA fallback; Vite dev proxy configured on `:3000`.
    - Added `tests/api/test_dashboard_endpoints.py` and updated `tests/api/test_auth_security.py` / `tests/api/test_system.py`. Verified **`python -m pytest -q`: 284 passed** and **`npm run build`: clean (`dist/` built in 1.63s)**.

31. **Dashboard Filter Clutter, Input/Select Clipping & Readability Overhaul (`dashboard/`)**
    - **Shared control fixes (`tailwind.config.js`, `src/index.css`):** Raised dark-mode secondary/muted text contrast (`#8B949E` / `#6E7681`), relaxed `label-sm`/`mono-xs` line heights, added `color-scheme: dark` and dark `<select option>` styling, reset `@tailwindcss/forms` vertical padding so fixed-height inputs/selects stop clipping text descenders, and introduced shared `.ui-input`, `.ui-form-input`, `.ui-select` (with crisp `#8B949E` SVG chevron), `.ui-segment-group`, and `.ui-segment-btn` classes.
    - **Overview (`src/pages/OverviewPage.tsx`):** Replaced the cluttered two-row 10-control filter bar with a sleek single-row toolbar (icon search input with clear `×`, unified quick-view segmented control, active removable filter pills, progressive-disclosure `Filters` popover for Tier/Language/Source with count badge + outside-click/`Escape` dismiss, conditional `Reset` button, and desktop offer count). Normalized top action buttons to `h-8`, added active sort arrows (`↓`/`↑`), and increased row height to `h-12`.
    - **Job Detail (`src/pages/JobDetailPage.tsx`), Outreach (`src/pages/OutreachPage.tsx`), Logs (`src/pages/LogsPage.tsx`), AppShell (`src/components/AppShell.tsx`):** Replaced clipped selects/inputs and mono control bars with `.ui-select`, `.ui-input`, `.ui-form-input`, and `.ui-segment-group`, aligned toolbar buttons to `h-8`, added live/paused indicator dot on Logs, and improved readability across job descriptions, metadata badges, log rows, and the bottom logs drawer.
    - **Settings (`src/pages/SettingsPage.tsx`):** Replaced clipped inputs with `.ui-form-input` (`h-9`) and fixed `STRUCTURED_FIELDS.filters` to match actual `config/filters.yaml` keys (`locations`, `languages_accepted`, `exclude_title_terms`, `exclude_description_terms`; empty numeric input saves as `null`). Added a tabbed **Keyword & Exclusion Lists** panel with counts, search filter, `+ Add term`, and scrollable chip wrap.
    - **Verification:** `tsc --noEmit --typeRoots ./node_modules/@types` (0 errors; note host `C:/Users/a/node_modules/@types` had broken `@types/d3-*` entries unrelated to this repo), `vite build` clean (`dist/` rebuilt), and **`python -m pytest -q`: 284 passed**.

32. **Excel-Style Column Header Filtering & Sorting Across All Dashboard Tables**
    - **Backend (`api/routes/jobs.py`, `api/services/job_service.py`):** Added `title`, `id_filter`, and `max_age_days` query params; added `contract_type`, `language`, `source`, and `easy_apply` sort columns; upgraded `source`, `contract_type`, `language`, and `work_mode` to comma-separated multi-select (backwards-compatible with single values).
    - **Backend (`api/routes/logs.py`, `api/services/log_service.py`):** Upgraded `severity` (validated against allowed levels, invalid returns `422`) and `layer` (up to `max_length=300`) to comma-separated multi-select and added `sort_order=asc|desc`.
    - **Frontend (`dashboard/src/components/ExcelColumnHeader.tsx`, `dashboard/src/index.css`):** Built portal-rendered, viewport-clamped `ExcelColumnHeader` with Sort Ascending/Descending, active green funnel badge, Clear filter/Done footer, plus reusable `ExcelCheckboxFilter`, `ExcelTextFilter`, `ExcelRangeFilter`, and `ExcelPresetFilter` widgets (and `.ui-checkbox` style).
    - **Tables Upgraded:**
      - `OverviewPage.tsx`: All 13 columns (`ID`, `Match`, `Tier`, `Role`, `Company`, `Effort`, `Location`+Work Mode, `Contract`, `Lang`, `Source`+New scrape toggle with live counts, `Age`, `Letter` artifact-aware `has_letter` filter/sort with inline `Generate` button, `Status`) wired to server-side Excel filter/sort menus, slim global search + active filter pills bar, clickable KPI shortcut cards, and default new-tab opening (`target="_blank"` on `ID`/`Role`, row click opens new tab, and `JobDetailPage` sets `document.title` to `<title> · <company>`).
    - **Bugfix (Numeric ID targeting on letter generation & explain):** Added `db_id` exact primary-key lookup to `JobStorage.find_job()` (`shared/db.py`) and updated `AgenticService.select_target_jobs()` (`layers/agentic/service.py`) and `format_explain_job()` (`layers/scoring/service.py`) so numeric identifiers (e.g. `"4181"`, `"#4181"`) resolve by SQLite `jobs.id` instead of substring-matching unrelated URLs (e.g. `hw-83194181`). Hardened relative path resolution in `api/services/job_service.py` (`_resolve_letter_path`), switched `JobDetailPage.tsx` `handleRegenerate()` to pass exact canonical `job.url || String(job.id)` (works immediately even on an un-restarted backend), remounted the `contentEditable` letter editor on letter updates, and verified `refreshedLetter.exists && refreshedLetter.paragraphs.length > 0` before reporting success. Added regression test in `tests/test_agentic.py`.
    - **Bugfix (`PUT /api/v1/jobs/{id}/letter` 500 error & in-place overwrite):** Fixed swapped argument order in `JobQueryService.save_letter()` (`api/services/job_service.py`) calling `renderer.render(draft, contact, job_offer, target_path, target_language=lang)` instead of `(job_offer, draft, contact, ...)`. Added `allow_pending_fallback=False` on `WordLetterRenderer.render()` / `_atomic_save_docx()` (`layers/agentic/renderers/word_letter.py`) so UI saves always overwrite the original `.docx` in place, normalize/clean up any old `.pending.docx` copies and DB rows, and return HTTP `409 FILE_LOCKED` if the file is open in Word (surfaced in red via `statusIsError` in `JobDetailPage.tsx`). Replaced the mocked render check in `tests/api/test_dashboard_endpoints.py` with unmocked in-place overwrite + locked-file `409` assertions.
      - `LogsPage.tsx`: All 4 columns (`Date & Time`, `Severity`, `Source / Agent`, `Message / Summary`) wired to Excel menus + clickable `Errors & Warnings` KPI card (`WARN,ERROR`).
      - `SettingsPage.tsx`: Tech Health `Scraping Sources` table (all 5 columns) wired to client-side Excel filter/sort menus with `Clear table filters`.
    - **Tests & Build:** Added `test_jobs_excel_column_filters_and_sorting` and multi-select log assertions in `tests/api/test_dashboard_endpoints.py`. Verified **`python -m pytest -q`: 285 passed** and **`tsc --noEmit --typeRoots ./node_modules/@types && vite build`: clean (`dist/` rebuilt in 3.37s)**.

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
# Layer 1 — Scraping & dedup
python main.py scrape --source all --catch-only
python main.py scrape --resume --catch-only
python main.py scrape --list-companies

# Layer 2a — Cleaning (hard filters, languages, work mode, quality gate)
python main.py clean --dry-run
python main.py clean
python main.py clean --restore language_requirement

# Layer 2b — Profile & CV-based local scoring (zero LLM calls by default)
python main.py profile init --cv "data\latex CVs\en\main.tex"
python main.py score
python main.py score --verbose
python main.py score --force
python main.py score --show-top 20
python main.py score --explain <job_id_or_title>

# Layer 3 — Application prep (legacy Markdown motivation letters)
python main.py draft

# Agentic Layer — One-page A4 Word (.docx) motivation letters (RAGaRenn default, parallel, Ollama failover)
python main.py agent status --check-health
python main.py agent models
python main.py agent letter --limit 3 --workers 3 --dry-run
python main.py agent letter --job <id_or_company_or_title>
python main.py agent letter --tier A --limit 6 --workers 3
python main.py agent letter --provider ollama --limit 3

# Layer 4 — Tracking & exports
python main.py track status
python main.py track export

# Stop any running command (from another terminal)
python main.py stop --list
python main.py stop
python main.py stop --force

# Tests
python -m pytest -q
```

## Next Steps / Ideas

- Optional: Add more direct company scrapers under `scrapers/companies/sites/`.
- Optional: Commit pending changes cleanly in small atomic git commits (`git status` / `git diff`).
- Optional: Run a live `python main.py --catch-only` followed by `python main.py --status` to confirm `url_cache` savings in practice.
