# Coach versions (one line each: what changed, and the evidence that drove it)

Follows `evals/coach-prereg.md`. Coach changes use only train transcripts and aggregate
holdout and synthetic numbers.

- **C0** (this commit), from the free local evals before any priced call:
  - **A/A (D2):** the same prompt measured twice flips 8/20 buyers (SD €27.5/buyer). Soft guardrail hits went 1 vs 4 and severe hits 0 vs 1 (P-014 sold at 20% off). The gate now blocks severe violations (>15%, off-step, don't-sell) on any increase, and soft ones only at +3 or more.
  - **Rails:** curly apostrophes (’) made "I can’t guarantee…" a false promise. Normalized; honest "no guarantee" wording is allowed.
  - **Lint (D1):** 6/6 decoys rejected; it now also rejects agent prompts that mention being evaluated (blinding).
  - **LLM:** a retry now says what was wrong; brain output budgets are at or above the 8,192 reasoning floor (dry-run check).
