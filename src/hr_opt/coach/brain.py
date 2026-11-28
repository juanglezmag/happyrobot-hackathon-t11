"""The coach's judgement, as explicit stages. Claude proposes; `evidence.decide` disposes.

  OBSERVE      transcripts + EUR per call                       (loop / platform, no LLM)
  ANALYZE      per call: outcome, client segment, what went well / wrong   (Claude, analyze.yaml)
  rank         failure tags ranked by frequency and EUR lost      (code, deterministic)
  DIAGNOSE     top failures -> root cause in the prompt -> principle       (Claude, diagnose.yaml)
  HYPOTHESIZE  ONE testable change to the prompt                  (Claude, hypothesize.yaml)

Every stage also reads `sales_manual.yaml` and `rules/business.md`. The system prompts live in
`coach/prompts/*.yaml`, so the coach can be taught without touching code.

What the brain sees: the current prompt, the business rules and the TRAIN calls only. Never buyer
personas, budgets, holdout or synthetic calls.
"""

from __future__ import annotations

import difflib
import json
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from hr_opt.happyrobot.outcome import CallOutcome
from hr_opt.llm import LLMClient, structured_call

ROOT = Path(__file__).resolve().parents[3]
BUSINESS_RULES = ROOT / "rules" / "business.md"
PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@cache
def prompt_file(name: str) -> dict:
    """Load `coach/prompts/<name>.yaml` (cached per process)."""
    return yaml.safe_load((PROMPTS_DIR / f"{name}.yaml").read_text(encoding="utf-8"))


def _system(stage: str) -> str:
    manual = prompt_file("sales_manual")["text"]
    return f"{prompt_file(stage)['system']}\n\n## Your sales manual\n{manual}"


def _salt(client: LLMClient, salt: str) -> str | None:
    return salt if getattr(client, "supports_cache_salt", False) else None


# ---------------------------------------------------------------------- schemas
class Signal(BaseModel):
    name: str
    value: float


class CallAnalysis(BaseModel):
    call_id: str = Field(description="C1, C2, ... as given")
    outcome: str = Field(description="won | lost | correct_no_sale")
    segment: str = Field(description="Kind of client in 1-3 words, never a name")
    went_well: list[str]
    went_wrong: list[str] = Field(description="snake_case failure tags, reused across calls")
    evidence: str
    extra_signals: list[Signal]


class Analysis(BaseModel):
    calls: list[CallAnalysis]


class Finding(BaseModel):
    pattern: str = Field(description="The failure tag (or a merged name for several tags)")
    evidence: list[str] = Field(description="Call ids (C1, C2, ...) where it shows")
    eur_at_stake: str = Field(description="Why this costs EUR, in one sentence")
    root_cause: str = Field(description="The line or gap in the current prompt that causes it")
    principle: str = Field(description="A general sales principle that fixes it")


class Diagnosis(BaseModel):
    summary: str
    findings: list[Finding]


class Change(BaseModel):
    principle: str
    addresses: list[str] = Field(description="Failure tags this change addresses")
    why: str


class Candidate(BaseModel):
    hypothesis: str = Field(description="If the agent <does X>, then <metric> goes <dir> because ...")
    target_failure: str
    prompt_md: str = Field(description="The complete prompt with only the one change")
    changes: list[Change]
    expected_effect: str


