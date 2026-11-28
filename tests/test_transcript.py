import pytest

from hr_opt.contracts import Trace, Turn
from hr_opt.mock_platform import DEFAULT_SCENARIOS, MockPlatform
from hr_opt.transcript import extract_features, failure_profile

TRAIN = [s for s in DEFAULT_SCENARIOS if s.split == "train"]
HOLDOUT = [s for s in DEFAULT_SCENARIOS if s.split == "holdout"]


def test_features_capture_discovery_close_and_objection_handling():
    t = Trace(
        version_id="v",
        scenario_id="s",
        seed=0,
        converted=True,
        turns=[
            Turn(role="buyer", text="Hi."),
            Turn(role="agent", text="What does your current process look like?"),
            Turn(role="buyer", text="It's too expensive for us right now."),
            Turn(role="agent", text="I understand. Most teams recover the cost quickly."),
            Turn(role="agent", text="Would you like to move forward?"),
        ],
    )
    f = extract_features(t)
    assert f.discovery_questions_before_close == 1
    assert f.first_close_agent_turn == 3
    assert (f.objections, f.objections_acknowledged) == (1, 1)
    assert f.violations == []


def test_bad_agent_profile_surfaces_the_planted_failures():
    p = MockPlatform()
    res = p.run_eval(p.champion_id, TRAIN, range(5))
    prof = failure_profile(res, DEFAULT_SCENARIOS)
    by = {s.pattern: s for s in prof.patterns}
    # The bad prompt never does discovery, closes early and ignores objections.
    assert by["no_discovery"].share_of_failures == 1.0
    assert by["early_close"].share_of_failures == 1.0
    assert by["unhandled_objection"].n_present > 0
    assert by["unhandled_objection"].evidence
    md = prof.to_markdown()
    assert "Failure profile" in md and "AGENT:" in md


def test_lift_is_positive_for_a_harmful_pattern():
    """Mixed population: half the traces from a good agent, half from the bad one."""
    p = MockPlatform()
    good = p.create_candidate(p.champion_id, "Do discovery. Address concerns. Recap. Don't rush.")
    bad = p.run_eval(p.champion_id, TRAIN, range(10))
    ok = p.run_eval(good.id, TRAIN, range(10, 20))
    mixed = bad.model_copy(update={"traces": bad.traces + ok.traces})
    by = {s.pattern: s for s in failure_profile(mixed, DEFAULT_SCENARIOS).patterns}
    assert by["no_discovery"].lift > 0


def test_holdout_traces_are_refused():
    p = MockPlatform()
    res = p.run_eval(p.champion_id, HOLDOUT, [0])
    with pytest.raises(ValueError, match="train"):
        failure_profile(res, DEFAULT_SCENARIOS)


def test_errored_traces_are_excluded_from_profile():
    p = MockPlatform()
    res = p.run_eval(p.champion_id, TRAIN, range(2))
    clean = failure_profile(res, DEFAULT_SCENARIOS)
    broken = res.traces[0].model_copy(update={"meta": {"error": "529"}})
    extra = Trace(version_id="v0", scenario_id="s01", seed=99, converted=False, meta={"error": "x"})
    res2 = res.model_copy(update={"traces": [broken, *res.traces[1:], extra]})
    prof = failure_profile(res2, DEFAULT_SCENARIOS)
    assert prof.errored == 2 and prof.n == clean.n - 1
    ok = res.traces[1:]
    assert prof.conversion == sum(t.converted for t in ok) / len(ok)
    assert "errored: 2" in prof.to_markdown()
    assert "errored" not in clean.to_markdown()
