"""Trace persistence (T11): every evaluated trace is kept so decisions can be replayed.

`RecordingPlatform` wraps any `AgentPlatform` and, transparently, appends every trace returned by
`run_eval` to `<traces_dir>/<version_id>.jsonl` (append-only). It returns the inner result
untouched, so promotion sees exactly the traces it saw before.

Each line is a `TraceRecord{recorded_at, trace}`: the raw trace as the platform returned it
(before rails), so a replay can re-apply different rules. `recorded_at` lets a replay pick, for a
(version, scenario, seed) evaluated more than once (e.g. a champion re-evaluated in a later
iteration, or ids reused by a fresh mock process), the trace a given decision actually used: the
latest one recorded at or before that decision.

The first time a version is evaluated, its snapshot (prompt + config) is appended to
`<traces_dir>/versions.jsonl`, for audit; the decision logic itself only needs the traces. If the
snapshot cannot be fetched, a warning is logged and the traces are still written.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from hr_opt.contracts import AgentVersion, EvalResult, Scenario, Trace
from hr_opt.platform import AgentPlatform

log = logging.getLogger(__name__)

DEFAULT_TRACES_DIR = Path(__file__).resolve().parents[2] / "runs" / "traces"
VERSIONS_FILE = "versions.jsonl"


def _now() -> datetime:
    return datetime.now(UTC)


class TraceRecord(BaseModel):
    recorded_at: datetime = Field(default_factory=_now)
    trace: Trace


class VersionRecord(BaseModel):
    recorded_at: datetime = Field(default_factory=_now)
    version: AgentVersion


def _safe_name(version_id: str) -> str:
    """Version ids become file names; keep them inside `traces_dir`."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in version_id) or "_"


def traces_file(traces_dir: Path, version_id: str) -> Path:
    return traces_dir / f"{_safe_name(version_id)}.jsonl"


class RecordingPlatform:
    """Delegates everything to `inner`; persists every `run_eval` trace (append-only).

    Like `CountingPlatform`, attribute access falls through to the inner platform, so signature
    inspection (e.g. `create_candidate(..., config=)`) sees the real methods.
    """

    def __init__(self, inner: AgentPlatform, traces_dir: Path = DEFAULT_TRACES_DIR) -> None:
        self.inner = inner
        self.traces_dir = Path(traces_dir)
        self._versions_seen: set[str] = set()

    def run_eval(
        self, version_id: str, scenarios: Sequence[Scenario], seeds: Sequence[int]
    ) -> EvalResult:
        result = self.inner.run_eval(version_id, scenarios, seeds)
        self.traces_dir.mkdir(parents=True, exist_ok=True)
        self._record_version(version_id)
        now = _now()
        with traces_file(self.traces_dir, version_id).open("a", encoding="utf-8") as f:
            for t in result.traces:
                f.write(TraceRecord(recorded_at=now, trace=t).model_dump_json() + "\n")
        return result

    def _record_version(self, version_id: str) -> None:
        if version_id in self._versions_seen:
            return
        self._versions_seen.add(version_id)
        try:
            rec = VersionRecord(version=self.inner.get_version(version_id))
        except Exception as e:  # never lose traces because a snapshot could not be fetched
            log.warning("could not snapshot version %s for replay audit: %r", version_id, e)
            return
        with (self.traces_dir / VERSIONS_FILE).open("a", encoding="utf-8") as f:
            f.write(rec.model_dump_json() + "\n")

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def read_trace_records(traces_dir: Path, version_id: str) -> list[TraceRecord]:
    path = traces_file(traces_dir, version_id)
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [TraceRecord.model_validate_json(line) for line in lines if line.strip()]
