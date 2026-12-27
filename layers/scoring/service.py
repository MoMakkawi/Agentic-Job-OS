"""Layer 2b service — CV profile management, fast local multi-signal CV scoring, and ranking."""

from __future__ import annotations

import logging
import statistics
import threading
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from layers.scoring.config import ScoringConfig, load_scoring_config
from layers.scoring.heuristic import load_cv, score_job
from layers.scoring.prescore import score_batch
from layers.scoring.profile import CandidateProfile, load_cv_text, load_profile, save_profile
from layers.scoring.skills import extract_profile_from_cv_text
from layers.scraping.utils.concurrency import compute_concurrency_plan
from shared.control import (
    RunCancelledError,
    check_stop,
    is_force_stop_requested,
    is_stop_requested,
)
from shared.db import JobStorage
from shared.llm import resolve_llm_provider
from shared.logging import get_logger, log_event
from shared.models import JobOffer, JobStatus, RunStats, SearchConfig
from shared.text import sha1_of

logger = get_logger("scoring")


@dataclass
class ScoreReport:
    scored: int = 0
    shortlisted: int = 0
    skipped_cached: int = 0
    errors: int = 0
    tiers: dict[str, int] = field(default_factory=dict)
    stopped: bool = False

    @property
    def prescored(self) -> int:
        return self.scored


def run_init_profile(
    config: SearchConfig,
    profile_path: str | Path,
    cv_path: Optional[str | Path] = None,
    *,
    use_llm: bool = False,
    llm_model: Optional[str] = None,
) -> Path:
    """Parse CV(s) (.pdf, .tex, .md, .txt) into config/cv_profile.yaml, keeping user preferences."""
    check_stop("profile.init")
    ppath = Path(profile_path)
    existing = load_profile(ppath, cv_path=None) if ppath.exists() else CandidateProfile()
    sources: list[Path] = []
    if cv_path:
        sources.append(Path(cv_path))
    elif config.cv_paths:
        sources.extend(Path(p) for p in config.cv_paths.values() if p and Path(p).exists())
    else:
        sources.append(Path(config.cv_path))
    cv_text = "\n\n".join(load_cv_text(s) for s in sources)
    cpath = ", ".join(str(s) for s in sources)

    check_stop("profile.extract")
    model = llm_model if use_llm else None
    if use_llm and not model:
        model = config.llm.models.get("ollama", "qwen3.8:27b")
    updated = extract_profile_from_cv_text(cv_text, existing=existing, llm_model=model)

    check_stop("profile.save")

    header = (
        "# Candidate profile — generated/updated by `python main.py profile init`.\n"
        "# Review and edit freely; scoring reads this file as the ground truth."
    )
    out = save_profile(updated, ppath, header=header)
    log_event(
        logger,
        logging.INFO,
        f"Saved profile to {out} (skills={len(updated.skills)}, tools={len(updated.tools)}, domains={len(updated.domains)})",
        profile_path=str(out),
        source_cv=cpath,
        skills=len(updated.skills),
        tools=len(updated.tools),
    )
    if updated.skills:
        logger.info("Top skills: %s", ", ".join(updated.skills[:15]))
    logger.info("Review config/cv_profile.yaml to verify years, skills, and target roles before scoring.")
    return out


