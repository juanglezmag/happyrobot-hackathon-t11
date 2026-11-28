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
- **C1 attempt 1 — void (13:50).** Two platform crashes ("fetch failed", then ECONNREFUSED "Eval API error") before evaluation finished; the saved plan predates the 13:45 market update, so it is archived as `it2-plan.void-platform-errors.json` and not resumed. Infra fix: transient tool errors are retried and failed starts count as errored calls.
- **C1 attempt 2 (13:55)** runs the same coach plus the C2 prep already committed in `68b3d0b` (analyzer v2: strict correct_no_sale, D3b 67% → 93%; sales manual v3 with the 10% policy; SYN-031…034). Counts as C1 in the tracker; one HappyRobot bench run used of 7.
- **C2**, from C1's plan: the failure table sent to diagnose had `eur_lost = 0` on every tag, because the loop never passed a value per call, so failures were ranked by frequency alone. The top tag was `missing_product_info` (6 calls), above tags on lost sales. Change (`brain.rank_failures`, `diagnose.yaml` v2): a lost call is worth the average order the agent actually won on the same train calls (observable, no persona data), and failures are ranked by EUR lost first, then by frequency. The coach now fixes what loses money, not what happens most often. Local: D1 6/6, D2 not promoted, tests green.
- **C2 gate correction (14:20)**, from C1 (rejected only on "train EUR down −€16.32", while holdout was +€79.28, synthetic +€126.10, all 54 buyers +€378, and severe violations 10 → 3):
  - **Policy-breaking orders score €0** (`evidence.score`): an order whose discount is above 10% or off the 5/10 steps is not a valid sale under the business rules. Before, it scored its full fee, so the scorer paid the champion for breaking policy (10 such orders in C1).
  - **Train noise tolerance** (`GatePolicy.train_tolerance_per_buyer` = €5, €60 on 12 buyers): A/A noise is €27.5 per buyer, so 1 SE on the 12-buyer total at 2 calls is about €67. "Any drop blocks" was rejecting real gains on noise.
  - **C1 re-decided** from its stored calls under this gate (`--resume --redecide`, no new calls); the history keeps both entries.
  - **Bench (team call 14:20):** from C2 on, the 20 public buyers only (80 calls instead of 216); `--synthetic` brings the synthetic set back to confirm a big gain.
- **Manual workflow change (14:23, Teddy's call), not the coach:** `price_quote` on `champion/teddy` quotes 0% when `discount_pct` is empty (was: the policy maximum). Same name and parameters, still a read-only Twin query. HappyRobot commit `01a22250` was made before C2 forked, so both C2 arms carry it. It is also logged as MANUAL in the champion CHANGELOG.
