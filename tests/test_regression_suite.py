from collections.abc import Sequence

import pytest

from hr_opt.contracts import DecisionKind, EvalResult, Scenario
from hr_opt.mock_platform import MockPlatform
from hr_opt.promotion import PromotionPolicy, policy_dict, policy_from_dict, run_promotion
from hr_opt.recording import RecordingPlatform
from hr_opt.regression_suite import SuiteEntry, add_fixed_keys, read_suite, suite_keys
from hr_opt.replay import replay

# Discovery+objection buyers (fixed by A) and many recap+patience buyers (where B shines).
FIXERS = [
    Scenario(id=f"d{i}", persona="Ops", hidden_goal="g", tags=["discovery", "objections"])
    for i in range(4)
]
RECAP = [
    Scenario(id=f"r{i}", persona="CFO", hidden_goal="g", tags=["summary", "no_early_close"])
    for i in range(12)
]
HOLDOUT = [
    Scenario(
        id=f"h{i}",
        persona="Owner",
        hidden_goal="g",
        tags=["discovery", "objections", "summary", "no_early_close"],
        split="holdout",
    )
    for i in range(3)
]
SCENARIOS = FIXERS + RECAP + HOLDOUT
A_PROMPT = "Do discovery. Address concerns."
B_PROMPT = "Recap. Don't rush."  # drops discovery + objections: breaks A's fixes


class SpyPlatform(MockPlatform):
    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.calls: list[tuple[str, tuple[str, ...], tuple[int, ...]]] = []

    def run_eval(
        self, version_id: str, scenarios: Sequence[Scenario], seeds: Sequence[int]
    ) -> EvalResult:
        self.calls.append((version_id, tuple(s.id for s in scenarios), tuple(seeds)))
        return super().run_eval(version_id, scenarios, seeds)


def promote_a(tmp_path, platform=None):
    p = platform or MockPlatform(noise=0.0)
    suite = tmp_path / "regression_suite.jsonl"
    v0 = p.champion_id
    a = p.create_candidate(v0, A_PROMPT)
    (d,) = run_promotion(p, v0, [a], SCENARIOS, regression_suite_path=suite, extra={"run_id": "r1"})
    assert d.kind == DecisionKind.PROMOTE, d.reason
    return p, a, suite, d


def test_promotion_adds_fixed_train_keys_to_the_suite(tmp_path):
    p, a, suite, d = promote_a(tmp_path)
    entries = read_suite(suite)
    assert entries and all(e.fixed_by == a.id and e.from_champion == "v0" for e in entries)
    assert all(e.run_id == "r1" for e in entries)
    # Only train keys, and exactly the keys champion failed and A converted.
    assert {e.scenario_id for e in entries} <= {s.id for s in FIXERS + RECAP}
    train = [s for s in SCENARIOS if s.split == "train"]
    seeds = [s for r in PromotionPolicy().train_rounds for s in r]
    old = MockPlatform(noise=0.0)
    champ = old.run_eval("v0", train, seeds).by_key()
    new = p.run_eval(a.id, train, seeds).by_key()
    expected = {k for k in champ if not champ[k].converted and new[k].converted}
    assert {e.key for e in entries} == expected
    assert len(entries) == d.stats["wins"]


def test_suite_blocks_a_candidate_that_breaks_a_fixed_case(tmp_path):
    p, a, suite, _ = promote_a(tmp_path)
    b = p.create_candidate(a.id, B_PROMPT)
    (d,) = run_promotion(p, a.id, [b], SCENARIOS, regression_suite_path=suite)
    assert d.kind == DecisionKind.REJECT
    assert d.reason.startswith("regression: ")
    # McNemar alone would have promoted it.
    assert d.stats["wins"] > d.stats["losses"] and d.stats["p"] <= 0.05
    assert d.stats["suite_losses"] > d.stats["suite_wins"]
    lost = d.reason.removeprefix("regression: ").split(",")
    assert lost == [f"{s}@{k}" for s, k in d.stats["suite_lost_keys"]]
    assert d.stats["provenance"]["suite_keys"] == [list(k) for k in suite_keys(suite)]
    assert "holdout_n" not in d.stats  # rejected before touching holdout
    assert p.champion_id == a.id

    # Control: without the suite the same comparison promotes B.
    p2, a2, _, _ = promote_a(tmp_path / "control")
    b2 = p2.create_candidate(a2.id, B_PROMPT)
    (d2,) = run_promotion(p2, a2.id, [b2], SCENARIOS)
    assert d2.kind == DecisionKind.PROMOTE


