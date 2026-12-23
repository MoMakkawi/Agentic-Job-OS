# Agentic Job Catcher

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-52%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

A local, **human-in-the-loop** job search pipeline for **entry-level CDI/CDD roles in France** across Product, Digital/AI Transformation, Operations, and Project Management (English and French equivalents). Built on **[Scrapling](https://github.com/D4Vinci/Scrapling)** (`Fetcher`, `FetcherSession`, and `Selector`), SQLite WAL persistence, and optional LLM evaluation — designed to run cleanly every 3 days **without ever auto-applying**.

---

## Key Features

- **Multi-source ingestion with bounded parallelism** — Un-gated job boards (HelloWork, JobTeaser, Welcome to the Jungle sitemaps + JSON API) plus 25 public company ATS JSON APIs (Ashby, Greenhouse, Lever, SmartRecruiters), running across threads with per-worker `FetcherSession` reuse and polite delays.
- **Single shared filter file (`filters.yaml`)** — Edit keywords, contract types, France-only rules, required locations, experience caps, company lists, languages, recency, and easy-apply filters in one place for every scraper and DB pruning command.
- **O(1)-indexed 3-layer deduplication (`DedupIndex`)** — Canonical URL match, composite key (`company + title + city`), and ≥85% same-company fuzzy description similarity, with full `duplicate_of` audit lineage.
- **Deterministic metadata extraction** — Extracts `easy_apply`, `years_required`, `required_languages`, `language_levels`, `language` (`fr`/`en`), and `content_hash` without needing an LLM.
- **Built for every-3-days runs** — Incremental resume-skipping, in-place enrichment of undescribed sitemap rows, `last_seen_at` / `times_seen` tracking, soft expiration (`EXPIRED`), SQLite WAL durability, and Excel-lock-safe atomic exports.
- **Grounded CV scoring & letter drafting** — Scores `NEW` offers (`0–100`) against your local CV (`.pdf`, `.md`, or `.txt`) and drafts concise **250–350 word** motivation letters strictly grounded in your CV for matches `≥ 70`.
- **Ethical, detection-only scraping** — Polite randomized delays, transient-error retries, and immediate clean pauses on HTTP `403`/`429`/`503` or anti-bot/CAPTCHA gates (never bypasses challenges).

---

## Architecture

```mermaid
flowchart LR
    S["Sources\n(HelloWork, JobTeaser,\nWTTJ, 25 ATS APIs)"] --> F["Shared Filters\n(filters.yaml + core/filters.py)"]
    F --> D["3-Layer DedupIndex\n(URL · Key · ≥85% Fuzzy)"]
    D --> DB[("SQLite WAL\n(jobs.db)")]
    DB --> E["Stage 2: Evaluate\n(0–100 vs. local CV)"]
    E --> L["Stage 3: Draft\n(250–350 word letters\nfor score ≥ 70)"]
    DB --> X["Atomic Exports\n(jobs_tracker.xlsx & .csv)"]
    E --> X
    L --> X
```

### Project Structure

```text
Agentic Job Catcher/
├── main.py                       # CLI orchestrator (Catch -> Evaluate -> Draft)
├── config.yaml                   # Sources, ATS boards, storage, lifecycle & LLM config
├── filters.yaml                  # Single shared filter file used by ALL scrapers
├── .env.example                  # Optional LLM API key template
├── requirements.txt              # Python dependencies
├── core/
│   ├── models.py                 # Dataclasses, JobStatus enum & YAML config loader
│   ├── filters.py                # Unified filter engine (listing, detail & DB pruning)
│   ├── geo.py                    # France-only checks, accent folding & seniority rules
│   ├── extractor.py              # easy_apply, years_required & language extraction
│   ├── dedup.py                  # O(1)-indexed DedupIndex & FR/EN language detection
│   ├── storage.py                # SQLite WAL DB, 3-day lifecycle, backups & atomic exports
│   └── matcher.py                # CV loading, 0–100 scoring & grounded letter drafting
├── scrapers/
│   ├── base.py                   # BaseScraper, ScraplingHttpClient, sitemap & JSON-LD helpers
│   ├── hellowork.py              # HelloWork search + detail scraper (FetcherSession + Selector)
│   ├── jobteaser.py              # JobTeaser sitemaps + detail scraper (FetcherSession + Selector)
│   ├── welcometothejungle.py     # WTTJ sitemaps + public JSON API detail scraper
│   └── ats_boards.py             # Ashby, Greenhouse, Lever & SmartRecruiters public APIs
└── tests/
    ├── conftest.py               # Shared test factories
    ├── test_dedup_storage.py     # DedupIndex, SQLite WAL, migrations, lifecycle & atomic export
    ├── test_filters_extractor.py # filters.yaml, geo, extractors & heuristic matcher
    ├── test_scrapers.py          # ScraplingHttpClient & all 4 source scrapers
    └── test_cli_pipeline.py      # End-to-end CLI pipeline workflows
```

---

## Supported Sources

| Source | Method | Details Fetched | Safety / Rate Limiting |
| :--- | :--- | :--- | :--- |
| **`hellowork`** | Scrapling `FetcherSession` + `Selector` | Full descriptions, JSON-LD, experience pill, `easy_apply` | Polite delays, retries, incremental resume, checkpoints every 25 offers |
| **`jobteaser`** | Official `robots.txt` sitemaps (`Fetcher`) + detail pages (`FetcherSession` + `Selector`) | Full descriptions, JSON-LD & header contract badges, `easy_apply` | Polite delays, retries, in-place enrichment; pauses cleanly on challenges (`--listing-only` for sitemap-only) |
| **`ats_boards`** | Public JSON APIs via Scrapling `Fetcher` (25 boards: Ashby, Greenhouse, Lever, SmartRecruiters) | Full descriptions, direct-apply status, dates | Stops cleanly on HTTP `429`; skips moved/closed single boards |
| **`welcometothejungle`** | Official `robots.txt` sitemaps (`Fetcher`) + public JSON API detail endpoint (`FetcherSession`) | Full descriptions, contract types, experience levels, `easy_apply`, languages | Polite delays, retries, incremental resume, skips stale 404s; pauses cleanly on challenges (`--listing-only` for sitemap-only) |

---

## Every-3-Days Database Lifecycle

`jobs.db` is engineered for recurring runs every 3 days without accumulating clutter or losing application history:

- **Status state machine**: `NEW → SHORTLISTED → DRAFTED → APPLIED`, alongside `REJECTED`, `EXPIRED`, and `DUPLICATE`.
- **Re-sighting without duplicates**: Seeing an existing canonical URL again increments `times_seen` and refreshes `last_seen_at` via `touch_seen()` — never creating duplicates or overwriting `SHORTLISTED`, `DRAFTED`, `APPLIED`, or `REJECTED`. Layer 2/3 duplicates also record `duplicate_of` for full auditability and refresh the canonical job's `last_seen_at`.
- **Soft expiration (`expire_stale_days: 21`)**: Untouched `NEW` / `SHORTLISTED` offers not re-seen for 21 days (~7 missed 3-day runs) are soft-archived as `EXPIRED` instead of deleted, keeping dedup history intact so closed listings are not re-inserted as new.
- **SQLite WAL durability**: Runs with `PRAGMA journal_mode = WAL` and `busy_timeout = 5000` with composite indexes on `(source, status)` and `(last_seen_at)`.
- **Atomic, Excel-lock-safe exports**: Writes to temporary files (`.tmp.xlsx` / `.tmp.csv`) and swaps via `os.replace()`. If `jobs_tracker.xlsx` is open in Excel during a scheduled run, output is safely written to `jobs_tracker.pending.xlsx` instead of crashing.
- **Safe database reset (`--reset-db`)**: Takes a WAL-safe online SQLite backup into `output/backups/<name>_<UTC_timestamp>.db` before clearing the DB and tracker files.

---

## Extracted Fields

All 24 fields exported to `jobs.db`, `jobs_tracker.xlsx`, and `jobs_tracker.csv`:

- **Core offer**: `job_id`, `source`, `title`, `company`, `location`, `contract_type`, `posted_date`, `url`, `description`, `language` (`fr`/`en`), `fetched_at`, `content_hash`
- **Structured requirements**: `easy_apply` (`Yes`/`No`), `years_required`, `required_languages`, `language_levels`
- **Workflow & evaluation**: `status`, `match_score`, `match_reason`, `letter_path`
- **Lifecycle & audit**: `last_seen_at`, `times_seen`, `evaluated_at`, `duplicate_of`

---

## Quick Start

### 1. Install dependencies

Requires **Python 3.10+**.

```powershell
pip install -r requirements.txt
```

*(Optional)* For LLM-powered Stage 2 scoring and Stage 3 motivation letter drafting, install your preferred SDK from [requirements.txt](requirements.txt) (e.g., `google-genai`, `openai`, `anthropic`, or `ollama`), copy `.env.example` to `.env`, and set the matching key. Without an LLM key, Stage 2 falls back to a deterministic heuristic scorer.

### 2. Configure filters and CV

- Edit **[filters.yaml](filters.yaml)** — the single source of truth shared across all scrapers:
  - `keywords`, `contract_types`, `france_only`, `locations`, `required_locations`
  - `entry_level_only`, `max_years_required` (`null` disables), `experience_levels`, `exclude_title_terms`
  - `exclude_description_terms`, `include_companies`, `exclude_companies`, `languages_accepted`, `max_age_days`, `easy_apply_only`
- Edit **[config.yaml](config.yaml)** to set `cv_path` (e.g., `./cv/my_cv.pdf`), `min_match_score` (default `70`), active `sources`, `ats_boards`, rate-limit delays, and `storage.expire_stale_days` (default `21`).

---

## Usage (3-Stage Workflow)

```powershell
# Safe dry-run (no DB writes, exports, or letters)
python main.py --source hellowork --dry-run --max-pages 1 --max-jobs 3 --keyword "Product Manager"

# Stage 1 — Catch, deduplicate, enrich & persist (ideal for scheduled runs every 3 days)
python main.py --catch-only

# Stage 2 — Evaluate NEW offers against your CV PDF (0–100)
python main.py --skip-scrape

# Stage 3 — Draft 250–350 word motivation letters for SHORTLISTED offers (≥ 70)
python main.py --skip-scrape --generate-letters

# Run a single source or override filters for one run
python main.py --source ats_boards
python main.py --filters my_filters.yaml --source all

# Maintenance & clean reset
python main.py --skip-scrape --remove-duplicates
python main.py --skip-scrape --prune-non-matching
python main.py --skip-scrape --expire-stale-days 21
python main.py --skip-scrape --backfill-extract
python main.py --reset-db --catch-only
```

### CLI Reference

| Flag | Description |
| :--- | :--- |
| `--config CONFIG` | Path to YAML configuration file (default: `config.yaml`). |
| `--filters FILTERS` | Path to shared filters YAML file (overrides `filters_path` in `config.yaml`). |
| `--source {all,hellowork,ats_boards,jobteaser,welcometothejungle}` | Job source to scrape (default: all configured sources in `config.yaml`). |
| `--dry-run` | Scrape and run 3-layer deduplication without writing to `jobs.db`, exporting spreadsheets, or generating letters. |
| `--max-pages MAX_PAGES` | Maximum search pages / sitemap shards to scan per source (`0` = all). |
| `--max-jobs MAX_JOBS` | Maximum job offers to return per source (`0` = unlimited). |
| `--keyword KEYWORD` | Optional single keyword override for quick targeted runs. |
| `--skip-scrape` | Skip Stage 1 scraping and run maintenance, scoring, or letter generation on stored DB rows. |
| `--catch-only`, `--skip-score` | Catch, deduplicate, enrich, and store jobs without running Stage 2 CV scoring. |
| `--expire-stale-days N` | Soft-archive untouched `NEW`/`SHORTLISTED` rows not seen in `>= N` days (`0` disables; overrides `config.yaml`). |
| `--listing-only` | Collect listing cards / sitemap entries only (skip fetching detail pages). |
| `--fetch-details` | Fetch individual detail pages where supported (overrides `listing_only: true` in `config.yaml`). |
| `--remove-duplicates` | Delete all rows marked `DUPLICATE` from `jobs.db` and refresh Excel/CSV exports. |
| `--reset-db` | Back up existing `jobs.db` to `output/backups/`, reset the database and tracker files, and start fresh. |
| `--prune-non-matching` | Remove existing `NEW` rows in `jobs.db` that violate the shared filters in `filters.yaml`. |
| `--backfill-extract` | Extract `easy_apply`, `years_required`, `required_languages`, and `language_levels` for described DB rows missing them. |
| `--generate-letters` | Generate tailored motivation letters for all `SHORTLISTED` jobs in `jobs.db`. |
| `--workers N`, `--concurrency N` | Per-source worker threads: `auto` (default, multi-factor + AIMD adaptive) or a positive integer (overrides `scraper.concurrency` in `config.yaml`). |
| `--sequential` | Disable parallelism and run sources and requests strictly sequentially (`1` worker). |

> **Stopping a run anytime:** While scraping, press **`Ctrl+C`** (or **`q`** in an interactive Windows terminal) once to stop gracefully — all worker threads wake up immediately, finish only any in-flight request, save every offer collected so far to `jobs.db`, `jobs_tracker.xlsx`, and `jobs_tracker.csv`, and skip scoring/letter drafting. Press **`Ctrl+C`** a second time to force quit immediately.

---

## Testing

The test suite covers deduplication, SQLite WAL migrations, recurring lifecycle & atomic lock-fallback exports, shared filters, metadata extractors, HTTP retry/blocker handling, all 4 scrapers, and end-to-end CLI workflows (using isolated `tmp_path` databases — never modifying your live `jobs.db`):

```powershell
python -m pytest -v
```

Current status: **52 tests passing**.

---

## Responsible Scraping & Human-in-the-Loop Guarantee

- **No auto-applying** — This tool only discovers, deduplicates, scores, and drafts letters for your review. Every application is submitted manually by you.
- **No anti-bot bypassing** — Uses only standard Scrapling `Fetcher`, `FetcherSession`, and `Selector` with polite randomized delays. If a site returns HTTP `403`/`429`/`503` or presents a CAPTCHA / Turnstile gate, the scraper pauses cleanly while preserving all collected offers.
- **Local & private** — Your CV, `.env` keys, `jobs.db`, backups, generated letters, and tracker spreadsheets stay strictly on your machine and are excluded from version control via [.gitignore](.gitignore).
