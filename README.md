# Agentic Job OS

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Concurrency](https://img.shields.io/badge/Concurrency-Auto%20AIMD-7C3AED)
![Tests](https://img.shields.io/badge/Tests-227%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

A local, **human-in-the-loop** job search OS for **entry-level CDI/CDD roles in France** across Product, Project Management, Digital/AI Transformation, Business Analysis, and Operations (EN/FR). Built on an extensible **modular layered architecture** over **[Scrapling](https://github.com/D4Vinci/Scrapling)**, adaptive AIMD concurrency, offline bilingual CV scoring, standard structured logging, and SQLite WAL — **without ever auto-applying**.

## Pipeline Modules & Features

The project is organized as independent, extensible functional layers that share a common foundation (`shared/`) and communicate through SQLite (`data/jobs.db`), so new modules (like a Dashboard/UI or CRM tracking) can be added without rewriting existing ones.

- **Scraping (`layers/scraping/`):**
  - **5 French job boards:** `hellowork`, `jobteaser`, `welcometothejungle`, `startupmap`, `stationf`.
  - **24 shared public ATS boards (`ats_boards`):** Ashby, Greenhouse, Lever, and SmartRecruiters.
  - **37 auto-discovered direct company scrapers (`companies`):** individual site modules under `layers/scraping/companies/sites/` backed by 8 reusable portal adapters (`eightfold`, `lever`, `oracle_cloud`, `phenom`, `smartrecruiters`, `successfactors`, `teamtailor`, `workday`).
  - **Auto AIMD concurrency, resumability & dedup:** adaptive per-host worker sizing (`concurrency: auto`), crash-proof SQLite checkpoints (`--resume`), internet-outage guard, persistent `url_cache` for `FILTERED`/`404` URLs, universal stop (`Ctrl+C` / `Ctrl+S` / `q` / `python main.py stop`), and 3-layer `DedupIndex` (canonical URL, composite key, ≥85% fuzzy via `rapidfuzz`).
- **Cleaning Gate (`layers/cleaning/`):**
  - Re-applies [config/filters.yaml](config/filters.yaml) alongside **source-aware France geo** (avoids false rejects for French towns/departments while blocking explicit foreign locations), configurable **experience range policy** (`min` / `mid` / `max`), **spoken-language checks** against [config/cv_profile.yaml](config/cv_profile.yaml) (ignoring non-language context and nice-to-have mentions), **work-mode detection** (`onsite` / `hybrid` vs 100% remote, handling negations and temporary perks), and completeness checks (`min_description_chars`, missing metadata).
  - **Versioned & non-destructive:** unchanged offers are skipped via a `gate_version` hash; rejected offers receive soft status `FILTERED_OUT` with a reason and are reversible via `clean --restore`.
- **Local CV Scoring (`layers/scoring/`):**
  - **Fast offline multi-signal scorer** (default `python main.py score`, zero LLM calls): combines **bilingual FR/EN TF-IDF cosine similarity** (`scikit-learn`), Bayesian-smoothed must-have vs nice-to-have skill coverage, title fit, experience fit, language fit, and logistics.
  - **Bilingual LaTeX/PDF CV support:** parses `.tex` (clean macro unwrapping), `.pdf`, `.md`, and `.txt`. Matches **French offers against your French CV** and **English offers against your English CV**.
  - **Transparent ranking:** applies deterministic knockout caps (including a specialized missing title-tool cap so roles like *Salesforce Business Analyst* don't outrank CV-aligned matches), assigns Tiers **A / B / C / D** and recommendations (`Apply`, `Apply (tailor CV)`, `Stretch / Review`, `Skip`), promotes matches `≥ shortlist_min_score` to `SHORTLISTED`, logs clean progress and a Top 10 preview, and offers `--show-top` and `--explain`.
- **Agentic Layer (`layers/agentic/`):**
  - Generates **one-page A4 Word (`.docx`) motivation letters** via a multi-step **Plan → Draft → Verify/Critic/Revise → Render** workflow grounded in your bilingual CVs and Layer 2 evaluations.
  - **Pluggable LLM providers & failover:** defaults to **RAGaRenn** (`https://sso-chat.ragarenn.univ-rennes.fr/api`, dynamic `/models` discovery, parallel workers, automatic model cascade) with `notify_only` failover alerting you to switch to local **Ollama** (`qwen3.8:27b`) if all RAGaRenn models fail (or pass `--auto-fallback`), plus drop-in support for **OpenAI**, **Gemini**, and **Anthropic** via [config/agentic.yaml](config/agentic.yaml) or `--provider`.
  - **One-page guarantee & grounding guardrails:** adaptive A4 typography tiers, EN/FR decimal normalization for numeric claims, language/placeholder/company-name checks, atomic `.docx` saves, and `agent_artifacts` audit tracking in SQLite. Includes a `CVTailorAgent` stub ready for future LaTeX CV tailoring.
- **Application Prep (`layers/application/`):**
  - Legacy grounded Markdown motivation letters (`draft`) for `SHORTLISTED` offers.
- **Tracking & Exports (`layers/tracking/`):**
  - Full pipeline funnel via `track status` (DB counts, evaluations, Tier A–D breakdown, filter-out categories, URL cache, and last session progress).
  - On-demand, lock-safe Excel export (`track export`) including scoring and cleaning columns (`tier`, `recommendation`, `pre_score`, `work_mode`, `missing_keywords`, `filter_reason`). Disabled by default during scraping (`export_tracker: false`).
- **Standard Structured Logging (`shared/logging.py`):**
  - Every module logs via `jobos.<layer>` with clean human-readable console lines (`HH:MM:SS | INFO  | scoring     | ...`) and structured JSONL records appended to `data/logs/pipeline.jsonl` (ready for a future Dashboard/UI to stream, filter by module/level, and display live).
- **Universal Stop & Run Control (`shared/control.py`, `stop`):**
  - Stop any running pipeline step (`scrape`, `clean`, `score`, `agent letter`, `draft`, `profile init`, `track export`) cleanly via `Ctrl+C` (2nd press = force quit), `Ctrl+S` or `q` (Windows TTY), or `python main.py stop [--force] [--list]` from another terminal — preserving saved DB rows/letters, canceling queued futures, aborting active HTTP clients, and avoiding false LLM provider failover alerts.

## Architecture & Folder Layout

```mermaid
flowchart LR
    S["Scraping\n(Boards · 24 ATS · 37 Companies)"] --> DB[("SQLite WAL\ndata/jobs.db")]
    DB --> C["Cleaning Gate\n(Filters · Geo · Lang · Work Mode)"]
    C --> SC["Local CV Scoring\n(Bilingual TF-IDF · Skills · Tiers)"]
    SC --> A["Application Prep\n(Grounded Letters)"]
    A --> T["Tracking & Exports\n(Funnel Status · Excel)"]
    CV["Bilingual CVs\n(EN + FR .tex / .pdf)"] --> SC
    CV --> A
    LOG["Standard Logging\n(Console + data/logs/pipeline.jsonl)"]
```

**Offer lifecycle:** `NEW` → `CLEANED` / `FILTERED_OUT` → `SHORTLISTED` / `SCORED` / `REJECTED` → `DRAFTED` → `APPLIED` *(plus `DUPLICATE` from scraping dedup).*

```text
Agentic-Job-OS/
├── main.py                      # Thin CLI entrypoint (~33 lines)
├── config/                      # All user-editable YAML configs
│   ├── app.yaml                 # Sources, ATS boards, CV paths, storage, LLM settings
│   ├── filters.yaml             # Shared keywords, contracts, geo, seniority, exclusions
│   ├── companies.yaml           # Enable/disable toggles & overrides for direct companies
│   ├── scoring.yaml             # Gate rules, scoring weights, caps, tiers, shortlist threshold
│   ├── cv_profile.yaml          # Reviewed candidate profile (skills, languages, preferences)
│   └── agentic.yaml             # Agentic LLM provider settings, letter styling & word targets
├── data/                        # Runtime artifacts (gitignored)
│   ├── jobs.db                  # SQLite WAL database
│   ├── latex CVs/               # Bilingual EN/FR LaTeX CVs
│   ├── exports/                 # Excel (.xlsx) / CSV exports
│   ├── letters/                 # Generated motivation letters
│   ├── logs/pipeline.jsonl      # Structured JSONL logs (ready for future UI)
│   └── runtime/                 # Active run & stop IPC files
├── shared/                      # Foundation (never imports from layers/)
│   ├── models.py                # Dataclasses, JobStatus, load_config()
│   ├── db.py                    # JobStorage (SQLite WAL, migrations, exports)
│   ├── logging.py               # Standard console + JSONL structured logging
│   ├── control.py               # Universal RunController, hotkeys & stop IPC
│   ├── llm.py                   # Unified Ollama / Gemini / OpenAI / Anthropic client
│   └── text.py                  # Accent folding, segmentation, optional markers, hashing
├── layers/                      # Extensible functional modules (add new ones as needed)
│   ├── scraping/                # service.py, base.py, boards/, companies/, utils/
│   ├── cleaning/                # service.py, filters.py, gate.py, languages.py, workmode.py
│   ├── scoring/                 # service.py, config.py, profile.py, skills.py, prescore.py, aggregate.py, heuristic.py
│   ├── agentic/                 # service.py, config.py, models.py, grounding.py, providers/, renderers/, agents/
│   ├── application/             # service.py, letters.py
│   └── tracking/                # service.py
├── cli/                         # Thin CLI router (subcommands + legacy flat flags)
│   ├── app.py
│   ├── common.py
│   └── commands/                # scrape.py, clean.py, score.py, agent.py, draft.py, track.py, stop.py
└── tests/                       # 227 unit & integration tests
```

## Configuration (`config/`)

| File | Purpose |
| :--- | :--- |
| [config/app.yaml](config/app.yaml) | Active sources, 24 ATS boards, `cv_path` / `cv_paths` (`en` + `fr`), concurrency, cache TTL, storage paths (`export_tracker: false`), and LLM provider/model. |
| [config/filters.yaml](config/filters.yaml) | Single source of truth for keywords, contracts, France-only rules, `max_years_required`, excluded title/description terms, companies, languages, and recency. |
| [config/companies.yaml](config/companies.yaml) | Operational enable/disable toggles and optional per-company overrides (`max_pages`, `max_jobs`, `location`). |
| [config/scoring.yaml](config/scoring.yaml) | Cleaning gate rules (`min_description_chars`, `experience_range_policy`, language/remote policies), local scoring weights, knockout caps, tiers (`A/B/C/D`), and `shortlist_min_score`. |
| [config/agentic.yaml](config/agentic.yaml) | Pluggable LLM provider config (RAGaRenn default with Ollama fallback, OpenAI/Gemini/Anthropic), word targets, A4 `.docx` styling, and future CV tailoring placeholder. |
| [config/cv_profile.yaml](config/cv_profile.yaml) | Human-reviewed candidate profile: target roles, spoken languages (`fr`, `en`, `ar`), work modes (`onsite`, `hybrid`), mobility, skills, tools, education, experience, and achievements. |

### Bilingual CV setup

Configure language-matched CVs in [config/app.yaml](config/app.yaml) (supports `.tex`, `.pdf`, `.md`, or `.txt`):

```yaml
cv_path: "data/latex CVs/MAKKAWI_Mohamad_CV_en/main.tex"
cv_paths:
  en: "data/latex CVs/MAKKAWI_Mohamad_CV_en/main.tex"
  fr: "data/latex CVs/MAKKAWI_Mohamad_CV_fr/main.tex"
```

## Quick Start & Daily Workflow

```powershell
# 1. Enter the project folder & install dependencies (Python 3.10+)
cd Agentic-Job-OS
pip install -r requirements.txt
```

*(Optional for motivation letter drafting)* Install an LLM SDK from [requirements.txt](requirements.txt) and copy [.env.example](.env.example) to `.env` if using Gemini/OpenAI/Anthropic (or run Ollama locally).

```powershell
# Scrape, deduplicate, enrich & save (auto-tuned parallelism)
python main.py scrape --source all --catch-only

# Or reset DB (auto-backs up old DB to data/output/backups/) and start fresh
python main.py scrape --reset-db --source all --catch-only

# Preview cleaning rules, then apply (non-destructive)
python main.py clean --dry-run
python main.py clean

# Refresh profile from your CVs (optional), then score locally
python main.py profile init
python main.py score
python main.py score --show-top 20
python main.py score --explain <job_id_or_company_or_title>

# Draft grounded one-page Word (.docx) motivation letters (agentic layer)
python main.py agent letter --tier A --limit 6 --workers 3

# Draft legacy Markdown motivation letters for SHORTLISTED offers
python main.py draft

# Stop any running command from another terminal
python main.py stop --list
python main.py stop
python main.py stop --force

# Inspect pipeline funnel & export Excel workbook on demand
python main.py track status
python main.py track export
```

## CLI Reference

Every module has its own subcommand under `main.py` *(legacy flat flags like `--status`, `--clean`, `--resume` are still supported).*

### `scrape`

| Flag | Description |
| :--- | :--- |
| `--source {all,boards,hellowork,ats_boards,jobteaser,welcometothejungle,startupmap,stationf,companies}` | Source to scrape (default: `all`). |
| `--company SLUG` | Limit direct company scraping to specific slug(s) (repeatable or comma-separated). |
| `--list-companies` | List all 37 auto-discovered direct company scrapers and exit. |
| `--catch-only` / `--skip-score` | Save offers without running post-scrape scoring. |
| `--dry-run` | Scrape and deduplicate without writing to `data/jobs.db`. |
| `--resume` / `--fresh` | Resume latest paused/unfinished session, or abandon it and start fresh. |
| `--ignore-cache` | Re-check cached `FILTERED`/`404` URLs in `url_cache`. |
| `--offline-wait SEC` | Seconds to wait during an internet outage before pausing cleanly (`0` = immediate). |
| `--workers N` / `--sequential` | Override `concurrency: auto` with a fixed worker count or sequential (`1`) mode. |
| `--max-pages N` / `--max-jobs N` / `--keyword TEXT` | Limit pages/shards, max offers, or target keyword. |
| `--reset-db` | Back up existing `data/jobs.db` to `data/output/backups/` and start fresh. |
| `--export-excel [PATH]` / `--export-tracker` / `--no-export` | Control end-of-run Excel/CSV export. |

### `clean`

| Flag | Description |
| :--- | :--- |
| `--dry-run` | Show what would be filtered by category (with samples) without modifying DB. |
| `--force` | Re-evaluate offers even when `gate_version` hash matches. |
| `--restore [CATEGORY]` | Restore `FILTERED_OUT` offers back to `NEW` (all, or matching a category/reason). |

### `profile` & `score`

| Command / Flag | Description |
| :--- | :--- |
| `profile init [--cv PATH] [--with-llm]` | Parse `.tex`/`.pdf`/`.md`/`.txt` CV(s) into `config/cv_profile.yaml`, preserving your preferences. |
| `score` | Run fast offline multi-signal CV scoring on all `CLEANED` offers (zero LLM calls). |
| `score --verbose` (`-v`) | Log a line for every scored offer instead of 500-offer progress checkpoints. |
| `score --force` | Rescore offers even when profile and scoring version hashes match. |
| `score --show-top [N]` | Print the top `N` ranked offers with score, tier, recommendation, and status. |
| `score --explain ID` | Print detailed sub-scores, cleaning decision, matched/missing skills, and caps. |

### `agent`

| Command / Flag | Description |
| :--- | :--- |
| `agent status [--check-health]` | Show active LLM provider, fallback status, workers, artifacts, and dual health check. |
| `agent models [--provider NAME]` | List live models discovered from the active (or specified) provider. |
| `agent letter [--job ID] [--limit N] [--tier A,B]` | Generate one-page A4 Word (`.docx`) motivation letters for matching offers (default: `SHORTLISTED`). |
| `--workers N --auto-fallback --no-fallback` | Set parallel workers for remote providers (Ollama stays at 1), opt into auto-failover, or explicitly alert & stop. |
| `--provider NAME --model MODEL` | Override provider (`ragarenn`, `ollama`, `openai`, `gemini`, `anthropic`) and model (`auto` for RAGaRenn). |
| `--lang {en,fr} --output-dir PATH --force` | Force output language, change output directory, or regenerate existing letters. |
| `--dry-run --no-critic --no-status-update` | Preview target jobs without LLM/DB writes, skip critic pass, or keep current status. |

### `draft` & `track`

| Command | Description |
| :--- | :--- |
| `draft [--cv PATH] [--llm-model MODEL]` | Draft language-matched motivation letters for all `SHORTLISTED` offers. |
| `track status` | Print DB status counts, evaluations, Tier A–D breakdown, filter reasons, URL cache, and last session. |
| `track export [PATH]` | Export `data/jobs.db` to Excel (`.xlsx`) with cleaning and scoring columns appended. |

### `stop`

In-terminal hotkeys work during any running command: `Ctrl+C` (graceful; 2nd press = force quit), `Ctrl+S`, or `q` (Windows TTY).

| Command / Flag | Description |
| :--- | :--- |
| `stop` | Signal active run(s) from another terminal to stop cleanly and save partial progress. |
| `stop --list` / `--status` | List currently active Agentic Job OS runs without stopping them. |
| `stop --force` (`-f`) | Force-terminate active run(s) if they do not exit cleanly. |
| `stop --wait SEC` / `--no-wait` | Wait up to `SEC` seconds for clean exit (default: `5.0`), or return immediately (`--no-wait`). |

## Scraping Sources & Adding a Direct Company

| Source | Method |
| :--- | :--- |
| **`hellowork`** | `FetcherSession` + `Selector` (streaming Stage A→B, JSON-LD, experience pill, `easy_apply`, languages) |
| **`jobteaser`** | Sitemaps (`Fetcher`) + detail JSON-LD (`FetcherSession`, city-over-region preservation) |
| **`welcometothejungle`** | Sitemaps (`Fetcher`) + public JSON API (`get_json()`) |
| **`startupmap`** | Sitemaps + SSR hubs & detail JSON-LD (`FetcherSession`) |
| **`stationf`** | Dynamic Algolia config + SSR detail pages (`FetcherSession`) |
| **`ats_boards`** | Public JSON APIs for 24 boards (Ashby, Greenhouse, Lever, SmartRecruiters) |
| **`companies`** | 37 auto-discovered modules under `layers/scraping/companies/sites/` + 8 adapters under `layers/scraping/companies/adapters/` |

To add a new direct company scraper (auto-discovered automatically — no edits to `registry.py` or `main.py`):

1. Create `layers/scraping/companies/sites/<slug>.py` subclassing an adapter in `layers/scraping/companies/adapters/` (or `BaseCompanyScraper` directly) and define `meta = CompanyMeta(...)`.
2. Add an entry to [config/companies.yaml](config/companies.yaml) to toggle `enabled: true/false` or set runtime overrides.
3. Verify with `python main.py scrape --list-companies` and `python main.py scrape --company <slug> --dry-run`.

## Testing

```powershell
python -m pytest -q
```

**227 tests passing** — covering universal stop/run control (`tests/test_run_control.py`: signal registration/restoration, `Ctrl+S`/`q` hotkeys, external `stop` IPC, mid-step agent cancellation, failover suppression on cancel, sequential & parallel graceful stops across scraping/agentic/cleaning/scoring/draft), the agentic layer (RAGaRenn live discovery/cascade/JSON fallback, `FailoverProvider`, parallel execution, pluggable providers, Ollama `think=False` fallback, grounding/contact verification, one-page A4 `.docx` rendering, revision loop, `agent` CLI), CLI subcommands, standard console + JSONL logging, cleaning gate (source-aware geo, languages, work mode, experience policies, versioning, restore), bilingual LaTeX CV loading, local scoring calibration & missing title-tool caps, quote verification & aggregation helpers, auto AIMD concurrency, resumable checkpoints, 3-layer deduplication, SQLite WAL migrations & atomic exports, and all scrapers (boards, ATS APIs, and 37 direct companies).

## Ethics & Privacy

- **No auto-applying** — You review and submit every application manually.
- **No anti-bot bypassing** — Uses standard Scrapling fetchers (`stealthy_headers=False`) and pauses cleanly on `403`/`429`/`503` or CAPTCHA gates.
- **Local & private** — Your CVs, `.env` keys, `data/jobs.db`, logs, backups, letters, and exports stay on your machine (excluded via [.gitignore](.gitignore)).
