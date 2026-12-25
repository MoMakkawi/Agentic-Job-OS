"""Pure deterministic aggregation, knockout caps, tier assignment, and evidence-quote validation."""

from __future__ import annotations

import re
from typing import Any

from rapidfuzz import fuzz

from layers.scraping.utils.geo import fold_accents

RUBRIC_DIMENSIONS: tuple[str, ...] = (
    "role_fit",
    "must_have_skills",
    "experience_fit",
    "responsibilities",
    "domain_fit",
    "language_fit",
    "logistics",
    "preferences",
)

_WS_COLLAPSE_RE = re.compile(r"\s+")


def _clean_for_match(text: str) -> str:
    folded = fold_accents(text or "").lower()
    return _WS_COLLAPSE_RE.sub(" ", folded).strip()


def clamp_rubric_score(val: Any) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return 0.0
    return max(0.0, min(5.0, num))


def compute_final_score(
    rubric_scores: dict[str, float],
    weights: dict[str, float],
    caps_triggered: list[tuple[str, int]] | None = None,
) -> tuple[int, list[str]]:
    """Deterministically combine 0-5 rubric scores using weights and apply knockout caps.

    Returns (final_score_0_100, list_of_applied_cap_reasons).
    """
    total_weight = sum(max(0.0, float(weights.get(d, 0.0))) for d in RUBRIC_DIMENSIONS)
    if total_weight <= 0:
        return 0, []

    weighted_sum = 0.0
    for dim in RUBRIC_DIMENSIONS:
        s = clamp_rubric_score(rubric_scores.get(dim, 0.0))
        w = max(0.0, float(weights.get(dim, 0.0)))
        weighted_sum += (s / 5.0) * w

    raw_score = (weighted_sum / total_weight) * 100.0
    score = int(round(max(0.0, min(100.0, raw_score))))

    applied_caps: list[str] = []
    for reason, cap_val in (caps_triggered or []):
        cap_int = max(0, min(100, int(cap_val)))
        if score > cap_int:
            score = cap_int
            applied_caps.append(f"{reason} (capped at {cap_int})")
        else:
            applied_caps.append(f"{reason} (cap {cap_int})")
    return score, applied_caps


def assign_tier(score: int, tiers: dict[str, int]) -> str:
    if score >= int(tiers.get("A", 80)):
        return "A"
    if score >= int(tiers.get("B", 65)):
        return "B"
    if score >= int(tiers.get("C", 50)):
        return "C"
    return "D"


def recommend_action(tier: str, caps: list[str] | None = None) -> str:
    has_cap = bool(caps)
    if tier == "A" and not has_cap:
        return "Apply"
    if tier in ("A", "B"):
        return "Apply (tailor CV)"
    if tier == "C":
        return "Stretch / Review"
    return "Skip"


def validate_evidence_quotes(
    quotes: list[dict[str, Any]],
    cv_text: str,
    job_text: str,
    min_partial_ratio: float = 82.0,
) -> tuple[list[dict[str, str]], float]:
    """Verify every quote actually appears in its claimed source ('cv' or 'job').

    Drops hallucinated quotes and returns (verified_quotes, verification_ratio).
    """
    if not quotes:
        return [], 1.0

    cv_norm = _clean_for_match(cv_text)
    job_norm = _clean_for_match(job_text)
    verified: list[dict[str, str]] = []
    checked = 0

    for item in quotes:
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "").strip()
        source = str(item.get("source") or "").strip().lower()
        claim = str(item.get("claim") or "").strip()
        if not quote or len(quote) < 6:
            continue
        checked += 1
        q_norm = _clean_for_match(quote)
        haystack = cv_norm if source == "cv" else job_norm if source == "job" else ""
        if not haystack:
            # Unknown source label: accept only if present in either text.
            found = (q_norm in cv_norm) or (q_norm in job_norm)
            if not found:
                found = max(
                    fuzz.partial_ratio(q_norm, cv_norm) if cv_norm else 0.0,
                    fuzz.partial_ratio(q_norm, job_norm) if job_norm else 0.0,
                ) >= min_partial_ratio
        else:
            found = q_norm in haystack
            if not found:
                found = fuzz.partial_ratio(q_norm, haystack) >= min_partial_ratio

        if found:
            verified.append({"source": source or "unknown", "quote": quote, "claim": claim})

    ratio = (len(verified) / checked) if checked > 0 else 1.0
    return verified, round(ratio, 3)
