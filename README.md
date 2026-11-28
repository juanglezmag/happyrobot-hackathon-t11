# hr-opt: a coach for the Nimbus sales agent on HappyRobot

A Claude agent (the **brain**) improves a phone-and-fiber sales agent running on HappyRobot, with no
human in the loop. The brain reads the agent's calls, finds what loses EUR and rewrites the agent's
prompt as principles. A deterministic gate on paired per-buyer EUR then decides whether the rewrite
ships. Claude proposes, statistics decide.

Results dashboard: [`dashboard/`](dashboard/README.md) (static site, built from this repo's data).

## What is deployed now

| | |
|---|---|
| Agent prompt | **C5** (coach iteration 6): learn what the buyer has today and pays before recommending, then quote as a monthly comparison with that bill |
| Agent model | **gpt-6.1-sol** (HappyRobot commit `01a222a2`, merged into development 2026-11-28 14:50 UTC; was gpt-5.6-luna through C5) |
| Tools | `get_catalog`, `price_quote`, `create_order`: names and parameters unchanged since the start |
| Discount policy | 5% or 10% at most, always with a reason and a 12-month commitment (Twin `discount_policy`, since the 13:45 market update) |

The model change was a manual team decision, not a coach decision. It has **not been measured on the
buyer bench** (the numbers below are all C5 on gpt-5.6-luna), so treat it as unproven until it is.

## What the brain does (`src/hr_opt/coach/brain.py`)

The brain is Claude, called through the local `claude` CLI (no API key needed) or the API when
`ANTHROPIC_API_KEY` is set. Default model `claude-opus-5-5`, override with `HR_OPT_MODEL`. It runs
four stages. Each one reads the coach's sales manual and the business rules, and returns strict
structured output.

| Stage | Who | What it does |
|---|---|---|
| **Analyze** (`analyze.yaml`) | Claude | Per call: won, lost or correct no-sale; client segment; what went well and wrong |
| **Rank** | code | Failure tags ranked by EUR lost, then frequency |
| **Diagnose** (`diagnose.yaml`) | Claude | Traces the top failures to the line of the prompt that causes them, and to a principle |
| **Hypothesize** (`hypothesize.yaml`) | Claude | ONE testable change, at most 12 changed lines, as a principle |

What the brain **sees**: the current prompt, the business rules and the 12 train calls. What it
**never sees**: buyer personas, budgets, the 8 holdout buyers or the synthetic calls. A generality
lint rejects hard-coded prices, buyer ids, copied buyer wording and prompts that omit a tool name.

## One iteration (`coach/loop.py`)

1. **Observe** the champion's latest calls on the train buyers.
2. **Analyze, diagnose, hypothesize** as above.
3. **Test**: fork a champion copy and the candidate off development, run every buyer `--repeats`
   times (default 2) on both at the same time. 20 public buyers (P-001 to P-020, hash split into
   12 train and 8 holdout) plus 34 synthetic buyers (`buyers/synthetic.toml`) that cover what the
   public ones do not.
4. **Gate** (`coach/evidence.py`, no LLM). The candidate is rejected unless all of this holds:
   - no more severe guardrail hits than the champion (an order to a don't-sell buyer is a violation
     and costs EUR 50; an order that breaks the discount policy is a violation and scores EUR 0);
   - train EUR does not fall beyond noise;
   - paired sign-flip test on train + synthetic is positive with p <= 0.20 (train + holdout when
     the synthetic bench is off);
   - holdout loses at most 5% or EUR 10, and synthetic does not regress.
5. **Decide**: promote (HappyRobot PR into development-branch, approve, merge, deploy; blocked after
   `HR_OPT_FREEZE`), reject, or roll back. A deployed champion that re-measures more than its noise
   band below its promotion record is rolled back.
6. **Log** to `CHANGELOG.md` and `runs/history.jsonl`. The coach writes both, never by hand.

## Results (from `CHANGELOG.md`)

Champion and candidate measured at the same time on the 20 public buyers, 2 calls each (40 calls per
side), EUR per month of closed orders.

| Iteration | Change | Result | Decision |
|---|---|---|---|
| C1 | Discounts follow the current policy only | severe violations 10 to 3; train + synthetic +160.40 (p = 0.07) | promoted by the gate |
| C2 | Close on the core plan instead of offering a callback | 390.00 to 532.00 (+142.00, p = 0.06); conversion 38% to 50% | promoted by hand; rolled back to C1 by the team |
| C3 | Treat an unconfirmable detail as a risk, not an ending | -21.73 (p = 0.63) | rejected |
| C4 | Re-check the catalog for any plan question | -97.27; orders 24 to 19 of 40 | rejected |
| **C5** | **Learn the buyer's current bill, quote as a monthly comparison** | **534.05 to 636.42 (+102.38, p = 0.047); conversion 52.5% to 62.5%** | **promoted by the gate, deployed** |
| C6, C7 | Manual quote-tool variants on C5 | -103.65 and +2.15 | not promoted |

**Read these numbers with the noise in mind.** The same prompt moves a lot between measurements: C1
scored EUR 390 in one run and EUR 588.92 in another on the same 20 buyers, and the per-buyer standard
deviation between identical runs is about EUR 27.5. A gap under roughly EUR 150 on 20 buyers is not
distinguishable from that noise, which is why the gate pools buyers, requires a paired test and keeps
a holdout.

## Run

```bash
uv sync
cp .env.example .env                         # then fill it in
uv run python -m hr_opt.mcp_bridge.login     # once, if you have no token or API key
uv run hr-opt analyze                        # read-only: what is the agent getting wrong?
uv run hr-opt coach --until 15:45            # iterate until the freeze
uv run hr-opt coach --dry-run                # one iteration, never promotes
uv run hr-opt coach --mock --iterations 2    # the whole loop offline (fake platform + fake brain)
uv run hr-opt coach --champion champion/teddy          # improve your champion branch, never deploys
uv run hr-opt ab --a champion/teddy --b champion/juan   # A/B two champions, same buyers
uv run hr-opt evals measure --source <branch> --label start   # measure a prompt, change nothing
uv run python -m hr_opt.coach.tracker        # export runs/tracker/*.json
uv run pytest
```

`--repeats N` sets calls per buyer per side. `--seed-baseline runs/baseline_public_*.json` uses the
scorer's baseline calls as the first diagnosis evidence. Working with Claude on this repo: see
`CLAUDE.md`.

## Teaching the coach (no code)

| File | What it controls |
|---|---|
| `src/hr_opt/coach/prompts/sales_manual.yaml` | the coach's own manual of how to sell; every stage reads it |
| `src/hr_opt/coach/prompts/analyze.yaml`, `diagnose.yaml`, `hypothesize.yaml` | how calls are classified, traced to a cause, and turned into one change |
| `rules/business.md`, `rules/sales.toml` | business rules (a Twin snapshot) and the deterministic guardrails |
| `buyers/synthetic.toml` | the synthetic buyers a candidate must not lose |

## Team workflow

One branch per person off `main`, each with their own loop. Publish your champion on HappyRobot as
`champion/<you>` (fork development) and run `--champion champion/<you>`: it forks from and merges
into that branch, never deploys, and keeps its state in `runs/champions/<you>/`. Compare champions
with `hr-opt ab`. The best one is merged into `main` and deployed to development.

## Layout

| Path | Role |
|---|---|
| `src/hr_opt/cli.py` | `hr-opt coach`, `analyze`, `ab`, `evals` |
| `src/hr_opt/coach/` | `loop`, `brain`, `prompts/` (YAML), `evidence` (bench, gate, lint, rollback), `ab`, `measure`, `changelog`, `tracker`, evals of the coach itself |
| `src/hr_opt/happyrobot/` | `platform.py`: prompt, branches, tests, transcripts, promote, rollback. `outcome.py`: EUR per call, read from the `create_order` tool call |
| `src/hr_opt/mcp_bridge/`, `servers/happyrobot/` | the HappyRobot MCP connector and its generated wrappers (`servers/` is generated, do not edit) |
| `src/hr_opt/` (rest) | the earlier promotion core: contracts, rails (guardrail rules), stats, promotion, history, replay, lessons, LLM client |
| `evals/` | preregistration and log of the evals of the coach itself |
| `dashboard/` | results site and its data builder |
| `runs/` | `history.jsonl`, `evidence/`, `coach_state.json`, scorer baseline, tracker export. Committed so every decision can be audited and the loop resumed from a fresh clone |

## Principles

1. Promotion is a deterministic function of paired evidence, never an LLM opinion.
2. The holdout never reaches diagnosis, prompts or candidate selection.
3. Every decision is logged with its evidence.
4. Development-branch always holds the deployed prompt: it is written only by promote and rollback.
