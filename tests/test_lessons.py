import json

import pytest

from hr_opt.lessons import (
    Lesson,
    LessonBook,
    jaccard,
    outcome_summary,
    reason_category,
    status_for,
    tokens,
)

RULE = "Ask at least two discovery questions about the buyer's current process before pitching"


def lesson(id="L1", rule=RULE, pattern="no_discovery", champion="v0", **kw) -> Lesson:
    return Lesson(
        id=id, rule=rule, pattern=pattern, champion_id=champion, champion_key=champion, **kw
    )


def test_tokens_normalise_case_stopwords_and_plurals():
    assert tokens("Ask Questions, then THE pitch") == tokens("ask question pitch")
    assert jaccard("", "x") == 0.0


def test_reason_categories_and_status():
    assert reason_category("guardrail: pressure") == "guardrail"
    assert reason_category("promoted: wins=5 losses=0 p=0.03; holdout ok") == "promoted"
    assert reason_category("inconclusive: keep champion") == "inconclusive"
    assert reason_category("holdout regression") == "holdout"
    assert reason_category("insufficient paired evidence: x") == "insufficient_evidence"
    assert reason_category("whatever") == "other"
    assert status_for("promote", "promoted") == "promoted"
    assert status_for("reject", "guardrail") == "rejected"
    assert status_for("reject", "inconclusive") == "inconclusive"


def test_outcome_keeps_only_decision_category_and_headline_counts():
    stats = {
        "wins": 4,
        "losses": 1,
        "p": 0.2,
        "per_scenario": [["s01", 0.1, 0.5]],
        "suite_lost_keys": [["s01", 3]],
        "holdout_wins": 2,
        "provenance": {"holdout_scenarios": ["h01"]},
    }
    out = outcome_summary("reject", "inconclusive: keep champion", stats)
    assert out == {
        "decision": "reject",
        "reason_category": "inconclusive",
        "wins": 4,
        "losses": 1,
        "p": 0.2,
    }


def test_append_only_status_updates_and_latest_wins(tmp_path):
    path = tmp_path / "lessons.jsonl"
    book = LessonBook(path)
    book.add(lesson())
    book.update_status("L1", "rejected", {"decision": "reject", "reason_category": "regression"})
    lines = path.read_text().splitlines()
    assert len(lines) == 2  # appended, never rewritten
    assert json.loads(lines[0])["status"] == "proposed"
    assert LessonBook(path).get("L1").status == "rejected"  # persisted, latest wins
    assert LessonBook(path).get("L1").decided_at is not None
    with pytest.raises(ValueError):
        book.add(lesson())
    with pytest.raises(KeyError):
        book.update_status("nope", "rejected")


def test_in_memory_book_has_same_api():
    book = LessonBook(None)
    book.add(lesson())
    book.update_status("L1", "inconclusive")
    assert [x.status for x in book.all()] == ["inconclusive"]


def test_rejected_similar_needs_same_pattern_status_and_similarity():
    book = LessonBook(None, threshold=0.6)
    book.add(lesson())
    assert book.rejected_similar(RULE, "no_discovery") == []  # still only proposed
    book.update_status("L1", "rejected")
    near = "Ask two discovery questions about the buyer's current process before the pitch"
    assert [x.id for x in book.rejected_similar(near, "no_discovery")] == ["L1"]
    assert book.rejected_similar(near, "early_close") == []  # other pattern
    assert book.rejected_similar("Offer a recap at the end of the call", "no_discovery") == []
    book.add(lesson(id="L2", rule="totally different rule here", pattern="no_discovery"))
    book.update_status("L2", "promoted")
    assert book.rejected_similar("totally different rule here", "no_discovery") == []


def test_threshold_is_configurable():
    strict = LessonBook(None, threshold=0.95)
    loose = LessonBook(None, threshold=0.3)
    for b in (strict, loose):
        b.add(lesson())
        b.update_status("L1", "rejected")
    near = "Ask discovery questions about the current process before pitching"
    assert strict.rejected_similar(near, "no_discovery") == []
    assert loose.rejected_similar(near, "no_discovery")
    with pytest.raises(ValueError):
        LessonBook(None, threshold=0)


def test_retest_only_after_champion_change_and_once_per_champion():
    book = LessonBook(None)
    book.add(lesson(champion="v0"))
    book.update_status("L1", "rejected")
    assert book.check(RULE, "no_discovery", "v0").blocking is not None  # same champion
    chk = book.check(RULE, "no_discovery", "v1")  # a promotion happened
    assert chk.blocking is None and chk.retest_of.id == "L1"
    book.mark_retest("L1", "v1")
    book.mark_retest("L1", "v1")  # idempotent
    assert book.get("L1").retested_on == ["v1"]
    assert book.check(RULE, "no_discovery", "v1").blocking is not None  # once per champion
    assert book.check(RULE, "no_discovery", "v2").blocking is None  # next champion: again


