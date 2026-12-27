<p align="left">
  <img src="stitch/images/agentic_logo_simple.jpg" alt="Agentic Job OS Logo" width="64" />
</p>

# Agentic Job OS

A local-first, **human-in-the-loop** job search operating system — combining multi-source scraping, offline CV scoring, agentic Word letters, proactive outreach drafts, a FastAPI backend, and a React workbench.

![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/API-FastAPI%20%2Fapi%2Fv1%2F-009688?logo=fastapi&logoColor=white)
![React 18 + TypeScript](https://img.shields.io/badge/Dashboard-React%2018%20%2B%20TS-61DAFB?logo=react&logoColor=black)
![Scrapling](https://img.shields.io/badge/Scraper-Scrapling-0E7490)
![SQLite WAL](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white)
![Tests](https://img.shields.io/badge/Tests-299%20passing-16A34A)
![Human in the Loop](https://img.shields.io/badge/Mode-Human--in--the--Loop-4F46E5)

[Capabilities](#capabilities) · [Architecture](#architecture) · [Workbench Dashboard](#workbench-dashboard) · [Quick Start](#quick-start) · [Configuration](#configuration) · [Testing](#extending--testing)

## Capabilities

| Module | Highlights |
| :--- | :--- |
| **Discovery** (`layers/scraping/`) | 5 job boards, 24 ATS APIs, and 37 direct company scrapers (8 reusable adapters); AIMD concurrency, resumable checkpoints, outage guard, 3-layer dedup, and `seen_companies` registry. |
| **Cleaning Gate** (`layers/cleaning/`) | Rule engine over `filters.yaml`, `scoring.yaml`, and `cv_profile.yaml` (geo, contract, experience, language, work-mode, recency); version-hashed caching and reversible soft-filtering (`FILTERED_OUT`). |
| **Offline Scoring** (`layers/scoring/`) | Zero-LLM local scorer combining bilingual TF-IDF similarity, skill coverage, title/tool fit, and logistics into transparent `A`–`D` tiers with `--explain`. |
| **Agentic Letters** (`layers/agentic/`) | Plan → Draft → Critic → Render loop producing table-free executive A4 `.docx` letters with clickable links; pluggable LLMs (`ragarenn` + `ollama` failover, OpenAI, Gemini, Anthropic) and deterministic grounding checks. |
| **Proactive Outreach** (`layers/application/`) | Live web discovery via Antigravity `/swarm`, auto-excluding `seen_companies` and cooldown ledger entries; named-contact personalization, CV + `.docx` attachments, and **Drafts-only** delivery (Graph / EML / IMAP). |
| **Workbench UI** (`dashboard/`) | React 18 + Tailwind dark-mode console served by FastAPI: live multi-stage progress banner, Excel-style column filters, in-app `.docx` editor, Outreach composer, Logs stream, and live Tech Health / YAML Settings. |
| **REST API & Worker** (`api/`) | Versioned `/api/v1/` FastAPI monolith (11 routers), single-owner token auth, persistent SQLite worker with cooperative cancellation, cron/interval scheduler, and redacted log streams. |
| **Ops & Control** (`shared/`, `layers/tracking/`) | Universal graceful stop (`Ctrl+C`, `Ctrl+S`, `q`, `main.py stop`, UI Stop), PID locks, JSONL logging, temp-dir LaTeX → PDF CV builder, funnel status, and `.xlsx` export. |

## Architecture

```mermaid
flowchart TB
    subgraph Interfaces["1. Clients & Entrypoints"]
        CLI["CLI (main.py · cli/)\nscrape · clean · score · agent · swarm · track · stop"]
        UI["React Workbench (dashboard/)\nOverview · Job Detail · Outreach · Logs · Settings\nLive Progress Banner · Excel Filters · .docx Editor"]
    end

    subgraph ControlPlane["2. API & Async Control Plane (api/)"]
        API["FastAPI Monolith (/api/v1/ · 11 Routers)\nSingle-Owner Auth · Rate Limit · Redaction · SPA Host"]
        Worker["Background Worker & Scheduler (api/worker/)\n6-State Queue · Cron Leader Lock · ExecutionProgressTracker"]
    end

    subgraph Pipeline["3. Modular Domain Layers (layers/)"]
        L1["L1 · Scraping (layers/scraping/)\n5 Boards · 24 ATS · 37 Direct Sites (8 Adapters)\nAIMD Concurrency · NetworkGuard · 3-Layer Dedup"]
        L2["L2a · Cleaning Gate (layers/cleaning/)\nGeo · Contract · Experience · Language · Work-Mode"]
        L3["L2b · Offline Scoring (layers/scoring/)\nBilingual CV Parser · TF-IDF · Skill & Title Fit · Tiers A-D"]
        L4["L3 · Agentic Letters (layers/agentic/)\nPlan -> Draft -> Verify/Critic -> Render A4 .docx\nRAGaRenn -> Ollama Failover · OpenAI · Gemini · Anthropic"]
        L5["L4 · Proactive Outreach (layers/application/)\nAntigravity /swarm -> seen_companies & Cooldown Filter\nGraph (Mail.ReadWrite) · EML · IMAP Drafts | UI Manual Send"]
        L6["L5 · Tracking (layers/tracking/)\nFunnel Snapshot · On-Demand .xlsx Export"]
    end

    subgraph Storage["4. Shared Foundation & Local State (shared/ · config/ · data/)"]
        Shared["Shared Core (shared/)\nRunController (Stop/Locks) · cv_builder (LaTeX->PDF) · JSONL Logger"]
        DB[("SQLite WAL (data/jobs.db)\njobs · job_cleaning · job_evaluations · url_cache\nseen_companies · agent_artifacts · outreach_ledger · api_*")]
        Assets["Config & Local Artifacts (config/ · data/)\nYAML Rules & Prompts · Bilingual CVs · .docx Letters · .eml Drafts"]
    end

    UI -->|"REST /api/v1/"| API
    API -->|"Enqueue / Cancel"| Worker
    Worker -->|"Executes"| Pipeline
    CLI -->|"Direct Runs"| Pipeline
    CLI --> Shared

    L1 --> L2 --> L3 --> L4
    L3 --> L6
    L1 -. "seen_companies" .-> L5
    L4 -. "outreach .docx" .-> L5

    Pipeline --> DB
    Worker --> DB
    API --> DB
    Assets --> Shared
    Shared --> Pipeline
```

**Offer lifecycle:** `NEW` → `CLEANED` / `FILTERED_OUT` → `SHORTLISTED` / `SCORED` / `REJECTED` → `DRAFTED` → `APPLIED` *(plus `DUPLICATE`).*

<details>
<summary><strong>Repository Structure</strong></summary>

```text
Agentic-Job-OS/
├── main.py                  # Thin CLI entrypoint
├── dashboard/               # React 18 + TypeScript + Vite 5 + Tailwind workbench UI
│   ├── src/
│   │   ├── pages/           # OverviewPage, JobDetailPage, OutreachPage, LogsPage, SettingsPage
│   │   ├── components/      # AppShell, PipelineStatusBanner, ExcelColumnHeader
│   │   ├── api/             # Typed REST API client
│   │   ├── hooks/           # usePolling
│   │   └── types/           # Shared API TypeScript interfaces
│   ├── vite.config.ts       # Dev proxy (/api -> 127.0.0.1:8000) & dist build
│   └── tailwind.config.js   # Dark-mode theme tokens
├── api/                     # FastAPI REST API modular monolith (/api/v1/)
│   ├── main.py              # App factory, lifespan, middleware & SPA static serving
│   ├── config.py            # Environment settings (JOBOS_API_*)
│   ├── routes/              # system, agents, workflows, executions, jobs, applications,
│   │                        # approvals, schedules, logs, outreach, config_mgmt
│   ├── schemas/             # Pydantic v2 request/response models
│   ├── services/            # Application services & agent/workflow registry
│   ├── persistence/         # Versioned api_* SQLite migrations & store
│   ├── worker/              # State machine, cron calculator, progress tracker & runner
│   ├── security/            # Single-owner token auth, redaction & keygen CLI
│   ├── middleware/          # Request ID, metrics, body limits, security headers & rate limit
│   ├── dependencies/        # Dependency injection container
│   └── exceptions/          # Structured JSON error handling
├── cli/                     # Subcommand router & legacy flag compatibility
│   └── commands/            # scrape, clean, score, draft, track, agent, swarm, stop
├── config/                  # app, filters, companies, scoring, cv_profile, agentic, outreach_prompt
├── layers/                  # scraping, cleaning, scoring, agentic, application, tracking
├── shared/                  # models, db, text, logging, control, cv_builder, llm
├── stitch/                  # Design system (DESIGN.md), Tailwind config, logo & HTML references
├── docs/API.md              # Full REST API & deployment reference
├── data/                    # Local DB, CVs, letters, drafts, logs & runtime (gitignored)
├── tests/                   # 299 unit & integration tests (incl. 33 in tests/api/)
├── Dockerfile               # Container image (non-root user + healthcheck)
├── docker-compose.yml       # Loopback-bound API + optional split-worker profile
└── .env.example             # Environment variable template
```

</details>

## Workbench Dashboard

Served directly by FastAPI at `http://127.0.0.1:8000` (Vite HMR on `:3000`); every route shares a persistent sidebar, live `PipelineStatusBanner`, and resizable bottom Logs drawer.

| Route | Screen | Key Actions |
| :--- | :--- | :--- |
| `/` | Overview | KPI cards, live progress banner, Excel-style filter/sort across all 13 job columns. |
| `/jobs/:jobId` | Job Detail | Score breakdown, status changes, and in-app dark-mode `.docx` letter editor/download. |
| `/outreach` | Outreach | Live swarm topology, cooldown ledger, attachment preview, discard, and manual send composer. |
| `/logs` | Logs | Unified redacted log stream with live/paused indicator, search, and multi-select filters. |
| `/settings` | Settings | Live Tech Health diagnostics plus structured/raw YAML and `.env` editors. |

Design tokens and original HTML reference exports live under `stitch/` ([stitch/DESIGN.md](stitch/DESIGN.md), [stitch/tailwind.config.js](stitch/tailwind.config.js)).

## Quick Start

**Prerequisites:** Python 3.10+ (tested on 3.12) · Optional: Node.js 18+ (dashboard build/dev), `pdflatex`/`xelatex` (LaTeX CV compilation), [Ollama](https://ollama.com/) (local LLM failover).

### 1. Setup

```powershell
git clone <repo-url>
cd Agentic-Job-OS
pip install -r requirements.txt
Copy-Item .env.example .env
```

### 2. Start Dashboard & API

```powershell
# Optional: generate JOBOS_API_TOKEN (required when JOBOS_API_ENV=production)
python -m api.security.keygen

# Build the React workbench & start FastAPI (serves UI + /api/v1/ on :8000)
cd dashboard; npm install; npm run build; cd ..
python -m uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

- **Dashboard:** `http://127.0.0.1:8000` · **Vite dev proxy:** `cd dashboard && npm run dev` → `http://localhost:3000` · **Swagger (dev only):** `http://127.0.0.1:8000/docs`
- **Docker Compose (`--profile split-worker`) & Tailscale setup:** [docs/API.md](docs/API.md)

### 3. Core CLI Commands

```powershell
# Discovery & cleaning
python main.py scrape --source all --catch-only     # Add --resume to continue, --list-companies to inspect
python main.py clean --dry-run                      # Preview; drop --dry-run to apply, or --restore [CATEGORY]

# Profile & offline CV scoring
python main.py profile init
python main.py score                                # Inspect with --show-top 20 or --explain <id_or_title>

# Agentic A4 Word (.docx) motivation letters
python main.py agent status --check-health
python main.py agent letter --tier A --limit 5      # Add --dry-run to preview; `agent models` lists live LLMs

# Proactive outreach (Drafts only — never sends)
python main.py swarm --dry-run --limit 2            # Add --show-prompt or --from-json as needed
python main.py swarm --limit 2

# Tracking & run control
python main.py track status                         # `track export` writes Excel workbook
python main.py stop                                 # Graceful stop (--list to inspect, --force if stuck)
```

*(Legacy Markdown letters remain available via `python main.py draft`. Pass `--help` to any subcommand for all flags.)*

## Configuration

| File | Purpose |
| :--- | :--- |
| [config/app.yaml](config/app.yaml) | Active sources, ATS boards, CV paths, concurrency, cache TTL, and storage defaults. |
| [config/filters.yaml](config/filters.yaml) | Unified target roles/keywords and filtering rules across scraping, cleaning, and outreach. |
| [config/companies.yaml](config/companies.yaml) | Enable/disable toggles and overrides for the 37 direct company scrapers. |
| [config/scoring.yaml](config/scoring.yaml) | Cleaning gate policies, local scoring weights, knockout caps, and tier thresholds. |
| [config/cv_profile.yaml](config/cv_profile.yaml) | Candidate skills, languages, work-mode preferences, experience, and education. |
| [config/agentic.yaml](config/agentic.yaml) | LLM providers/failover, `.docx` styling, outreach limits, cooldowns, and draft accounts. |
| [config/outreach_prompt.md](config/outreach_prompt.md) | Editable `/swarm` outreach prompt template using `{{placeholder}}` variables. |
| [.env.example](.env.example) | Template for `JOBOS_API_TOKEN`, CORS origins, LLM keys, and mail-provider credentials. |

LaTeX CVs compile automatically on change inside a temp directory (zero `.aux`/`.log` clutter) via `shared/cv_builder.py`:

```yaml
cv_path: "data/latex CVs/en/main.tex"
cv_paths:
  en: "data/latex CVs/en/main.tex"
  fr: "data/latex CVs/fr/main.tex"
cv_pdf_filename: "Resume.pdf"
```

## Extending & Testing

**Add a Direct Company Scraper** (auto-discovered, no registry edits needed):

1. Create `layers/scraping/companies/sites/<slug>.py` subclassing an adapter (`eightfold`, `lever`, `oracle_cloud`, `phenom`, `smartrecruiters`, `successfactors`, `teamtailor`, `workday`) or `BaseCompanyScraper` with `meta = CompanyMeta(...)`.
2. Add an optional toggle/override in [config/companies.yaml](config/companies.yaml).
3. Verify with `python main.py scrape --list-companies` and `python main.py scrape --company <slug> --dry-run`.

**Run Tests & Build:**

```powershell
python -m pytest -q            # 299 tests passing (isolated SQLite, mocked external calls)
python -m pytest tests/api -q  # 33 REST API tests
cd dashboard && npm run build  # TypeScript check + Vite production bundle
```

## Human-in-the-Loop & Privacy

- **Zero auto-apply / Drafts-only automation:** Automated CLI and worker `/swarm` runs save **Drafts only** (`GraphDraftProvider` uses `Mail.ReadWrite`, never `Mail.Send`; `.eml` sets `X-Unsent: 1`). Sending happens strictly when you click **Send** in the Dashboard Outreach composer.
- **Respectful scraping:** Adaptive rate limiting with automatic clean pauses on `403`/`429`/`503` or anti-bot gates.
- **Local & private:** CVs, `.env` secrets, SQLite databases, logs, drafts, letters, exports, and `dashboard/dist/` stay on your machine via [.gitignore](.gitignore).
