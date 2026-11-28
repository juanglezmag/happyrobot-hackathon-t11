# hr-opt core

Reusable block extracted from `happyrobot-setup`: promotion by paired evidence. Claude proposes,
statistics decide.

## What is inside (`src/hr_opt/`)
| Module | Role |
|---|---|
| `contracts.py`, `platform.py` | Data shapes and the `AgentPlatform` protocol, the only interface to the agent platform. |
| `stats.py` | Paired counts (errored keys excluded) and exact McNemar. |
| `rails.py` + `rules/sales.toml` | Guardrails reject, signals measure. **Domain-specific (sales).** |
| `promotion.py` | Guardrails -> halving -> McNemar + Bonferroni -> regression suite -> holdout. |
| `history.py`, `recording.py`, `replay.py` | Append-only decision log, stored traces, recompute decisions without calls. |
| `regression_suite.py`, `segments.py`, `transcript.py` | Supporting pieces of the promotion gate. |
| `lessons.py`, `evidence_gate.py`, `lint.py` | Brain memory and filters. Never decide promotion. |
| `llm.py`, `llm_claude_code.py` | Structured-output Claude client (API or CLI). |
| `mcp_bridge/` | Code-mode bridge to the HappyRobot MCP. `TODO(api)` until the organizers' docs. |
| `mock_platform.py` | Deterministic test double used by the tests. |

## Left out on purpose
`loop`, `optimizer`, `diagnose`, `adversary`, `calibrate`, `experiment`, `report`, `cli`,
`prompt_only_platform`, `confirm`, `personas`. They rest on premises not yet verified against the
real platform (own simulator, LLM judge, prompt as the only lever). Three tests that exercised
`loop` (`test_replay`, `test_evidence_gate`, `test_lint`) were left out with them.

## Principles that must survive the move
1. Promotion is a deterministic function of paired evidence, never an LLM opinion.
2. The holdout never reaches diagnosis, prompts or candidate selection.
3. Every decision is logged with its evidence.
4. Never invent HappyRobot endpoints.

Run: `uv run pytest`.
