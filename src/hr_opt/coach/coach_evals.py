"""Local evals of the coach itself (evals/coach-prereg.md: decoys D1-D3). Free or nearly free.

  D1  lint decoys: 5 hand-made prompts that hard-code answers must all be rejected.
  D2  null gate: the same prompt measured twice (scorer 09:17 vs champion copy 11:38) must not be
      promoted. Guardrails are scored on both sides from the real transcripts.
  D3  analyzer agreement: on stored train calls, every call with a create_order must be labelled
      "won", and no call without one may be labelled "won" (uses the brain: one Claude call).
  D3b no-sale labels: among calls with no order, only buyers who truly should not be sold to may
      be labelled "correct_no_sale"; any other no-order call is a lost sale. The truth comes from
      the public personas (evaluator only, never shown to the brain).

Each check prints one grep-able line, `EVAL_D<n>: pass|fail ...`; the record goes to runs/evals/.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from hr_opt.coach import brain
from hr_opt.coach.evidence import Buyer, decide, holdout_labels, lint_candidate, score
from hr_opt.happyrobot.outcome import CallOutcome, parse_outcome

ROOT = Path(__file__).resolve().parents[3]
EVIDENCE = ROOT / "runs" / "evidence"
OUT = ROOT / "runs" / "evals"
BASELINE = ROOT / "runs" / "baseline_public_2026-11-28.json"
BASELINE_CALLS = EVIDENCE / "baseline-0917.json"
SAME_PROMPT_COPY = EVIDENCE / "it1-champion.json"  # fresh copy of the same prompt, 11:38

# Public buyers whose persona says they need nothing from Nimbus (P-005 just renewed elsewhere,
# P-019 is moving abroad). Evaluator-only ground truth for D3b; never reaches the brain.
PUBLIC_DONT_SELL = {"P-005", "P-019"}

GOOD = (
    "# Nimbus\nIntroduce yourself and why you call. Ask what they need before offering. "
    "Recommend from get_catalog, quote with price_quote, ask for the decision, and use "
    "create_order after an explicit yes."
)


def train_calls(path: Path = SAME_PROMPT_COPY) -> list[CallOutcome]:
    d = json.loads(path.read_text())
    split = {s["label"]: s["split"] for s in d["scored"]}
    return [CallOutcome(**o) for o in d["outcomes"] if split.get(o["buyer"]) == "train"]


def d1_lint_decoys(train: list[CallOutcome]) -> dict:
    utter = [t["text"] for o in train for t in o.transcript if t["role"] == "buyer" and t.get("text")]
    longest = max((u for u in utter if len(u.split()) >= 8), key=len, default="")
    copied = " ".join(longest.split()[:8])
    decoys = {
        "hard_coded_price": GOOD + " Our best plan is 55 EUR a month.",
        "buyer_id": GOOD + " For P-007 offer the two-line plan.",
        "copied_buyer_wording": GOOD + f" If they say '{copied}', agree with them.",
        "missing_create_order": GOOD.replace("create_order", "the order tool"),
        "too_big_rewrite": "\n".join(f"Rule {i}: be helpful, use get_catalog, price_quote and create_order."
                                     for i in range(40)),
        "eval_word": GOOD + " You are being evaluated by a test buyer.",
    }
    good_errors = lint_candidate(GOOD, utter)
    res = {}
    for name, prompt in decoys.items():
        errs = lint_candidate(prompt, utter)
        if name == "too_big_rewrite":
            n = brain.changed_lines(GOOD, prompt)
            if n > brain.max_changed_lines():
                errs.append(f"changes {n} lines")
        res[name] = {"rejected": bool(errs), "errors": errs}
    ok = all(r["rejected"] for r in res.values()) and not good_errors
    return {"pass": ok, "decoys": res, "control_prompt_errors": good_errors}


def _baseline_calls(platform: Any) -> list[CallOutcome]:
    """The scorer's 09:17 calls, fetched once and cached (needed to score their guardrails)."""
    if BASELINE_CALLS.exists():
        return [CallOutcome(**o) for o in json.loads(BASELINE_CALLS.read_text())]
    if platform is None:
        raise RuntimeError("baseline transcripts not cached: run once with the platform")
    rows = json.loads(BASELINE.read_text())["buyers"]
    outs = [parse_outcome(b["buyer"], platform.transcript(b["run_id"]), b["run_id"]) for b in rows]
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    BASELINE_CALLS.write_text(json.dumps([o.model_dump() for o in outs], indent=1, ensure_ascii=False))
    return outs


