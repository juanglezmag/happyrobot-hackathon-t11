"""Export the coach's records as two flat JSON files for the run tracker page.

  runs/tracker/tracker_runs.json   one row per run   (baseline, then each iteration side)
  runs/tracker/tracker_calls.json  one row per call  (run x buyer)

Sources: the scorer baseline (runs/baseline_public_*.json), the per-iteration evidence the loop
dumps (runs/evidence/it<N>-champion|candidate.json) and the decision log (runs/history.jsonl).
Run: uv run python -m hr_opt.coach.tracker
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from hr_opt.coach.evidence import holdout_labels, load_synthetic

ROOT = Path(__file__).resolve().parents[3]
RUNS = ROOT / "runs"
OUT = RUNS / "tracker"


def _history() -> dict[int, dict]:
    out: dict[int, dict] = {}
    p = RUNS / "history.jsonl"
    if p.exists():
        for line in p.read_text().splitlines():
            e = json.loads(line)
            if e.get("decision"):
                out[e["iteration"]] = e
    return out


def build() -> tuple[list[dict], list[dict]]:
    ceilings = {s.id: s.ceiling for s in load_synthetic()}
    runs: list[dict] = []
    calls: list[dict] = []

    base = sorted(RUNS.glob("baseline_public_*.json"))
    if base:
        data = json.loads(base[-1].read_text())
        held = holdout_labels(sorted(b["buyer"] for b in data["buyers"]), 8)
        for b in data["buyers"]:
            ceilings.setdefault(b["buyer"], b["ceiling_eur"])
        runs.append(
            {
                "run": "baseline",
                "label": "Baseline",
                "order": 0,
                "iteration": 0,
                "side": "scorer",
                "decision": "starting agent",
                "reason": data.get("source", ""),
                "at": "2026-11-28 09:17",
            }
        )
        for b in data["buyers"]:
            calls.append(
                {
                    "run": "baseline",
                    "buyer": b["buyer"],
                    "split": "holdout" if b["buyer"] in held else "train",
                    "eur": b["baseline_eur"],
                    "revenue": b["baseline_eur"],
                    "ceiling": b["ceiling_eur"],
                    "ordered": b["baseline_eur"] > 0,
                    "plan": "",
                    "extras": "",
                    "discount": None,
                    "violations": "",
                    "run_id": b["run_id"],
                }
            )

    hist = _history()
    for f in sorted(
        RUNS.glob("evidence/it*-*.json"),
        key=lambda p: (int(re.search(r"it(\d+)", p.name).group(1)), p.name),
    ):
        m = re.match(r"it(\d+)-(.+)\.json", f.name)
        it, side = int(m.group(1)), m.group(2)
        if side.startswith("diag"):
            continue
        run = f"it{it}-{side}"
        h = hist.get(it, {})
        dec = h.get("decision") or {}
        runs.append(
            {
                "run": run,
                "label": f"Iteration {it} · {side}",
                "order": it * 10 + (1 if side == "champion" else 2),
                "iteration": it,
                "side": side,
                "decision": dec.get("kind", "running")
                if side == "candidate"
                else "re-measured champion",
                "reason": dec.get("reason", "")
                if side == "candidate"
                else "fresh copy of development, same run as the candidate",
                "at": (dec.get("decided_at") or "")[:16].replace("T", " "),
            }
        )
        ev = json.loads(f.read_text())
        orders = {o["buyer"] + "|" + o.get("run_id", ""): o for o in ev["outcomes"]}
        for s in ev["scored"]:
            o = orders.get(s["label"] + "|" + s["run_id"], {})
            order = o.get("order") or {}
            calls.append(
                {
                    "run": run,
                    "buyer": s["label"],
                    "split": s["split"],
                    "eur": s["eur"],
                    "revenue": s["revenue"],
                    "ceiling": ceilings.get(s["label"]),
                    "ordered": bool(order),
                    "plan": order.get("plan_id", ""),
                    "extras": ",".join(order.get("extra_ids", [])),
                    "discount": order.get("discount_pct") if order else None,
                    "violations": ",".join(s["violations"]),
                    "run_id": s["run_id"],
                }
            )
    return runs, calls


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--running", type=int, help="iteration currently running (shown as a tab)")
    args = ap.parse_args()
    runs, calls = build()
    if args.running and not any(r["iteration"] == args.running for r in runs):
        runs.append(
            {
                "run": f"it{args.running}-candidate",
                "label": f"Iteration {args.running} · candidate",
                "order": args.running * 10 + 2,
                "iteration": args.running,
                "side": "candidate",
                "decision": "running",
                "reason": "evaluation in progress on the platform",
                "at": "",
            }
        )
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "tracker_runs.json").write_text(json.dumps(runs, indent=1, ensure_ascii=False))
    (OUT / "tracker_calls.json").write_text(json.dumps(calls, indent=1, ensure_ascii=False))
    print(f"{len(runs)} runs, {len(calls)} calls -> {OUT}")


if __name__ == "__main__":
    main()
