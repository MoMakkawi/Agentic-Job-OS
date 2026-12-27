"""Local multi-signal CV scoring engine: TF-IDF similarity + skills + title + experience + language + logistics."""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
from typing import Optional

import numpy as np
from rapidfuzz import fuzz
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

from layers.cleaning.gate import extract_years_bounds
from layers.cleaning.languages import assess_languages, detect_language_requirements
from layers.cleaning.workmode import detect_work_mode
from layers.scoring.aggregate import recommend_action
from layers.scoring.config import ScoringConfig
from layers.scoring.profile import CandidateProfile, profile_evidence_text
from layers.scoring.skills import extract_skills
from layers.scraping.utils.geo import fold_accents, keyword_matches_text
from shared.control import RunCancelledError, is_stop_requested
from shared.logging import get_logger, log_event
from shared.models import JobOffer, SearchConfig
from shared.text import norm

logger = get_logger("scoring")

# Bilingual EN + FR stopwords for clean TF-IDF semantic matching.
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "your", "our", "you",
        "are", "will", "have", "has", "been", "their", "they", "about", "into",
        "across", "within", "through", "who", "what", "when", "where", "how",
        "can", "all", "more", "also", "not", "but", "was", "were", "its", "may",
        "such", "other", "role", "team", "work", "company", "job", "join", "looking",
        "position", "opportunity", "apply", "please", "years", "experience",
        "les", "des", "une", "dans", "pour", "avec", "sur", "par", "plus", "vous",
        "nous", "votre", "notre", "est", "sont", "aux", "qui", "que", "mais", "chez",
        "poste", "equipe", "entreprise", "mission", "missions", "profil", "recherchons",
        "candidature", "contrat", "france", "paris", "lyon", "cdi", "cdd", "offre",
        "au", "du", "de", "la", "le", "et", "en", "un", "ce", "se", "ou", "ne", "pas",
        "etre", "avoir", "faire", "comme", "tout", "tous", "toutes", "nos", "vos",
        "ses", "son", "sa", "leurs", "leur", "ainsi", "afin", "entre", "vers",
        "sens", "part", "fait", "dont", "lors", "tres", "bien", "ete", "sera", "seront",
    }
)

# Specialized platforms/tools: if explicitly named in the JOB TITLE and absent from the candidate's
# CV/profile, the role is almost certainly a specialist role the candidate cannot compete for cleanly.
_SPECIALIZED_TITLE_TOOLS = frozenset(
    {
        "Salesforce",
        "ServiceNow",
        "Workday",
        "Coupa / Jaggaer / Ivalua",
        "HubSpot",
        "Zendesk / Intercom",
        "Snowflake",
        "BigQuery",
        "Databricks",
        "dbt",
        "Qlik",
        "Looker",
        "Tableau",
        "SAP",
        "Palantir",
        "AWS",
        "GCP",
        "Docker",
        "Cybersecurity / ISO 27001",
        "Integration / Middleware",
    }
)


@dataclass
class PreScoreResult:
    url: str
    job_id: str
    pre_score: int
    tier: str
    subscores: dict[str, float]
    matched_skills: list[str] = field(default_factory=list)
    missing_skills: list[str] = field(default_factory=list)
    language_gaps: list[str] = field(default_factory=list)
    caps_applied: list[str] = field(default_factory=list)
    work_mode: str = "unspecified"
    recommendation: str = ""
    reason: str = ""


def _title_fit(title: str, profile: CandidateProfile, config: SearchConfig) -> float:
    t_norm = norm(title).strip()
    if not t_norm:
        return 0.0
    targets = list(dict.fromkeys([*(profile.target_roles or []), *(config.keywords or [])]))
    if not targets:
        return 55.0
    t_tokens = set(t_norm.replace("-", " ").split())
    best = 0.0
    for tgt in targets:
        g_norm = norm(tgt).strip()
        if not g_norm:
            continue
        if g_norm in t_norm or keyword_matches_text(tgt, title):
            return 100.0
        g_tokens = set(g_norm.replace("-", " ").split())
        if g_tokens and g_tokens.issubset(t_tokens):
            best = max(best, 90.0)
            continue
        ratio = fuzz.token_set_ratio(t_norm, g_norm)
        best = max(best, float(ratio) * 0.70)
    return min(100.0, round(best, 1))


