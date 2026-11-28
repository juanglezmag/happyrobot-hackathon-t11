"""The coach's judgement: two structured Claude calls. They propose; `evidence.decide` disposes.

What the brain sees: the current prompt, the business rules, and the TRAIN calls only
(transcripts + EUR outcome + order). It never sees buyer personas, budgets, holdout or synthetic
calls, so it has to infer what went wrong the way a sales manager would from call recordings.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from hr_opt.happyrobot.outcome import CallOutcome
from hr_opt.llm import LLMClient, structured_call

ROOT = Path(__file__).resolve().parents[3]
BUSINESS_RULES = ROOT / "rules" / "business.md"


class Finding(BaseModel):
    pattern: str = Field(
        description="Short name of the behaviour pattern, e.g. 'pitches before discovery'"
    )
    evidence: list[str] = Field(description="Call ids (C1, C2, ...) where the pattern shows")
    eur_at_stake: str = Field(description="Why this pattern costs EUR, in one sentence")
    root_cause: str = Field(description="The line or gap in the current prompt that causes it")
    principle: str = Field(
        description="A general sales principle that fixes it, never a script for one buyer"
    )


class Diagnosis(BaseModel):
    summary: str
    findings: list[Finding]


class Change(BaseModel):
    principle: str
    addresses: list[str] = Field(description="Finding patterns this change addresses")
    why: str


class Candidate(BaseModel):
    prompt_md: str = Field(description="The complete new prompt, in markdown")
    changes: list[Change]
    expected_effect: str


DIAGNOSE_SYSTEM = """You are a senior sales coach reviewing recorded calls of an AI phone sales agent.
You see the agent's current instructions (its prompt), the company's business rules, and a set of
calls with their outcome: the monthly EUR the agent sold (0 = no sale) and the order it placed.

Find the behaviour patterns that cost revenue or break policy. Work from evidence in the calls:
cite call ids. Look at what the agent did turn by turn (openings, questions, monologues, how
objections were answered, whether it asked for the decision, what it offered, discounts) and
trace each pattern back to the instruction in the prompt that causes it, or the gap that allows it.

Rules:
- Principles, not scripts. Each fix must work for buyers you have not seen. Never write a fix
  for one specific caller, never reuse a caller's words, never hard-code a price.
- A call with no sale is not automatically a failure: some callers should not be sold to (no
  need, cannot decide, asked for a callback). Selling to them is a failure.
- Respect the business rules exactly (discount steps, commitment, no price from memory).
- Rank findings by EUR impact. 3 to 6 findings."""

PROPOSE_SYSTEM = """You are a senior sales coach rewriting the instructions of an AI phone sales agent.
You receive its current prompt, the company's business rules, the coach's findings from recent
calls, and lessons from earlier attempts (what was promoted, what was rejected and why).

Write the complete new prompt. Requirements:
- Keep the agent's identity and the call setup (it calls people who left their number).
- Express behaviour as general principles and a short call flow, not scripts for specific callers.
- Never write prices or amounts: prices always come from get_catalog and price_quote; the order is
  placed with create_order only after an explicit yes, with the quoted plan, extras and price.
- Encode the business rules the agent needs (discount policy, commitment, portability, no other
  fees, setup fee waivable, do-not rules) as rules, not as numbers per plan.
- Voice call: short turns (at most 2-3 sentences), one question at a time, answer in the
  caller's language.
- Fix every finding without breaking what already works. Prefer the smallest prompt that does it.
- Do not repeat a change that the lessons say was rejected, unless you change the approach."""


def _salt(client: LLMClient, salt: str) -> str | None:
    return salt if getattr(client, "supports_cache_salt", False) else None


def _call_block(i: int, o: CallOutcome) -> str:
    order = (
        f"order {o.order.plan_id} extras={o.order.extra_ids or '-'} "
        f"discount={o.order.discount_pct:g}% "
        f"setup_waived={o.order.setup_waived} -> {o.revenue_eur:.2f} EUR/month"
        if o.order
        else "no order (0 EUR)"
    )
    lines = [f"### Call C{i} · {order}"]
    for t in o.transcript:
        if t.get("text"):
            lines.append(f"{'AGENT' if t['role'] == 'agent' else 'CALLER'}: {t['text']}")
        for tool in t.get("tools", []) or []:
            lines.append(f"  [tool {tool['name']} {json.dumps(tool['args'], ensure_ascii=False)}]")
    return "\n".join(lines)


def diagnose(
    client: LLMClient, prompt_md: str, train: list[CallOutcome], lessons: list[str], salt: str
) -> tuple[Diagnosis, dict[str, str]]:
    """Returns the diagnosis and the C# -> buyer label map (kept out of the LLM's view)."""
    calls = [o for o in train if o.error is None]
    ids = {f"C{i + 1}": o.buyer for i, o in enumerate(calls)}
    blocks = "\n\n".join(_call_block(i + 1, o) for i, o in enumerate(calls))
    user = (
        f"## Current prompt\n{prompt_md}\n\n## Business rules\n{BUSINESS_RULES.read_text()}\n\n"
        f"## Lessons from earlier iterations\n"
        + ("\n".join(f"- {x}" for x in lessons) or "- none yet")
        + f"\n\n## Calls ({len(calls)})\n{blocks}"
    )
    out = structured_call(
        client,
        Diagnosis,
        system=DIAGNOSE_SYSTEM,
        messages=[{"role": "user", "content": user}],
        max_tokens=4000,
        effort="high",
        cache_salt=_salt(client, salt),
    )
    return out, ids


def propose(
    client: LLMClient,
    prompt_md: str,
    diagnosis: Diagnosis,
    lessons: list[str],
    salt: str,
    lint_errors: list[str] | None = None,
    previous: str | None = None,
) -> Candidate:
    user = (
        f"## Current prompt\n{prompt_md}\n\n## Business rules\n{BUSINESS_RULES.read_text()}\n\n"
        f"## Findings\n{diagnosis.model_dump_json(indent=1)}\n\n## Lessons\n"
        + ("\n".join(f"- {x}" for x in lessons) or "- none yet")
    )
    if lint_errors:
        user += (
            "\n\n## Your previous draft was rejected by the generality check\n"
            + "\n".join(f"- {e}" for e in lint_errors)
            + f"\n\nPrevious draft:\n{previous}\n\n"
            + "Fix these problems and return the full prompt again."
        )
    return structured_call(
        client,
        Candidate,
        system=PROPOSE_SYSTEM,
        messages=[{"role": "user", "content": user}],
        max_tokens=6000,
        effort="high",
        cache_salt=_salt(client, salt + ("-repair" if lint_errors else "")),
    )