def test_regression_tolerance_lets_small_net_losses_through(tmp_path):
    p, a, suite, _ = promote_a(tmp_path)
    b = p.create_candidate(a.id, B_PROMPT)
    policy = PromotionPolicy(regression_tolerance=100)
    (d,) = run_promotion(p, a.id, [b], SCENARIOS, policy, regression_suite_path=suite)
    assert d.kind == DecisionKind.PROMOTE
    assert d.stats["suite_losses"] > 0
    with pytest.raises(ValueError):
        PromotionPolicy(regression_tolerance=-1)


def test_suite_keys_outside_train_rounds_are_evaluated_paired(tmp_path):
    p = SpyPlatform(noise=0.0)
    suite = tmp_path / "suite.jsonl"
    add_fixed_keys(suite, [("d0", 50), ("d0", 51), ("r0", 3), ("h0", 60)], "vX", "v0")
    cand = p.create_candidate(p.champion_id, A_PROMPT)
    (d,) = run_promotion(p, "v0", [cand], SCENARIOS, regression_suite_path=suite)
    extra = [c for c in p.calls if c[2] == (50, 51)]
    # Champion first, then the finalist; one call per scenario with only the missing seeds.
    assert extra == [("v0", ("d0",), (50, 51)), (cand.id, ("d0",), (50, 51))]
    # Holdout scenarios never enter the suite check; r0@3 reuses train evidence.
    assert d.stats["provenance"]["suite_keys"] == [["d0", 50], ["d0", 51], ["r0", 3]]
    assert d.stats["suite_n"] == 3
    assert not any(60 in seeds for _, _, seeds in p.calls)


def test_suite_file_is_append_only_and_deduplicated(tmp_path):
    path = tmp_path / "s.jsonl"
    first = add_fixed_keys(path, [("s01", 1), ("s02", 2)], "v1", "v0", "r")
    before = path.read_text()
    again = add_fixed_keys(path, [("s01", 1), ("s03", 3)], "v2", "v1", "r")
    assert len(first) == 2 and [e.key for e in again] == [("s03", 3)]
    assert path.read_text().startswith(before)
    assert suite_keys(path) == [("s01", 1), ("s02", 2), ("s03", 3)]
    assert isinstance(read_suite(path)[0], SuiteEntry)


def test_policy_dict_round_trip():
    p = PromotionPolicy(alpha=0.01, regression_tolerance=2, train_rounds=((0,), (1, 2)))
    assert policy_from_dict(policy_dict(p)) == p
    assert policy_from_dict({"alpha": 0.05, "unknown": 1}) == PromotionPolicy()


def test_replay_reproduces_regression_rejects_with_the_suite_as_it_was(tmp_path):
    hist, traces = tmp_path / "h.jsonl", tmp_path / "traces"
    p = RecordingPlatform(MockPlatform(noise=0.0), traces)
    suite = tmp_path / "regression_suite.jsonl"
    a = p.create_candidate("v0", A_PROMPT)
    run_promotion(p, "v0", [a], SCENARIOS, history_path=hist, regression_suite_path=suite)
    b = p.create_candidate(a.id, B_PROMPT)
    run_promotion(p, a.id, [b], SCENARIOS, history_path=hist, regression_suite_path=suite)
    # The suite grows afterwards; replay must still use the suite each decision saw.
    add_fixed_keys(suite, [("r0", 0), ("r1", 1)], "vZ", "vY")
    report = replay(hist, traces)
    assert [(r.old_kind, r.status) for r in report.decisions] == [
        ("promote", "same"),
        ("reject", "same"),
    ]
    assert report.decisions[1].new_reason.startswith("regression: ")
    assert report.decisions[0].new_stats["provenance"]["suite_keys"] == []


def test_suite_with_every_key_errored_is_rejected_not_passed(tmp_path):
    class ErrorsOnSuiteSeeds(MockPlatform):
        def run_eval(self, version_id, scenarios, seeds):
            res = super().run_eval(version_id, scenarios, seeds)
            if version_id == self.champion_id:
                return res
            traces = [
                t.model_copy(update={"converted": False, "meta": {"error": "529"}})
                if t.seed >= 50
                else t
                for t in res.traces
            ]
            return EvalResult(version_id=version_id, traces=traces)

    suite = tmp_path / "suite.jsonl"
    add_fixed_keys(suite, [("d0", 50), ("d1", 51), ("d2", 52)], "vX", "v0")
    p = ErrorsOnSuiteSeeds(noise=0.0)
    cand = p.create_candidate("v0", A_PROMPT)
    (d,) = run_promotion(p, "v0", [cand], SCENARIOS, regression_suite_path=suite)
    assert d.kind == DecisionKind.REJECT
    assert d.reason == "insufficient paired evidence (suite): excluded=3/3"
    assert d.stats["suite_n"] == 0 and d.stats["suite_excluded"] == 3
    assert p.champion_id == "v0"
