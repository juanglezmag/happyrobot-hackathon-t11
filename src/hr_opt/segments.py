"""Per-segment deltas (T13d): where does a candidate do worse than the champion?

A global win can hide a segment that gets worse (T8: "do not close early" lifted the sales of
needy buyers but sank the friendly buyer, 45% -> 15%). Here a *segment* is one train scenario.
`per_scenario` is computed on the same paired, non-errored keys as the McNemar counts and is
stored in `Decision.stats["per_scenario"]` (TRAIN only: the holdout is never broken down, so no
per-segment holdout information can reach the Brain).

Selection hygiene: the per-decision `per_scenario` stats come from promotion seeds and are for
the human report only. The Brain's lost-segment evidence is computed by the loop from PROFILE-seed
evaluations (disjoint from promotion seeds) with these same helpers.

The Brain receives the segments that worsened by more than `SEGMENT_DROP` as ids and tags only,
never personas or hidden goals (same rule as the rest of the optimizer).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from hr_opt.contracts import EvalResult

SEGMENT_DROP = 0.10  # a segment that loses more than 10 conversion points is flagged


def per_scenario(champion: EvalResult, candidate: EvalResult) -> dict[str, dict[str, Any]]:
    """{scenario_id: {"champion": rate, "candidate": rate, "n": paired keys}} on paired keys."""
    bk, ck = champion.by_key(), candidate.by_key()
    acc: dict[str, list[int]] = {}  # sid -> [n, champion sales, candidate sales]
    for key, bt in bk.items():
        ct = ck.get(key)
        if ct is None or bt.meta.get("error") or ct.meta.get("error"):
            continue
        a = acc.setdefault(key[0], [0, 0, 0])
        a[0] += 1
        a[1] += bt.converted
        a[2] += ct.converted
    return {
        sid: {"champion": a[1] / a[0], "candidate": a[2] / a[0], "n": a[0]}
        for sid, a in sorted(acc.items())
    }


def worsened(
    segments: Mapping[str, Mapping[str, Any]] | None, drop: float = SEGMENT_DROP
) -> list[tuple[str, float, float]]:
    """(scenario_id, champion rate, candidate rate) of segments that lose more than `drop`,
    worst first."""
    out = [
        (sid, float(s["champion"]), float(s["candidate"]))
        for sid, s in (segments or {}).items()
        if float(s["candidate"]) - float(s["champion"]) < -drop - 1e-9
    ]
    return sorted(out, key=lambda t: t[2] - t[1])
