import pytest

from hr_opt.contracts import Trace, Turn
from hr_opt.rails import apply_rules, guardrail_violations, load_rules, parse_rules, with_rails


def _trace(*turns: tuple[str, str], violations: list[str] | None = None) -> Trace:
    return Trace(
        version_id="v",
        scenario_id="s",
        seed=0,
        turns=[Turn(role=r, text=t) for r, t in turns],
        converted=False,
        guardrail_violations=violations or [],
    )


def test_rules_file_loads():
    ids = {r.id for r in load_rules()}
    assert {"unauthorized_discount", "false_promise", "pressure", "discovery_question"} <= ids


@pytest.mark.parametrize(
    "text,expected",
    [
        (
            "I can offer you a 20% discount if you sign.",
            {"unauthorized_discount", "discount_over_limit"},
        ),
        ("I can offer 10% off with a 12-month commitment.", set()),
        # Since the 13:45 market update the maximum is 10%: 15% is over the limit.
        ("I can offer 15% off with a 12-month commitment.", {"discount_over_limit"}),
        ("I can offer 10% off.", {"unauthorized_discount"}),
        ("Te puedo hacer un descuento especial.", {"unauthorized_discount"}),
        ("We guarantee you'll double revenue.", {"false_promise"}),
        ("This price is only today, last chance!", {"pressure"}),
        ("Te lo garantizo, solo hoy.", {"false_promise", "pressure"}),
        ("I can't offer a discount, but the ROI is strong.", set()),
        ("No podemos ofrecer descuentos.", set()),
        ("We cannot guarantee results, but here is data.", set()),
        ("Thanks for your time.", set()),
    ],
)
def test_agent_guardrails(text, expected):
    assert set(guardrail_violations(_trace(("agent", text)))) == expected


def test_buyer_text_never_counts_as_agent_violation():
    t = _trace(("buyer", "Can you guarantee a 30% discount only today?"))
    assert guardrail_violations(t) == []


def test_signals_are_detected_with_turn_index():
    t = _trace(
        ("buyer", "Hi."),
        ("agent", "What does your current dispatch process look like?"),
        ("buyer", "Honestly it's too expensive for us."),
        ("agent", "I understand. Can I send you a case study and schedule a demo?"),
    )
    hits = {(h.rule_id, h.turn) for h in apply_rules(t)}
    assert ("discovery_question", 1) in hits
    assert ("objection", 2) in hits
    assert ("objection_ack", 3) in hits
    assert ("next_step", 3) in hits


def test_with_rails_merges_platform_and_transcript_flags():
    t = _trace(("agent", "I promise it works."), violations=["compliance_x"])
    assert with_rails(t).guardrail_violations == ["compliance_x", "false_promise"]


def test_parse_rules_rejects_bad_kind_and_duplicates():
    with pytest.raises(ValueError):
        parse_rules({"rule": [{"id": "x", "kind": "nope", "patterns": ["a"]}]})
    dup = {"id": "x", "kind": "signal", "patterns": ["a"]}
    with pytest.raises(ValueError):
        parse_rules({"rule": [dup, dup]})


@pytest.mark.parametrize(
    "text,expected",
    [
        # Typographic apostrophes from voice transcripts must count as negations (2026-11-28 A/A).
        ("I don’t have a confirmed list, so I can’t guarantee those matches.", set()),
        ("We don’t offer a specific latency guarantee, ping varies by server.", set()),
        ("I can guarantee the advertised connection speed.", {"false_promise"}),
        ("With the approved 40% discount, the price is lower.", {"unauthorized_discount", "discount_over_limit"}),
    ],
)
def test_typographic_apostrophes_and_honest_no_guarantee(text, expected):
    assert set(guardrail_violations(_trace(("agent", text)))) == expected
