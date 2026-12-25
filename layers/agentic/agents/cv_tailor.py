"""Placeholder agent for future LaTeX CV tailoring (deferred by user)."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from layers.agentic.agents.base import BaseAgent
from layers.agentic.models import AgentArtifactResult, AgentContext, AgentTaskType


class CVTailorAgent(BaseAgent):
    """Future agent that will tailor the candidate's LaTeX CV per job offer.

    Intended contract:
    - Read bilingual LaTeX source (`data/latex CVs/.../main.tex`).
    - Select/reorder bullet points strictly grounded in `cv_profile.yaml` and source `.tex`.
    - Emit a tailored `.tex` (and optionally compiled `.pdf`) under `config.cv_tailoring.output_dir`.
    """

    task_type = AgentTaskType.TAILORED_CV

    def run(
        self,
        ctx: AgentContext,
        *,
        output_dir: Optional[str | Path] = None,
        render: bool = True,
    ) -> AgentArtifactResult:
        raise NotImplementedError(
            "LaTeX CV tailoring is postponed for a future milestone. "
            "Use MotivationLetterAgent (`python main.py agent letter`) for now."
        )
