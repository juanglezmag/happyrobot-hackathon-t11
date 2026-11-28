# hr-opt: a coach for the Nimbus sales agent on HappyRobot

The coach improves the Nimbus sales agent with no human in the loop. Claude reads the agent's
calls, finds what loses EUR and rewrites the prompt as principles. A deterministic gate on paired
per-buyer EUR then decides whether the rewrite is deployed. Claude proposes, statistics decide.

## Run

```bash
uv sync
cp .env.example .env                         # then fill it in
uv run python -m hr_opt.mcp_bridge.login     # once, if you have no token or API key
uv run hr-opt coach --until 15:45            # iterate until the freeze
uv run hr-opt coach --dry-run                # one iteration, never promotes
uv run hr-opt coach --mock --iterations 2    # the whole loop offline (fake platform + fake brain)
uv run python -m hr_opt.coach.tracker        # export runs/tracker/*.json for the run tracker
uv run pytest
```

Options: `--repeats N` (calls per buyer per side), `--seed-baseline runs/baseline_public_*.json`
(use the scorer's baseline calls as the first diagnosis evidence).

## One iteration (`coach/loop.py`)

1. **Evidence:** the champion's latest calls on the 12 train buyers (of the 20 public ones).
2. **Diagnose** (`coach/brain.py`): Claude reads train transcripts and EUR only. Never personas,
   holdout or synthetic calls.
3. **Propose:** the prompt rewritten as principles plus the business rules in `rules/business.md`.
4. **Generality lint:** no hard-coded prices, no buyer ids, no copied buyer wording, all three
   tools named. One repair attempt, then the candidate is rejected and logged.
5. **Test:** fork a champion copy and the candidate from development as `coach/*` branches, add
   the 18 synthetic buyers (`buyers/synthetic.toml`), run the full bench on both in parallel.
   Development is never used for testing.
6. **Gate** (`coach/evidence.py`, no LLM): train EUR up (paired sign-flip, p <= 0.20), holdout
   loses at most 5% or EUR 10, synthetic doesn't regress, no new guardrail hits (an order to a
   don't-sell buyer is a violation and costs EUR 50).
7. **Promote:** PR into development-branch, merge, deploy development. Blocked after
   `HR_OPT_FREEZE`.
8. **Rollback:** if the deployed champion, re-measured, falls more than 10% below its promotion
   record, the previous champion's prompt is restored on development-branch (fork, write, PR,
   merge) and deployed, so the next iteration starts from it.
9. **Log:** `CHANGELOG.md` (findings, principles, EUR per set, run ids, prompt diff) and
   `runs/history.jsonl`. Both are written by the coach, never by hand.

## Layout

| Path | Role |
|---|---|
| `src/hr_opt/cli.py` | `hr-opt coach` |
| `src/hr_opt/coach/` | loop, brain (diagnose/propose), evidence (bench, gate, lint, rollback), changelog, tracker export, fakes |
| `src/hr_opt/happyrobot/` | `platform.py`: prompt, branches, tests, transcripts, promote, rollback. `outcome.py`: EUR per call from the `create_order` tool call |
| `src/hr_opt/mcp_bridge/`, `servers/happyrobot/` | Juan's code-mode MCP connector and its generated wrappers (`servers/` is generated, do not edit) |
| `src/hr_opt/` (rest) | the promotion core: contracts, rails, stats, promotion, history, replay, lessons, LLM client |
| `rules/` | `sales.toml` guardrails (discounts 5/10/15% with a 12-month commitment), `business.md` Twin snapshot |
| `buyers/synthetic.toml` | synthetic buyers covering what the public 20 never test |
| `runs/` | `history.jsonl`, `evidence/`, `coach_state.json` (champion record, lessons), scorer baseline, tracker export. Committed so every decision can be audited and the loop resumed from a fresh clone |

## Principles

1. Promotion is a deterministic function of paired evidence, never an LLM opinion.
2. The holdout never reaches diagnosis, prompts or candidate selection.
3. Every decision is logged with its evidence.
4. Development-branch always holds the deployed prompt: it is written only by promote and rollback.
5. Never invent HappyRobot endpoints.

## Known limits

- The workflow, branch and node ids of the Nimbus agent are fixed in `happyrobot/platform.py`
  (`Ids`). Another workflow needs new ids there.
- One call per buyer per side by default. Buyers are LLMs, so small deltas are noise: that is
  why the gate is a paired test with a holdout.
- The coach edits the prompt only. The model and the tools are left alone on purpose.
