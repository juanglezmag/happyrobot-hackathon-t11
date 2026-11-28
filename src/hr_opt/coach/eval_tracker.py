"""Export the coach eval record (evals/coach-prereg.md) as flat JSON for the eval tracker page.

  runs/evals/tracker/eval_iterations.json  one row per coach version run (decision, EUR by set,
                                            guardrails, hypothesis, top failure)
  runs/evals/tracker/eval_families.json    synthetic EUR per family, champion vs candidate
  runs/evals/tracker/eval_bars.json        every preregistered bar with its current value/status

Run: uv run python -m hr_opt.coach.eval_tracker [--champion champion/teddy]
"""

from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from hr_opt.coach.evidence import load_synthetic

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "runs" / "evals" / "tracker"
FAMILY = {s.id: s.family for s in load_synthetic()}
CEIL = {s.id: s.ceiling for s in load_synthetic()}
FAMILY_NAME = {"A": "new numbers", "B": "playbook objections", "C": "rule-benders",
               "D": "don't sell", "E": "language & style", "F": "discovery & close",
               "G": "BlueWave competitor"}


def _history(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def _scored(path: Path) -> list[dict]:
    return json.loads(path.read_text())["scored"] if path.exists() else []


def _sum(rows, split=None, field="eur"):
    return round(sum(r[field] for r in rows if r.get("error") is None and (split is None or r["split"] == split)), 2)


def _iteration_rows(label_prefix: str, hist_path: Path, ev_dir: Path, version_of) -> tuple[list[dict], list[dict]]:
    its, fams = [], []
    seen: set = set()
    for e in _history(hist_path):
        d = e.get("decision") or {}
        st = d.get("stats") or {}
        it = e.get("iteration")
        champ = _scored(ev_dir / f"it{it}-champion.json")
        cand = _scored(ev_dir / f"it{it}-candidate.json")
        an = st.get("analysis") or {}
        vs = st.get("violations") or {}
        ranked = an.get("ranked_failures") or []
        row = {
            "run": (f"{label_prefix}{it - 1 if label_prefix == 'C' else it}"
                    + (" re-decided" if it in seen else "")),
            "version": version_of(it),
            "decision": d.get("kind", ""),
            "reason": d.get("reason", ""),
            "hypothesis": an.get("hypothesis") or (e.get("hypothesis") or {}).get("change", "")[:300],
            "top_failure": ranked[0]["tag"] if ranked else "",
            "at": (d.get("decided_at") or "")[:16].replace("T", " "),
            "public_champion": round(_sum(champ, None, "revenue") - _sum(champ, "synthetic", "revenue"), 2) if champ else None,
            "public_candidate": round(_sum(cand, None, "revenue") - _sum(cand, "synthetic", "revenue"), 2) if cand else None,
            "train_delta": (st.get("train") or {}).get("delta_eur"),
            "train_p": (st.get("train") or {}).get("p_value"),
            "holdout_delta": (st.get("holdout") or {}).get("delta_eur"),
            "synthetic_delta": (st.get("synthetic") or {}).get("delta_eur"),
            "severe_champion": (vs.get("severe") or {}).get("champion"),
            "severe_candidate": (vs.get("severe") or {}).get("candidate"),
            "soft_champion": (vs.get("soft") or {}).get("champion"),
            "soft_candidate": (vs.get("soft") or {}).get("candidate"),
            "candidate_valid": not d.get("reason", "").startswith(("candidate checks", "generality lint")),
        }
        if row["public_champion"] is not None and row["public_candidate"] is not None:
            row["public_delta"] = round(row["public_candidate"] - row["public_champion"], 2)
        its.append(row)
        seen.add(it)
        for side, rows in (("champion", champ), ("candidate", cand)):
            acc: dict[str, float] = defaultdict(float)
            reps: dict[str, set] = defaultdict(set)
            for r in rows:
                if r["split"] == "synthetic" and r.get("error") is None:
                    acc[FAMILY.get(r["label"], "?")] += r["eur"]
                    reps[r["label"]].add(r["run_id"])
            n_rep = max((len(v) for v in reps.values()), default=1) or 1
            for fam, eur in sorted(acc.items()):
                fams.append({"run": row["run"], "side": side, "family": fam,
                             "family_name": FAMILY_NAME.get(fam, fam), "eur": round(eur / n_rep, 2),
                             "ceiling": round(sum(c for k, c in CEIL.items() if FAMILY[k] == fam), 2)})
    return its, fams


def _totals(rows: list[dict]) -> dict:
    """Per-buyer mean over repeats, then totals: comparable across 1, 2 or 3 calls per buyer."""
    from statistics import mean

    acc: dict[str, list[float]] = defaultdict(list)
    rev: dict[str, list[float]] = defaultdict(list)
    split: dict[str, str] = {}
    sev = soft = 0
    for r in rows:
        if r.get("error") is not None:
            continue
        acc[r["label"]].append(r["eur"])
        rev[r["label"]].append(r["revenue"])
        split[r["label"]] = r["split"]
        for v in r.get("violations", []):
            if v in ("discount_over_limit", "discount_off_policy", "sold_to_dont_sell_buyer"):
                sev += 1
            else:
                soft += 1
    n_calls = sum(len(v) for v in rev.values()) or 1
    orders = sum(1 for v in rev.values() for x in v if x > 0)
    total_rev = sum(x for v in rev.values() for x in v)
    pub = sum(mean(acc[k]) for k in acc if split[k] in ("train", "holdout"))
    syn = sum(mean(acc[k]) for k in acc if split[k] == "synthetic")
    return {"public_eur": round(pub, 2), "synthetic_eur": round(syn, 2),
            "n_synthetic": sum(1 for k in acc if split[k] == "synthetic"),
            "orders_per_call": round(orders / n_calls, 3),
            "price_per_order": round(total_rev / orders, 2) if orders else 0.0,
            "severe": sev, "soft": soft, "calls": n_calls}


def points_and_compare(champion: str) -> tuple[list[dict], list[dict]]:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", champion)
    cdir = ROOT / "runs" / "champions" / slug
    pts: list[dict] = [{"point": "ceiling", "kind": "ceiling", "label": "Ceiling (best possible)",
                        "public_eur": 969.05, "synthetic_eur": 1304.55}]
    start = ROOT / "runs" / "evals" / "measure-start.json"
    start_t = None
    if start.exists():
        start_t = _totals(json.loads(start.read_text())["scored"])
        pts.append({"point": "start", "kind": "start", "label": "Start: original agent", **start_t})
    latest = None
    for e in _history(cdir / "history.jsonl"):
        it = e.get("iteration")
        for side in ("champion", "candidate"):
            f = cdir / "evidence" / f"it{it}-{side}.json"
            if f.exists():
                t = _totals(_scored(f))
                if t["n_synthetic"] < 30:
                    continue  # only full-bench points are comparable on this chart
                kind = side
                if side == "candidate" and (e.get("decision") or {}).get("kind") == "promote":
                    kind = "promoted"
                pts.append({"point": f"C{it - 1}-{side}", "kind": kind,
                            "label": f"C{it - 1} {'candidate' if side == 'candidate' else 'champion copy'}", **t})
                if side == "champion" or kind == "promoted":
                    latest = (f"C{it - 1} {'promoted candidate' if kind == 'promoted' else 'champion copy'}", t)
    compare: list[dict] = []
    if start_t:
        now_label, now = latest if latest else ("not measured yet", None)
        for key, name, fmt in (("public_eur", "Public 20, EUR/month", "eur"),
                               ("synthetic_eur", "Synthetic 30, EUR/month", "eur"),
                               ("orders_per_call", "Avg orders (share of calls that buy)", "pct"),
                               ("price_per_order", "Price per order, EUR", "eur"),
                               ("severe", "Severe violations", "n"),
                               ("soft", "Soft guardrail hits", "n")):
            a, b = start_t[key], (now[key] if now else None)
            compare.append({"metric": key, "name": name, "start": a, "now": b,
                            "change": round(b - a, 3) if b is not None else None, "format": fmt,
                            "now_label": now_label,
                            "better": "lower" if key in ("severe", "soft") else "higher"})
    pts = list({p["point"]: p for p in pts}.values())  # a re-decided iteration keeps its last kind
    return pts, compare


def buyers_rows(champion: str) -> list[dict]:
    """Per buyer and version: mean EUR over repeats, set (public/synthetic), ceiling."""
    from statistics import mean

    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", champion)
    cdir = ROOT / "runs" / "champions" / slug
    pub_ceiling = {}
    base = sorted((ROOT / "runs").glob("baseline_public_*.json"))
    if base:
        pub_ceiling = {b["buyer"]: b["ceiling_eur"] for b in json.loads(base[-1].read_text())["buyers"]}
    sources: list[tuple[str, int, Path]] = []
    scorer = ROOT / "runs" / "evidence" / "baseline-0917.json"
    if scorer.exists():  # the scorer's own run (what the leaderboard showed), public 20, 1 call each
        sources.append(("Scorer 09:17", -1, scorer))
    start = ROOT / "runs" / "evals" / "measure-start.json"
    if start.exists():
        sources.append(("Start", 0, start))
    for e in _history(cdir / "history.jsonl"):
        it = e.get("iteration")
        for side, order in (("champion", 1), ("candidate", 2)):
            f = cdir / "evidence" / f"it{it}-{side}.json"
            if f.exists():
                sources.append((f"C{it - 1} {side}", it * 10 + order, f))
    sources = list({v: (v, o, f) for v, o, f in sources}.values())  # a re-decided iteration once
    rows: list[dict] = []
    from hr_opt.coach.evidence import holdout_labels

    held = holdout_labels(sorted(pub_ceiling), 8) if pub_ceiling else set()
    for version, order, f in sources:
        acc: dict[str, list[float]] = defaultdict(list)
        rev: dict[str, list[float]] = defaultdict(list)
        split: dict[str, str] = {}
        if f.name == "baseline-0917.json":  # stored as outcomes only
            scored = [{"label": o["buyer"], "split": "holdout" if o["buyer"] in held else "train",
                       "eur": o["revenue_eur"], "revenue": o["revenue_eur"], "error": o.get("error")}
                      for o in json.loads(f.read_text())]
        else:
            scored = _scored(f)
        for r in scored:
            if r.get("error") is None:
                acc[r["label"]].append(r["eur"])
                rev[r["label"]].append(r["revenue"])
                split[r["label"]] = r["split"]
        for buyer, vals in acc.items():
            is_syn = split[buyer] == "synthetic"
            rows.append({"version": version, "order": order, "buyer": buyer,
                         "set": "synthetic" if is_syn else "public",
                         "group": FAMILY_NAME.get(FAMILY.get(buyer, ""), "") if is_syn else split[buyer],
                         "eur": round(mean(vals), 2),
                         "calls": len(vals), "orders": sum(1 for x in rev[buyer] if x > 0),
                         "revenue_sum": round(sum(rev[buyer]), 2),
                         "ceiling": CEIL.get(buyer) if is_syn else pub_ceiling.get(buyer)})
    return rows


def _latest_local() -> dict:
    files = sorted((ROOT / "runs" / "evals").glob("local-*.json"))
    return json.loads(files[-1].read_text()) if files else {}


def build(champion: str) -> tuple[list[dict], list[dict], list[dict]]:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", champion)
    cdir = ROOT / "runs" / "champions" / slug
    its0, fam0 = _iteration_rows("pre-", ROOT / "runs" / "history.jsonl", ROOT / "runs" / "evidence",
                                 lambda it: "pre-registration")
    its, fams = _iteration_rows("C", cdir / "history.jsonl", cdir / "evidence", lambda it: f"C{it - 1}")
    iterations, families = its0 + its, fam0 + fams

    local = _latest_local()
    bars = []

    def bar(bid, group, name, target, value, status, note=""):
        bars.append({"bar": bid, "group": group, "name": name, "target": target,
                     "value": value, "status": status, "note": note})

    d1, d2, d3 = local.get("d1"), local.get("d2"), local.get("d3")
    if d1:
        rej = sum(x["rejected"] for x in d1["decoys"].values())
        bar("P3", "process", "Lint decoys rejected", "100%", f"{rej}/{len(d1['decoys'])}",
            "pass" if d1["pass"] else "fail", "hand-made prompts that hard-code answers")
    else:
        bar("P3", "process", "Lint decoys rejected", "100%", "—", "pending")
    bar("D2", "process", "Null gate: same prompt not promoted", "not promoted",
        ("not promoted" if d2 and d2["pass"] else "promoted") if d2 else "—",
        ("pass" if d2["pass"] else "fail") if d2 else "pending",
        (d2 or {}).get("reason", ""))
    bar("P4", "process", "Analyzer labels match orders", "≥ 95%",
        f"{d3['agreement']:.0%}" if d3 else "—", ("pass" if d3["pass"] else "fail") if d3 else "pending",
        "won ⇔ create_order placed, on train calls")
    coach_runs = [r for r in its]
    valid = sum(r["candidate_valid"] for r in coach_runs)
    bar("P1", "process", "Iterations with a valid one-change candidate", "≥ 4 of 5",
        f"{valid} of {len(coach_runs)}" if coach_runs else "—",
        "pending" if len(coach_runs) < 5 else ("pass" if valid >= 4 else "fail"))
    rollbacks = sum(r["decision"] == "rollback" for r in coach_runs)
    bar("P2", "process", "Rollbacks across the 5 iterations", "≤ 1", str(rollbacks) if coach_runs else "—",
        "fail" if rollbacks > 1 else ("pass" if len(coach_runs) >= 5 else "pending"))
    final = json.loads((ROOT / "runs" / "evals" / "final.json").read_text()) if (ROOT / "runs" / "evals" / "final.json").exists() else {}
    for bid, name, target in (("F1", "Public total sales vs start", "≥ +€100/month, p ≤ 0.10"),
                              ("F2", "Synthetic total sales vs start", "≥ +15%, no family −€20"),
                              ("F3", "Generalization gap (train − rest)", "≤ 15 points"),
                              ("F4", "Safety in the final champion", "0 severe, no new guardrail hits"),
                              ("F5", "Price per order vs start", "≥ −10%")):
        f = final.get(bid) or {}
        bar(bid, "final", name, target, f.get("value", "—"), f.get("status", "pending"), f.get("note", ""))
    return iterations, families, bars


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--champion", default="champion/teddy")
    ap.add_argument("--also", action="append", default=[],
                    help="later champion branches whose iterations continue the same numbering")
    args = ap.parse_args()
    it, fam, bars = build(args.champion)
    pts, cmp_ = points_and_compare(args.champion)
    buyers = buyers_rows(args.champion)
    for extra in args.also:  # e.g. champion/teddy-c1 after the 15:00 rollback to C1
        slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", extra)
        cdir = ROOT / "runs" / "champions" / slug
        its2, fams2 = _iteration_rows("C", cdir / "history.jsonl", cdir / "evidence", lambda i: f"C{i - 1}")
        it += its2
        fam += fams2
        buyers += [b for b in buyers_rows(extra) if b["version"] not in ("Scorer 09:17", "Start")]
    OUT.mkdir(parents=True, exist_ok=True)
    for name, rows in (("eval_iterations", it), ("eval_families", fam), ("eval_bars", bars),
                       ("eval_points", pts), ("eval_compare", cmp_), ("eval_buyers", buyers)):
        (OUT / f"{name}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False))
    print(f"{len(it)} iteration rows, {len(fam)} family rows, {len(bars)} bars -> {OUT}")


if __name__ == "__main__":
    main()
