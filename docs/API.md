# Agentic Job OS — REST API Documentation (`/api/v1/`)

## 1. Repository Assessment & Architecture

### Existing System Reuse
The REST API is built as a **modular monolith** directly inside `api/`, reusing existing Agentic Job OS modules without rewriting or modifying `shared/`, `layers/`, `cli/`, or `main.py`:

| Layer | Reused Module | Exposed Capability |
| :--- | :--- | :--- |
| Foundation | `shared/models.py`, `shared/db.py`, `shared/logging.py`, `shared/control.py` | Config loading, SQLite WAL `data/jobs.db`, structured JSONL logging, cooperative `RunController` cancellation |
| Scraping | `layers/scraping/service.py` | `run_scrape_pipeline` (5 boards, 24 ATS boards, 37 direct company scrapers, 3-layer dedup) |
| Cleaning | `layers/cleaning/service.py` | `CleaningService.run()` and `CleaningService.restore()` |
| Scoring | `layers/scoring/service.py` | `ScoringService.init_profile()` and `ScoringService.run()` |
| Agentic | `layers/agentic/service.py` | `AgenticService.generate_motivation_letters()` and `status_summary()` |
| Application | `layers/application/service.py`, `layers/application/outreach.py` | Legacy Markdown letters and `/swarm` outreach drafts (**Drafts only, never sends**) |
| Tracking | `layers/tracking/service.py` | `TrackingService.status_snapshot()` and `export_excel()` |

### Honest Gaps & Safeguards
- **`cv_tailor` agent:** `layers/agentic/agents/cv_tailor.py` is currently a `NotImplementedError` stub. The API lists it honestly as `available: false` / `status: "unavailable"` and returns `501 AGENT_NOT_IMPLEMENTED` if invoked.
- **No automated job submission or email sending:** `/api/v1/applications` is read-only. Outreach drafts only ever save Drafts and require **admin approval** whenever `dry_run=false`.
- **Single-machine local-first persistence:** Uses the existing SQLite WAL database (`data/jobs.db`) with versioned `api_*` tables—no Redis, Celery, or extra database required.

### Module Layout
```text
api/
├── main.py                  # FastAPI factory, lifespan, middleware, router mounting
├── config.py                # APISettings (JOBOS_API_* env vars, fail-closed prod checks)
├── dependencies/            # DI container, auth/scope dependencies, rate limiter
├── exceptions/              # APIError hierarchy + JSON error envelope handlers
├── middleware/              # Request ID & metrics, body limit, security headers, rate limiter
├── persistence/             # Idempotent api_* SQLite migrations + transactional APIStore
├── routes/                  # Thin /api/v1/ routers (system, agents, workflows, executions, ...)
├── schemas/                 # Strict Pydantic v2 request/response models
├── security/                # SHA-256 token auth, scopes, secret redaction, keygen CLI
├── services/                # Application services & verified agent/workflow registry
└── worker/                  # State machine, pure-Python 5-field cron, ExecutionWorker, CLI
```

### Execution Flow
```text
HTTP Request -> SecurityHeaders / RequestID / BodyLimit / CORS
             -> Token Auth & Scope Check -> Rate Limiter
             -> Thin Route -> Application Service -> SQLite WAL (api_*)
                                                  -> ExecutionWorker (background thread or standalone process)
                                                  -> Existing layers/* service (with RunController cancel hook)
```

---

## 2. Endpoint Reference (`/api/v1`)