def _experience_fit(
    min_years: Optional[int],
    max_years: Optional[int],
    candidate_years: Optional[float],
) -> float:
    if min_years is None:
        return 85.0  # unspecified -> neutral-positive
    cand = 1.0 if candidate_years is None else float(candidate_years)
    diff_min = float(min_years) - cand
    if diff_min <= 0.5:
        if max_years is not None and max_years >= cand + 4:
            return 65.0  # wide range like 1-7 years
        return 100.0
    if diff_min <= 1.5:
        return 78.0
    if diff_min <= 2.5:
        return 50.0  # stretch (e.g. 3-5 years for a 1-2 year candidate)
    if diff_min <= 3.5:
        return 25.0
    return 10.0


def _logistics_fit(job: JobOffer, work_mode: str, profile: CandidateProfile, config: SearchConfig) -> float:
    score = 0.0
    if work_mode in ("hybrid", "onsite"):
        score += 45.0
    elif work_mode == "unspecified":
        score += 34.0
    else:
        score += 0.0 if profile.rejects_full_remote else 45.0

    ct = (job.contract_type or "").strip().upper()
    accepted = {c.upper() for c in (config.contract_types or [])}
    if not accepted or ct in accepted:
        score += 35.0 if ct == "CDI" else 28.0 if ct == "CDD" else 24.0
    else:
        score += 10.0

    if profile.open_to_relocation:
        score += 16.0
        loc_low = norm(job.location or "")
        if any(norm(p) in loc_low for p in (config.locations or []) if norm(p) != "france"):
            score += 4.0
    else:
        loc_low = norm(job.location or "")
        score += 20.0 if any(norm(p) in loc_low for p in (config.locations or [])) else 8.0
    return min(100.0, score)


def _has_skill(skill: str, candidate_skills_norm: set[str], candidate_text_norm: str) -> bool:
    s_low = skill.lower()
    if s_low in candidate_skills_norm:
        return True
    parts = [p.strip() for p in s_low.split("/") if len(p.strip()) >= 4]
    return any(p in candidate_text_norm for p in parts)


def _skill_coverage(
    job_text: str,
    candidate_skills_norm: set[str],
    candidate_text_norm: str,
) -> tuple[float, list[str], list[str]]:
    extracted = extract_skills(job_text)
    must = extracted.must_have
    nice = extracted.nice_to_have

    if not must and not nice:
        return 35.0, [], []

    matched_must = [s for s in must if _has_skill(s, candidate_skills_norm, candidate_text_norm)]
    missing_must = [s for s in must if not _has_skill(s, candidate_skills_norm, candidate_text_norm)]
    matched_nice = [s for s in nice if _has_skill(s, candidate_skills_norm, candidate_text_norm)]

    # Bayesian smoothing + depth factor so matching 1/1 generic skill cannot beat matching 5/7 real skills.
    must_ratio = len(matched_must) / (len(must) + 1.5) if must else 0.35
    nice_ratio = len(matched_nice) / (len(nice) + 1.0) if nice else must_ratio
    raw_cov = 0.82 * must_ratio + 0.18 * nice_ratio
    depth = min(1.0, (len(matched_must) + 0.5 * len(matched_nice)) / 3.5)
    # Blend ratio and depth smoothly: full credit requires >=3.5 weighted skill hits.
    score = raw_cov * (0.45 + 0.55 * depth) * 100.0
    return round(min(100.0, score), 1), [*matched_must, *matched_nice], missing_must