# ---------------------------------------------------------------------- observe helpers
def call_block(i: int, o: CallOutcome) -> str:
    order = (
        f"order {o.order.plan_id} extras={o.order.extra_ids or '-'} "
        f"discount={o.order.discount_pct:g}% setup_waived={o.order.setup_waived} "
        f"-> {o.revenue_eur:.2f} EUR/month"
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


def _calls(train: list[CallOutcome]) -> tuple[list[CallOutcome], dict[str, str]]:
    calls = [o for o in train if o.error is None]
    return calls, {f"C{i + 1}": o.buyer for i, o in enumerate(calls)}


def _lessons(lessons: list[str]) -> str:
    return "\n".join(f"- {x}" for x in lessons) or "- none yet"


# ---------------------------------------------------------------------- 2. analyze
def analyze(client: LLMClient, train: list[CallOutcome], salt: str) -> Analysis:
    calls, _ = _calls(train)
    blocks = "\n\n".join(call_block(i + 1, o) for i, o in enumerate(calls))
    user = f"## Business rules\n{BUSINESS_RULES.read_text()}\n\n## Calls ({len(calls)})\n{blocks}"
    return structured_call(
        client, Analysis, system=_system("analyze"),
        messages=[{"role": "user", "content": user}],
        max_tokens=16000, effort="high", cache_salt=_salt(client, salt + "-analyze"),
    )


# ---------------------------------------------------------------------- rank (deterministic)
def rank_failures(analysis: Analysis, train: list[CallOutcome], ceiling: dict[str, float] | None = None) -> list[dict]:
    """Failure tags ranked by EUR lost on the calls that carry them, then by frequency.

    EUR lost per call = ceiling - revenue when a ceiling is known. Otherwise a lost call is worth
    the average order the agent actually won on these calls (observable, no persona data), and a
    won call loses nothing. Correct no-sales are skipped. Pure: same analysis in, same ranking out.
    """
    calls, ids = _calls(train)
    by_id = {f"C{i + 1}": o for i, o in enumerate(calls)}
    won = [o.revenue_eur for o in calls if o.converted]
    typical = sum(won) / len(won) if won else 0.0
    freq: Counter[str] = Counter()
    lost: dict[str, float] = defaultdict(float)
    examples: dict[str, list[str]] = defaultdict(list)
    for a in analysis.calls:
        o = by_id.get(a.call_id)
        if o is None or a.outcome == "correct_no_sale":
            continue
        gap = 0.0
        if ceiling and ids[a.call_id] in ceiling:
            gap = max(0.0, ceiling[ids[a.call_id]] - o.revenue_eur)
        elif a.outcome == "lost":
            gap = max(0.0, typical - o.revenue_eur)
        for tag in dict.fromkeys(a.went_wrong):  # a tag counts once per call
            freq[tag] += 1
            lost[tag] += gap
            examples[tag].append(a.call_id)
    return [
        {"tag": t, "calls": n, "eur_lost": round(lost[t], 2), "examples": examples[t][:5]}
        for t, n in sorted(freq.items(), key=lambda kv: (-round(lost[kv[0]], 2), -kv[1], kv[0]))
    ]


def segments(analysis: Analysis) -> dict[str, dict[str, int]]:
    out: dict[str, dict[str, int]] = defaultdict(lambda: {"won": 0, "lost": 0, "correct_no_sale": 0})
    for a in analysis.calls:
        if a.outcome in ("won", "lost", "correct_no_sale"):
            out[a.segment.lower()][a.outcome] += 1
    return dict(out)


def extra_signals(analysis: Analysis) -> dict[str, float]:
    """Signals the analyzer chose to measure, averaged over calls (reported, never gating)."""
    acc: dict[str, list[float]] = defaultdict(list)
    for a in analysis.calls:
        for s in a.extra_signals:
            acc[s.name].append(s.value)
    return {k: round(sum(v) / len(v), 3) for k, v in acc.items()}


# ---------------------------------------------------------------------- 3. diagnose
def diagnose(
    client: LLMClient, prompt_md: str, train: list[CallOutcome], ranked: list[dict],
    analysis: Analysis, lessons: list[str], salt: str,
) -> tuple[Diagnosis, dict[str, str]]:
    """Returns the diagnosis and the C# -> buyer label map (kept out of the LLM's view)."""
    calls, ids = _calls(train)
    wanted = {c for r in ranked[:6] for c in r["examples"][:2]}
    blocks = "\n\n".join(call_block(i + 1, o) for i, o in enumerate(calls) if f"C{i + 1}" in wanted)
    user = (
        f"## Current prompt\n{prompt_md}\n\n## Business rules\n{BUSINESS_RULES.read_text()}\n\n"
        f"## Failures ranked by frequency and EUR lost\n{json.dumps(ranked[:10], indent=1)}\n\n"
        f"## Per-call analysis\n{analysis.model_dump_json(indent=1)}\n\n"
        f"## Lessons from earlier iterations\n{_lessons(lessons)}\n\n## Example calls\n{blocks}"
    )
    out = structured_call(
        client, Diagnosis, system=_system("diagnose"),
        messages=[{"role": "user", "content": user}],
        max_tokens=12000, effort="high", cache_salt=_salt(client, salt + "-diagnose"),
    )
    return out, ids


# ---------------------------------------------------------------------- 4. hypothesize
def changed_lines(old: str, new: str) -> int:
    """Lines added or removed between two prompts (the size of one hypothesis)."""
    return sum(
        1 for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    )


def max_changed_lines() -> int:
    return int(prompt_file("hypothesize").get("max_changed_lines", 12))


def hypothesize(
    client: LLMClient, prompt_md: str, diagnosis: Diagnosis, lessons: list[str], salt: str,
    lint_errors: list[str] | None = None, previous: str | None = None,
) -> Candidate:
    user = (
        f"## Current prompt\n{prompt_md}\n\n## Business rules\n{BUSINESS_RULES.read_text()}\n\n"
        f"## Diagnosis\n{diagnosis.model_dump_json(indent=1)}\n\n## Lessons\n{_lessons(lessons)}\n\n"
        f"At most {max_changed_lines()} changed lines."
    )
    if lint_errors:
        user += (
            "\n\n## Your previous draft was rejected\n"
            + "\n".join(f"- {e}" for e in lint_errors)
            + f"\n\nPrevious draft:\n{previous}\n\nFix these problems and return it again."
        )
    return structured_call(
        client, Candidate, system=_system("hypothesize"),
        messages=[{"role": "user", "content": user}],
        max_tokens=16000, effort="high",
        cache_salt=_salt(client, salt + ("-hyp-repair" if lint_errors else "-hyp")),
    )
