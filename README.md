<p align="left">
  <img src="stitch/images/agentic_logo_simple.jpg" alt="Agentic Job OS Logo" width="64" />
</p>

# Agentic Job OS

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-284%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

A local-first, **human-in-the-loop** job search operating system built on a modular layered architecture. It combines configurable multi-source job discovery over **[Scrapling](https://github.com/D4Vinci/Scrapling)**, rule-based cleaning, offline CV scoring, LLM-assisted motivation letters, proactive outreach drafts, and a versioned **FastAPI REST API** — **without ever auto-applying or auto-sending emails**.

## Features

- **Multi-Source Scraping (`layers/scraping/`):** Collects listings from job boards, public ATS APIs (Ashby, Greenhouse, Lever, SmartRecruiters), and auto-discovered direct company scrapers backed by reusable portal adapters (`eightfold`, `lever`, `oracle_cloud`, `phenom`, `smartrecruiters`, `successfactors`, `teamtailor`, `workday`). Includes adaptive AIMD concurrency, resumable SQLite checkpoints (`--resume`), internet-outage recovery, persistent `url_cache`, and 3-layer deduplication (canonical URL, composite key, fuzzy matching).
- **Configurable Cleaning Gate (`layers/cleaning/`):** Applies user-defined rules from [config/filters.yaml](config/filters.yaml), [config/scoring.yaml](config/scoring.yaml), and [config/cv_profile.yaml](config/cv_profile.yaml). Supported filter categories include target keywords, contract types, geography/location, experience range policy, spoken-language requirements, work mode, company/term exclusions, recency, and description completeness. Unchanged offers are cached by version hash, and rejected offers are soft-marked `FILTERED_OUT` (reversible via `clean --restore`).
- **Offline CV Scoring (`layers/scoring/`):** Fast local multi-signal scorer with zero LLM calls by default — combines TF-IDF cosine similarity (`scikit-learn`), skill coverage, title fit, experience fit, language fit, and logistics fit. Parses `.tex`, `.pdf`, `.md`, and `.txt` CVs (with multi-language matching), assigns transparent `A`–`D` tiers, promotes shortlisted offers, and explains decisions via `--show-top` and `--explain`.
- **Agentic Motivation Letters (`layers/agentic/`):** Generates grounded one-page A4 Word (`.docx`) motivation letters via a **Plan → Draft → Verify/Critic/Revise → Render** loop using pluggable LLM providers (OpenAI-compatible endpoints, Ollama, OpenAI, Gemini, Anthropic) with configurable failover. Includes a `CVTailorAgent` stub reserved for future LaTeX CV tailoring.
- **Proactive Outreach Drafts (`layers/application/`):** Discovers target companies on the live web via Antigravity CLI (`/swarm`) using an editable prompt template ([config/outreach_prompt.md](config/outreach_prompt.md)). Enforces strict URL and published-email validation, skips recently contacted entries via the SQLite `outreach_ledger` cooldown table, supports optional CV and `.docx` letter attachments, and saves **Drafts only** via Microsoft Graph (`Mail.ReadWrite`), local `.eml` (`X-Unsent: 1`), or IMAP. Also supports legacy Markdown letter drafting (`draft`).
- **REST API Layer (`api/`, `/api/v1/`):** Modular monolith FastAPI backend ready for web dashboard integration. Exposes system health/readiness/metrics, agent and workflow management, a persistent SQLite background worker with cooperative cancellation and safe retries, read-only job queries and application pipeline views, admin-gated approvals with audit logging, interval/cron scheduling with leader election, and redacted log streams. See [docs/API.md](docs/API.md).
- **Run Control, Logging & Tracking (`shared/`, `layers/tracking/`):** Universal graceful stop (`Ctrl+C`, `Ctrl+S`, `q`, or `python main.py stop`), PID-verified single-run locks, structured console + JSONL logging (`data/logs/pipeline.jsonl`), change-aware LaTeX CV → PDF compilation in temp directories, pipeline funnel status (`track status`), and on-demand Excel export (`track export`).
- **Workbench UI Designs (`stitch/`):** Flat, high-density dark-mode engineering console specifications ([stitch/DESIGN.md](stitch/DESIGN.md), [stitch/tailwind.config.js](stitch/tailwind.config.js)), project logo, and 5 reference HTML screens (`Overview`, `Job Detail`, `Outreach`, `Logs`, `Settings`) exported from Google Stitch to pair with the `/api/v1/` REST API.

## Architecture

```mermaid
flowchart LR
    CLI["CLI (main.py)"] --> L["Modular Layers"]
    API["REST API (api/ · /api/v1/)"] --> L
    L --> DB[("SQLite WAL\ndata/jobs.db")]
    L --> LOG["Structured Logging\n(Console + JSONL)"]
    CV["User CVs\n(.tex / .pdf / .md / .txt)"] --> L
```

**Offer lifecycle:** `NEW` → `CLEANED` / `FILTERED_OUT` → `SHORTLISTED` / `SCORED` / `REJECTED` → `DRAFTED` → `APPLIED` *(plus `DUPLICATE` from deduplication).*

```text
Agentic-Job-OS/
├── main.py                  # Thin CLI entrypoint
├── api/                     # FastAPI REST API modular monolith (/api/v1/)
│   ├── main.py              # App factory, lifespan, middleware & routers
│   ├── config.py            # Environment settings (JOBOS_API_*)
│   ├── routes/              # system, agents, workflows, executions, jobs, applications, approvals, schedules, logs
│   ├── schemas/             # Pydantic v2 request/response models
│   ├── services/            # Application services & agent/workflow registry
│   ├── persistence/         # Versioned api_* SQLite migrations & store
│   ├── worker/              # State machine, cron calculator & background worker
│   ├── security/            # Token auth, RBAC scopes, redaction & keygen CLI
│   ├── middleware/          # Request ID, metrics, body limits, security headers & rate limiting
│   ├── dependencies/        # Dependency injection container
│   └── exceptions/          # Structured JSON error handling
├── cli/                     # Subcommand router & legacy flag compatibility
├── config/                  # User-editable YAML configs & prompt templates
├── layers/                  # Independent functional layers
│   ├── scraping/            # Boards, ATS APIs, direct companies & utilities
│   ├── cleaning/            # Rule gate, language & work-mode checks
│   ├── scoring/             # Profile parser, local scorer & ranking
│   ├── agentic/             # Agents, LLM providers, grounding & .docx renderer
│   ├── application/         # Outreach swarm, draft providers & legacy letters
│   └── tracking/            # Funnel status & Excel/CSV exports
├── shared/                  # Core models, SQLite storage, logging, control & CV builder
├── docs/API.md              # Complete REST API & deployment reference
├── stitch/                  # Stitch Workbench UI specs, Tailwind config, logo & HTML screens
│   ├── DESIGN.md            # Dark-mode engineering console design system & constraints
│   ├── tailwind.config.js   # Shared Tailwind color, spacing & typography tokens
│   ├── images/              # Project logo asset (agentic_logo_simple.jpg)
│   └── screens/             # Reference HTML screens (overview, job-detail, outreach, logs, config)
├── data/                    # Local DB, CVs, letters, drafts, logs & runtime (gitignored)
├── tests/                   # 279 unit & integration tests (incl. tests/api/)
├── Dockerfile               # Container image (non-root user + healthcheck)
├── docker-compose.yml       # Loopback-bound API + optional split-worker profile
└── .env.example             # Environment variable template
```

## Configuration

All user-specific preferences, targets, and filters live in `config/` and `.env` (never hardcoded):

| File | Purpose |
| :--- | :--- |
| [config/app.yaml](config/app.yaml) | Active sources, ATS board definitions, CV paths, concurrency, cache TTL, storage paths, and LLM defaults. |
| [config/filters.yaml](config/filters.yaml) | Custom job discovery and filtering rules (keywords, contract types, geography, seniority/experience bounds, exclusions, languages, recency). |
| [config/companies.yaml](config/companies.yaml) | Enable/disable toggles and optional per-company overrides for direct company scrapers. |
| [config/scoring.yaml](config/scoring.yaml) | Cleaning gate policies, local scoring weights, knockout caps, tier thresholds, and shortlist cutoff. |
| [config/cv_profile.yaml](config/cv_profile.yaml) | Candidate profile used for cleaning and scoring (skills, languages, work-mode preferences, experience, education). |
| [config/agentic.yaml](config/agentic.yaml) | LLM provider configuration, failover behavior, `.docx` letter styling, outreach limits, cooldown window, attachments, and draft account aliases. |
| [config/outreach_prompt.md](config/outreach_prompt.md) | Editable `/swarm` outreach prompt template using `{{placeholder}}` variables. |
| [.env.example](.env.example) | Template for API tokens, CORS origins, LLM API keys, and draft-provider credentials. |

### Multi-Language CV Setup

Point [config/app.yaml](config/app.yaml) at your own CV files (`.tex`, `.pdf`, `.md`, or `.txt`). LaTeX CVs are automatically compiled on change in a temporary directory (no `.aux`/`.log` clutter):

```yaml
cv_path: "data/latex CVs/en/main.tex"
cv_paths:
  en: "data/latex CVs/en/main.tex"
  fr: "data/latex CVs/fr/main.tex"
cv_pdf_filename: "Resume.pdf"
```

## Quick Start

### 1. Install & Configure

```powershell
git clone <repo-url>
cd Agentic-Job-OS
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `config/app.yaml`, `config/filters.yaml`, `config/scoring.yaml`, and `config/cv_profile.yaml` with your target roles, filters, and CV paths. Add any required LLM or email-provider keys to `.env`.

### 2. CLI Workflow

```powershell
# Discover, deduplicate, and store job listings
python main.py scrape --source all --catch-only
python main.py scrape --resume --catch-only         # Resume an interrupted run
python main.py scrape --list-companies              # List discovered company scrapers

# Apply cleaning rules (preview first, then apply)
python main.py clean --dry-run
python main.py clean
python main.py clean --restore [CATEGORY]           # Undo soft filters if needed

# Build candidate profile from CVs & run offline scoring
python main.py profile init
python main.py score
python main.py score --show-top 20
python main.py score --explain <job_id_or_title>

# Generate grounded one-page Word (.docx) motivation letters
python main.py agent status --check-health
python main.py agent models
python main.py agent letter --tier A --limit 5 --dry-run
python main.py agent letter --tier A --limit 5

# Proactive outreach (Drafts only — never sends)
python main.py swarm --show-prompt --limit 2
python main.py swarm --dry-run --limit 2
python main.py swarm --limit 2

# Inspect pipeline funnel, export Excel, or stop an active run
python main.py track status
python main.py track export
python main.py stop                                 # Graceful stop from another terminal
```

*(Legacy Markdown letters are also available via `python main.py draft`. Pass `--help` to any subcommand for all flags.)*

### 3. REST API & Web Dashboard

```powershell
# Optional: generate a single-owner API token (needed in production mode)
python -m api.security.keygen

# Build the React + Tailwind Stitch dashboard (served automatically by FastAPI)
cd dashboard
npm install
npm run build
cd ..

# Start the FastAPI server (serves both /api/v1/ and the built dashboard on :8000)
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

- **Dashboard UI:** `http://127.0.0.1:8000` (or run `cd dashboard && npm run dev` for Vite hot-reload on `http://localhost:3000`)
- **Swagger UI (development only):** `http://127.0.0.1:8000/docs`
- **Full API reference, auth, Tailscale & Docker Compose deployment:** [docs/API.md](docs/API.md)

## Workbench UI (Stitch Designs)

Reference UI screens and design tokens for the local web workbench (flat `#0D1117` / `#010409` dark-mode console, `Inter` + `JetBrains Mono`) live under `stitch/` and map onto the `/api/v1/` REST API:

| Asset | Path | Purpose |
| :--- | :--- | :--- |
| Design System | [stitch/DESIGN.md](stitch/DESIGN.md) | Color palette, typography, spacing, layout, and component rules. |
| Tailwind Config | [stitch/tailwind.config.js](stitch/tailwind.config.js) | Shared Tailwind theme tokens (`canvas`, `surface`, `tier-*`, `mono-*`). |
| Logo | [stitch/images/agentic_logo_simple.jpg](stitch/images/agentic_logo_simple.jpg) | Minimalist dark-mode square mark. |
| Overview | [stitch/screens/overview/Overview.html](stitch/screens/overview/Overview.html) | Pipeline overview and operations console entry screen. |
| Job Detail | [stitch/screens/job-detail/JobDetail.html](stitch/screens/job-detail/JobDetail.html) | Offer inspection, score breakdown, and actions view. |
| Outreach | [stitch/screens/outreach/Outreach.html](stitch/screens/outreach/Outreach.html) | Proactive outreach targets, ledger, and draft workflow view. |
| Logs | [stitch/screens/logs/Logs.html](stitch/screens/logs/Logs.html) | Redacted operational log stream viewer. |
| Settings | [stitch/screens/config/Config.html](stitch/screens/config/Config.html) | Workspace configuration, filters, and provider settings view. |

## Adding a Direct Company Scraper

Direct company scrapers under `layers/scraping/companies/sites/` are auto-discovered without editing the registry:

1. Create `layers/scraping/companies/sites/<slug>.py` subclassing an adapter in `layers/scraping/companies/adapters/` (or `BaseCompanyScraper`) and define `meta = CompanyMeta(...)`.
2. Add an optional toggle/override entry in [config/companies.yaml](config/companies.yaml).
3. Verify with `python main.py scrape --list-companies` and `python main.py scrape --company <slug> --dry-run`.

## Testing

```powershell
python -m pytest -q            # Full test suite (279 tests passing)
python -m pytest tests/api -q  # REST API suite only (26 tests)
```

All tests run against isolated temporary SQLite databases and mocked external integrations — no real scraping requests, LLM calls, or mailbox writes occur.

## Ethics & Privacy

- **Human-in-the-loop only:** Never auto-applies to jobs or sends emails automatically. Outreach providers save Drafts only (Microsoft Graph uses `Mail.ReadWrite`, never `Mail.Send`).
- **Respectful scraping:** Uses standard requests with adaptive rate limiting and pauses cleanly on `403`/`429`/`503` or anti-bot gates.
- **Local & private:** CVs, `.env` secrets, SQLite databases, logs, drafts, letters, and exports remain on your machine and are excluded via [.gitignore](.gitignore).
