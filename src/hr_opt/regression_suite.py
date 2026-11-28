"""Permanent regression suite (T11, SigmaLoop): every failure a promotion fixed stays fixed.

When a candidate is promoted, each TRAIN key (scenario, seed) where the previous champion failed
and the promoted version converted is appended to `runs/regression_suite.jsonl`. Later
promotions evaluate their finalist on those keys (paired with the current champion) and reject
it if it loses more suite keys than it wins beyond `PromotionPolicy.regression_tolerance`.
Holdout keys never enter the suite (principle 4).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, Field

DEFAULT_SUITE_PATH = Path(__file__).resolve().parents[2] / "runs" / "regression_suite.jsonl"


def _now() -> datetime:
    return datetime.now(UTC)


class SuiteEntry(BaseModel):
    scenario_id: str
    seed: int
    fixed_by: str
    from_champion: str
    run_id: str = ""
    added_at: datetime = Field(default_factory=_now)

    @property
    def key(self) -> tuple[str, int]:
        return (self.scenario_id, self.seed)


def read_suite(path: Path = DEFAULT_SUITE_PATH) -> list[SuiteEntry]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [SuiteEntry.model_validate_json(line) for line in lines if line.strip()]


def suite_keys(path: Path = DEFAULT_SUITE_PATH) -> list[tuple[str, int]]:
    """Unique keys of the suite, sorted."""
    return sorted({e.key for e in read_suite(path)})


def add_fixed_keys(
    path: Path,
    keys: Iterable[tuple[str, int]],
    fixed_by: str,
    from_champion: str,
    run_id: str = "",
) -> list[SuiteEntry]:
    """Append keys not already in the suite (append-only, never rewrites). Returns new entries."""
    known = set(suite_keys(path))
    new = [
        SuiteEntry(
            scenario_id=sid,
            seed=seed,
            fixed_by=fixed_by,
            from_champion=from_champion,
            run_id=run_id,
        )
        for sid, seed in sorted(set(keys))
        if (sid, seed) not in known
    ]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            for e in new:
                f.write(e.model_dump_json() + "\n")
    return new
