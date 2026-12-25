"""CV text loading and legacy single-pass heuristic/LLM scoring helpers."""

from __future__ import annotations

import re
from pathlib import Path

from shared.llm import call_llm, extract_json_object, resolve_llm_provider
from shared.models import JobOffer, SearchConfig
from shared.text import fold_accents

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "your", "our", "you",
    "are", "will", "have", "has", "been", "their", "they", "about", "into",
    "across", "within", "through", "les", "des", "une", "dans", "pour", "avec",
    "sur", "par", "plus", "vous", "nous", "votre", "notre", "est", "sont",
    "aux", "qui", "que", "mais", "chez", "poste", "role", "team", "work",
    "company", "entreprise", "équipe", "equipe", "experience", "expérience",
    "skills", "compétences", "competences", "job", "mission", "missions",
    "profil", "recherchons", "candidate", "candidature", "contract", "contrat",
    "location", "france", "paris", "lyon", "remote",
}

_SENIOR_PATTERNS = re.compile(
    r"\b(senior|lead|principal|staff|head of|director|vp|directeur|directrice|responsable confirme|confirmé|"
    r"[5-9]\+?\s*(?:years|ans)|10\+?\s*(?:years|ans))\b",
    re.IGNORECASE,
)

_JUNIOR_PATTERNS = re.compile(
    r"\b(junior|graduate|entry[- ]level|young graduate|débutant|debutant|jeune diplômé|jeune diplome|"
    r"0[-–to à]2\s*(?:years|ans)|1[-–to à]3\s*(?:years|ans)|first experience|première expérience)\b",
    re.IGNORECASE,
)


def load_cv(cv_path: str | Path) -> str:
    """Load CV text from a .pdf, .tex, .md, or .txt file."""
    from layers.scoring.profile import load_cv_text

    return load_cv_text(cv_path)


def _tokenize(text: str) -> set[str]:
    norm = fold_accents((text or "").lower())
    tokens = re.findall(r"[a-z0-9\+\#]{3,}", norm)
    return {t for t in tokens if t not in _STOPWORDS}


def heuristic_score_job(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[int, str]:
    """Deterministic fallback scorer when no LLM API key is configured."""
    title_low = (job.title or "").lower()
    desc_low = (job.description or "").lower()
    combined = f"{title_low}\n{desc_low}"
    contract_low = (job.contract_type or "").lower()
    location_low = (job.location or "").lower()

    score = 0
    strengths: list[str] = []
    gaps: list[str] = []

    matched_kw = [kw for kw in config.keywords if kw.lower() in combined]
    title_kw = [kw for kw in config.keywords if kw.lower() in title_low]
    if title_kw:
        score += 35
        strengths.append(f"title matches target role ({', '.join(title_kw[:2])})")
    elif matched_kw:
        score += min(26, 14 + 6 * len(matched_kw))
        strengths.append(f"description references {', '.join(matched_kw[:2])}")
    else:
        gaps.append("title/description lacks target role keywords")

    cv_tokens = _tokenize(cv_text)
    job_tokens = _tokenize(combined)
    overlap = sorted(cv_tokens.intersection(job_tokens))
    if job_tokens:
        overlap_ratio = len(overlap) / max(1, min(len(cv_tokens), 60))
        cv_pts = int(round(min(30, overlap_ratio * 65)))
        score += cv_pts
        if overlap:
            strengths.append(f"CV overlaps on {len(overlap)} terms ({', '.join(overlap[:4])})")
        else:
            gaps.append("minimal direct term overlap with CV")

    if config.contract_types:
        contract_match = [
            ct for ct in config.contract_types
            if ct.lower() in contract_low or re.search(rf"\b{re.escape(ct.lower())}\b", desc_low[:600])
        ]
        if contract_match:
            score += 15
            strengths.append(f"contract matches ({contract_match[0]})")
        elif contract_low:
            gaps.append(f"contract '{job.contract_type}' differs from {config.contract_types}")
        else:
            score += 5
            gaps.append("contract type not clearly listed")
    else:
        score += 10

    if config.locations:
        loc_match = [
            loc for loc in config.locations
            if loc.lower() in location_low or loc.lower() in desc_low[:400]
        ]
        if loc_match:
            score += 10
            strengths.append(f"location fits ({loc_match[0]})")
        elif location_low:
            gaps.append(f"location '{job.location}' outside preferred list")
        else:
            score += 4
            gaps.append("location unspecified")
    else:
        score += 8

    if job.language and config.languages_accepted and job.language.lower() not in config.languages_accepted:
        gaps.append(f"language '{job.language}' not in accepted languages")
    else:
        score += 5

    if _JUNIOR_PATTERNS.search(combined):
        score += 5
        strengths.append("junior/graduate friendly")
    elif _SENIOR_PATTERNS.search(title_low) or _SENIOR_PATTERNS.search(desc_low[:1200]):
        score -= 15
        gaps.append("posting asks for senior/5+ years experience")
    else:
        score += 3

    final_score = max(0, min(100, int(score)))
    s_text = "; ".join(strengths[:3]) if strengths else "limited direct alignment detected"
    g_text = "; ".join(gaps[:3]) if gaps else "no major gaps flagged heuristically"
    reason = f"[Heuristic] Strengths: {s_text}. Gaps: {g_text}."
    return final_score, reason


def build_scoring_prompt(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[str, str]:
    system_prompt = (
        "You are an objective recruiting evaluator. Score how well a candidate's CV and "
        "search preferences match a job posting. Never invent candidate skills that are "
        "not explicitly present in the CV. Respond strictly with valid JSON."
    )
    user_prompt = f"""Evaluate this job offer against the candidate CV and search parameters.

Search Parameters:
- Target roles: {", ".join(config.keywords)}
- Contract types: {", ".join(config.contract_types)}
- Preferred locations: {", ".join(config.locations)}
- Experience levels: {", ".join(config.experience_levels)}
- Accepted languages: {", ".join(config.languages_accepted)}

Candidate CV:
\"\"\"
{cv_text[:8000]}
\"\"\"

Job Offer:
- Title: {job.title}
- Company: {job.company}
- Location: {job.location}
- Contract type: {job.contract_type}
- Language: {job.language}
- Posted date: {job.posted_date}
- Easy Apply: {job.easy_apply or "Unknown"}
- Years Required: {job.years_required or "Not specified"}
- Required Languages: {job.required_languages or "Not specified"}
- Language Levels: {job.language_levels or "Not specified"}
- Description:
\"\"\"
{job.description[:9000]}
\"\"\"

Return ONLY a JSON object with this exact schema:
{{
  "match_score": <integer from 0 to 100>,
  "match_reason": "<exactly 2 concise sentences summarizing key strengths and any gaps>"
}}"""
    return system_prompt, user_prompt


def score_job(job: JobOffer, cv_text: str, config: SearchConfig) -> tuple[int, str]:
    """Score a job offer (0-100) and return (score, 2-sentence match_reason)."""
    provider = resolve_llm_provider(config)
    if provider == "heuristic":
        return heuristic_score_job(job, cv_text, config)

    system_prompt, user_prompt = build_scoring_prompt(job, cv_text, config)
    raw = call_llm(user_prompt, config, system_prompt=system_prompt, json_mode=True)
    parsed = extract_json_object(raw)
    score = max(0, min(100, int(round(float(parsed.get("match_score", 0))))))
    reason = re.sub(r"\s+", " ", str(parsed.get("match_reason", ""))).strip()
    if not reason:
        _, reason = heuristic_score_job(job, cv_text, config)
    return score, reason
