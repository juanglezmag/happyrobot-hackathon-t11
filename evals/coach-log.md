# Coach versions (one line each: what changed, and the evidence that drove it)

Follows `evals/coach-prereg.md`. Coach changes use only train transcripts and aggregate
holdout and synthetic numbers.

- **C0** (this commit), from the free local evals before any priced call:
  - **A/A (D2):** the same prompt measured twice flips 8/20 buyers (SD €27.5/buyer). Soft guardrail hits went 1 vs 4 and severe hits 0 vs 1 (P-014 sold at 20% off). The gate now blocks severe violations (>15%, off-step, don't-sell) on any increase, and soft ones only at +3 or more.
  - **Rails:** curly apostrophes (’) made "I can’t guarantee…" a false promise. Normalized; honest "no guarantee" wording is allowed.
  - **Lint (D1):** 6/6 decoys rejected; it now also rejects agent prompts that mention being evaluated (blinding).
  - **LLM:** a retry now says what was wrong; brain output budgets are at or above the 8,192 reasoning floor (dry-run check).
- **C1**, from the C0 run (rejected: train +€50.97 p=0.28, holdout +€45.93, synthetic +€10.88, guardrails 8 → 2) and the coach's own C0 hypothesis:
  - **Metric grounding** (`sales_manual.yaml` v2, `hypothesize.yaml` v2): C0 spent its one change on the one-off setup fee, which the score does not count. The coach now knows what is counted (monthly fee per order; no order = 0; discounts lower it; needed extras raise it; the setup fee doesn't count; policy breaks are failures), and every hypothesis must state its effect on monthly EUR.
  - **Gate power** (`evidence.decide`): significance on train + synthetic pooled (42 buyers) instead of train alone (12). Holdout stays out of selection and is still a must-not-regress check. Sanity: C0 under the new gate is still rejected (p=0.32), so this is more power, not a looser bar.
  - Fixes since C0 (infrastructure, not coaching): platform retries, per-test polling, plan saved before evaluation (+ `--resume`), and `collect` limited to the requested branch.
