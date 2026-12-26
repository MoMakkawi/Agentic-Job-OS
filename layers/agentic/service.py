"""Agentic layer service — orchestrates agents, providers, grounding context, and persistence."""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Optional

from layers.agentic.agents.motivation_letter import MotivationLetterAgent
from layers.agentic.config import AgenticConfig, load_agentic_config
from layers.agentic.grounding import extract_candidate_contact
from layers.agentic.models import (
    AgentArtifactResult,
    AgentContext,
    AgenticRunReport,
    AgentTaskType,
)
from layers.agentic.providers import (
    BaseLLMProvider,
    FailoverProvider,
    create_provider,
    create_provider_with_fallback,
    list_providers,
)
from layers.scoring.profile import CandidateProfile, load_profile, profile_evidence_text
from shared.control import (
    RunCancelledError,
    get_active_controller,
    get_stop_event,
    is_force_stop_requested,
    is_stop_requested,
)
from shared.db import JobStorage
from shared.logging import get_logger, log_event
from shared.models import JobOffer, JobStatus, SearchConfig

logger = get_logger("agentic")


def _resolve_target_language(job: JobOffer, lang_override: Optional[str]) -> str:
    if lang_override and lang_override.strip().lower() in ("en", "fr"):
        return lang_override.strip().lower()
    job_lang = (job.language or "").strip().lower()
    if job_lang.startswith("fr"):
        return "fr"
    return "en"


