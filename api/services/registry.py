"""Registry of real Agentic Job OS agents and workflows with validated parameter models."""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Type

from pydantic import BaseModel, ValidationError

from api.exceptions.errors import BadRequestError, NotFoundError, NotImplementedAPIError
from api.worker.progress import get_active_tracker, report_stage_complete, report_stage_start
from api.schemas.workflows import (
    CleanParams,
    CleanRestoreParams,
    EmptyParams,
    MotivationLetterParams,
    ProfileInitParams,
    RefreshPipelineParams,
    ScoreParams,
    ScrapeParams,
    SwarmOutreachParams,
    TrackExportParams,
)
from shared.control import RunCancelledError, check_stop
from shared.db import JobStorage
from shared.models import SearchConfig

ExecutorFn = Callable[[SearchConfig, JobStorage, dict[str, Any], threading.Event], dict[str, Any]]
PolicyFn = Callable[[dict[str, Any]], bool]
NoteFn = Callable[[dict[str, Any]], Optional[str]]


def validate_safe_subpath(base_dir: Path, raw_path: str, *, field_name: str = "path") -> Path:
    """Resolve `raw_path` relative to `base_dir` and reject traversal outside `base_dir`."""
    cleaned = (raw_path or "").strip()
    if not cleaned:
        raise BadRequestError("INVALID_PATH", f"'{field_name}' must not be empty.")
    root = base_dir.resolve()
    candidate = Path(cleaned)
    resolved = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise BadRequestError(
            "PATH_TRAVERSAL_REJECTED",
            f"'{field_name}' must resolve inside '{root.name}'.",
            details={"field": field_name},
        ) from exc
    return resolved


@dataclass
class AgentSpec:
    agent_id: str
    name: str
    description: str
    layer: str
    params_model: Type[BaseModel]
    executor: ExecutorFn
    available: bool = True
    supports_dry_run: bool = False
    requires_approval_when: Optional[PolicyFn] = None
    has_side_effects_when: Optional[PolicyFn] = None
    approval_note: Optional[str] = None
    unavailable_reason: Optional[str] = None
    config_summary: Callable[[SearchConfig], dict[str, Any]] = field(
        default=lambda _cfg: {}
    )


@dataclass
class WorkflowSpec:
    workflow_id: str
    name: str
    description: str
    layer: str
    params_model: Type[BaseModel]
    executor: ExecutorFn
    steps: list[str] = field(default_factory=list)
    available: bool = True
    supports_scheduling: bool = True
    supports_dry_run: bool = False
    requires_approval_when: Optional[PolicyFn] = None
    has_side_effects_when: Optional[PolicyFn] = None
    approval_note: Optional[str] = None
    allow_overlap_default: bool = False
    force_no_overlap: bool = False


def _workspace_root(config: SearchConfig) -> Path:
    return Path.cwd().resolve()


def _clone_config(config: SearchConfig) -> SearchConfig:
    """Create a per-execution shallow/deep clone so concurrent reads never mutate shared config."""
    return copy.deepcopy(config)


# --------------------------------------------------------------------------- Real executors