def _semantic_scores(jobs: list[JobOffer], candidate_doc: str) -> list[float]:
    if not jobs:
        return []
    cand_clean = norm(candidate_doc).strip()
    if len(cand_clean) < 15:
        return [40.0] * len(jobs)

    job_docs = [norm(f"{j.title}\n{j.title}\n{j.description}") for j in jobs]
    corpus = [cand_clean, *job_docs]

    try:
        vec = TfidfVectorizer(
            ngram_range=(1, 2),
            sublinear_tf=True,
            max_features=25000,
            min_df=1 if len(corpus) < 10 else 2,
            token_pattern=r"(?u)\b[a-zA-Z0-9\+#]{2,}\b",
            stop_words=list(_STOPWORDS),
        )
        mat = vec.fit_transform(corpus)
        sims = cosine_similarity(mat[0:1], mat[1:]).ravel()
    except ValueError:
        return [40.0] * len(jobs)

    if len(sims) == 0 or float(np.max(sims)) <= 1e-6:
        return [25.0] * len(jobs)

    # Linear scaling against p98 (floor 0.25) so weak matches stay low (20-35)
    # and genuinely CV-aligned roles stand out clearly (75-95).
    p98 = float(np.percentile(sims, 98)) if len(sims) >= 20 else float(np.max(sims))
    scale = max(p98, 0.25)
    return [round(max(0.0, min(100.0, (float(raw) / scale) * 95.0)), 1) for raw in sims]


def _tier_for(score: int, tiers: dict[str, int]) -> str:
    if score >= tiers.get("A", 80):
        return "A"
    if score >= tiers.get("B", 70):
        return "B"
    if score >= tiers.get("C", 55):
        return "C"
    return "D"