def test_summary_for_prompt_is_compact_and_free_of_sensitive_data():
    book = LessonBook(None)
    book.add(
        lesson(
            evidence_keys=[("s01", 200)],
            trigger="buyer asks about price",
            outcome={"wins": 9, "losses": 1},
        )
    )
    assert book.summary_for_prompt(5) == ""  # nothing decided yet
    book.update_status(
        "L1", "rejected", {"decision": "reject", "reason_category": "regression", "wins": 3}
    )
    text = book.summary_for_prompt(5)
    assert "[not adopted]" in text and "no_discovery" in text and RULE in text
    assert "rejected" not in text and "inconclusive" not in text
    assert "regression" not in text
    assert "s01" not in text and "200" not in text and "wins" not in text
    assert book.summary_for_prompt(0) == ""
    book.add(lesson(id="L2", rule="Recap the needs", pattern="no_recap"))
    book.update_status("L2", "promoted")
    assert book.summary_for_prompt(1).count("\n- ") == 1  # k caps the lines


def test_holdout_and_regression_outcomes_never_expose_their_category():
    for reason in ("holdout regression", "holdout insufficient paired evidence", "regression: s01"):
        out = outcome_summary("reject", reason, {"wins": 3, "losses": 1, "p": 0.2})
        assert out["reason_category"] == "other"
    assert outcome_summary("reject", "guardrail: pressure")["reason_category"] == "guardrail"
    book = LessonBook(None)
    book.add(lesson())
    book.update_status("L1", "rejected", outcome_summary("reject", "holdout regression"))
    assert "holdout" not in book.summary_for_prompt(5).lower()


def test_champion_is_identified_by_prompt_hash_not_by_reused_id():
    from hr_opt.lessons import champion_key

    assert champion_key("prompt a") != champion_key("prompt b")
    assert champion_key("prompt a") == champion_key("prompt a")
    book = LessonBook(None)
    book.add(lesson(champion="v0"))  # tested on prompt A (key "v0" here)
    book.update_status("L1", "rejected")
    other_run_same_id = champion_key("another run's prompt")  # id "v0" reused, prompt differs
    assert book.check(RULE, "no_discovery", other_run_same_id).blocking is None
    assert book.check(RULE, "no_discovery", "v0").blocking is not None


def test_opposite_polarity_rules_are_never_similar():
    from hr_opt.lessons import rule_in_prompt, similar

    assert not similar(
        "Never offer discounts to hesitant buyers early",
        "Offer discounts to hesitant buyers early",
        0.5,
    )
    assert not similar(
        "Do not close early in the call with hesitant buyers",
        "Close early in the call with hesitant buyers",
        0.5,
    )
    assert similar(
        "Ask the buyer about the current process before pitching",
        "Ask the buyer about their current process before pitching",
        0.6,
    )
    assert not rule_in_prompt("Never offer discounts", "Offer discounts to every buyer.")
    assert rule_in_prompt("Never offer discounts freely", "Never offer discounts freely.")


def test_short_rules_need_more_overlap():
    from hr_opt.lessons import similar

    # borderline: one word apart on a 4-word rule is a different rule, not a repeat
    assert not similar("Ask discovery questions first", "Ask discovery questions early", 0.6)
    assert similar("Ask discovery questions first", "Ask discovery questions first!", 0.6)
    assert not similar("Recap needs", "Recap needs politely", 0.5)  # < 3 shared tokens


def test_digest_is_one_bit_adopted_vs_not_adopted():
    book = LessonBook(None)
    for i, st in enumerate(("rejected", "inconclusive", "promoted")):
        book.add(lesson(id=f"L{i}", rule=f"Rule number {i} about recap", pattern="no_recap"))
        book.update_status(f"L{i}", st)
    text = book.summary_for_prompt(10)
    assert text.count("\n- [not adopted]") == 2 and text.count("\n- [adopted]") == 1
    lines = "\n".join(x for x in text.splitlines() if x.startswith("- ["))
    assert "rejected" not in lines and "inconclusive" not in lines and "promoted" not in lines


def test_legacy_records_are_normalised_and_stay_blocked():
    legacy = Lesson.model_validate(
        {
            "id": "L",
            "rule": RULE,
            "pattern": "no_discovery",
            "status": "rejected",
            "outcome": {"decision": "reject", "reason_category": "holdout"},
        }
    )
    assert legacy.outcome["reason_category"] == "other"  # normalised on load
    assert legacy.champion_key == ""
    book = LessonBook(None)
    assert not book.retest_allowed(legacy, "anything")  # unknown champion: blocked
