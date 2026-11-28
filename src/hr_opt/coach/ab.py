"""A/B two HappyRobot branches (e.g. two teammates' champions) on the same buyers, same time.

  uv run hr-opt ab --a champion/teddy --b champion/juan --repeats 2

Read-only on both branches unless `--synthetic` is given (that adds the SYN-xxx bench tests to a
branch that lacks them). Never deploys anything. Results go to runs/ab/<stamp>-<a>-vs-<b>.json.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from hr_opt.coach.evidence import build_bench, core_metrics, load_synthetic, paired_eur, per_buyer, score

ROOT = Path(__file__).resolve().parents[3]
AB_DIR = ROOT / "runs" / "ab"


def resolve_branch(platform: Any, name_or_id: str) -> str:
    for b in platform.branches():
        if name_or_id in (b.get("name"), b.get("id")):
            return b["id"]
    names = ", ".join(sorted(b.get("name", "") for b in platform.branches()))
    raise SystemExit(f"no HappyRobot branch named {name_or_id!r}. Branches: {names}")


def _eval(platform: Any, branch_id: str, repeats: int, synthetic: bool):
    if synthetic:
        from hr_opt.coach.loop import ensure_synthetic

        ensure_synthetic(platform, branch_id)
    bench = build_bench(platform.tests(branch_id), load_synthetic() if synthetic else [])
    by = {b.label: b for b in bench}
    outs = platform.run_tests(branch_id, [(b.label, b.test_id) for b in bench], repeats=repeats)
    return [score(o, by[o.buyer]) for o in outs]


def run_ab(platform: Any, a: str, b: str, repeats: int = 2, synthetic: bool = False) -> dict:
    ida, idb = resolve_branch(platform, a), resolve_branch(platform, b)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(_eval, platform, ida, repeats, synthetic)
        fb = pool.submit(_eval, platform, idb, repeats, synthetic)
        sa, sb = fa.result(), fb.result()
    result: dict = {"a": a, "b": b, "repeats": repeats,
                    "metrics": {"a": core_metrics(sa), "b": core_metrics(sb)}, "paired": {}}
    for split in ("train", "holdout", "synthetic"):
        pa = per_buyer([s for s in sa if s.split == split])
        pb = per_buyer([s for s in sb if s.split == split])
        if pa and pb:
            result["paired"][split] = paired_eur(pa, pb).as_dict()  # "candidate" = b
    pub_a = per_buyer([s for s in sa if s.split in ("train", "holdout")])
    pub_b = per_buyer([s for s in sb if s.split in ("train", "holdout")])
    result["paired"]["public"] = paired_eur(pub_a, pub_b).as_dict()
    result["calls"] = {"a": [asdict(s) for s in sa], "b": [asdict(s) for s in sb]}
    AB_DIR.mkdir(parents=True, exist_ok=True)
    slug = lambda s: re.sub(r"[^A-Za-z0-9_.-]+", "_", s)  # noqa: E731
    path = AB_DIR / f"{datetime.now():%Y%m%d-%H%M%S}-{slug(a)}-vs-{slug(b)}.json"
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    result["path"] = str(path)
    return result


def report(r: dict) -> str:
    ma, mb = r["metrics"]["a"], r["metrics"]["b"]
    lines = [f"A = {r['a']}   B = {r['b']}   ({r['repeats']} calls per buyer)", "",
             f"{'set':<10}{'orders A->B':>14}{'total sales A->B':>22}{'price/order A->B':>22}{'avg orders A->B':>20}"]
    for split in ("train", "holdout", "synthetic", "all"):
        x, y = ma.get(split), mb.get(split)
        if x and y:
            lines.append(
                f"{split:<10}{x['orders']:>6} -> {y['orders']:<5}"
                f"{x['total_sales']:>10.2f} -> {y['total_sales']:<9.2f}"
                f"{x['price_per_order']:>10.2f} -> {y['price_per_order']:<9.2f}"
                f"{x['avg_orders']:>9.2f} -> {y['avg_orders']:<6.2f}"
            )
    p = r["paired"]["public"]
    lines += ["", f"Public buyers, paired per buyer: B - A = {p['delta_eur']:+.2f} EUR "
                  f"(wins {p['wins']}, losses {p['losses']}, one-sided p = {p['p_value']})",
              f"Saved: {r['path']}"]
    return "\n".join(lines)
