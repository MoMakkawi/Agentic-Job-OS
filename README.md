# Agentic Job OS

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Concurrency](https://img.shields.io/badge/Concurrency-Auto%20AIMD-7C3AED)
![Tests](https://img.shields.io/badge/Tests-111%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

A local, **human-in-the-loop** job search pipeline for **entry-level CDI/CDD roles in France** across Product, Digital/AI Transformation, Operations, and Project Management (EN/FR). Built on **[Scrapling](https://github.com/D4Vinci/Scrapling)**, adaptive AIMD concurrency, and SQLite WAL — designed to run every 3 days **without ever auto-applying**.

## Features

- **Full-description multi-source scraping** — HelloWork, JobTeaser, Welcome to the Jungle (sitemaps + public JSON API), StartupMap (sitemaps + SSR JSON-LD), STATION F (dynamic Algolia + SSR detail pages), 25 public ATS boards (Ashby, Greenhouse, Lever, SmartRecruiters), and direct company career sites.
- **Auto AIMD concurrency (`concurrency: auto`)** — Sizes worker threads from CPU cores, host profile, polite delays, active sources, and workload, then adapts live on errors or latency spikes.
- **Graceful stop anytime** — Press `Ctrl+C` (or `q` in an interactive Windows terminal) to halt cleanly, save all collected offers, and skip scoring; press `Ctrl+C` twice to force quit.
- **Single shared filter file ([filters.yaml](filters.yaml))** — One source of truth for keywords, contracts, France-only rules, experience caps, companies, languages, recency, and easy-apply filtering.
- **3-layer dedup & 3-day SQLite WAL lifecycle** — Canonical URL, composite key (`company + title + city`), and ≥85% fuzzy matching, plus `touch_seen`, soft `EXPIRED` archival (`21` days), WAL-safe backups, and Excel-lock-safe atomic exports (24 fields to `jobs.db`, `jobs_tracker.xlsx`, and `jobs_tracker.csv`).
- **Grounded CV scoring & letter drafting** — Scores `NEW` offers (`0–100`) against your local CV (`.pdf`/`.md`/`.txt`) via Gemini, OpenAI, Anthropic, Ollama, or a heuristic fallback, and drafts 250–350 word motivation letters for matches `≥ 70`.

## Architecture

```mermaid
flowchart LR
    S["Parallel Sources\n(HelloWork, JobTeaser, WTTJ API,\nStartupMap, STATION F, 25 ATS APIs, Companies)"] --> C["Auto AIMD Concurrency\n(core/concurrency.py)"]
    C --> F["Shared Filters\n(filters.yaml)"]
    F --> D["3-Layer DedupIndex\n(URL · Key · ≥85% Fuzzy)"]
    D --> DB[("SQLite WAL\n(jobs.db)")]
    DB --> E["Evaluate (0–100)\n& Draft Letters (≥70)"]
    DB --> X["Atomic Exports\n(.xlsx & .csv)"]
    E --> X
```

## Sources

Scraping is organized into **two distinct parts**:

- **Part 1 — Job Boards (`--source boards`)**: `hellowork`, `jobteaser`, `welcometothejungle`, `startupmap`, `stationf`
- **Part 2 — Direct Company Career Sites (`--source companies`)**: one explicit scraper per company under `scrapers/companies/sites/` (auto-discovered), sharing reusable portal adapters in `scrapers/companies/adapters/` and the `BaseCompanyScraper` pipeline template.

| Source | Part | Method | Details Fetched |
| :--- | :--- | :--- | :--- |
| **`hellowork`** | Part 1: Boards | `FetcherSession` + `Selector` | Full descriptions, JSON-LD, experience pill, `easy_apply`, languages |
| **`jobteaser`** | Part 1: Boards | Sitemaps (`Fetcher`) + detail pages (`FetcherSession`) | Full descriptions, JSON-LD & contract badges, `easy_apply`, languages |
| **`welcometothejungle`** | Part 1: Boards | Sitemaps (`Fetcher`) + public JSON API (`get_json()`) | Full descriptions, contract types, experience levels, `easy_apply`, languages |
| **`startupmap`** | Part 1: Boards | Sitemaps + SSR hubs & detail JSON-LD (`FetcherSession`) | Full descriptions, contract types, `posted_date`, `easy_apply`, languages |
| **`stationf`** | Part 1: Boards | Dynamic Algolia config + SSR detail pages (`FetcherSession`) | Full descriptions (boilerplate-trimmed), contract types, experience hints, `easy_apply`, languages |
| **`ats_boards`** | Shared ATS APIs | Public JSON APIs (`Fetcher`, 25 boards) | Full descriptions, direct-apply status, dates, languages |
| **`companies`** | Part 2: Companies | `scrapers/companies/sites/<slug>.py` + reusable `adapters/` | Full descriptions, normalized cities, apply-redirect detection, health summary |

### Adding a New Direct Company Site

Every site lives in its own module under `scrapers/companies/sites/<slug>.py` and is auto-discovered automatically (zero edits to `registry.py` or `main.py`):

1. **Shared platform** (e.g. Eightfold AI, used by Forvia): subclass the adapter in `scrapers/companies/adapters/` and set `meta = CompanyMeta(...)`.
2. **Custom bespoke site** (e.g. Orange): subclass `BaseCompanyScraper` directly and implement `iter_listings(...)` (plus `fetch_detail(...)` if full descriptions live on a detail URL).

Use [companies.yaml](companies.yaml) only for operational toggles (`enabled: true/false`) and optional runtime overrides (`location`, `max_pages`, `max_jobs`, `listing_only`). Run `python main.py --list-companies` to inspect all discovered companies.

All sources use polite delays, transient-error retries, incremental resume-skipping, and clean pauses on HTTP `403`/`429`/`503` or CAPTCHA gates.

## Quick Start & Usage

```powershell
# 1. Install dependencies (Python 3.10+)
pip install -r requirements.txt
```

Optionally install an LLM SDK from [requirements.txt](requirements.txt) and copy [.env.example](.env.example) to `.env` for LLM scoring and motivation letters (without a key, scoring uses a heuristic fallback). Edit [filters.yaml](filters.yaml) for targeting and [config.yaml](config.yaml) for `cv_path`, `sources`, `*_fetch_details`, `scraper.concurrency: auto`, and `storage.expire_stale_days`.

```powershell
# Safe dry-run (no DB writes)
python main.py --source hellowork --dry-run --max-pages 1 --max-jobs 3 --keyword "Product Manager"

# Stage 1 — Catch, deduplicate, enrich & save (auto-tuned parallelism)
python main.py --catch-only

# Stage 2 — Score NEW offers against your CV (0–100)
python main.py --skip-scrape

# Stage 3 — Draft motivation letters for SHORTLISTED offers (≥ 70)
python main.py --skip-scrape --generate-letters

# Part 1 — Job boards only
python main.py --source boards --catch-only

# Part 2 — Direct company career sites
python main.py --list-companies
python main.py --company forvia --dry-run
python main.py --source companies --catch-only

# Overrides & maintenance
python main.py --source welcometothejungle --catch-only --workers 4
python main.py --catch-only --sequential
python main.py --skip-scrape --prune-non-matching --remove-duplicates --backfill-extract
python main.py --reset-db --catch-only
```

## CLI Reference

| Flag | Description |
| :--- | :--- |
| `--source {all,boards,hellowork,ats_boards,jobteaser,welcometothejungle,startupmap,stationf,companies}` | Source to scrape: `boards` (Part 1), `companies` (Part 2), a single source, or `all`. |
| `--companies FILE` | Override operational `companies.yaml` path. |
| `--company SLUG` | Limit direct company scraping to specific slug(s) (repeatable or comma-separated; defaults `--source` to `companies`). |
| `--list-companies` | Print a table of all auto-discovered direct company scrapers and exit. |
| `--dry-run` | Scrape and deduplicate without writing to DB or exports. |
| `--catch-only`, `--skip-score` | Scrape and save offers without running CV scoring. |
| `--skip-scrape` | Run maintenance, scoring, or letter drafting on stored rows. |
| `--generate-letters` | Draft motivation letters for all `SHORTLISTED` offers. |
| `--workers N` / `--concurrency N` | Per-source workers: `auto` (default) or a positive integer. |
| `--sequential` | Disable parallelism (`1` worker, sources run one by one). |
| `--resume` | Resume the latest unfinished (`PAUSED`/`RUNNING`) session from SQLite checkpoint. |
| `--status` | Print DB totals, URL cache counts, and latest session progress, then exit. |
| `--fresh` | Abandon any previous paused session and start a new one. |
| `--ignore-cache` | Ignore cached `FILTERED`/`404` URLs in `url_cache` for this run. |
| `--offline-wait SEC` | Seconds to wait for internet reconnection before pausing cleanly (`0` = pause immediately). |
| `--export-excel [PATH]` | Export `jobs.db` to an Excel (`.xlsx`) file only (no CSV) — standalone after scraping or once at the end of a run. |
| `--export-tracker` / `--no-export` | Opt-in/out of Excel (`.xlsx`) and CSV exports (disabled by default in `config.yaml`). |
| `--listing-only` / `--fetch-details` | Force sitemap/card-only mode or full detail fetching. |
| `--config FILE` / `--filters FILE` | Override `config.yaml` or `filters.yaml` path. |
| `--max-pages N` / `--max-jobs N` / `--keyword TEXT` | Limit pages/shards, max offers, or target keyword. |
| `--prune-non-matching` / `--remove-duplicates` | Delete non-matching `NEW` rows or `DUPLICATE` rows. |
| `--expire-stale-days N` / `--backfill-extract` | Soft-expire untouched rows (`0` disables) or backfill metadata. |
| `--reset-db` | Back up `jobs.db` to `output/backups/` and start fresh. |

## Testing

```powershell
python -m pytest -v
```

**111 tests passing** — covering auto-concurrency/AIMD, graceful cancellation, 3-layer deduplication, SQLite WAL migrations & atomic exports, shared filters, extractors, all scrapers (boards, StartupMap, STATION F, ATS APIs, direct companies), and end-to-end CLI pipelines.

## Ethics & Privacy

- **No auto-applying** — You review and submit every application manually.
- **No anti-bot bypassing** — Uses standard Scrapling fetchers (`stealthy_headers=False`) and pauses cleanly on challenges or rate limits.
- **Local & private** — Your CV, `.env` keys, `jobs.db`, backups, letters, and trackers stay on your machine (excluded via [.gitignore](.gitignore)).
