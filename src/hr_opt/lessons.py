"""Brain memory: an append-only book of lessons (`runs/lessons.jsonl`).

The measured problem (docs/analysis_headless_run.md): a 12-iteration run produced 44 proposals
that were only 3 distinct ideas, re-evaluated over and over (~3,800 simulated calls). The Brain
had no memory. A `Lesson` is one proposed rule plus what the Lab decided about it; the `LessonBook`
lets the loop (a) tell the Brain what was already tried and (b) drop exact repeats *without any
LLM call* and without spending evaluation calls.

Principles kept:
- The book never decides anything. Promotion stays a deterministic function of paired evidence
  (`promotion.py`); a lesson only records the outcome and filters repeats before evaluation.
- No leak (principles 3-4): evidence keys are train/profile seeds only, and the outcome stores the
  decision kind, a reason CATEGORY and the headline paired counts (wins / losses / p). It never
  stores per-key, per-scenario or per-segment promotion-seed data, and nothing from the holdout, so
  feeding lessons back to the Brain cannot make it react to promotion-seed observations.
- Append-only: a status change appends a new record with the same id; the latest record wins.

Retest policy: a rejected / inconclusive rule is blocked while the champion is the one it was
tested against. After a promotion changed the champion it may be re-proposed once per champion
(the context changed, the effect may too); that retest is recorded in the old lesson
(`retested_on`) and the new lesson (`retest_of`), and only when a retest candidate is actually
evaluated. A champion is identified by the hash of its prompt (`champion_key`), not by its version
id, which other runs reuse.

Holdout hygiene: the reason category of a holdout or regression-suite rejection is stored as
"other" and the Brain-visible digest shows only the coarse status. The status itself (rejected /
inconclusive / promoted) derives from promotion-seed results: an accepted, headline-level
trade-off (docs/brain_design.md), never per-key, and distinct from the holdout.

Dedup similarity is deterministic: normalised token Jaccard between the rule texts (stop words
removed, crude plural stemming) with the same failure pattern.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

DEFAULT_SIMILARITY = 0.6
DEFAULT_LESSONS_NAME = "lessons.jsonl"

Status = Literal["proposed", "rejected", "inconclusive", "promoted"]
BLOCKING: tuple[Status, ...] = ("rejected", "inconclusive")

_WORD = re.compile(r"[a-z0-9']+")
_STOP = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "for",
        "from",
        "has",
        "have",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "up",
        "was",
        "were",
        "when",
        "whenever",
        "where",
        "which",
        "while",
        "will",
        "with",
        "you",
        "your",
        "should",
        "must",
        "can",
        "may",
        "also",
        "any",
        "each",
        "every",
        "all",
    }
)


def tokens(text: str) -> frozenset[str]:
    """Normalised content words of `text` (lowercase, no stop words, plural 's' stripped)."""
    out = set()
    for w in _WORD.findall(text.lower().replace("'", "")):
        if w in _STOP:
            continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return frozenset(out)


_NEG = frozenset({"not", "never", "no", "dont", "without", "avoid", "nunca", "cannot", "cant"})
SHORT_RULE_TOKENS = 5
SHORT_RULE_MIN_SHARED = 3
SHORT_RULE_MIN_JACCARD = 0.75


def negative(text: str) -> bool:
    """Does the text carry a negation ("never offer discounts")? Opposite polarity = other rule."""
    return bool(tokens(text) & _NEG)


def similar(a: str, b: str, threshold: float) -> bool:
    """Deterministic rule similarity: same polarity, token Jaccard >= threshold, and for short
    rules (<= 5 content words, where one word flips the meaning) also >= 3 shared words and a
    Jaccard of at least 0.75. "Ask discovery questions first" vs "... early" are not similar."""
    if negative(a) != negative(b):
        return False
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return False
    j = len(ta & tb) / len(ta | tb)
    if min(len(ta), len(tb)) <= SHORT_RULE_TOKENS:
        return len(ta & tb) >= SHORT_RULE_MIN_SHARED and j >= max(threshold, SHORT_RULE_MIN_JACCARD)
    return j >= threshold


def champion_key(prompt: str) -> str:
    """Identity of a champion for lessons: hash of its prompt, not its (reusable) version id."""
    return hashlib.sha256(prompt.encode()).hexdigest()[:12]


def jaccard(a: str, b: str) -> float:
    ta, tb = tokens(a), tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


RULE_PRESENT_THRESHOLD = 0.8
_SENTENCES = re.compile(r"[.;!?\n]+")


def containment(rule: str, text: str) -> float:
    """Best share of the rule's content words found in a single sentence/line of `text`.

    Asymmetric on purpose: a rule is shorter than the prompt sentence that already states it, so
    plain Jaccard would under-report ("Ask discovery questions" vs a long sentence containing it).
    Rules with fewer than 3 content words score 0 (too little to compare). Only sentences of the
    same polarity count: "Never offer discounts" is not contained in "Offer discounts".
    """
    r = tokens(rule)
    if len(r) < 3:
        return 0.0
    neg = negative(rule)
    return max(
        (len(r & tokens(s)) / len(r) for s in _SENTENCES.split(text) if negative(s) == neg),
        default=0.0,
    )


def rule_in_prompt(rule: str, prompt: str, threshold: float = RULE_PRESENT_THRESHOLD) -> bool:
    return containment(rule, prompt) >= threshold


def reason_category(reason: str) -> str:
    """Coarse category of a Decision reason (no numbers, no keys)."""
    r = reason.lower()
    for prefix, cat in (
        ("promoted", "promoted"),
        ("guardrail", "guardrail"),
        ("holdout", "holdout"),
        ("regression", "regression"),
        ("insufficient", "insufficient_evidence"),
        ("inconclusive", "inconclusive"),
        ("halving", "halving"),
        ("power plan", "power_plan"),
        ("identical", "no_op"),
        ("lint", "lint"),
    ):
        if r.startswith(prefix):
            return cat
    return "other"


# Categories where the evidence says the idea hurt (vs. was merely not provable / outranked).
_REJECTED_CATEGORIES = frozenset({"guardrail", "holdout", "regression"})


def status_for(kind: str, category: str) -> Status:
    if kind == "promote":
        return "promoted"
    return "rejected" if category in _REJECTED_CATEGORIES else "inconclusive"


class Lesson(BaseModel):
    id: str
    pattern: str | None = None  # a FAILURE_PATTERNS id
    rule: str  # the proposed change, as a rule
    trigger: str = ""  # when it applies, in terms of a buyer signal
    when_not_to_use: str = ""
    kpi: str = ""  # profile metric it should move
    status: Status = "proposed"
    champion_id: str = ""  # champion it was proposed against / tested on (display only)
    champion_key: str = ""  # hash of that champion's prompt: what blocking / retest compare
    iteration: int = 0
    run_id: str = ""
    evidence_keys: list[tuple[str, int]] = Field(default_factory=list)  # train/profile seeds
    # decision kind + reason category + wins / losses / p only (see module docstring)
    outcome: dict[str, Any] = Field(default_factory=dict)
    retest_of: str | None = None
    retested_on: list[str] = Field(default_factory=list)  # champion keys it was retested on
    decided_at: datetime | None = None

    @model_validator(mode="after")
    def _hide_holdout_categories(self) -> Lesson:
        """Records written before the holdout-hygiene fix may carry 'holdout' / 'regression'."""
        cat = self.outcome.get("reason_category")
        if isinstance(cat, str) and public_category(cat) != cat:
            self.outcome = {**self.outcome, "reason_category": public_category(cat)}
        return self

    @property
    def reason_category(self) -> str:
        return str(self.outcome.get("reason_category", ""))


# Categories derived from the holdout or the regression suite are never exposed (principle 4):
# they are stored as "other", so neither the digest nor the history can tell them apart.
_HIDDEN_CATEGORIES = frozenset({"holdout", "regression"})


def public_category(category: str) -> str:
    return "other" if category in _HIDDEN_CATEGORIES else category


def outcome_summary(kind: str, reason: str, stats: dict[str, Any] | None = None) -> dict[str, Any]:
    """The only slice of a Decision a lesson keeps."""
    stats = stats or {}
    out: dict[str, Any] = {
        "decision": kind,
        "reason_category": public_category(reason_category(reason)),
    }
    for k in ("wins", "losses", "p"):
        if isinstance(stats.get(k), int | float):
            out[k] = stats[k]
    return out


@dataclass(frozen=True)
class LessonCheck:
    """Result of `LessonBook.check`: `blocking` = a similar lesson that forbids the repeat;
    `retest_of` = a similar lesson whose retest this proposal would use (allowed, not blocked)."""

    blocking: Lesson | None = None
    retest_of: Lesson | None = None


class LessonBook:
    """Append-only lessons. `path=None` keeps them in memory only (same API)."""

    def __init__(self, path: Path | None = None, threshold: float = DEFAULT_SIMILARITY) -> None:
        if not 0.0 < threshold <= 1.0:
            raise ValueError("threshold must be in (0, 1]")
        self.path = Path(path) if path is not None else None
        self.threshold = threshold
        self._mem: list[Lesson] = []

    # ------------------------------------------------------------ storage

    def _records(self) -> list[Lesson]:
        if self.path is None:
            return list(self._mem)
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        return [Lesson.model_validate_json(x) for x in lines if x.strip()]

    def _append(self, lesson: Lesson) -> None:
        if self.path is None:
            self._mem.append(lesson)
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(lesson.model_dump_json() + "\n")

    def all(self) -> list[Lesson]:
        """Latest record of every lesson id, in first-seen order."""
        latest: dict[str, Lesson] = {}
        for rec in self._records():
            latest[rec.id] = rec
        return list(latest.values())

    def get(self, lesson_id: str) -> Lesson | None:
        return next((x for x in self.all() if x.id == lesson_id), None)

    # ------------------------------------------------------------ writes

    def add(self, lesson: Lesson) -> Lesson:
        if self.get(lesson.id) is not None:
            raise ValueError(f"lesson {lesson.id!r} already exists; use update_status")
        self._append(lesson)
        return lesson

    def update_status(
        self,
        lesson_id: str,
        status: Status,
        outcome: dict[str, Any] | None = None,
        *,
        champion_id: str | None = None,
    ) -> Lesson:
        """Append a new record with the new status (never rewrites the old one)."""
        old = self.get(lesson_id)
        if old is None:
            raise KeyError(lesson_id)
        update: dict[str, Any] = {
            "status": status,
            "decided_at": datetime.now(UTC),
            "outcome": outcome if outcome is not None else old.outcome,
        }
        if champion_id is not None:
            update["champion_id"] = champion_id
        new = old.model_copy(update=update)
        self._append(new)
        return new

    def mark_retest(self, lesson_id: str, champion_key: str) -> Lesson:
        """Record that `lesson_id` was retested on `champion_key` (call when the retest candidate is
        actually evaluated; at most once per champion)."""
        old = self.get(lesson_id)
        if old is None:
            raise KeyError(lesson_id)
        if champion_key in old.retested_on:
            return old
        new = old.model_copy(update={"retested_on": [*old.retested_on, champion_key]})
        self._append(new)
        return new

    # ------------------------------------------------------------ queries

    def retest_allowed(self, lesson: Lesson, champion_key: str) -> bool:
        """Only after the champion changed (different prompt hash), once per champion."""
        if not lesson.champion_key:  # legacy record: unknown champion, so stay blocked
            return False
        return champion_key != lesson.champion_key and champion_key not in lesson.retested_on

    def rejected_similar(
        self, rule: str, pattern: str | None, exclude_id: str | None = None
    ) -> list[Lesson]:
        """Rejected / inconclusive lessons of the same pattern whose rule is similar enough
        (token Jaccard >= threshold), most similar first. Deterministic; no LLM."""
        scored = [
            (jaccard(rule, x.rule), x)
            for x in self.all()
            if x.status in BLOCKING
            and x.pattern == pattern
            and x.id != exclude_id
            and similar(rule, x.rule, self.threshold)
        ]
        scored.sort(key=lambda sx: -sx[0])
        return [x for _, x in scored]

    def is_similar(self, a: str, b: str) -> bool:
        return similar(a, b, self.threshold)

    def check(self, rule: str, pattern: str | None, champion_key: str) -> LessonCheck:
        similar = self.rejected_similar(rule, pattern)
        blocking = next((x for x in similar if not self.retest_allowed(x, champion_key)), None)
        if blocking is not None:
            return LessonCheck(blocking=blocking)
        return LessonCheck(retest_of=similar[0] if similar else None)

    def summary_for_prompt(self, k: int = 10) -> str:
        """Compact digest for the diagnosis prompt: pattern, rule and a ONE-BIT status
        ([adopted] = promoted, [not adopted] = anything else). It cannot tell rejected from
        inconclusive, nor give a reason category, because either could reveal a holdout or
        regression-suite verdict. No hidden goals, personas, keys or per-segment data."""
        decided = [x for x in self.all() if x.status != "proposed"]
        decided.sort(key=lambda x: x.decided_at or datetime.min.replace(tzinfo=UTC), reverse=True)
        if k <= 0 or not decided:
            return ""
        lines = [
            "## Lessons from earlier iterations (already evaluated; do not re-propose "
            "rules marked [not adopted], not even reworded: they are dropped automatically)"
        ]
        for x in decided[:k]:
            tag = "adopted" if x.status == "promoted" else "not adopted"
            lines.append(f"- [{tag}] pattern={x.pattern or '-'}: {x.rule}")
        return "\n".join(lines)


def default_lessons_path(history_path: Path | None) -> Path | None:
    """`<history dir>/lessons.jsonl` (like traces); None when there is no history."""
    return None if history_path is None else history_path.parent / DEFAULT_LESSONS_NAME
