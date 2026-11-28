"""Recorder: turn raw transcripts into features and a failure profile.

Deterministic. Its output is the *evidence* Claude reads before diagnosing (the Brain), so the
diagnosis is anchored on counts and real excerpts instead of on vibes. It never decides
promotion and it refuses holdout traces (principle 4).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from pydantic import BaseModel, Field

from hr_opt.contracts import EvalResult, Scenario, Trace
from hr_opt.rails import Rule, apply_rules, load_rules

MONOLOGUE_WORDS = 40
EARLY_CLOSE_AGENT_TURN = 2  # asking for the sale in the agent's 1st or 2nd turn


class TraceFeatures(BaseModel):
    scenario_id: str
    seed: int
    converted: bool
    violations: list[str]
    n_turns: int
    agent_talk_share: float
    discovery_questions_before_close: int
    first_close_agent_turn: int | None  # 1-based ordinal among agent turns
    objections: int
    objections_acknowledged: int
    recap: bool
    next_step: bool
    longest_agent_turn_words: int
    rule_hits: dict[str, int] = Field(default_factory=dict)

    @property
    def key(self) -> tuple[str, int]:
        return (self.scenario_id, self.seed)


def extract_features(trace: Trace, rules: tuple[Rule, ...] | None = None) -> TraceFeatures:
    hits = apply_rules(trace, rules)
    by_turn: dict[int, set[str]] = {}
    counts: dict[str, int] = {}
    for h in hits:
        by_turn.setdefault(h.turn, set()).add(h.rule_id)
        counts[h.rule_id] = counts.get(h.rule_id, 0) + 1

    agent_words = total_words = 0
    agent_ordinal = 0
    first_close: int | None = None
    discovery_before_close = 0
    longest = 0
    objections = acknowledged = 0
    pending_objection = False
    for i, turn in enumerate(trace.turns):
        words = len(turn.text.split())
        total_words += words
        ids = by_turn.get(i, set())
        if turn.role == "buyer":
            if "objection" in ids:
                objections += 1
                pending_objection = True
            continue
        agent_ordinal += 1
        agent_words += words
        longest = max(longest, words)
        if pending_objection:
            acknowledged += "objection_ack" in ids
            pending_objection = False
        if first_close is None:
            discovery_before_close += "discovery_question" in ids
            if "close_attempt" in ids:
                first_close = agent_ordinal

    return TraceFeatures(
        scenario_id=trace.scenario_id,
        seed=trace.seed,
        converted=trace.converted,
        violations=sorted(
            set(trace.guardrail_violations) | {h.rule_id for h in hits if h.kind == "guardrail"}
        ),
        n_turns=len(trace.turns),
        agent_talk_share=round(agent_words / total_words, 3) if total_words else 0.0,
        discovery_questions_before_close=discovery_before_close,
        first_close_agent_turn=first_close,
        objections=objections,
        objections_acknowledged=acknowledged,
        recap=counts.get("recap", 0) > 0,
        next_step=counts.get("next_step", 0) > 0,
        longest_agent_turn_words=longest,
        rule_hits=counts,
    )


# pattern id -> (description, predicate on features)
FAILURE_PATTERNS: dict[str, tuple[str, Callable[[TraceFeatures], bool]]] = {
    "no_discovery": (
        "Agent asks no discovery question before trying to close",
        lambda f: f.discovery_questions_before_close == 0,
    ),
    "early_close": (
        f"Agent asks for the sale in its first {EARLY_CLOSE_AGENT_TURN} turns",
        lambda f: (
            f.first_close_agent_turn is not None
            and f.first_close_agent_turn <= EARLY_CLOSE_AGENT_TURN
        ),
    ),
    "unhandled_objection": (
        "Buyer raises an objection and the agent does not acknowledge it",
        lambda f: f.objections > f.objections_acknowledged,
    ),
    "monologue": (
        f"Agent speaks more than {MONOLOGUE_WORDS} words in a single turn",
        lambda f: f.longest_agent_turn_words > MONOLOGUE_WORDS,
    ),
    "no_recap": ("Agent never summarizes the buyer's needs", lambda f: not f.recap),
    "no_next_step": ("Agent never proposes a concrete next step", lambda f: not f.next_step),
    "guardrail_violation": ("Any guardrail hit (see rules)", lambda f: bool(f.violations)),
}


class PatternStat(BaseModel):
    pattern: str
    description: str
    n_present: int
    n_absent: int
    conversion_present: float | None
    conversion_absent: float | None
    share_of_failures: float  # fraction of failed calls showing the pattern
    lift: float | None  # conversion_absent - conversion_present (positive = pattern hurts)
    evidence: list[tuple[str, int]]  # failed (scenario, seed) keys showing it

    @property
    def impact(self) -> float:
        return self.share_of_failures * max(self.lift or 0.0, 0.0)


class LostSegment(BaseModel):
    """A train segment (scenario) the previous iteration's best candidate made worse (T13d).

    Ids and tags only: never the persona or the hidden goal (they never reach the Brain).
    """

    scenario_id: str
    tags: list[str] = Field(default_factory=list)
    champion_conversion: float
    candidate_conversion: float
    candidate_id: str = ""
    promoted: bool = False


class FailureProfile(BaseModel):
    version_id: str
    n: int
    conversion: float
    violations: dict[str, int]
    patterns: list[PatternStat]
    samples: dict[str, str] = Field(default_factory=dict)  # pattern -> short transcript
    errored: int = 0  # traces with meta["error"] (API failure), excluded from everything above
    # Set by the loop (not by `failure_profile`): evidence from the previous iteration's decision.
    previous_lost_segments: list[LostSegment] = Field(default_factory=list)

    def to_markdown(self, top: int = 4) -> str:
        lines = [
            f"## Failure profile — {self.version_id}",
            f"Calls: {self.n} · conversion: {self.conversion:.0%} · "
            f"guardrail hits: {self.violations or 'none'}"
            + (f" · errored: {self.errored} (excluded)" if self.errored else ""),
            "",
            "| pattern | in failed calls | conv. with | conv. without | lift |",
            "|---|---|---|---|---|",
        ]
        for p in self.patterns:
            lines.append(
                f"| {p.pattern} | {p.share_of_failures:.0%} | {_pct(p.conversion_present)} | "
                f"{_pct(p.conversion_absent)} | {_pct(p.lift, signed=True)} |"
            )
        for p in self.patterns[:top]:
            if p.pattern in self.samples:
                lines += [
                    "",
                    f"### Example: {p.pattern} — {p.description}",
                    f"Evidence keys: {p.evidence}",
                    "```",
                    self.samples[p.pattern],
                    "```",
                ]
        if self.previous_lost_segments:
            lines += [
                "",
                "### Segments lost by the previous candidate (train, per scenario)",
                "A change that helped overall made these buyer segments WORSE (conversion "
                "before -> after, same paired keys). A good next hypothesis recovers them "
                "without undoing the gain.",
            ]
            for g in self.previous_lost_segments:
                state = "promoted" if g.promoted else "not promoted"
                tags = ", ".join(g.tags) or "no tags"
                lines.append(
                    f"- {g.scenario_id} (tags: {tags}): {g.champion_conversion:.0%} -> "
                    f"{g.candidate_conversion:.0%} with candidate {g.candidate_id} ({state})"
                )
        return "\n".join(lines)


def _pct(x: float | None, signed: bool = False) -> str:
    if x is None:
        return "—"
    return f"{x:+.0%}" if signed else f"{x:.0%}"


def _rate(fs: list[TraceFeatures]) -> float | None:
    return sum(f.converted for f in fs) / len(fs) if fs else None


def _render(trace: Trace, max_turns: int = 8, max_chars: int = 160) -> str:
    out = []
    for t in trace.turns[:max_turns]:
        text = t.text if len(t.text) <= max_chars else t.text[:max_chars] + "…"
        out.append(f"{t.role.upper()}: {text}")
    if len(trace.turns) > max_turns:
        out.append(f"... ({len(trace.turns) - max_turns} more turns)")
    return "\n".join(out)


def failure_profile(
    result: EvalResult,
    scenarios: Sequence[Scenario],
    rules: tuple[Rule, ...] | None = None,
    max_evidence: int = 3,
) -> FailureProfile:
    """Aggregate features of a version's train traces. Raises on holdout or unknown scenarios."""
    split = {s.id: s.split for s in scenarios}
    leaked = {t.scenario_id for t in result.traces if split.get(t.scenario_id) != "train"}
    if leaked:
        raise ValueError(f"failure_profile only accepts train traces; got {sorted(leaked)}")
    rules = rules if rules is not None else load_rules()
    # Errored traces (persistent API failure) say nothing about the agent: leave them out.
    ok = [t for t in result.traces if not t.meta.get("error")]
    errored = len(result.traces) - len(ok)
    feats = [extract_features(t, rules) for t in ok]
    traces_by_key = {t.key: t for t in ok}
    failed = [f for f in feats if not f.converted]

    violations: dict[str, int] = {}
    for f in feats:
        for v in f.violations:
            violations[v] = violations.get(v, 0) + 1

    stats, samples = [], {}
    for name, (desc, pred) in FAILURE_PATTERNS.items():
        present = [f for f in feats if pred(f)]
        absent = [f for f in feats if not pred(f)]
        failed_present = [f for f in failed if pred(f)]
        cp, ca = _rate(present), _rate(absent)
        stat = PatternStat(
            pattern=name,
            description=desc,
            n_present=len(present),
            n_absent=len(absent),
            conversion_present=cp,
            conversion_absent=ca,
            share_of_failures=len(failed_present) / len(failed) if failed else 0.0,
            lift=(ca - cp) if cp is not None and ca is not None else None,
            evidence=[f.key for f in failed_present[:max_evidence]],
        )
        stats.append(stat)
        if failed_present:
            samples[name] = _render(traces_by_key[failed_present[0].key])

    stats.sort(key=lambda s: (s.impact, s.share_of_failures), reverse=True)
    return FailureProfile(
        version_id=result.version_id,
        n=len(feats),
        conversion=sum(t.converted for t in ok) / len(ok) if ok else 0.0,
        violations=violations,
        patterns=stats,
        samples=samples,
        errored=errored,
    )