### System
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/system/health/live` | Public | Liveness probe (process alive) |
| `GET` | `/api/v1/system/health/ready` | Public | Readiness probe (DB connectivity + worker alive; `503` if not ready) |
| `GET` | `/api/v1/system/health` | Public | Combined liveness & readiness health check (`503` if degraded) |
| `GET` | `/api/v1/system/status` | `read` | Pipeline funnel, worker state, execution/approval/schedule counts, active CLI runs |
| `GET` | `/api/v1/system/metrics` | `read` | HTTP counters/latency, execution counts, CPU/RAM/disk via `psutil` |

### Agents
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/agents` | `read` | List registered agents (`motivation_letter`, `outreach_swarm`, `legacy_letter_drafter`, `cv_tailor`) |
| `GET` | `/api/v1/agents/{agent_id}` | `read` | Agent definition, JSON schema, config summary |
| `GET` | `/api/v1/agents/{agent_id}/status` | `read` | Availability, active execution count, last execution |
| `GET` | `/api/v1/agents/{agent_id}/executions` | `read` | Paginated execution history for the agent |
| `POST` | `/api/v1/agents/{agent_id}/run` | `agents:run` | Queue execution (`202 Accepted`) or create approval request (`pending_approval`) |

### Workflows
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/workflows` | `read` | List registered workflows (`scrape`, `clean`, `clean_restore`, `profile_init`, `score`, `motivation_letters`, `legacy_draft`, `swarm_outreach`, `track_export`, `refresh_pipeline`) |
| `GET` | `/api/v1/workflows/{workflow_id}` | `read` | Workflow definition, steps, parameter schema |
| `GET` | `/api/v1/workflows/{workflow_id}/executions` | `read` | Paginated execution history for the workflow |
| `POST` | `/api/v1/workflows/{workflow_id}/run` | `workflows:run` | Queue execution (`202 Accepted`) or create approval request (`pending_approval`) |

### Executions
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/executions` | `read` | List executions (filter by `kind`, `target_id`, `status`) |
| `GET` | `/api/v1/executions/{execution_id}` | `read` | Get execution status, params, result, errors |
| `GET` | `/api/v1/executions/{execution_id}/logs` | `read` | Get redacted execution logs (filter by `severity`, `since`, `until`) |
| `POST` | `/api/v1/executions/{execution_id}/cancel` | `executions:write` | Cooperative cancellation (`200` if cancelled while queued; `202` `cancel_requested` if running) |
| `POST` | `/api/v1/executions/{execution_id}/retry` | `executions:write` | Retry `failed`/`cancelled` execution (blocks side-effecting retries unless `request_approval=true`) |

Explicit states: `queued`, `running`, `completed`, `failed`, `cancel_requested`, `cancelled`.

### Jobs (Read-Only)
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/jobs` | `read` | Pagination, filters (`status`, `source`, `company`, `location`, `contract_type`, `language`, `tier`, `work_mode`, `min_score`, `max_score`, `has_letter`), full-text `q`, allowlisted `sort_by`/`sort_order` |
| `GET` | `/api/v1/jobs/{job_id}` | `read` | Full job record by numeric `id` or string `job_id`, plus cleaning, evaluation, and `agent_artifacts` |

### Application Pipeline (Read-Only)
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/applications` | `read` | Combined view of `SHORTLISTED`/`DRAFTED`/`APPLIED` jobs and `outreach_ledger` drafts |
| `GET` | `/api/v1/applications/{application_id}` | `read` | Detail record (`job:<id>` or `outreach:<id>`) |

### Approvals
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/approvals` | `approvals:read` | List approval requests (filter by `status`, `action_type`, `agent_id`) |
| `GET` | `/api/v1/approvals/{approval_id}` | `approvals:read` | Get approval request details |
| `POST` | `/api/v1/approvals/{approval_id}/approve` | `approvals:write` | **Admin only.** Atomically approves, enqueues execution, and writes audit log |
| `POST` | `/api/v1/approvals/{approval_id}/reject` | `approvals:write` | **Admin only.** Atomically rejects and writes audit log |

Sensitive operations requiring approval:
- `outreach_swarm` / `swarm_outreach` when `dry_run=false`
- `scrape` when `reset_db=true`
- `clean_restore` (bulk DB mutation)
- Retrying any failed/cancelled execution flagged with `has_side_effects=true`

### Schedules
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/schedules` | `read` | List schedules (filter by `enabled`, `workflow_id`) |
| `GET` | `/api/v1/schedules/{schedule_id}` | `read` | Get schedule record |
| `POST` | `/api/v1/schedules` | `schedules:write` | Create schedule (`interval` >= 60s or 5-field UTC `cron`) |
| `PATCH` | `/api/v1/schedules/{schedule_id}` | `schedules:write` | Update schedule timing, params, or enabled state |
| `DELETE` | `/api/v1/schedules/{schedule_id}` | `schedules:write` | Delete schedule |

