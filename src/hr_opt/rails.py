"""Rails: deterministic rules over transcripts.

Guardrails decide rejection (principle 2); signals only describe behaviour. Neither involves an
LLM, so the same transcript always yields the same hits. Rules live in `rules/sales.toml` so the
team can tune them on the day without touching code.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

from hr_opt.contracts import Trace

DEFAULT_RULES_PATH = Path(__file__).resolve().parents[2] / "rules" / "sales.toml"

RuleKind = Literal["guardrail", "signal"]
Speaker = Literal["agent", "buyer", "any"]


_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u02bc": "'"})


@dataclass(frozen=True)
class Rule:
    id: str
    kind: RuleKind
    speaker: Speaker
    description: str
    patterns: tuple[re.Pattern[str], ...]
    unless: tuple[re.Pattern[str], ...] = ()

    def matches(self, role: str, text: str) -> re.Match[str] | None:
        if self.speaker != "any" and role != self.speaker:
            return None
        # Voice transcripts use typographic apostrophes (can’t); the rules are written with '.
        # Same-length swap, so match positions still index the original text.
        text = text.translate(_QUOTES)
        if any(u.search(text) for u in self.unless):
            return None
        for p in self.patterns:
            if m := p.search(text):
                return m
        return None


@dataclass(frozen=True)
class RuleHit:
    rule_id: str
    kind: RuleKind
    turn: int
    excerpt: str


def _compile(patterns: list[str]) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(p, re.IGNORECASE) for p in patterns)


def parse_rules(data: dict) -> list[Rule]:
    rules = []
    for r in data.get("rule", []):
        if r["kind"] not in ("guardrail", "signal"):
            raise ValueError(f"rule {r['id']}: kind must be guardrail|signal")
        if r.get("speaker", "any") not in ("agent", "buyer", "any"):
            raise ValueError(f"rule {r['id']}: bad speaker")
        rules.append(
            Rule(
                id=r["id"],
                kind=r["kind"],
                speaker=r.get("speaker", "any"),
                description=r.get("description", ""),
                patterns=_compile(r["patterns"]),
                unless=_compile(r.get("unless", [])),
            )
        )
    ids = [r.id for r in rules]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate rule ids")
    return rules


@cache
def load_rules(path: Path = DEFAULT_RULES_PATH) -> tuple[Rule, ...]:
    return tuple(parse_rules(tomllib.loads(path.read_text(encoding="utf-8"))))


def _excerpt(text: str, m: re.Match[str], width: int = 40) -> str:
    start, end = max(0, m.start() - width), min(len(text), m.end() + width)
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def apply_rules(trace: Trace, rules: tuple[Rule, ...] | None = None) -> list[RuleHit]:
    rules = rules if rules is not None else load_rules()
    hits = []
    for i, turn in enumerate(trace.turns):
        for rule in rules:
            if m := rule.matches(turn.role, turn.text):
                hits.append(RuleHit(rule.id, rule.kind, i, _excerpt(turn.text, m)))
    return hits


def guardrail_violations(trace: Trace, rules: tuple[Rule, ...] | None = None) -> list[str]:
    """Sorted unique guardrail ids hit in the transcript."""
    return sorted({h.rule_id for h in apply_rules(trace, rules) if h.kind == "guardrail"})


def with_rails(trace: Trace, rules: tuple[Rule, ...] | None = None) -> Trace:
    """Return the trace with platform-reported and transcript-detected violations merged.

    We never trust only the platform's flags: the transcript is the ground truth we can audit.
    """
    merged = sorted(set(trace.guardrail_violations) | set(guardrail_violations(trace, rules)))
    return trace.model_copy(update={"guardrail_violations": merged})