def prescore_batch(
    jobs: list[JobOffer],
    profile: CandidateProfile,
    config: SearchConfig,
    scoring_cfg: ScoringConfig,
    *,
    verbose: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> list[PreScoreResult]:
    """Fast local multi-signal CV scoring across a batch of offers."""
    if not jobs:
        return []

    cand_text = profile_evidence_text(profile)
    if len(cand_text.strip()) < 40:
        cand_text = " ".join(
            [
                *profile.target_roles,
                *config.keywords,
                *profile.skills,
                *profile.tools,
                *profile.domains,
            ]
        )
    cand_text_norm = fold_accents(cand_text).lower()
    cand_skills_norm = {s.lower() for s in profile.skills} | {s.lower() for s in profile.tools}
    for cv_txt in list(profile.cv_texts.values()) + ([profile.cv_text] if profile.cv_text else []):
        if cv_txt:
            cand_skills_norm |= {s.lower() for s in extract_skills(cv_txt).all_skills}

    # Language-matched TF-IDF semantic similarity when both EN and FR CVs are loaded.
    if profile.cv_texts.get("fr") and profile.cv_texts.get("en"):
        sem_by_idx: dict[int, float] = {}
        compact = profile.compact_text(max_items=100)
        fr_idxs = [i for i, j in enumerate(jobs) if (j.language or "").strip().lower() == "fr"]
        en_idxs = [i for i, j in enumerate(jobs) if (j.language or "").strip().lower() != "fr"]
        log_event(
            logger,
            20,
            f"Building bilingual TF-IDF model: FR={len(fr_idxs)} offer(s) vs FR CV, EN/other={len(en_idxs)} offer(s) vs EN CV",
            fr_offers=len(fr_idxs),
            en_offers=len(en_idxs),
        )
        for lang_group, idxs in (("fr", fr_idxs), ("en", en_idxs)):
            if is_stop_requested(stop_event):
                raise RunCancelledError("Stopped by user")
            if not idxs:
                continue
            group_jobs = [jobs[i] for i in idxs]
            group_doc = f"{profile.cv_for_language(lang_group)}\n{compact}"
            for i, sc in zip(idxs, _semantic_scores(group_jobs, group_doc)):
                sem_by_idx[i] = sc
        sem_scores = [sem_by_idx.get(i, 40.0) for i in range(len(jobs))]
    else:
        log_event(logger, 20, f"Building TF-IDF model across {len(jobs)} offer(s)", offers=len(jobs))
        sem_scores = _semantic_scores(jobs, cand_text)

    scfg = scoring_cfg.scoring
    w = scfg.weights
    w_sum = sum(max(0.0, float(v)) for v in w.values()) or 1.0
    tiers = scfg.tiers
    caps_cfg = scfg.knockout_caps
    cand_yrs = 1.0 if profile.total_years_experience is None else float(profile.total_years_experience)

    results: list[PreScoreResult] = []
    for job, sem in zip(jobs, sem_scores):
        if is_stop_requested(stop_event):
            raise RunCancelledError("Stopped by user")
        desc = job.description or ""
        title = job.title or ""
        wm = detect_work_mode(title=title, location=job.location or "", description=desc)
        min_yrs, max_yrs = extract_years_bounds(job.years_required or "", desc)
        lang_reqs = detect_language_requirements(desc, job.language or "")
        lang_ass = assess_languages(
            lang_reqs,
            profile,
            hard_reject_gap=scoring_cfg.gate.known_language_hard_reject_gap,
            unknown_required_policy=scoring_cfg.gate.normalized_lang_policy(),
        )

        sk_score, matched, missing = _skill_coverage(f"{title}\n{desc}", cand_skills_norm, cand_text_norm)
        t_score = _title_fit(title, profile, config)
        e_score = _experience_fit(min_yrs, max_yrs, profile.total_years_experience)
        l_score = round(lang_ass.fit * 100.0, 1)
        log_score = _logistics_fit(job, wm.mode, profile, config)

        # Detect specialized platform/tool named in the title that is missing from candidate's CV.
        title_missing_tools = [
            s for s in extract_skills(title).all_skills
            if s in _SPECIALIZED_TITLE_TOOLS and not _has_skill(s, cand_skills_norm, cand_text_norm)
        ]
        if title_missing_tools:
            t_score = max(0.0, t_score - 35.0)
            for tool in title_missing_tools:
                if tool not in missing:
                    missing.insert(0, tool)

        subscores = {
            "semantic": sem,
            "skills": sk_score,
            "title": t_score,
            "experience": e_score,
            "language": l_score,
            "logistics": log_score,
        }
        weighted = sum(subscores[k] * max(0.0, float(w.get(k, 0.0))) for k in subscores) / w_sum

        applied_caps: list[str] = []
        if lang_ass.blocked:
            cap_val = int(caps_cfg.get("unknown_language", 35))
            weighted = min(weighted, float(cap_val))
            applied_caps.append(f"blocked language (capped at {cap_val})")
        elif lang_ass.max_gap >= 2:
            cap_val = int(caps_cfg.get("language_gap_2", 55))
            weighted = min(weighted, float(cap_val))
            applied_caps.append(f"language level gap >= 2 (capped at {cap_val})")

        if min_yrs is not None and min_yrs >= cand_yrs + 4:
            cap_val = int(caps_cfg.get("overqualified_experience", 50))
            weighted = min(weighted, float(cap_val))
            applied_caps.append(f"asks for {min_yrs}+ yrs vs {cand_yrs:g} (capped at {cap_val})")

        gap_notes: list[str] = [*lang_ass.blockers, *lang_ass.gaps]
        if title_missing_tools:
            cap_val = int(caps_cfg.get("missing_title_tool", 58))
            weighted = min(weighted, float(cap_val))
            tools_str = ", ".join(title_missing_tools[:2])
            applied_caps.append(f"title requires {tools_str} (capped at {cap_val})")
            gap_notes.insert(0, f"Title requires {tools_str} (not in CV)")

        final = max(0, min(100, int(round(weighted))))
        tier = _tier_for(final, tiers)
        rec = recommend_action(tier, applied_caps)

        parts = [f"sem={sem:.0f}", f"skills={sk_score:.0f}", f"title={t_score:.0f}", f"exp={e_score:.0f}", f"lang={l_score:.0f}"]
        extras: list[str] = []
        if matched:
            extras.append(f"matched: {', '.join(matched[:4])}")
        if missing:
            extras.append(f"missing: {', '.join(missing[:3])}")
        if applied_caps:
            extras.append(f"caps: {'; '.join(applied_caps[:2])}")

        reason = f"[Score {tier} | {rec}] ({', '.join(parts)})" + (f" | {' | '.join(extras)}" if extras else "")
        results.append(
            PreScoreResult(
                url=job.url,
                job_id=job.job_id,
                pre_score=final,
                tier=tier,
                subscores=subscores,
                matched_skills=matched,
                missing_skills=missing,
                language_gaps=gap_notes,
                caps_applied=applied_caps,
                work_mode=wm.mode,
                recommendation=rec,
                reason=reason,
            )
        )
    return results


score_batch = prescore_batch