Leader election via SQLite `api_scheduler_locks` plus atomic `claim_schedule_tick` prevents duplicate scheduling across multiple API/worker processes.

### Logs
| Method | Path | Auth Scope | Description |
| :--- | :--- | :--- | :--- |
| `GET` | `/api/v1/logs` | `read` | Unified redacted feed across `execution`, `audit`, and `pipeline` JSONL (`source`, `severity`, `execution_id`, `layer`, `since`, `until`, `limit`, `offset`) |

---

## 3. Authentication, Authorization & Tailscale Security

Pass a token via either header:
- `Authorization: Bearer <token>`
- `X-API-Key: <token>`

Generate strong tokens:
```powershell
python -m api.security.keygen
```

Tokens are hashed with SHA-256 on startup and verified using constant-time `hmac.compare_digest`.

| Role | Env Variable | Scopes |
| :--- | :--- | :--- |
| `reader` | `JOBOS_API_READ_TOKEN` | `read`, `approvals:read` |
| `operator` | `JOBOS_API_OPERATOR_TOKEN` | `read`, `approvals:read`, `agents:run`, `workflows:run`, `executions:write`, `schedules:write` |
| `admin` | `JOBOS_API_ADMIN_TOKEN` | All scopes including `approvals:write` and `admin` |

**Tailscale guidance:** Bind the API to `127.0.0.1:8000` on your laptop and publish privately inside your tailnet (e.g. `tailscale serve --bg 8000`). Do **not** expose port `8000` directly to the public internet.

---

## 4. Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `JOBOS_API_ENV` | `development` | `development` or `production` (production fails closed without tokens and rejects `*` CORS) |
| `JOBOS_API_HOST` | `127.0.0.1` | Bind host |
| `JOBOS_API_PORT` | `8000` | Bind port |
| `JOBOS_API_APP_CONFIG_PATH` | `config/app.yaml` | Path to existing app YAML config |
| `JOBOS_API_DB_PATH` | *(from `app.yaml`)* | Optional SQLite database override |
| `JOBOS_API_LOG_FILE` | `data/logs/pipeline.jsonl` | Pipeline JSONL log path |
| `JOBOS_API_RUNTIME_DIR` | `data/runtime` | Runtime lock/IPC dir |
| `JOBOS_API_ADMIN_TOKEN` | `""` | Admin bearer/API key token |
| `JOBOS_API_OPERATOR_TOKEN` | `""` | Operator bearer/API key token |
| `JOBOS_API_READ_TOKEN` | `""` | Reader bearer/API key token |
| `JOBOS_API_CORS_ORIGINS` | `localhost:3000` in dev; empty in prod | Comma-separated allowed origins |
| `JOBOS_API_ENABLE_DOCS` | `true` in dev; `false` in prod | Enable/disable `/docs`, `/redoc`, `/openapi.json` |
| `JOBOS_API_MAX_REQUEST_BYTES` | `1048576` | Max HTTP request payload (1 MB) |
| `JOBOS_API_RATE_LIMIT_DEFAULT_PER_MIN` | `120` | Sliding-window limit for standard endpoints |
| `JOBOS_API_RATE_LIMIT_SENSITIVE_PER_MIN` | `20` | Sliding-window limit for mutating/execution endpoints |
| `JOBOS_API_EMBEDDED_WORKER` | `true` | Run persistent worker inside the FastAPI process |
| `JOBOS_API_SCHEDULER_ENABLED` | `true` | Enable SQLite leader-elected scheduler loop |
| `JOBOS_API_WORKER_POLL_INTERVAL_SEC` | `0.5` | Queue polling interval |
| `JOBOS_API_SCHEDULER_POLL_INTERVAL_SEC` | `5.0` | Scheduler tick interval |
| `JOBOS_API_SHUTDOWN_TIMEOUT_SEC` | `10.0` | Graceful shutdown join timeout |
| `JOBOS_API_MAX_EXECUTION_RETRIES` | `3` | Maximum retry attempts per execution chain |

