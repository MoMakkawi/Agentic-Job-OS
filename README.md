# Agentic Job OS

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Concurrency](https://img.shields.io/badge/Concurrency-Auto%20AIMD-7C3AED)
![Tests](https://img.shields.io/badge/Tests-71%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

A local, **human-in-the-loop** job search pipeline for **entry-level CDI/CDD roles in France** across Product, Digital/AI Transformation, Operations, and Project Management (EN/FR). Built on **[Scrapling](https://github.com/D4Vinci/Scrapling)**, adaptive AIMD concurrency, and SQLite WAL — designed to run every 3 days **without ever auto-applying**.

## Features

- **Full-description multi-source scraping** — HelloWork, JobTeaser, Welcome to the Jungle (sitemaps + public JSON API), and 25 public ATS boards (Ashby, Greenhouse, Lever, SmartRecruiters).
- **Auto AIMD concurrency (`concurrency: auto`)** — Sizes worker threads from CPU cores, host profile, polite delays, active sources, and workload, then adapts live on errors or latency spikes.
- **Graceful stop anytime** — Press `Ctrl+C` (or `q` in an interactive Windows terminal) to halt cleanly, save all collected offers, and skip scoring; press `Ctrl+C` twice to force quit.
- **Single shared filter file ([filters.yaml](filters.yaml))** — One source of truth for keywords, contracts, France-only rules, experience caps, companies, languages, recency, and easy-apply filtering.
- **3-layer dedup & 3-day SQLite WAL lifecycle** — Canonical URL, composite key (`company + title + city`), and ≥85% fuzzy matching, plus `touch_seen`, soft `EXPIRED` archival (`21` days), WAL-safe backups, and Excel-lock-safe atomic exports (24 fields to `jobs.db`, `jobs_tracker.xlsx`, and `jobs_tracker.csv`).
- **Grounded CV scoring & letter drafting** — Scores `NEW` offers (`0–100`) against your local CV (`.pdf`/`.md`/`.txt`) via Gemini, OpenAI, Anthropic, Ollama, or a heuristic fallback, and drafts 250–350 word motivation letters for matches `≥ 70`.

## Architecture

```mermaid
flowchart LR
    S["Parallel Sources\n(HelloWork, JobTeaser,\nWTTJ API, 25 ATS APIs)"] --> C["Auto AIMD Concurrency\n(core/concurrency.py)"]
    C --> F["Shared Filters\n(filters.yaml)"]
    F --> D["3-Layer DedupIndex\n(URL · Key · ≥85% Fuzzy)"]
    D --> DB[("SQLite WAL\n(jobs.db)")]
    DB --> E["Evaluate (0–100)\n& Draft Letters (≥70)"]
    DB --> X["Atomic Exports\n(.xlsx & .csv)"]
    E --> X
```

## Sources

| Source | Method | Details Fetched |
| :--- | :--- | :--- |
| **`hellowork`** | `FetcherSession` + `Selector` | Full descriptions, JSON-LD, experience pill, `easy_apply`, languages |
| **`jobteaser`** | Sitemaps (`Fetcher`) + detail pages (`FetcherSession`) | Full descriptions, JSON-LD & contract badges, `easy_apply`, languages |
| **`welcometothejungle`** | Sitemaps (`Fetcher`) + public JSON API (`get_json()`) | Full descriptions, contract types, experience levels, `easy_apply`, languages |
| **`ats_boards`** | Public JSON APIs (`Fetcher`, 25 boards) | Full descriptions, direct-apply status, dates, languages |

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

# Overrides & maintenance
python main.py --source welcometothejungle --catch-only --workers 4
python main.py --catch-only --sequential
python main.py --skip-scrape --prune-non-matching --remove-duplicates --backfill-extract
python main.py --reset-db --catch-only
```

## CLI Reference

| Flag | Description |
| :--- | :--- |
| `--source {all,hellowork,ats_boards,jobteaser,welcometothejungle}` | Source to scrape (default: all in `config.yaml`). |
| `--dry-run` | Scrape and deduplicate without writing to DB or exports. |
| `--catch-only`, `--skip-score` | Scrape and save offers without running CV scoring. |
| `--skip-scrape` | Run maintenance, scoring, or letter drafting on stored rows. |
| `--generate-letters` | Draft motivation letters for all `SHORTLISTED` offers. |
| `--workers N` / `--concurrency N` | Per-source workers: `auto` (default) or a positive integer. |
| `--sequential` | Disable parallelism (`1` worker, sources run one by one). |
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

**71 tests passing** — covering auto-concurrency/AIMD, graceful cancellation, 3-layer deduplication, SQLite WAL migrations & atomic exports, shared filters, extractors, all 4 scrapers, and end-to-end CLI pipelines.

## Ethics & Privacy

- **No auto-applying** — You review and submit every application manually.
- **No anti-bot bypassing** — Uses standard Scrapling fetchers (`stealthy_headers=False`) and pauses cleanly on challenges or rate limits.
- **Local & private** — Your CV, `.env` keys, `jobs.db`, backups, letters, and trackers stay on your machine (excluded via [.gitignore](.gitignore)).
