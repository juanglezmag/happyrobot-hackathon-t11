"""Measure one prompt on the full bench without changing anything: fork a `coach/measure-*` copy of
a branch, add the synthetic buyers, run every buyer `repeats` times, save the evidence.

  uv run hr-opt evals measure --source zz-scorer-public-20261128-091730 --label start

Used for reference points in the eval tracker (e.g. the original starting agent on all 50 buyers).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from hr_opt.coach.ab import resolve_branch
from hr_opt.coach.evidence import core_metrics

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "runs" / "evals"


def measure(platform: Any, source: str, label: str, repeats: int = 2, recover: str | None = None) -> dict:
    """Measure `source` on the full bench. With `recover` (a `coach/measure-*` branch name), collect
    the finished runs already on that branch instead of running anything again."""
    from hr_opt.coach.evidence import build_bench, load_synthetic, score
    from hr_opt.coach.loop import CoachConfig, ensure_synthetic, evaluate

    if recover:
        bid = resolve_branch(platform, recover)
        bench = build_bench(platform.tests(bid), load_synthetic())
        by = {b.label: b for b in bench}
        outcomes = platform.collect(bid, [(b.label, b.test_id) for b in bench], repeats)
        scored = [score(o, by[o.buyer]) for o in outcomes]
    else:
        src = resolve_branch(platform, source)
        bid = platform.fork(src, f"coach/measure-{label}-{datetime.now():%Y%m%d-%H%M%S}")
        ensure_synthetic(platform, bid)
        _, outcomes, scored = evaluate(platform, bid, CoachConfig(repeats=repeats))
    rec = {"label": label, "source": source, "branch": bid, "repeats": repeats,
           "at": datetime.now().isoformat(timespec="seconds"),
           "metrics": core_metrics(scored),
           "outcomes": [o.model_dump() for o in outcomes], "scored": [asdict(s) for s in scored]}
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"measure-{label}.json"
    path.write_text(json.dumps(rec, indent=1, ensure_ascii=False))
    rec["path"] = str(path)
    return rec