class AgenticService:
    """Reusable facade called by both the CLI (`python main.py agent ...`) and a future Dashboard."""

    def __init__(
        self,
        config: SearchConfig,
        storage: JobStorage,
        *,
        agentic_config: Optional[AgenticConfig] = None,
        provider: Optional[BaseLLMProvider] = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.agentic_config = agentic_config or load_agentic_config(
            config.agentic_path,
            app_config=config,
        )
        self._provider = provider

    def _get_provider(
        self,
        *,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
        fallback_mode_override: Optional[str] = None,
    ) -> BaseLLMProvider:
        if self._provider is not None and not provider_override and not model_override:
            return self._provider
        return create_provider_with_fallback(
            self.agentic_config.llm,
            provider_override=provider_override,
            model_override=model_override,
            fallback_mode_override=fallback_mode_override,
        )

    def _load_profile_and_paths(self) -> tuple[CandidateProfile, list[str]]:
        profile = load_profile(
            self.config.profile_path,
            cv_path=self.config.cv_path,
            cv_paths=self.config.cv_paths or None,
        )
        raw_paths: list[str] = []
        if self.config.cv_paths:
            raw_paths.extend(str(p) for p in self.config.cv_paths.values() if p)
        if self.config.cv_path and str(self.config.cv_path) not in raw_paths:
            raw_paths.append(str(self.config.cv_path))
        return profile, raw_paths

    def select_target_jobs(
        self,
        *,
        job_identifier: Optional[str] = None,
        status: Optional[str] = None,
        tier: Optional[str] = None,
        min_score: Optional[int] = None,
        limit: Optional[int] = None,
        force: bool = False,
    ) -> list[JobOffer]:
        """Select job offer(s) to process, sorted by match_score DESC."""
        with self.storage.session():
            if job_identifier:
                ident = job_identifier.strip()
                num_candidate = ident.lstrip("#").strip()
                if num_candidate.isdigit():
                    job = self.storage.find_job(db_id=int(num_candidate)) or self.storage.find_job(
                        job_id=ident
                    )
                    return [job] if job is not None else []
                job = self.storage.find_job(url=ident) or self.storage.find_job(job_id=ident)
                if job is None:
                    low = ident.lower()
                    for cand in self.storage.get_all_jobs():
                        if (
                            low in (cand.job_id or "").lower()
                            or low in (cand.url or "").lower()
                            or low in (cand.title or "").lower()
                            or low in (cand.company or "").lower()
                        ):
                            job = cand
                            break
                return [job] if job is not None else []

            target_status = (status or JobStatus.SHORTLISTED.value).strip().upper()
            if target_status == "ALL":
                pool = self.storage.get_all_jobs()
            else:
                pool = self.storage.get_jobs_by_status(target_status)

            evals = self.storage.get_all_evaluations()
            existing_artifacts = {
                a["job_url"]
                for a in self.storage.get_agent_artifacts(
                    artifact_type=AgentTaskType.MOTIVATION_LETTER.value,
                    limit=10000,
                )
            }

            allowed_tiers: set[str] = set()
            if tier:
                allowed_tiers = {t.strip().upper() for t in tier.split(",") if t.strip()}

            selected: list[JobOffer] = []
            for job in pool:
                if not force and job.url in existing_artifacts:
                    continue
                ev = evals.get(job.url) or {}
                if allowed_tiers and str(ev.get("tier") or "").upper() not in allowed_tiers:
                    continue
                if min_score is not None and int(job.match_score or 0) < int(min_score):
                    continue
                selected.append(job)

            selected.sort(key=lambda j: int(j.match_score or 0), reverse=True)
            if limit is not None and limit > 0:
                selected = selected[:limit]
            return selected

    def generate_motivation_letters(
        self,
        *,
        job_identifier: Optional[str] = None,
        status: Optional[str] = None,
        tier: Optional[str] = None,
        min_score: Optional[int] = None,
        limit: Optional[int] = None,
        force: bool = False,
        provider_override: Optional[str] = None,
        model_override: Optional[str] = None,
        fallback_mode_override: Optional[str] = None,
        workers: Optional[int] = None,
        lang_override: Optional[str] = None,
        output_dir: Optional[str | Path] = None,
        critic_enabled: Optional[bool] = None,
        update_status: bool = True,
        dry_run: bool = False,
        stop_event: Optional[threading.Event] = None,
    ) -> AgenticRunReport:
        t0 = time.perf_counter()
        eff_stop = stop_event if stop_event is not None else get_stop_event()
        report = AgenticRunReport(task_type=AgentTaskType.MOTIVATION_LETTER)
        jobs = self.select_target_jobs(
            job_identifier=job_identifier,
            status=status,
            tier=tier,
            min_score=min_score,
            limit=limit,
            force=force,
        )
        report.selected = len(jobs)
        if not jobs:
            logger.info("No matching job offers selected for motivation letter generation.")
            return report

        profile, raw_paths = self._load_profile_and_paths()
        contact = extract_candidate_contact(
            profile,
            raw_paths,
            overrides=self.agentic_config.motivation_letter.contact,
        )
        evidence_text = profile_evidence_text(profile)

        ml_cfg = self.agentic_config.motivation_letter
        if critic_enabled is not None:
            ml_cfg = type(ml_cfg)(
                **{
                    **ml_cfg.__dict__,
                    "critic_enabled": bool(critic_enabled),
                }
            )
        target_dir = Path(output_dir or ml_cfg.output_dir)

        active_provider_name = (provider_override or self.agentic_config.llm.provider or "ollama").strip().lower()
        active_model_name = (
            model_override
            or self.agentic_config.llm.endpoint_for(active_provider_name).model
            or ""
        )
        fb_name = (self.agentic_config.llm.fallback_provider or "").strip().lower()
        fb_mode = (fallback_mode_override or self.agentic_config.llm.fallback_mode or "auto").strip().lower()
        requested_workers = 1 if active_provider_name == "ollama" else max(1, workers if workers is not None else ml_cfg.max_workers)
        planned_workers = min(requested_workers, len(jobs))

        if dry_run:
            log_event(
                logger,
                logging.INFO,
                f"[DRY-RUN] Would generate {len(jobs)} Word motivation letter(s) using "
                f"{active_provider_name}/{active_model_name} across {planned_workers} worker(s)",
                selected=len(jobs),
                provider=active_provider_name,
                model=active_model_name,
                workers=planned_workers,
                output_dir=str(target_dir),
            )
            print(f"\n=== AGENT DRY-RUN: MOTIVATION LETTERS ({len(jobs)}) ===")
            print(f"Provider:   {active_provider_name} | Model: {active_model_name} | Workers: {planned_workers}")
            if fb_name and fb_name != active_provider_name and fb_mode != "none":
                print(f"Fallback:   {fb_name} (mode={fb_mode})")
            print(f"Output dir: {target_dir}")
            print(f"Candidate:  {contact.full_name or '(unnamed)'} | {contact.email or '(no email)'}")
            print("-" * 92)
            for idx, job in enumerate(jobs, start=1):
                lang = _resolve_target_language(job, lang_override)
                cv_key = lang if lang in profile.cv_texts else "default"
                print(
                    f"  {idx:>2}. [{job.match_score or '-':>3}/100] lang={lang} (cv={cv_key}) | "
                    f"{(job.company or '')[:22]:<22} — {(job.title or '')[:42]}"
                )
            print("=" * 92 + "\n")
            report.elapsed_sec = round(time.perf_counter() - t0, 2)
            return report

        provider = self._get_provider(
            provider_override=provider_override,
            model_override=model_override,
            fallback_mode_override=fallback_mode_override,
        )
        agent = MotivationLetterAgent(provider, cfg=ml_cfg)

        with self.storage.session():
            evals = self.storage.get_all_evaluations()
            cleanings = self.storage.get_all_cleaning_records()

        contexts: list[AgentContext] = []
        for job in jobs:
            lang = _resolve_target_language(job, lang_override)
            cv_text = profile.cv_for_language(lang)
            if not cv_text:
                logger.warning("No CV text loaded for '%s'; using compact profile summary.", lang)
                cv_text = profile.compact_text(max_items=80)
            contexts.append(
                AgentContext(
                    job=job,
                    profile=profile,
                    contact=contact,
                    target_language=lang,
                    cv_text=cv_text,
                    evidence_text=evidence_text,
                    evaluation=evals.get(job.url),
                    cleaning=cleanings.get(job.url),
                )
            )

        primary_name = provider.primary.name if isinstance(provider, FailoverProvider) else provider.name
        effective_workers = (
            1
            if primary_name == "ollama"
            else max(1, min(workers if workers is not None else ml_cfg.max_workers, len(contexts)))
        )

        log_event(
            logger,
            logging.INFO,
            f"Generating {len(contexts)} Word motivation letter(s) across {effective_workers} worker(s) "
            f"with {primary_name}/{provider.model}",
            selected=len(contexts),
            workers=effective_workers,
            provider=primary_name,
            model=provider.model,
            critic=ml_cfg.critic_enabled,
        )

        def _persist(result: AgentArtifactResult) -> None:
            with self.storage.session():
                self.storage.save_agent_artifact(
                    job_url=result.job_url,
                    artifact_type=result.task_type.value,
                    file_path=str(result.output_path or ""),
                    language=result.language,
                    provider=result.provider,
                    model=result.model,
                    word_count=result.word_count,
                    estimated_pages=result.estimated_pages,
                    revisions=result.revisions,
                    grounding_warnings=result.grounding_warnings,
                    metadata=result.metadata,
                )
                if update_status and result.output_path is not None:
                    self.storage.update_letter(
                        result.job_url,
                        str(result.output_path),
                        status=JobStatus.DRAFTED.value,
                    )

        def _record_success(result: AgentArtifactResult, idx: int) -> None:
            _persist(result)
            report.generated += 1
            report.artifacts.append(result)
            warn_note = f" | warnings={len(result.grounding_warnings)}" if result.grounding_warnings else ""
            log_event(
                logger,
                logging.INFO,
                f"[{idx}/{len(contexts)}] Saved {result.output_path} ({result.language}, "
                f"{result.word_count}w, p={result.estimated_pages}, tier={result.typography_tier}, "
                f"rev={result.revisions}{warn_note}) in {result.elapsed_sec:.1f}s",
                company=result.company,
                title=result.title,
                language=result.language,
                words=result.word_count,
                pages=result.estimated_pages,
                revisions=result.revisions,
                path=str(result.output_path or ""),
            )

        def _stop_reason() -> str:
            ctrl = get_active_controller()
            return ctrl.stop_reason if (ctrl is not None and ctrl.stop_reason) else "Stopped by user"

        if effective_workers <= 1:
            for idx, ctx in enumerate(contexts, start=1):
                if is_stop_requested(eff_stop):
                    report.stopped = True
                    report.stop_reason = _stop_reason()
                    logger.info("[stop] Stopped before job %d/%d — keeping %d generated letter(s).", idx, len(contexts), report.generated)
                    break
                try:
                    res = agent.run(ctx, output_dir=target_dir, render=True, stop_event=eff_stop)
                except RunCancelledError as exc:
                    report.stopped = True
                    report.stop_reason = _stop_reason() or str(exc)
                    logger.info("[stop] Cancelled during %s — %s — keeping %d generated letter(s).", ctx.job.company, ctx.job.title, report.generated)
                    break
                except Exception as exc:
                    if is_stop_requested(eff_stop):
                        report.stopped = True
                        report.stop_reason = _stop_reason()
                        break
                    report.failed += 1
                    report.errors.append((f"{ctx.job.company} — {ctx.job.title}", str(exc)))
                    logger.error("Failed for %s — %s: %s", ctx.job.company, ctx.job.title, exc)
                    continue
                _record_success(res, idx)
        else:
            ex = ThreadPoolExecutor(max_workers=effective_workers)
            fut_to_ctx = {
                ex.submit(agent.run, ctx, output_dir=target_dir, render=True, stop_event=eff_stop): ctx
                for ctx in contexts
            }
            pending = set(fut_to_ctx.keys())
            done_count = 0
            stop_deadline: Optional[float] = None
            aborted_early = False
            try:
                while pending:
                    finished, pending = wait(pending, timeout=0.2)
                    for fut in finished:
                        ctx = fut_to_ctx[fut]
                        try:
                            res = fut.result()
                        except (RunCancelledError, CancelledError):
                            report.stopped = True
                            report.stop_reason = report.stop_reason or _stop_reason()
                            continue
                        except Exception as exc:
                            if is_stop_requested(eff_stop):
                                report.stopped = True
                                report.stop_reason = report.stop_reason or _stop_reason()
                                continue
                            done_count += 1
                            report.failed += 1
                            report.errors.append((f"{ctx.job.company} — {ctx.job.title}", str(exc)))
                            logger.error("Failed for %s — %s: %s", ctx.job.company, ctx.job.title, exc)
                            continue
                        done_count += 1
                        _record_success(res, done_count)

                    if pending and is_stop_requested(eff_stop):
                        report.stopped = True
                        report.stop_reason = report.stop_reason or _stop_reason()
                        for fut in list(pending):
                            fut.cancel()
                        if is_force_stop_requested():
                            aborted_early = True
                            break
                        if stop_deadline is None:
                            stop_deadline = time.monotonic() + 3.0
                        elif time.monotonic() >= stop_deadline:
                            aborted_early = True
                            break
            except KeyboardInterrupt:
                report.stopped = True
                report.stop_reason = "Interrupted by user (force)"
                aborted_early = True
                for fut in fut_to_ctx:
                    fut.cancel()
                raise
            finally:
                ex.shutdown(wait=not aborted_early and not report.stopped, cancel_futures=True)

        report.elapsed_sec = round(time.perf_counter() - t0, 2)
        print("\n=== AGENTIC SUMMARY: MOTIVATION LETTERS ===")
        print(f"Selected:   {report.selected}")
        print(f"Generated:  {report.generated}")
        print(f"Failed:     {report.failed}")
        print(f"Workers:    {effective_workers}")
        if report.stopped:
            print(f"Stopped:    YES ({report.stop_reason or 'Stopped by user'})")
        if isinstance(provider, FailoverProvider) and provider.switched:
            print(
                f"FAILOVER ALERT: Switched from {provider.primary.name} -> {provider.fallback.name} "
                f"({provider.switch_reason})"
            )
        print(f"Provider:   {provider.name} ({provider.model})")
        print(f"Elapsed:    {report.elapsed_sec:.1f}s")
        if report.artifacts:
            for art in report.artifacts:
                flag = "OK" if art.estimated_pages == 1 else f"WARN:{art.estimated_pages}p"
                fb_tag = f" [fallback from {art.metadata['fallback_from']}]" if art.metadata.get("fallback_from") else ""
                print(
                    f"  - [{flag}] {art.language} | {art.word_count:>3}w | rev={art.revisions} | "
                    f"{art.provider}/{art.model}{fb_tag} | {art.output_path}"
                )
        print("===========================================\n")
        return report

    def print_models(self, *, provider_override: Optional[str] = None) -> list[str]:
        prov = create_provider(self.agentic_config.llm, provider_override=provider_override)
        print(f"\n=== LIVE MODELS: {prov.name} ===")
        try:
            models = prov.list_models()
        except Exception as exc:
            print(f"Error: {exc}")
            print("============================\n")
            return []
        if not models:
            print("(no live chat models found)")
        else:
            for idx, mid in enumerate(models, start=1):
                print(f"  {idx:>2}. {mid}")
        print("============================\n")
        return models

    def status_summary(self, *, check_health: bool = False) -> dict:
        cfg = self.agentic_config
        active = cfg.llm.provider
        ep = cfg.llm.endpoint_for(active)
        health: Optional[tuple[bool, str]] = None
        if check_health:
            try:
                prov = self._get_provider()
                health = prov.health_check()
            except Exception as exc:
                health = (False, str(exc))
        with self.storage.session():
            counts = self.storage.get_agent_artifact_counts()
            recent = self.storage.get_agent_artifacts(limit=5)
        return {
            "active_provider": active,
            "active_model": ep.model,
            "fallback_provider": cfg.llm.fallback_provider,
            "fallback_mode": cfg.llm.fallback_mode,
            "max_workers": 1 if active == "ollama" else cfg.motivation_letter.max_workers,
            "registered_providers": list_providers(),
            "output_dir": cfg.motivation_letter.output_dir,
            "cv_tailoring_enabled": cfg.cv_tailoring.enabled,
            "artifact_counts": counts,
            "recent_artifacts": recent,
            "health": health,
        }

    def print_status(self, *, check_health: bool = False) -> dict:
        info = self.status_summary(check_health=check_health)
        print("\n=== AGENTIC LAYER STATUS ===")
        print(f"Config:        {self.agentic_config.source_path}")
        print(f"LLM Provider:  {info['active_provider']} (model: {info['active_model']})")
        fb = info["fallback_provider"]
        if fb and fb != info["active_provider"] and info["fallback_mode"] != "none":
            print(f"Fallback:      {fb} (mode: {info['fallback_mode']})")
        print(f"Max workers:   {info['max_workers']}")
        print(f"Registered:    {', '.join(info['registered_providers'])}")
        print(f"Letters dir:   {info['output_dir']}")
        print(f"CV tailoring:  {'enabled' if info['cv_tailoring_enabled'] else 'postponed (stub ready)'}")
        if info["health"] is not None:
            ok, msg = info["health"]
            print(f"Health check:  {'OK' if ok else 'FAIL'} — {msg}")
        counts = info["artifact_counts"]
        if counts:
            parts = [f"{k}={v}" for k, v in sorted(counts.items())]
            print(f"Artifacts:     {' | '.join(parts)}")
        else:
            print("Artifacts:     (none generated yet)")
        if info["recent_artifacts"]:
            print("Recent:")
            for item in info["recent_artifacts"]:
                print(
                    f"  - [{item['language']}] {item['word_count']}w p={item['estimated_pages']} "
                    f"({item['provider']}/{item['model']}) {item['file_path']}"
                )
        print("============================\n")
        return info
