"""Append-only decision log (`runs/history.jsonl`). The report is generated from this file."""

from __future__ import annotations

import difflib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, model_validator

from hr_opt.contracts import Decision, Hypothesis
from hr_opt.platform import AgentPlatform

DEFAULT_HISTORY_PATH = Path(__file__).resolve().parents[2] / "runs" / "history.jsonl"


class HistoryEntry(BaseModel):
    """One line of history. `event="decision"` requires a Decision; other events (e.g. the
    `calibration` events of T1b) carry their payload in `data`."""

    event: str = "decision"
    decision: Decision | None = None
    hypothesis: Hypothesis | None = None
    diff: str = ""
    iteration: int = 0
    data: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def _decision_events_need_a_decision(self) -> HistoryEntry:
        if self.event == "decision" and self.decision is None:
            raise ValueError("event='decision' requires a decision")
        return self


def prompt_diff(old: str, new: str, old_name: str = "champion", new_name: str = "candidate") -> str:
    """Unified diff between two prompts (line based)."""
    return "\n".join(
        difflib.unified_diff(
            old.splitlines(), new.splitlines(), fromfile=old_name, tofile=new_name, lineterm=""
        )
    )


def append_history(entry: HistoryEntry, path: Path = DEFAULT_HISTORY_PATH) -> None:
    """Append one entry as a JSON line. Never rewrites existing lines."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(entry.model_dump_json() + "\n")


def read_history(path: Path = DEFAULT_HISTORY_PATH) -> list[HistoryEntry]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [HistoryEntry.model_validate_json(line) for line in lines if line.strip()]


def entries_for_decisions(
    platform: AgentPlatform,
    decisions: Sequence[Decision],
    iteration: int,
    hypotheses: Mapping[str, Hypothesis] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> list[HistoryEntry]:
    """Build entries with the champion -> candidate prompt diff. `hypotheses` is keyed by
    candidate id (same mapping passed to `run_promotion`). `extra` (e.g. a loop `run_id`) is
    copied into each entry's `data`."""
    hypotheses = hypotheses or {}
    return [
        HistoryEntry(
            decision=d,
            hypothesis=hypotheses.get(d.candidate_id),
            diff=prompt_diff(
                platform.get_version(d.champion_id).prompt,
                platform.get_version(d.candidate_id).prompt,
            ),
            iteration=iteration,
            data=dict(extra or {}),
        )
        for d in decisions
    ]


def log_decisions(
    platform: AgentPlatform,
    decisions: Sequence[Decision],
    iteration: int,
    hypotheses: Mapping[str, Hypothesis] | None = None,
    path: Path = DEFAULT_HISTORY_PATH,
    extra: Mapping[str, Any] | None = None,
) -> list[HistoryEntry]:
    """Build and append one entry per decision; returns the entries written."""
    entries = entries_for_decisions(platform, decisions, iteration, hypotheses, extra)
    for e in entries:
        append_history(e, path)
    return entries
