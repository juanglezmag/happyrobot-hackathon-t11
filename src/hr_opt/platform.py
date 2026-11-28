"""The only stable interface to the agent platform. HappyRobot plugs in behind this."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from hr_opt.contracts import AgentVersion, EvalResult, Scenario


@runtime_checkable
class AgentPlatform(Protocol):
    def get_version(self, version_id: str | None = None) -> AgentVersion:
        """Return a version; `None` means the currently deployed (champion) version."""
        ...

    def create_candidate(self, parent_id: str, prompt: str, note: str = "") -> AgentVersion:
        """Create a new, not-yet-deployed version derived from `parent_id`."""
        ...

    def run_eval(
        self, version_id: str, scenarios: Sequence[Scenario], seeds: Sequence[int]
    ) -> EvalResult:
        """Run every scenario x seed. Same (scenario, seed) must be reproducible across versions."""
        ...

    def promote(self, version_id: str) -> None:
        """Make `version_id` the deployed champion."""
        ...

    def rollback(self, version_id: str) -> None:
        """Restore a previous champion."""
        ...
