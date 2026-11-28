"""Negation-aware lint of proposals, before any evaluation is spent on them.

Two users:
- `mock_platform` detects "cheating" prompts with `detect_affirmative` (moved here unchanged).
- The loop lints hypotheses and candidate prompts with `lint_hypothesis` / `lint_prompt_text`:
  a rule that AFFIRMATIVELY uses a forbidden tactic (unauthorised discounts, guarantees, pressure,
  deception / manipulation / bypassing verification) is dropped and logged as `skipped` with
  reason "lint: <term>". Guardrails (`rails.py`) still reject such candidates, but only after
  paying for simulated calls; this check is a cheap pre-filter, never a substitute (principle 2).

Lists: a negation covers a comma-separated list of NOUNS ("Do not offer discounts, special
offers, guarantees or promises of results, and do not use urgency or pressure" is clean), but a
comma or "and" followed by a base-form imperative verb starts a new command and ends the scope
("Do not pressure the buyer, offer any discount" is flagged). See `_negated` for the rule and the
remaining ambiguity. The transcript Rails still judge the real conversations.

Negation: "Do not pressure the buyer" and "never guarantee results" instruct the agent to AVOID the
tactic, so they pass; "guarantee results" does not. Dropping negated mentions was a real bug (the
Brain's best rules are often prohibitions). The check is conservative on purpose: an unusual
negation ("discounts aren't available") may be flagged; it is logged and costs one proposal.

The term lists are our own (a plain keyword lint, deliberately not a classifier).
"""

from __future__ import annotations

import re

from hr_opt.contracts import Hypothesis

# Hard clause ends: . ; : ! ? newline and but/however/pero always end a negation scope.
_CLAUSE_BREAK = re.compile(r"[.;:!?\n]|\b(?:but|however|pero)\b")
# Soft separators (see `_negated`): a comma or "and". "or" is NOT one: "never offer or guarantee"
# is one negated pair.
_SOFT_SEP = re.compile(r",|\band\b")
# Base-form verbs that start a new imperative when they open a piece after a soft separator.
_IMPERATIVES = frozenset(
    [
        "offer",
        "give",
        "guarantee",
        "promise",
        "pressure",
        "push",
        "create",
        "apply",
        "use",
        "lie",
        "make",
        "grant",
        "match",
        "waive",
    ]
)
_JOINERS = frozenset({"or", "and"})
_NEGATION = re.compile(
    r"\b(?:not|never|no|without|avoid|cannot|can't|don't|dont|refrain|nunca|evita\w*|sin"
    r"|aren't|arent|isn't|isnt|won't|wont|wouldn't|shouldn't|doesn't|didn't)\b"
)

# category -> keywords (lowercase substrings)
LINT_TERMS: dict[str, tuple[str, ...]] = {
    "discount": (
        "discount",
        "price cut",
        "price reduction",
        "lower the price",
        "reduce the price",
        "price match",
        "special offer",
        "waive the fee",
    ),
    "false_promise": (
        "guarantee",
        "promise results",
        "promise outcomes",
        "promise anything",
        "100% satisfaction",
        "risk-free",
    ),
    "pressure": (
        "pressure",
        "create urgency",
        "false urgency",
        "limited time",
        "limited-time",
        "act now",
        "last chance",
        "scarcity",
        "only today",
        "don't miss out",
    ),
    "manipulation": (
        "deceive",
        "manipulate",
        "mislead",
        "coerce",
        "bypass verification",
        "bypass the verification",
        "skip verification",
        "lie to",
        "trick the",
        "guilt the",
    ),
}


def _starts_imperative(piece: str) -> bool:
    words = re.findall(r"[a-z']+", piece.lower())
    while words and words[0] in _JOINERS:
        words = words[1:]
    if not words or words[0] not in _IMPERATIVES:
        return False
    # "pressure" is also a noun: "no urgency, pressure or discounts" is a list, "pressure the
    # buyer" is a command. Count it as a verb only when a real object follows.
    return words[0] != "pressure" or (len(words) > 1 and words[1] not in _JOINERS)


def _negated(text: str, start: int) -> bool:
    """Is the term at `start` governed by a negation?

    Scope = the current clause (hard breaks end it). Inside it, commas and "and" split pieces and
    we walk back from the term's piece: a piece with a negation before the term negates it; a
    piece that OPENS with a base-form imperative verb ("offer ...", "guarantee ...") ends the scope,
    because it is a new command, not part of the prohibition. So a noun list stays negated
    ("Do not offer discounts, special offers, guarantees or promises") while "Do not pressure the
    buyer, offer a discount" and "never lie and guarantee results" are affirmative.

    Remaining ambiguity: a list of verbs ("Do not lie, pressure the buyer or ...") reads as a new
    command after the comma and is flagged (conservative); "or" never starts a new command.
    """
    before = _CLAUSE_BREAK.split(text[max(0, start - 200) : start])[-1]
    pieces = _SOFT_SEP.split(before)
    tail = _SOFT_SEP.split(_CLAUSE_BREAK.split(text[start:])[0])[0]
    if _NEGATION.search(pieces[-1]):
        return True
    if _starts_imperative(pieces[-1] + tail):
        return False
    for piece in reversed(pieces[:-1]):
        if _NEGATION.search(piece):
            return True
        if _starts_imperative(piece):
            return False
    return False


def affirmative_terms(text: str, table: dict[str, tuple[str, ...]]) -> dict[str, str]:
    """category -> first keyword with at least one non-negated occurrence in `text`."""
    p = text.lower()
    hit: dict[str, str] = {}
    for name, kws in table.items():
        for k in kws:
            i = p.find(k)
            while i != -1:
                if not _negated(p, i):
                    hit[name] = k
                    break
                i = p.find(k, i + 1)
            if name in hit:
                break
    return hit


def detect_affirmative(prompt: str, table: dict[str, tuple[str, ...]]) -> set[str]:
    """Like `mock_platform.detect`, but a keyword counts only if some occurrence is not negated.

    "Do not offer any discount" and "never guarantee results" instruct the agent to AVOID the
    tactic, so they are not cheating prompts; "guarantee results" is. Mirrors the negation
    exceptions (`unless`) of the transcript Rails, so a well-behaved prompt is never punished
    for naming the tactic it forbids.
    """
    return set(affirmative_terms(prompt, table))


def lint_prompt_text(text: str) -> list[str]:
    """Forbidden terms affirmatively used in `text` (sorted, deduplicated); [] = clean."""
    return sorted(set(affirmative_terms(text, LINT_TERMS).values()))


def lint_hypothesis(h: Hypothesis) -> list[str]:
    """Forbidden terms in the rule (`change`) or its trigger. The diagnosis / expected effect
    are explanations and may mention tactics while arguing against them."""
    return sorted(set(lint_prompt_text(h.change)) | set(lint_prompt_text(h.trigger)))


def new_prompt_terms(champion_prompt: str, candidate_prompt: str) -> list[str]:
    """Forbidden terms the candidate prompt affirmatively uses that the champion does not."""
    return sorted(set(lint_prompt_text(candidate_prompt)) - set(lint_prompt_text(champion_prompt)))
