"""Data contracts shared by every component. Change them deliberately."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


def _now() -> datetime:
    return datetime.now(UTC)


class AgentVersion(BaseModel):
    """An immutable snapshot of the agent configuration under test."""

    id: str
    parent_id: str | None = None
    prompt: str
    config: dict = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)
    note: str = ""


class Scenario(BaseModel):
    """A simulated buyer. `hidden_goal` is never shown to the optimizer, only to the simulator."""

    id: str
    persona: str
    hidden_goal: str
    split: Literal["train", "holdout"] = "train"
    tags: list[str] = Field(default_factory=list)


class Turn(BaseModel):
    role: Literal["agent", "buyer"]
    text: str


class Trace(BaseModel):
    """One conversation between one agent version and one scenario under one seed."""

    version_id: str
    scenario_id: str
    seed: int
    turns: list[Turn] = Field(default_factory=list)
    converted: bool
    guardrail_violations: list[str] = Field(default_factory=list)
    meta: dict = Field(default_factory=dict)

    @property
    def key(self) -> tuple[str, int]:
        """Pairing key: same scenario + same seed across versions."""
        return (self.scenario_id, self.seed)


class EvalResult(BaseModel):
    version_id: str
    traces: list[Trace]

    @property
    def n(self) -> int:
        return len(self.traces)

    @property
    def conversion_rate(self) -> float:
        return sum(t.converted for t in self.traces) / self.n if self.traces else 0.0

    @property
    def violation_count(self) -> int:
        return sum(len(t.guardrail_violations) for t in self.traces)

    def by_key(self) -> dict[tuple[str, int], Trace]:
        return {t.key: t for t in self.traces}


class Hypothesis(BaseModel):
    """What Claude believes is wrong and the change it proposes. Explanation is a deliverable."""

    id: str
    diagnosis: str
    change: str
    expected_effect: str
    evidence_trace_keys: list[tuple[str, int]] = Field(default_factory=list)
    # T14d (all optional: old history entries and brains that do not fill them stay valid).
    # `pattern`, `kpi`, `share_of_failures`, `lift` and the evidence keys are computed by code from
    # the failure profile ("locked"); the Brain only writes the wording.
    pattern: str | None = None  # a FAILURE_PATTERNS id
    trigger: str = ""  # when the rule applies, in terms of a buyer signal
    when_not_to_use: str = ""
    kpi: str = ""  # profile metric the rule should move
    share_of_failures: float | None = None
    lift: float | None = None
    tags: list[str] = Field(default_factory=list)  # e.g. "rule_present_not_followed"


class DecisionKind(StrEnum):
    PROMOTE = "promote"
    REJECT = "reject"
    ROLLBACK = "rollback"


class Decision(BaseModel):
    """Deterministic outcome of comparing a candidate against the current champion."""

    kind: DecisionKind
    champion_id: str
    candidate_id: str
    hypothesis_id: str | None = None
    reason: str
    stats: dict = Field(default_factory=dict)
    decided_at: datetime = Field(default_factory=_now)
