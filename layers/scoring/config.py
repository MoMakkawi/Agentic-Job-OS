"""Configuration dataclasses and loader for Layer 2 (config/scoring.yaml)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from shared.text import sha1_of

DEFAULT_FRANCE_ONLY_SOURCES: tuple[str, ...] = (
    "hellowork",
    "glassdoor",
    "jobteaser",
    "welcometothejungle",
    "startupmap",
    "stationf",
)

DEFAULT_SCORING_WEIGHTS: dict[str, float] = {
    "semantic": 0.35,
    "skills": 0.35,
    "title": 0.15,
    "experience": 0.08,
    "language": 0.04,
    "logistics": 0.03,
}

DEFAULT_KNOCKOUT_CAPS: dict[str, int] = {
    "unknown_language": 35,
    "language_gap_2": 55,
    "missing_title_tool": 58,
    "overqualified_experience": 50,
}

DEFAULT_TIERS: dict[str, int] = {
    "A": 65,
    "B": 60,
    "C": 55,
}


@dataclass
class GateConfig:
    min_description_chars: int = 300
    experience_range_policy: str = "min"  # "min" | "mid" | "max"
    unknown_required_language_policy: str = "reject"  # "reject" | "flag"
    known_language_hard_reject_gap: int = 3
    reject_full_remote: bool = True
    france_only_sources: list[str] = field(default_factory=lambda: list(DEFAULT_FRANCE_ONLY_SOURCES))

    def normalized_policy(self) -> str:
        pol = (self.experience_range_policy or "min").strip().lower()
        return pol if pol in ("min", "mid", "max") else "min"

    def normalized_lang_policy(self) -> str:
        pol = (self.unknown_required_language_policy or "reject").strip().lower()
        return pol if pol in ("reject", "flag") else "reject"


@dataclass
class ScoreSettings:
    weights: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_SCORING_WEIGHTS))
    knockout_caps: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_KNOCKOUT_CAPS))
    tiers: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_TIERS))
    shortlist_min_score: int = 62


@dataclass
class ScoringConfig:
    version: str = "2.0"
    gate: GateConfig = field(default_factory=GateConfig)
    scoring: ScoreSettings = field(default_factory=ScoreSettings)
    source_path: str = ""
    scoring_hash: str = ""

    @property
    def prescore(self) -> ScoreSettings:
        """Backwards-compatible alias for `scoring`."""
        return self.scoring


def _merge_float_dict(defaults: dict[str, float], raw: Any) -> dict[str, float]:
    out = dict(defaults)
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                out[str(k)] = float(v)
            except (TypeError, ValueError):
                continue
    return out


def _merge_int_dict(defaults: dict[str, int], raw: Any) -> dict[str, int]:
    out = dict(defaults)
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                out[str(k)] = int(v)
            except (TypeError, ValueError):
                continue
    return out


def scoring_version_hash(path: str | Path = "config/scoring.yaml") -> str:
    p = Path(path)
    if p.exists():
        return sha1_of(p.read_bytes())
    return sha1_of(b"default-scoring-v2")


def load_scoring_config(path: str | Path = "config/scoring.yaml") -> ScoringConfig:
    """Load config/scoring.yaml, falling back cleanly to built-in defaults if missing."""
    p = Path(path)
    if not p.exists():
        return ScoringConfig(source_path=str(p), scoring_hash=sha1_of(b"default-scoring-v2"))

    raw_bytes = p.read_bytes()
    raw: dict[str, Any] = yaml.safe_load(raw_bytes.decode("utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Scoring config must be a YAML mapping: {p}")

    gate_raw = raw.get("gate") or {}
    scoring_raw = raw.get("scoring") or raw.get("prescore") or {}

    sources_raw = gate_raw.get("france_only_sources")
    france_sources = (
        [str(s).strip().lower() for s in sources_raw if str(s or "").strip()]
        if isinstance(sources_raw, list)
        else list(DEFAULT_FRANCE_ONLY_SOURCES)
    )

    gate = GateConfig(
        min_description_chars=max(0, int(gate_raw.get("min_description_chars", 300))),
        experience_range_policy=str(gate_raw.get("experience_range_policy", "min")).strip().lower(),
        unknown_required_language_policy=str(
            gate_raw.get("unknown_required_language_policy", "reject")
        )
        .strip()
        .lower(),
        known_language_hard_reject_gap=max(
            1, int(gate_raw.get("known_language_hard_reject_gap", 3))
        ),
        reject_full_remote=bool(gate_raw.get("reject_full_remote", True)),
        france_only_sources=france_sources,
    )

    scoring = ScoreSettings(
        weights=_merge_float_dict(DEFAULT_SCORING_WEIGHTS, scoring_raw.get("weights")),
        knockout_caps=_merge_int_dict(DEFAULT_KNOCKOUT_CAPS, scoring_raw.get("knockout_caps")),
        tiers=_merge_int_dict(DEFAULT_TIERS, scoring_raw.get("tiers")),
        shortlist_min_score=int(scoring_raw.get("shortlist_min_score", 62)),
    )

    return ScoringConfig(
        version=str(raw.get("version", "2.0")),
        gate=gate,
        scoring=scoring,
        source_path=str(p),
        scoring_hash=sha1_of(raw_bytes),
    )
