# Working on the coach (read this first)

This repo is a **coach**: a Claude agent that improves the Nimbus sales agent running on
HappyRobot, with no human in the loop. You (Claude) can run it, change it and extend it.

## You already have everything connected

- **HappyRobot:** two ways in, both already set up.
  - The coach's own connector (`src/hr_opt/mcp_bridge`, wrappers in `servers/happyrobot`). It
    needs a one-time `uv run python -m hr_opt.mcp_bridge.login` and `HAPPYROBOT_MCP_URL` in
    `.env` (copy `.env.example`).
  - Your own MCP tools (`mcp__happyrobot__*`, from `.mcp.json`) for looking around by hand:
    runs, transcripts (`view_run`), tests, branches, the Twin (`query_twin`, read-only).
- **Claude brain:** the coach calls Claude through the local `claude` CLI. No API key needed.

## The loop (`src/hr_opt/coach/loop.py`)

1. **Observe**: the champion's latest calls on the train buyers.
2. **Analyze**: Claude classifies each call (won / lost / correct no-sale, client segment, what
   went well and wrong). Prompt: `coach/prompts/analyze.yaml`.
3. **Diagnose**: code ranks the failures by frequency. Claude traces the top ones to the
   prompt. Prompt: `diagnose.yaml`.
4. **Hypothesize**: Claude writes ONE change (at most `max_changed_lines`), checked by the
   generality lint. Prompt: `hypothesize.yaml`.
5. **Test**: fork a champion copy and the candidate off development, run every buyer on both,
   `--repeats` times each (default 2).
6. **Evaluate**: the core metrics (orders, total sales, price per order, avg orders) and the
   gate in `coach/evidence.py`.
7. **Decide**: promote (PR, approve, merge, deploy development), reject, or roll back.
8. **Log**: `CHANGELOG.md` and `runs/history.jsonl`. These are written by the coach, never by hand.

All stages read the coach's sales manual, `coach/prompts/sales_manual.yaml`, and the business
rules in `rules/business.md`.

## Commands

```bash
uv run hr-opt analyze                       # read-only: what is the agent getting wrong?
uv run hr-opt coach --iterations 1          # one full iteration on the platform
uv run hr-opt coach --dry-run               # full iteration, never promotes
uv run hr-opt coach --champion champion/lucia   # coach your own champion branch; never touches development
uv run hr-opt coach --mock --iterations 2   # the whole loop offline, no network
uv run hr-opt ab --a champion/teddy --b champion/juan   # two champions, same buyers
uv run pytest                               # must stay green
```

## How we work

- **One branch per person, off `main`** (e.g. `teddy/loop-v2`). Each person builds their own
  version of the whole loop.
- **Publish your champion on HappyRobot** as a branch named `champion/<you>`. Fork it from
  development and let your coach write to it. Then `hr-opt ab` compares any two champions on
  the same buyers at the same time.
- The best approach gets merged into `main` and deployed to development. Everyone rebases on
  the new `main` and the next round starts.
- **Teach the coach through the YAML files first** (`coach/prompts/*.yaml`, `rules/`,
  `buyers/synthetic.toml`). Touch Python only when the loop itself must change.
- If you're not sure how someone wants a piece built, interview them first (one question at a
  time), then write the code and the tests.

## Organizer update (13:45)

- **Market:** BlueWave sells Fiber 600 + 2 lines at 45 EUR. Nimbus dropped that plan from 55 to
  49 EUR (already in the catalog). Some buyers now mention BlueWave. The leaderboard re-scores
  every team with those buyers from the 13:45 round; our own 20 public tests still play the
  morning buyers, so practise the objection with synthetic buyers (SYN-019 to SYN-021).
- **Discounts:** maximum 10% (steps of 5 or 10%), with a reason and a 12-month commitment. 15%
  is now a violation (`rules/sales.toml` flags it).
- **Workflow changes are allowed** (new tools, code nodes, extra logic) on four conditions:
  1. Keep the main path as it is: web call -> sales agent -> its prompt. New things go in as tools
     of the agent or behind its tools, never between the web call and the agent.
  2. Keep `get_catalog`, `price_quote` and `create_order` with the same names and parameters, and
     only one `create_order`.
  3. A sale only counts through `create_order`, at the price from `price_quote`.
  4. No calls to outside services (no webhooks or external APIs).
  Test on a branch first, check that the scoring still works with the web call, and log every
  change in `CHANGELOG.md`.

## Rules that never bend

- Only the coach changes the sales agent. Humans change the coach. A manual change to the
  agent is logged as manual in `CHANGELOG.md`.
- Never test on development-branch. It is written only by promote and rollback, and it is what
  gets scored.
- The coach's brain never sees buyer personas, budgets, holdout or synthetic calls.
- No hard-coded prices or buyer-specific answers in the agent's prompt (the generality lint
  enforces this).
- Never write to the Twin, and never invent HappyRobot endpoints.
- `uv run pytest` passes before every push.
