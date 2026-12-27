"""Domain models for the agentic layer."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from layers.scoring.profile import CandidateProfile
from shared.models import JobOffer

_WORD_RE = re.compile(r"\b[\w'’-]+\b", flags=re.UNICODE)


class AgentTaskType(str, Enum):
    MOTIVATION_LETTER = "motivation_letter"
    TAILORED_CV = "tailored_cv"


@dataclass
class CandidateContact:
    full_name: str = ""
    headline: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""
    linkedin: str = ""
    github: str = ""

    def contact_items(self) -> list[str]:
        items: list[str] = []
        for val in (self.phone, self.email, self.location, self.linkedin, self.github):
            clean = (val or "").strip()
            if clean:
                items.append(clean)
        return items


@dataclass
class AgentContext:
    job: JobOffer
    profile: CandidateProfile
    contact: CandidateContact
    target_language: str  # "en" | "fr"
    cv_text: str
    evidence_text: str
    evaluation: Optional[dict[str, Any]] = None
    cleaning: Optional[dict[str, Any]] = None
    company_overview: str = ""
    alignment_rationale: str = ""
    outreach_hook: str = ""
    recipient_name: str = ""


@dataclass
class LetterPlan:
    role_priorities: list[str] = field(default_factory=list)
    selected_evidence: list[dict[str, str]] = field(default_factory=list)
    positioning_angle: str = ""
    subject_suggestion: str = ""


@dataclass
class LetterDraft:
    subject: str = ""
    salutation: str = ""
    opening: str = ""
    body_paragraphs: list[str] = field(default_factory=list)
    closing: str = ""
    sign_off: str = ""

    def body_text(self) -> str:
        parts = [self.opening, *self.body_paragraphs, self.closing]
        return "\n\n".join(p.strip() for p in parts if (p or "").strip())

    def all_paragraphs(self) -> list[str]:
        parts = [self.salutation, self.opening, *self.body_paragraphs, self.closing]
        return [p.strip() for p in parts if (p or "").strip()]

    def word_count(self) -> int:
        return len(_WORD_RE.findall(self.body_text()))

    def to_plain_text(self) -> str:
        lines: list[str] = []
        if self.subject.strip():
            lines.append(self.subject.strip())
        if self.salutation.strip():
            lines.append(self.salutation.strip())
        for p in (self.opening, *self.body_paragraphs, self.closing):
            if (p or "").strip():
                lines.append(p.strip())
        if self.sign_off.strip():
            lines.append(self.sign_off.strip())
        return "\n\n".join(lines)


@dataclass
class GroundingReport:
    violations: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detected_language: str = ""
    ungrounded_numbers: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return len(self.violations) == 0


@dataclass
class LayoutMetrics:
    tier_name: str = "standard"
    font_size_pt: float = 10.5
    line_spacing: float = 1.15
    margin_top_mm: float = 18.0
    margin_bottom_mm: float = 18.0
    margin_left_mm: float = 20.0
    margin_right_mm: float = 20.0
    estimated_lines: int = 0
    estimated_height_pt: float = 0.0
    printable_height_pt: float = 0.0
    height_ratio: float = 0.0
    estimated_pages: int = 1
    fits_one_page: bool = True


@dataclass
class AgentArtifactResult:
    task_type: AgentTaskType
    job_url: str
    job_id: str
    company: str
    title: str
    language: str
    output_path: Optional[Path]
    provider: str
    model: str
    word_count: int = 0
    estimated_pages: int = 1
    typography_tier: str = "standard"
    revisions: int = 0
    grounding_warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    elapsed_sec: float = 0.0


@dataclass
class AgenticRunReport:
    task_type: AgentTaskType
    selected: int = 0
    generated: int = 0
    skipped: int = 0
    failed: int = 0
    artifacts: list[AgentArtifactResult] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)
    elapsed_sec: float = 0.0
    stopped: bool = False
    stop_reason: str = ""
