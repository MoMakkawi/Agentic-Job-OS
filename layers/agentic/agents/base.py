"""Base contract for agentic layer agents."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from layers.agentic.models import AgentArtifactResult, AgentContext, AgentTaskType


class BaseAgent(ABC):
    """Abstract base class for every task agent (motivation letters, future CV tailoring)."""

    task_type: AgentTaskType

    @abstractmethod
    def run(
        self,
        ctx: AgentContext,
        *,
        output_dir: Optional[str | Path] = None,
        render: bool = True,
    ) -> AgentArtifactResult:
        """Execute the agent workflow for a single job offer context."""