def _exec_motivation_letters(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.agentic.service import AgenticService

    report_stage_start("letter", "Planning & drafting motivation letter...")
    svc = AgenticService(_clone_config(config), storage)
    report = svc.generate_motivation_letters(
        job_identifier=params.get("job_identifier"),
        status=params.get("status", "SHORTLISTED"),
        tier=params.get("tier"),
        min_score=params.get("min_score"),
        limit=params.get("limit"),
        force=bool(params.get("force", False)),
        provider_override=params.get("provider"),
        model_override=params.get("model"),
        fallback_mode_override=params.get("fallback_mode"),
        workers=params.get("workers"),
        lang_override=params.get("lang"),
        critic_enabled=params.get("critic_enabled"),
        update_status=bool(params.get("update_status", True)),
        dry_run=bool(params.get("dry_run", False)),
        stop_event=stop_event,
    )
    report_stage_complete("letter", f"{report.generated} generated · {report.failed} failed")
    return {
        "selected": report.selected,
        "generated": report.generated,
        "failed": report.failed,
        "stopped": report.stopped,
        "stop_reason": report.stop_reason or None,
        "elapsed_sec": report.elapsed_sec,
        "artifacts": [
            {
                "company": a.company,
                "title": a.title,
                "language": a.language,
                "word_count": a.word_count,
                "estimated_pages": a.estimated_pages,
                "revisions": a.revisions,
                "provider": a.provider,
                "model": a.model,
                "output_path": str(a.output_path) if a.output_path else None,
            }
            for a in report.artifacts
        ],
        "errors": [f"{k}: {v}" for k, v in report.errors[:10]],
    }


def _exec_outreach_swarm(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.agentic.config import load_agentic_config
    from layers.application.outreach import OutreachService

    check_stop("swarm_outreach", stop_event=stop_event)
    cfg = _clone_config(config)
    agentic_cfg = load_agentic_config(cfg.agentic_path, app_config=cfg)
    from_json_override: Optional[Path] = None
    if params.get("from_json"):
        from_json_override = validate_safe_subpath(
            _workspace_root(cfg), str(params["from_json"]), field_name="from_json"
        )
    report_stage_start("outreach", "Running proactive outreach swarm...")
    svc = OutreachService(cfg, agentic_cfg)
    report = svc.run(
        scheduled=True,
        dry_run=bool(params.get("dry_run", True)),
        limit=params.get("limit"),
        provider_override=params.get("provider"),
        account_override=params.get("account"),
        lookback_days_override=params.get("lookback_days"),
        from_json=from_json_override,
        attach_cv=params.get("attach_cv"),
        attach_motivation_letter=params.get("attach_motivation_letter"),
    )
    report_stage_complete("outreach", f"{report.saved} drafted · {report.failed} failed")
    return {
        "raw_count": report.raw_count,
        "valid_count": report.valid_count,
        "dropped_count": report.dropped_count,
        "skipped_cooldown": report.skipped_cooldown,
        "saved": report.saved,
        "failed": report.failed,
        "dry_run": report.dry_run,
        "provider": report.provider,
        "account": report.account,
        "draft_refs": report.draft_refs,
        "stopped": report.stopped,
        "elapsed_sec": round(report.elapsed_sec, 2),
        "errors": report.errors[:10],
    }


def _exec_legacy_draft(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.application.service import ApplicationService

    svc = ApplicationService(_clone_config(config), storage)
    stats = svc.draft_letters(stop_event=stop_event)
    return {
        "drafted": stats.drafted,
        "stopped": stop_event.is_set(),
    }


def _exec_cv_tailor_unavailable(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    raise NotImplementedAPIError(
        "AGENT_NOT_IMPLEMENTED",
        "CVTailorAgent is a postponed stub in the repository and is not implemented yet.",
    )


def _exec_scrape(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.scraping.service import run_scrape_pipeline

    src_label = params.get("source", "all")
    report_stage_start("scrape", f"Discovering offers ({src_label})...")
    cfg = _clone_config(config)
    # Never trigger unexpected Excel/CSV exports via API scrape
    cfg.storage.export_tracker = False
    if params.get("reset_db"):
        backup_path = JobStorage.reset_database(
            cfg.storage.db_path,
            backup_dir="data/output/backups",
        )
        _ = backup_path
        storage = JobStorage(cfg.storage.db_path)

    existing_jobs = storage.get_all_jobs()
    workers_val = str(params["workers"]) if params.get("workers") is not None else None
    rc = run_scrape_pipeline(
        cfg,
        storage=None if params.get("dry_run") else storage,
        existing_jobs=existing_jobs,
        source=src_label,
        company_filter=params.get("companies") or [],
        dry_run=bool(params.get("dry_run", False)),
        skip_score=bool(params.get("skip_score", True)),
        resume=bool(params.get("resume", False)),
        fresh=bool(params.get("fresh", False)),
        ignore_cache=bool(params.get("ignore_cache", False)),
        offline_wait=params.get("offline_wait_sec"),
        max_pages=params.get("max_pages"),
        max_jobs=params.get("max_jobs"),
        keyword_override=params.get("keyword"),
        sequential=bool(params.get("sequential", False)),
        workers=workers_val,
        export_tracker=False,
        no_export=True,
    )
    tracker = get_active_tracker()
    scrape_detail = ""
    if tracker is not None:
        c = tracker.counters_copy()
        if c.get("new", 0) or c.get("duplicates", 0):
            scrape_detail = f"+{c.get('new', 0)} new · {c.get('duplicates', 0)} dup"
    report_stage_complete("scrape", scrape_detail or "Scrape finished")
    return {
        "exit_code": int(rc),
        "source": params.get("source", "all"),
        "dry_run": bool(params.get("dry_run", False)),
        "stopped": stop_event.is_set(),
    }


def _exec_clean(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.cleaning.service import CleaningService

    report_stage_start("clean", "Running Layer 2a cleaning gate...")
    report = CleaningService(_clone_config(config), storage).run(
        dry_run=bool(params.get("dry_run", False)),
        force=bool(params.get("force", False)),
        stop_event=stop_event,
    )
    report_stage_complete(
        "clean",
        f"{report.kept} cleaned · {report.filtered_out} filtered",
        counters={"cleaned": report.kept, "filtered_out": report.filtered_out},
    )
    return {
        "evaluated": report.evaluated,
        "skipped_cached": report.skipped_cached,
        "kept": report.kept,
        "filtered_out": report.filtered_out,
        "by_category": report.by_category,
        "gate_version": report.gate_version,
        "stopped": report.stopped,
    }


def _exec_clean_restore(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.cleaning.service import CleaningService

    check_stop("clean_restore", stop_event=stop_event)
    category = params.get("category")
    restored = CleaningService(_clone_config(config), storage).restore(category)
    return {
        "restored": int(restored),
        "category": category,
    }


def _exec_profile_init(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.scoring.service import ScoringService

    check_stop("profile_init", stop_event=stop_event)
    cfg = _clone_config(config)
    cv_path_str: Optional[str] = None
    if params.get("cv_path"):
        safe_cv = validate_safe_subpath(
            _workspace_root(cfg), str(params["cv_path"]), field_name="cv_path"
        )
        cv_path_str = str(safe_cv)
    out = ScoringService(cfg, storage).init_profile(
        cv_path=cv_path_str,
        use_llm=bool(params.get("use_llm", False)),
        llm_model=params.get("llm_model"),
    )
    return {"profile_path": str(out)}


def _exec_score(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.scoring.service import ScoringService

    report_stage_start("score", "Scoring offers against your CV...")
    report = ScoringService(_clone_config(config), storage).run(
        rescore=bool(params.get("force", False)),
        verbose=bool(params.get("verbose", False)),
        stop_event=stop_event,
    )
    report_stage_complete(
        "score",
        f"{report.scored} scored · {report.shortlisted} shortlisted",
        counters={"scored": report.scored, "shortlisted": report.shortlisted},
    )
    return {
        "scored": report.scored,
        "shortlisted": report.shortlisted,
        "skipped_cached": report.skipped_cached,
        "errors": report.errors,
        "tiers": report.tiers,
        "stopped": report.stopped,
    }


def _exec_track_export(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    from layers.tracking.service import TrackingService

    check_stop("track_export", stop_event=stop_event)
    cfg = _clone_config(config)
    target: Optional[Path] = None
    if params.get("filename"):
        exports_dir = Path(cfg.storage.excel_path).parent
        target = validate_safe_subpath(exports_dir, str(params["filename"]), field_name="filename")
        if target.suffix.lower() != ".xlsx":
            raise BadRequestError("INVALID_FILENAME", "Export filename must end with '.xlsx'.")
    saved = TrackingService(cfg, storage).export_excel(target)
    return {"excel_path": str(saved)}


def _exec_refresh_pipeline(
    config: SearchConfig,
    storage: JobStorage,
    params: dict[str, Any],
    stop_event: threading.Event,
) -> dict[str, Any]:
    report_stage_start("scrape", "Discovering offers across configured sources...")
    scrape_res = _exec_scrape(
        config,
        storage,
        {
            "source": params.get("source", "all"),
            "companies": params.get("companies") or [],
            "max_pages": params.get("max_pages"),
            "max_jobs": params.get("max_jobs"),
            "skip_score": True,
            "dry_run": False,
        },
        stop_event,
    )
    tracker = get_active_tracker()
    scrape_detail = ""
    if tracker is not None:
        c = tracker.counters_copy()
        if c.get("new", 0) or c.get("duplicates", 0):
            scrape_detail = f"+{c.get('new', 0)} new · {c.get('duplicates', 0)} dup"
    report_stage_complete("scrape", scrape_detail or "Scrape finished")
    if stop_event.is_set():
        raise RunCancelledError("Cancelled after scrape stage.")

    report_stage_start("clean", "Running Layer 2a cleaning gate...")
    clean_res = _exec_clean(
        config,
        storage,
        {"dry_run": False, "force": bool(params.get("force_clean", False))},
        stop_event,
    )
    report_stage_complete(
        "clean",
        f"{clean_res['kept']} cleaned · {clean_res['filtered_out']} filtered",
        counters={"cleaned": clean_res["kept"], "filtered_out": clean_res["filtered_out"]},
    )
    if stop_event.is_set() or clean_res.get("stopped"):
        raise RunCancelledError("Cancelled after clean stage.")

    report_stage_start("score", "Scoring offers against your CV...")
    score_res = _exec_score(
        config,
        storage,
        {"force": bool(params.get("force_score", False)), "verbose": False},
        stop_event,
    )
    report_stage_complete(
        "score",
        f"{score_res['scored']} scored · {score_res['shortlisted']} shortlisted",
        counters={"scored": score_res["scored"], "shortlisted": score_res["shortlisted"]},
    )
    return {
        "scrape": scrape_res,
        "clean": clean_res,
        "score": score_res,
        "stopped": bool(score_res.get("stopped")),
    }


def _agentic_summary(config: SearchConfig) -> dict[str, Any]:
    from layers.agentic.config import load_agentic_config

    try:
        acfg = load_agentic_config(config.agentic_path, app_config=config)
        return {
            "provider": acfg.llm.provider,
            "fallback_provider": acfg.llm.fallback_provider,
            "fallback_mode": acfg.llm.fallback_mode,
            "max_workers": acfg.motivation_letter.max_workers,
            "critic_enabled": acfg.motivation_letter.critic_enabled,
        }
    except Exception:
        return {}


def _outreach_summary(config: SearchConfig) -> dict[str, Any]:
    from layers.agentic.config import load_agentic_config

    try:
        acfg = load_agentic_config(config.agentic_path, app_config=config)
        return {
            "enabled": acfg.outreach.enabled,
            "default_provider": acfg.outreach.default_provider,
            "default_account": acfg.outreach.default_account,
            "weekly_limit": acfg.outreach.weekly_limit,
            "limit_window_days": acfg.outreach.limit_window_days,
            "daily_limit": acfg.outreach.weekly_limit,
            "lookback_days": acfg.outreach.lookback_days,
            "drafts_only": True,
        }
    except Exception:
        return {}


class ServiceRegistry:
    """Central registry exposing verified agents and workflows (supports test overrides)."""

    def __init__(
        self,
        *,
        agent_overrides: Optional[dict[str, ExecutorFn]] = None,
        workflow_overrides: Optional[dict[str, ExecutorFn]] = None,
    ) -> None:
        self.agents: dict[str, AgentSpec] = self._build_agents()
        self.workflows: dict[str, WorkflowSpec] = self._build_workflows()

        for agent_id, fn in (agent_overrides or {}).items():
            if agent_id in self.agents:
                self.agents[agent_id].executor = fn
        for wf_id, fn in (workflow_overrides or {}).items():
            if wf_id in self.workflows:
                self.workflows[wf_id].executor = fn

    @staticmethod
    def _build_agents() -> dict[str, AgentSpec]:
        specs = [
            AgentSpec(
                agent_id="motivation_letter",
                name="Motivation Letter Agent",
                description=(
                    "Plan -> Draft -> Verify/Critic/Revise -> Render workflow producing grounded "
                    "one-page A4 Word (.docx) motivation letters."
                ),
                layer="agentic",
                params_model=MotivationLetterParams,
                executor=_exec_motivation_letters,
                available=True,
                supports_dry_run=True,
                config_summary=_agentic_summary,
            ),
            AgentSpec(
                agent_id="outreach_swarm",
                name="Proactive Outreach Swarm Agent",
                description=(
                    "Live-web French-market company discovery via Antigravity CLI (`/swarm`). "
                    "Saves email Drafts only — never sends emails."
                ),
                layer="application",
                params_model=SwarmOutreachParams,
                executor=_exec_outreach_swarm,
                available=True,
                supports_dry_run=True,
                requires_approval_when=lambda p: not bool(p.get("dry_run", True)),
                has_side_effects_when=lambda p: not bool(p.get("dry_run", True)),
                approval_note="Requires admin approval when dry_run=false (creates email drafts and writes outreach_ledger).",
                config_summary=_outreach_summary,
            ),
            AgentSpec(
                agent_id="legacy_letter_drafter",
                name="Legacy Markdown Letter Drafter",
                description="Generates grounded Markdown motivation letters for SHORTLISTED offers.",
                layer="application",
                params_model=EmptyParams,
                executor=_exec_legacy_draft,
                available=True,
                supports_dry_run=False,
            ),
            AgentSpec(
                agent_id="cv_tailor",
                name="LaTeX CV Tailor Agent",
                description="Postponed stub for per-job LaTeX CV tailoring (not implemented yet).",
                layer="agentic",
                params_model=EmptyParams,
                executor=_exec_cv_tailor_unavailable,
                available=False,
                supports_dry_run=False,
                unavailable_reason="CVTailorAgent is currently a NotImplementedError stub in layers/agentic/agents/cv_tailor.py.",
            ),
        ]
        return {s.agent_id: s for s in specs}

    @staticmethod
    def _build_workflows() -> dict[str, WorkflowSpec]:
        specs = [
            WorkflowSpec(
                workflow_id="scrape",
                name="Job Discovery & Scraping",
                description="Runs Layer 1 scrapers (boards, ATS boards, 37 direct company sites) with 3-layer deduplication.",
                layer="scraping",
                params_model=ScrapeParams,
                executor=_exec_scrape,
                steps=["discover_sources", "fetch_details", "deduplicate", "persist_sqlite"],
                supports_scheduling=True,
                supports_dry_run=True,
                requires_approval_when=lambda p: bool(p.get("reset_db", False)),
                has_side_effects_when=lambda p: bool(p.get("reset_db", False)),
                approval_note="Requires admin approval when reset_db=true.",
                allow_overlap_default=False,
                force_no_overlap=True,
            ),
            WorkflowSpec(
                workflow_id="clean",
                name="Cleaning Gate",
                description="Re-applies filters, France geo checks, experience policy, language checks, and work-mode gate (non-destructive).",
                layer="cleaning",
                params_model=CleanParams,
                executor=_exec_clean,
                steps=["load_rules", "evaluate_gate", "persist_decisions"],
                supports_scheduling=True,
                supports_dry_run=True,
            ),
            WorkflowSpec(
                workflow_id="clean_restore",
                name="Restore Filtered Offers",
                description="Restores FILTERED_OUT offers back to NEW (all or filtered by category/reason).",
                layer="cleaning",
                params_model=CleanRestoreParams,
                executor=_exec_clean_restore,
                steps=["match_filtered_offers", "restore_to_new"],
                supports_scheduling=False,
                supports_dry_run=False,
                requires_approval_when=lambda _p: True,
                has_side_effects_when=lambda _p: True,
                approval_note="Requires admin approval (bulk DB status mutation).",
            ),
            WorkflowSpec(
                workflow_id="profile_init",
                name="Refresh Candidate Profile from CVs",
                description="Parses configured bilingual CV files into config/cv_profile.yaml preserving user preferences.",
                layer="scoring",
                params_model=ProfileInitParams,
                executor=_exec_profile_init,
                steps=["parse_cv", "extract_skills", "save_profile_yaml"],
                supports_scheduling=False,
                supports_dry_run=False,
            ),
            WorkflowSpec(
                workflow_id="score",
                name="Local CV Scoring",
                description="Fast offline multi-signal bilingual CV scoring (TF-IDF, skills, title, experience, language, logistics).",
                layer="scoring",
                params_model=ScoreParams,
                executor=_exec_score,
                steps=["load_profile", "compute_scores", "assign_tiers", "shortlist"],
                supports_scheduling=True,
                supports_dry_run=False,
            ),
            WorkflowSpec(
                workflow_id="motivation_letters",
                name="Generate Word Motivation Letters",
                description="Runs MotivationLetterAgent to produce grounded one-page A4 Word (.docx) letters.",
                layer="agentic",
                params_model=MotivationLetterParams,
                executor=_exec_motivation_letters,
                steps=["select_jobs", "plan_draft_critic", "render_docx", "record_artifacts"],
                supports_scheduling=True,
                supports_dry_run=True,
            ),
            WorkflowSpec(
                workflow_id="legacy_draft",
                name="Generate Legacy Markdown Letters",
                description="Runs legacy ApplicationService to draft Markdown letters for SHORTLISTED offers.",
                layer="application",
                params_model=EmptyParams,
                executor=_exec_legacy_draft,
                steps=["select_shortlisted", "generate_markdown", "mark_drafted"],
                supports_scheduling=False,
                supports_dry_run=False,
            ),
            WorkflowSpec(
                workflow_id="swarm_outreach",
                name="Proactive Outreach Swarm",
                description="Runs Antigravity CLI `/swarm` live-web discovery and creates Drafts only (never sends).",
                layer="application",
                params_model=SwarmOutreachParams,
                executor=_exec_outreach_swarm,
                steps=["preflight", "swarm_discover", "validate", "cooldown_check", "save_drafts"],
                supports_scheduling=True,
                supports_dry_run=True,
                requires_approval_when=lambda p: not bool(p.get("dry_run", True)),
                has_side_effects_when=lambda p: not bool(p.get("dry_run", True)),
                approval_note="Requires admin approval when dry_run=false (creates email drafts and records cooldown ledger).",
                allow_overlap_default=False,
                force_no_overlap=True,
            ),
            WorkflowSpec(
                workflow_id="track_export",
                name="Export Excel Tracker",
                description="Exports data/jobs.db (with cleaning and scoring columns) to an Excel workbook inside data/exports/.",
                layer="tracking",
                params_model=TrackExportParams,
                executor=_exec_track_export,
                steps=["load_jobs", "merge_evaluations", "write_xlsx"],
                supports_scheduling=True,
                supports_dry_run=False,
            ),
            WorkflowSpec(
                workflow_id="refresh_pipeline",
                name="Full Refresh Pipeline (Scrape -> Clean -> Score)",
                description="Runs Layer 1 scraping (skip_score), Layer 2a cleaning, and Layer 2b local scoring sequentially.",
                layer="orchestration",
                params_model=RefreshPipelineParams,
                executor=_exec_refresh_pipeline,
                steps=["scrape", "clean", "score"],
                supports_scheduling=True,
                supports_dry_run=False,
                allow_overlap_default=False,
                force_no_overlap=True,
            ),
        ]
        return {s.workflow_id: s for s in specs}

    def get_agent(self, agent_id: str) -> AgentSpec:
        spec = self.agents.get(agent_id)
        if spec is None:
            raise NotFoundError("AGENT_NOT_FOUND", f"Agent '{agent_id}' is not registered.")
        return spec

    def get_workflow(self, workflow_id: str) -> WorkflowSpec:
        spec = self.workflows.get(workflow_id)
        if spec is None:
            raise NotFoundError("WORKFLOW_NOT_FOUND", f"The requested workflow '{workflow_id}' does not exist.")
        return spec

    def validate_params(self, model: Type[BaseModel], raw_params: dict[str, Any]) -> dict[str, Any]:
        try:
            validated = model.model_validate(raw_params or {})
        except ValidationError as exc:
            errors = [
                {
                    "field": ".".join(str(x) for x in err.get("loc", ())) or "params",
                    "message": str(err.get("msg", "Invalid parameter.")),
                    "type": str(err.get("type", "value_error")),
                }
                for err in exc.errors()
            ]
            raise BadRequestError(
                "INVALID_PARAMETERS",
                "Invalid execution parameters.",
                status_code=422,
                details={"errors": errors},
            ) from exc
        return validated.model_dump(mode="json")

    def validate_agent_params(self, spec: AgentSpec, raw_params: dict[str, Any], config: SearchConfig) -> dict[str, Any]:
        params = self.validate_params(spec.params_model, raw_params)
        if spec.agent_id == "outreach_swarm" and params.get("from_json"):
            validate_safe_subpath(_workspace_root(config), str(params["from_json"]), field_name="from_json")
        return params

    def validate_workflow_params(self, spec: WorkflowSpec, raw_params: dict[str, Any], config: SearchConfig) -> dict[str, Any]:
        params = self.validate_params(spec.params_model, raw_params)
        if spec.workflow_id == "profile_init" and params.get("cv_path"):
            validate_safe_subpath(_workspace_root(config), str(params["cv_path"]), field_name="cv_path")
        if spec.workflow_id == "swarm_outreach" and params.get("from_json"):
            validate_safe_subpath(_workspace_root(config), str(params["from_json"]), field_name="from_json")
        if spec.workflow_id == "track_export" and params.get("filename"):
            exports_dir = Path(config.storage.excel_path).parent
            target = validate_safe_subpath(exports_dir, str(params["filename"]), field_name="filename")
            if target.suffix.lower() != ".xlsx":
                raise BadRequestError("INVALID_FILENAME", "Export filename must end with '.xlsx'.")
        return params