---

## 5. Local Development

```powershell
cd Agentic-Job-OS
pip install -r requirements.txt
python -m api.security.keygen   # paste into .env
uvicorn api.main:app --host 127.0.0.1 --port 8000 --reload
```

Open Swagger UI at `http://127.0.0.1:8000/docs` (development mode only).

---

## 6. Deployment (Docker Compose)

Single container (API + embedded worker, bound to loopback only):
```powershell
docker compose up -d --build
```

Optional split API + standalone worker:
```powershell
$env:JOBOS_API_EMBEDDED_WORKER="false"
docker compose --profile split-worker up -d --build
```

Standalone worker without Docker:
```powershell
python -m api.worker
```

---

## 7. Testing

```powershell
python -m pytest -q                # full suite (existing CLI/layers + API tests)
python -m pytest tests/api -q      # API test suite only
```

All API tests use isolated temporary SQLite databases and mocked executors—no external scraping, LLM calls, or mailbox writes occur.

---

## 8. Example Requests

### PowerShell
```powershell
$headers = @{ Authorization = "Bearer $env:JOBOS_API_OPERATOR_TOKEN" }

# Check readiness (no auth needed)
Invoke-RestMethod http://127.0.0.1:8000/api/v1/system/health/ready

# Queue local CV scoring with idempotency key
$body = @{ params = @{ force = $false } } | ConvertTo-Json
$exec = Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/workflows/score/run `
  -Headers ($headers + @{ "Idempotency-Key" = "score-daily-2026-12-26" }) `
  -ContentType "application/json" -Body $body

# Poll execution status
Invoke-RestMethod -Headers $headers "http://127.0.0.1:8000$($exec.status_url)"

# List Tier A shortlisted jobs
Invoke-RestMethod -Headers $headers "http://127.0.0.1:8000/api/v1/jobs?tier=A&status=SHORTLISTED&limit=10"
```

### curl
```bash
# Queue outreach dry run
curl -X POST http://127.0.0.1:8000/api/v1/agents/outreach_swarm/run \
  -H "Authorization: Bearer $JOBOS_API_OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: swarm-dry-001" \
  -d '{"params": {"dry_run": true, "limit": 2}}'

# Admin approval decision
curl -X POST http://127.0.0.1:8000/api/v1/approvals/apr_123/approve \
  -H "Authorization: Bearer $JOBOS_API_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"note": "Reviewed target parameters"}'
```

---

## 9. Future Dashboard Integration Guidance

- **Error contract:** Always inspect `response.error.code`, `response.error.message`, and `response.error.request_id`.
- **Async polling:** On `202 Accepted`, branch on `status`:
  - `queued`: poll `status_url` (`/api/v1/executions/{id}`) every 1–2s until status is in `completed | failed | cancelled`.
  - `pending_approval`: display approval item from `status_url` (`/api/v1/approvals/{id}`) with admin approve/reject controls.
- **Cancellation UX:** After `POST /executions/{id}/cancel`, if status is `cancel_requested`, keep polling until the worker confirms `cancelled` (or `completed`/`failed`).
- **Pagination:** All collection endpoints return `{ items: [...], pagination: { total, limit, offset, has_more } }`.
- **Real-time upgrade path:** The execution log table (`api_execution_logs`) and execution state timestamps are append-ordered so Server-Sent Events (SSE) can be added later without changing database tables or client models.