def run_score(
    config: SearchConfig,
    storage: JobStorage,
    scoring_cfg: ScoringConfig,
    profile: CandidateProfile,
    *,
    rescore: bool = False,
    verbose: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> ScoreReport:
    """Run fast local multi-signal CV scoring across all CLEANED offers (zero LLM calls)."""
    report = ScoreReport()
    t_start = time.time()
    scfg = scoring_cfg.scoring
    scoring_ver = scoring_cfg.scoring_hash or scoring_cfg.version
    kw_sig = ",".join(config.keywords or ())
    prof_ver = (
        sha1_of(profile.version or "empty", kw_sig)
        if kw_sig
        else (profile.version or "empty")
    )
    shortlist_min = int(scfg.shortlist_min_score)
    existing_evals = storage.get_all_evaluations()

    cv_keys = ", ".join(sorted(profile.cv_texts.keys())) if profile.cv_texts else "none"
    langs = ", ".join(f"{k.upper()}={v}" for k, v in profile.languages.items()) or "none"
    log_event(
        logger,
        logging.INFO,
        f"Config: {scoring_cfg.source_path or config.scoring_path} (v{scoring_cfg.version}) | profile: {profile.source_path or config.profile_path}",
        scoring_version=scoring_cfg.version,
        cv_keys=list(sorted(profile.cv_texts.keys())),
    )
    logger.info("Candidate CVs: [%s] | skills=%d | tools=%d | languages=[%s]", cv_keys, len(profile.skills), len(profile.tools), langs)
    logger.info(
        "Weights: sem=%.2f skills=%.2f title=%.2f exp=%.2f lang=%.2f log=%.2f | shortlist>=%d",
        scfg.weights.get("semantic", 0),
        scfg.weights.get("skills", 0),
        scfg.weights.get("title", 0),
        scfg.weights.get("experience", 0),
        scfg.weights.get("language", 0),
        scfg.weights.get("logistics", 0),
        shortlist_min,
    )

    if not profile.cv_text and not profile.cv_texts:
        logger.warning("No CV text loaded at '%s'. Scoring with cv_profile.yaml + filters keywords only.", config.cv_path)

    cleaned_jobs = storage.get_jobs_by_status(JobStatus.CLEANED.value)
    scored_jobs = storage.get_jobs_by_status(JobStatus.SCORED.value)
    pool: list[JobOffer] = []
    seen_urls: set[str] = set()
    for job in [*cleaned_jobs, *scored_jobs]:
        if job.url not in seen_urls:
            seen_urls.add(job.url)
            pool.append(job)
    if rescore:
        for st in (JobStatus.SHORTLISTED.value, JobStatus.REJECTED.value):
            for job in storage.get_jobs_by_status(st):
                if job.url not in seen_urls:
                    seen_urls.add(job.url)
                    pool.append(job)

    if not pool:
        logger.info("No CLEANED offers found. Run `python main.py clean` first.")
        return report

    job_by_url = {j.url: j for j in pool}
    to_score: list[JobOffer] = []
    for job in pool:
        ev = existing_evals.get(job.url)
        if (
            not rescore
            and ev is not None
            and ev.get("profile_version") == prof_ver
            and ev.get("scoring_version") == scoring_ver
            and ev.get("stage") == "scored"
            and ev.get("final_score") is not None
        ):
            report.skipped_cached += 1
            continue
        to_score.append(job)

    log_event(
        logger,
        logging.INFO,
        f"Pool: {len(pool)} eligible offer(s) (CLEANED={len(cleaned_jobs)}, SCORED={len(scored_jobs)}) | cached={report.skipped_cached} | to_score={len(to_score)}",
        pool=len(pool),
        cleaned=len(cleaned_jobs),
        scored=len(scored_jobs),
        cached=report.skipped_cached,
        to_score=len(to_score),
    )

    batch_tiers: dict[str, int] = {"A": 0, "B": 0, "C": 0, "D": 0}
    batch_scores: list[int] = []
    top_preview: list[tuple[int, str, JobOffer, list[str]]] = []

    if to_score:
        t0 = time.time()
        all_results = []
        try:
            all_results = score_batch(pool, profile, config, scoring_cfg, verbose=verbose, stop_event=stop_event)
        except RunCancelledError:
            report.stopped = True
            logger.info("[stop] Scoring cancelled before saving results.")
        score_urls = {j.url for j in to_score}
        to_save = [] if report.stopped else [r for r in all_results if r.url in score_urls]
        total_save = len(to_save)
        log_every = 1 if (verbose or total_save <= 25) else 500
        save_start_t = time.time()
        chunk_size = 500
        idx = 0

        if to_save:
            with storage.session():
                for start in range(0, total_save, chunk_size):
                    if is_stop_requested(stop_event):
                        report.stopped = True
                        logger.info("[stop] Stopped saving scores at %d/%d row(s).", start, total_save)
                        break
                    chunk = to_save[start : start + chunk_size]
                    with storage.batch_transaction():
                        for res in chunk:
                            idx += 1
                            job = job_by_url[res.url]
                            rec = res.recommendation or "Stretch / Review"
                            new_status = (
                                JobStatus.SHORTLISTED.value
                                if res.pre_score >= shortlist_min
                                else (JobStatus.REJECTED.value if res.tier == "D" else JobStatus.SCORED.value)
                            )
                            if new_status == JobStatus.SHORTLISTED.value:
                                report.shortlisted += 1

                            batch_tiers[res.tier] = batch_tiers.get(res.tier, 0) + 1
                            batch_scores.append(res.pre_score)
                            top_preview.append((res.pre_score, res.tier, job, res.matched_skills))

                            eval_dict = {
                                "profile_version": prof_ver,
                                "scoring_version": scoring_ver,
                                "stage": "scored",
                                "pre_score": res.pre_score,
                                "final_score": res.pre_score,
                                "tier": res.tier,
                                "recommendation": rec,
                                "confidence": 0.75,
                                "subscores": res.subscores,
                                "strengths": [f"Matched skill: {s}" for s in res.matched_skills[:4]],
                                "gaps": [
                                    *[g for g in res.language_gaps[:2]],
                                    *[f"Missing skill: {s}" for s in res.missing_skills[:3]],
                                ],
                                "missing_keywords": res.missing_skills[:8],
                                "evidence": [],
                                "caps": res.caps_applied,
                                "model": "local-scoring",
                            }
                            storage.save_evaluation(
                                url=res.url,
                                eval_dict=eval_dict,
                                new_status=new_status,
                                match_score=res.pre_score,
                                match_reason=res.reason,
                            )
                            report.scored += 1

                            if log_every == 1:
                                logger.info(
                                    "[%d/%d] %3d/100 Tier %s (%-11s) | %s — %s",
                                    idx, total_save, res.pre_score, res.tier, new_status,
                                    (job.company or "")[:22], (job.title or "")[:46],
                                )
                            elif idx % log_every == 0 or idx == total_save:
                                pct = int(round((idx / max(1, total_save)) * 100))
                                avg = sum(batch_scores) / max(1, len(batch_scores))
                                rate = idx / max(0.01, time.time() - save_start_t)
                                log_event(
                                    logger,
                                    logging.INFO,
                                    f"Saving {idx}/{total_save} ({pct}%) | A={batch_tiers['A']} B={batch_tiers['B']} C={batch_tiers['C']} D={batch_tiers['D']} | avg={avg:.1f} | {rate:.0f} rows/s",
                                    done=idx, total=total_save, pct=pct, tiers=dict(batch_tiers), avg=round(avg, 1),
                                )
        elapsed_save = time.time() - t0
        if not report.stopped:
            log_event(logger, logging.INFO, f"Scored & saved {report.scored} offer(s) in {elapsed_save:.1f}s", scored=report.scored, elapsed_sec=round(elapsed_save, 2))
    else:
        logger.info("All %d eligible offer(s) already up to date (use --force to rescore).", report.skipped_cached)

    stats = storage.get_layer2_stats()
    report.tiers = dict(stats.get("tiers") or {})
    elapsed = time.time() - t_start
    log_event(
        logger,
        logging.INFO,
        f"Scoring finished: scored={report.scored}, shortlisted={report.shortlisted}, skipped={report.skipped_cached}, elapsed={elapsed:.1f}s",
        scored=report.scored,
        shortlisted=report.shortlisted,
        skipped=report.skipped_cached,
        tiers=report.tiers,
        elapsed_sec=round(elapsed, 2),
    )
    print("\n=== SCORING SUMMARY ===")
    if report.stopped:
        print("Stopped:             YES (partial progress preserved where saved)")
    print(f"Scored:              {report.scored}")
    print(f"Skipped (cached):    {report.skipped_cached}")
    print(f"Shortlisted (>={shortlist_min}):  {report.shortlisted}")
    print(f"Errors:              {report.errors}")
    if report.tiers:
        t_parts = [f"{t}={report.tiers.get(t, 0)}" for t in ("A", "B", "C", "D")]
        print(f"Tiers in DB:         {' | '.join(t_parts)}")
    if batch_scores:
        med = statistics.median(batch_scores)
        print(f"Score range:         min={min(batch_scores)}  median={med:.1f}  max={max(batch_scores)}")
    print(f"Elapsed:             {elapsed:.1f}s")
    print("=======================\n")

    if top_preview:
        top_preview.sort(key=lambda item: item[0], reverse=True)
        print("Top 10 matches:")
        for rank, (sc, tier, job, matched) in enumerate(top_preview[:10], start=1):
            sk = f" [{', '.join(matched[:4])}]" if matched else ""
            print(
                f"  {rank:>2}. [{sc:>3}/100] Tier {tier} | {(job.company or '')[:20]} — "
                f"{(job.title or '')[:44]} ({(job.location or '')[:16]}){sk}"
            )
        print("\nTip: run `python main.py score --show-top 20` or `python main.py score --explain <title>`.\n")
    return report


def run_legacy_scoring(
    config: SearchConfig,
    storage: JobStorage,
    stats: RunStats,
    *,
    scorer: Optional[Callable[[JobOffer, str, SearchConfig], tuple[int, str]]] = None,
    stop_event: Optional[threading.Event] = None,
) -> None:
    """Legacy single-pass scoring on NEW offers (used by scrape pipeline unless --catch-only)."""
    score_fn = scorer or score_job
    all_new_jobs = storage.get_jobs_by_status(JobStatus.NEW.value)
    scoreable_jobs = [j for j in all_new_jobs if len((j.description or "").strip()) >= 40]
    awaiting_desc_count = len(all_new_jobs) - len(scoreable_jobs)

    if awaiting_desc_count > 0:
        print(
            f"[score] {awaiting_desc_count} NEW sitemap listing(s) do not have descriptions yet "
            "(re-run scraping to fetch full descriptions before scoring)."
        )

    if not scoreable_jobs:
        return

    provider = resolve_llm_provider(config)
    print(f"[score] Scoring {len(scoreable_jobs)} NEW job(s) using provider='{provider}'...")
    try:
        cv_text = load_cv(config.cv_path)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[warn] Skipping scoring: {exc}")
        return

    if provider == "heuristic":
        with storage.batch_transaction():
            for job in scoreable_jobs:
                if is_stop_requested(stop_event):
                    print("[stop] Stopped legacy scoring early.")
                    break
                score, reason = score_fn(job, cv_text, config)
                new_status = (
                    JobStatus.SHORTLISTED.value
                    if score >= config.min_match_score
                    else JobStatus.REJECTED.value
                )
                storage.update_score(job.url, score, reason, new_status)
                if new_status == JobStatus.SHORTLISTED.value:
                    stats.shortlisted += 1
                else:
                    stats.rejected += 1
                print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")
        return

    workers = 1
    if config.scraper.concurrency != 1 and len(scoreable_jobs) > 1:
        workers = compute_concurrency_plan(
            config.scraper.concurrency,
            source_profile="llm_api",
            min_delay_sec=0.0,
            max_delay_sec=0.0,
            item_count=len(scoreable_jobs),
        ).max_workers
        if provider == "ollama":
            workers = min(workers, 2)

    if workers <= 1:
        for job in scoreable_jobs:
            if is_stop_requested(stop_event):
                print("[stop] Stopped legacy scoring early.")
                break
            try:
                score, reason = score_fn(job, cv_text, config)
            except RunCancelledError:
                print("[stop] Stopped legacy scoring early.")
                break
            new_status = (
                JobStatus.SHORTLISTED.value
                if score >= config.min_match_score
                else JobStatus.REJECTED.value
            )
            storage.update_score(job.url, score, reason, new_status)
            if new_status == JobStatus.SHORTLISTED.value:
                stats.shortlisted += 1
            else:
                stats.rejected += 1
            print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")
        return

    print(f"[score] Running {len(scoreable_jobs)} scoring call(s) across {workers} worker(s)...")
    ex = ThreadPoolExecutor(max_workers=workers)
    fut_to_job = {ex.submit(score_fn, job, cv_text, config): job for job in scoreable_jobs}
    pending = set(fut_to_job.keys())
    aborted_early = False
    stopped = False
    stop_deadline: Optional[float] = None
    try:
        while pending:
            finished, pending = wait(pending, timeout=0.2)
            for fut in finished:
                job = fut_to_job[fut]
                try:
                    score, reason = fut.result()
                except (RunCancelledError, CancelledError):
                    stopped = True
                    continue
                except Exception as exc:
                    if is_stop_requested(stop_event):
                        stopped = True
                        continue
                    print(f"  - [error] {job.company} — {job.title}: {exc}")
                    continue
                new_status = (
                    JobStatus.SHORTLISTED.value
                    if score >= config.min_match_score
                    else JobStatus.REJECTED.value
                )
                storage.update_score(job.url, score, reason, new_status)
                if new_status == JobStatus.SHORTLISTED.value:
                    stats.shortlisted += 1
                else:
                    stats.rejected += 1
                print(f"  - [{score:>3}/100] {new_status:<11} | {job.company} — {job.title}")
            if pending and is_stop_requested(stop_event):
                stopped = True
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
    finally:
        ex.shutdown(wait=not aborted_early and not stopped, cancel_futures=True)


def print_top_jobs(storage: JobStorage, n: int = 20) -> None:
    """Print top N ranked offers from jobs.db sorted purely by match_score DESC."""
    evals = storage.get_all_evaluations()
    jobs = [j for j in storage.get_all_jobs() if j.match_score is not None]
    jobs.sort(key=lambda j: int(j.match_score or 0), reverse=True)
    top = jobs[: max(1, int(n))]
    if not top:
        print("[top] No scored offers found yet. Run `python main.py score` first.")
        return

    print(f"\n=== TOP {len(top)} OFFERS ===")
    print(
        f"{'#':>3} | {'Scr':>3} | {'T':<1} | {'Recommendation':<17} | {'Status':<11} | "
        f"{'Company':<20} | {'Title':<36} | Location"
    )
    print("-" * 126)
    for idx, j in enumerate(top, start=1):
        ev = evals.get(j.url) or {}
        tier = str(ev.get("tier") or "-")
        rec = str(ev.get("recommendation") or "Scored")[:17]
        print(
            f"{idx:>3} | {int(j.match_score or 0):>3} | {tier:<1} | {rec:<17} | "
            f"{j.status:<11} | {(j.company or '')[:20]:<20} | {(j.title or '')[:36]:<36} | "
            f"{(j.location or '')[:18]}"
        )
    print()


def format_explain_job(storage: JobStorage, identifier: str) -> str:
    """Return a rich human-readable explanation of a stored offer and its Layer 2 evaluation."""
    ident = (identifier or "").strip()
    if not ident:
        return "Provide a job_id, URL, or title/company fragment."

    num_candidate = ident.lstrip("#").strip()
    if num_candidate.isdigit():
        job = storage.find_job(db_id=int(num_candidate)) or storage.find_job(job_id=ident)
    else:
        job = storage.find_job(url=ident) or storage.find_job(job_id=ident)
        if job is None:
            low = ident.lower()
            for j in storage.get_all_jobs():
                if (
                    low in (j.job_id or "").lower()
                    or low in (j.url or "").lower()
                    or low in (j.title or "").lower()
                    or low in (j.company or "").lower()
                ):
                    job = j
                    break
    if job is None:
        return f"No job found matching '{ident}'."

    ev = storage.get_evaluation(job.url) or {}
    clean = storage.get_cleaning_record(job.url) or {}
    lines = [
        "\n=== OFFER EXPLANATION ===",
        f"Title:          {job.title}",
        f"Company:        {job.company}",
        f"Location:       {job.location} | Contract: {job.contract_type} | Source: {job.source}",
        f"Job ID:         {job.job_id}",
        f"URL:            {job.url}",
        f"Status:         {job.status} | Score: {job.match_score}/100",
    ]
    if clean:
        lines.append(
            f"Cleaning:       decision={clean.get('decision')} | work_mode={clean.get('work_mode')} | "
            f"years={clean.get('min_years')}-{clean.get('max_years')} | languages={clean.get('language_summary')}"
        )
        if clean.get("reason"):
            lines.append(f"Filter reason:  [{clean.get('category')}] {clean.get('reason')}")
    if ev:
        lines.append(
            f"Evaluation:     stage={ev.get('stage')} | model={ev.get('model')} | "
            f"score={ev.get('final_score')} | tier={ev.get('tier')} | "
            f"rec={ev.get('recommendation')} | conf={ev.get('confidence')}"
        )
        if job.match_reason:
            lines.append(f"Summary:        {job.match_reason}")
        subs = ev.get("subscores") or {}
        if subs:
            lines.append("Sub-scores:")
            for k, v in subs.items():
                lines.append(f"  - {k:<20} {v}")
        caps = ev.get("caps") or []
        if caps:
            lines.append("Caps/blockers:  " + "; ".join(str(c) for c in caps))
        for label, key, sign in (("Strengths:", "strengths", "+"), ("Gaps:", "gaps", "-")):
            items = ev.get(key) or []
            if items:
                lines.append(label)
                for it in items:
                    lines.append(f"  {sign} {it}")
        missing = ev.get("missing_keywords") or []
        if missing:
            lines.append("Missing KW:     " + ", ".join(str(m) for m in missing))
    else:
        lines.append("Evaluation:     (not scored yet)")
    lines.append("=" * 25 + "\n")
    return "\n".join(lines)


class ScoringService:
    """Reusable facade called by both the CLI and the future Dashboard."""

    def __init__(self, config: SearchConfig, storage: JobStorage) -> None:
        self.config = config
        self.storage = storage

    def init_profile(
        self,
        *,
        cv_path: Optional[str] = None,
        use_llm: bool = False,
        llm_model: Optional[str] = None,
    ) -> Path:
        return run_init_profile(
            self.config,
            self.config.profile_path,
            cv_path=cv_path,
            use_llm=use_llm,
            llm_model=llm_model,
        )

    def run(
        self,
        *,
        rescore: bool = False,
        verbose: bool = False,
        stop_event: Optional[threading.Event] = None,
    ) -> ScoreReport:
        scoring_cfg = load_scoring_config(self.config.scoring_path)
        profile = load_profile(
            self.config.profile_path,
            cv_path=self.config.cv_path,
            cv_paths=self.config.cv_paths or None,
        )
        return run_score(
            self.config,
            self.storage,
            scoring_cfg,
            profile,
            rescore=rescore,
            verbose=verbose,
            stop_event=stop_event,
        )

    def show_top(self, n: int = 20) -> None:
        print_top_jobs(self.storage, n=n)

    def explain(self, identifier: str) -> str:
        return format_explain_job(self.storage, identifier)