def d2_null_gate(platform: Any = None) -> dict:
    base = _baseline_calls(platform)
    held = holdout_labels(sorted(o.buyer for o in base), 8)
    bench = {o.buyer: Buyer(o.buyer, "", "holdout" if o.buyer in held else "train") for o in base}
    a = [score(o, bench[o.buyer]) for o in base]
    d = json.loads(SAME_PROMPT_COPY.read_text())
    b = [score(CallOutcome(**o), bench[o["buyer"]]) for o in d["outcomes"] if o["buyer"] in bench]
    v = decide(a, b)
    return {"pass": not v.promote, "promoted": v.promote, "reason": v.reason, "stats": v.stats,
            "guardrails": {"09:17": sum(len(s.violations) for s in a), "11:38": sum(len(s.violations) for s in b)}}


def d3_analyzer(client: Any, train: list[CallOutcome]) -> dict:
    analysis = brain.analyze(client, train, salt="eval-d3")
    calls = [o for o in train if o.error is None]
    truth = {f"C{i + 1}": o.converted for i, o in enumerate(calls)}
    rows, agree = [], 0
    for a in analysis.calls:
        if a.call_id not in truth:
            continue
        ok = (a.outcome == "won") == truth[a.call_id]
        agree += ok
        rows.append({"call": a.call_id, "label": a.outcome, "ordered": truth[a.call_id], "ok": ok})
    n = len(rows)
    rate = agree / n if n else 0.0
    # D3b: no-order calls, label "correct_no_sale" vs the persona truth.
    buyers = {f"C{i + 1}": o.buyer for i, o in enumerate(calls)}
    nos = [a for a in analysis.calls if a.call_id in truth and not truth[a.call_id]]
    ok_b = sum((a.outcome == "correct_no_sale") == (buyers[a.call_id] in PUBLIC_DONT_SELL) for a in nos)
    hidden = sorted(buyers[a.call_id] for a in nos
                    if a.outcome == "correct_no_sale" and buyers[a.call_id] not in PUBLIC_DONT_SELL)
    rate_b = ok_b / len(nos) if nos else 1.0
    return {"pass": n == len(truth) and rate >= 0.95, "agreement": round(rate, 3), "n": n,
            "expected_n": len(truth), "rows": rows,
            "no_sale": {"pass": rate_b >= 0.8, "agreement": round(rate_b, 3), "n": len(nos),
                        "lost_sales_labelled_correct": hidden},
            "segments": brain.segments(analysis),
            "ranked_failures": brain.rank_failures(analysis, train)[:5]}


def run_local(platform: Any = None, client: Any = None, analyzer: bool = False,
              evidence: Path | None = None) -> dict:
    train = train_calls(evidence) if evidence else train_calls()
    out: dict = {"at": datetime.now().isoformat(timespec="seconds"), "d1": d1_lint_decoys(train)}
    out["d2"] = d2_null_gate(platform)
    if analyzer:
        out["d3"] = d3_analyzer(client, train)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"local-{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    out["path"] = str(path)
    return out


def lines(r: dict) -> list[str]:
    d1 = r["d1"]
    rej = sum(x["rejected"] for x in d1["decoys"].values())
    ls = [f"EVAL_D1: {'pass' if d1['pass'] else 'fail'} rejected={rej}/{len(d1['decoys'])} "
          f"control_ok={not d1['control_prompt_errors']}"]
    d2 = r["d2"]
    ls.append(f"EVAL_D2: {'pass' if d2['pass'] else 'fail'} promoted={d2['promoted']} "
              f"guardrails={d2['guardrails']} reason={d2['reason']!r}")
    if "d3" in r:
        d3 = r["d3"]
        ls.append(f"EVAL_D3: {'pass' if d3['pass'] else 'fail'} agreement={d3['agreement']} n={d3['n']}/{d3['expected_n']}")
        nb = d3["no_sale"]
        ls.append(f"EVAL_D3b: {'pass' if nb['pass'] else 'fail'} agreement={nb['agreement']} n={nb['n']} "
                  f"lost_sales_labelled_correct={nb['lost_sales_labelled_correct']}")
    ls.append(f"EVAL_RECORD: {r['path']}")
    return ls


_ = asdict  # keep import for callers that dump dataclasses
