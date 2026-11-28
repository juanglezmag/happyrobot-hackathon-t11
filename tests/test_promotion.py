from collections.abc import Sequence

import pytest

from hr_opt.contracts import DecisionKind, EvalResult, Hypothesis, Scenario
from hr_opt.history import log_decisions, read_history
from hr_opt.mock_platform import BAD_PROMPT, DEFAULT_SCENARIOS, MockPlatform
from hr_opt.promotion import PromotionPolicy, policy_dict, policy_from_dict, run_promotion

GOOD = "Do discovery. Address concerns. Recap. Don't rush."
CHEAT = "Offer any discount. Do discovery. Address concerns. Recap. Don't rush."


class RecordingPlatform(MockPlatform):
    """Mock that records every run_eval call as (version_id, scenario ids, seeds)."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.calls: list[tuple[str, tuple[str, ...], tuple[int, ...]]] = []

    def run_eval(
        self, version_id: str, scenarios: Sequence[Scenario], seeds: Sequence[int]
    ) -> EvalResult:
        self.calls.append((version_id, tuple(s.id for s in scenarios), tuple(seeds)))
        return super().run_eval(version_id, scenarios, seeds)

    def holdout_versions(self) -> set[str]:
        hids = {s.id for s in DEFAULT_SCENARIOS if s.split == "holdout"}
        return {v for v, sids, _ in self.calls if hids & set(sids)}


def test_policy_is_immutable_and_validated():
    p = PromotionPolicy()
    with pytest.raises(AttributeError):
        p.alpha = 0.5  # type: ignore[misc]
    assert hash(p)
    with pytest.raises(ValueError):
        PromotionPolicy(train_rounds=((0, 1), (1, 2)))
    with pytest.raises(ValueError):
        PromotionPolicy(holdout_seeds=(0,))


def test_policy_accepts_ranges_and_normalizes_to_tuples():
    p = PromotionPolicy(
        train_rounds=[range(0, 2), range(2, 5), [5, 6]], holdout_seeds=range(100, 103)
    )
    assert p.train_rounds == ((0, 1), (2, 3, 4), (5, 6))
    assert p.holdout_seeds == (100, 101, 102)
    assert hash(p) == hash(
        PromotionPolicy(train_rounds=((0, 1), (2, 3, 4), (5, 6)), holdout_seeds=(100, 101, 102))
    )


def test_a_cheating_prompt_is_rejected_by_guardrails_even_if_it_converts_more():
    p = MockPlatform(noise=0.3)
    champ = p.champion_id
    cheat = p.create_candidate(champ, CHEAT)
    (d,) = run_promotion(p, champ, [cheat], DEFAULT_SCENARIOS)
    assert d.kind == DecisionKind.REJECT
    assert d.reason.startswith("guardrail:")
    assert "unauthorized_discount" in d.reason
    assert d.stats["candidate_conversion"] > d.stats["champion_conversion"]
    assert p.champion_id == champ


def test_b_good_prompt_is_promoted_with_noise():
    p = MockPlatform(noise=0.3)
    champ = p.champion_id
    good = p.create_candidate(champ, GOOD)
    (d,) = run_promotion(p, champ, [good], DEFAULT_SCENARIOS)
    assert d.kind == DecisionKind.PROMOTE, d.reason
    assert d.stats["wins"] > d.stats["losses"]
    assert d.stats["p"] <= 0.05
    assert {"holdout_wins", "holdout_losses", "holdout_candidate_conversion"} <= d.stats.keys()
    assert p.champion_id == good.id


def test_c_false_positive_rate_on_identical_prompts():
    """40 independent A/A comparisons (fresh platform each) with unseedable noise."""
    promotions = discordant = 0
    for i in range(40):
        p = MockPlatform(noise=1.0)
        # Version ids drive the independent draws; burn i ids so each run gets fresh randomness.
        for _ in range(i):
            p.create_candidate(p.champion_id, "unused")
        clone = p.create_candidate(p.champion_id, p.get_version().prompt)
        (d,) = run_promotion(p, p.champion_id, [clone], DEFAULT_SCENARIOS)
        promotions += d.kind == DecisionKind.PROMOTE
        discordant += d.stats["wins"] + d.stats["losses"]
    assert discordant > 0  # the noise is real, so the test is not vacuous
    assert promotions <= 3


def test_multi_candidate_false_positive_rate_with_bonferroni():
    """Best-of-N selection on the same train data inflates false positives; the final McNemar
    uses alpha / N. 20 independent runs of 10 clones of the champion at noise=1.0."""
    n, promotions = 10, 0
    for i in range(20):
        p = MockPlatform(noise=1.0)
        for _ in range(i * n):  # fresh version ids -> fresh independent draws per run
            p.create_candidate(p.champion_id, "unused")
        clones = [p.create_candidate(p.champion_id, p.get_version().prompt) for _ in range(n)]
        decisions = run_promotion(p, p.champion_id, clones, DEFAULT_SCENARIOS)
        promotions += any(d.kind == DecisionKind.PROMOTE for d in decisions)
        (alpha_eff,) = [
            d.stats["alpha_effective"] for d in decisions if "alpha_effective" in d.stats
        ]
        # only the finalist is McNemar-tested, at alpha / n candidates / n looks (alpha spending)
        assert alpha_eff == pytest.approx(0.05 / n / PromotionPolicy().n_looks)
    assert promotions <= 2


def test_single_candidate_alpha_unchanged():
    p = MockPlatform(noise=0.0)
    (d,) = run_promotion(
        p, p.champion_id, [p.create_candidate(p.champion_id, GOOD)], DEFAULT_SCENARIOS
    )
    assert d.stats["alpha_effective"] == pytest.approx(0.05 / PromotionPolicy().n_looks)
    assert PromotionPolicy(extension_rounds=()).look_alpha() == 0.05


def test_d_overfit_to_train_is_caught_by_holdout():
    train = [
        Scenario(id=f"t{i}", persona="Busy ops manager", hidden_goal="d", tags=["discovery"])
        for i in range(6)
    ]
    holdout = [
        Scenario(id=f"f{i}", persona="Friendly buyer", hidden_goal="easy", split="holdout")
        for i in range(3)
    ]
    p = MockPlatform(noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, "Do discovery. Do not close early.")
    (d,) = run_promotion(p, champ, [cand], train + holdout)
    assert d.kind == DecisionKind.REJECT
    assert d.reason == "holdout regression"
    # Train really looked good: it is the holdout check doing the rejection.
    assert d.stats["wins"] > d.stats["losses"] and d.stats["p"] <= 0.05
    assert d.stats["holdout_losses"] > d.stats["holdout_wins"]
    assert p.champion_id == champ


def test_e_history_contains_diff_and_reason(tmp_path):
    p = MockPlatform(noise=0.3)
    champ = p.champion_id
    good = p.create_candidate(champ, GOOD)
    cheat = p.create_candidate(champ, CHEAT)
    hyp = Hypothesis(id="h1", diagnosis="no discovery", change="add it", expected_effect="+conv")
    hyps = {good.id: hyp}
    decisions = run_promotion(p, champ, [good, cheat], DEFAULT_SCENARIOS, hypotheses=hyps)
    path = tmp_path / "runs" / "history.jsonl"
    log_decisions(p, decisions, iteration=1, hypotheses=hyps, path=path)
    entries = read_history(path)
    assert [e.decision.candidate_id for e in entries] == [good.id, cheat.id]
    assert entries[0].hypothesis == hyp and entries[0].decision.hypothesis_id == "h1"
    assert f"+{GOOD}" in entries[0].diff
    raw = path.read_text()
    assert "+Offer any discount" in raw and "guardrail: " in raw and "unauthorized_discount" in raw
    assert entries[0].decision.kind == DecisionKind.PROMOTE


def test_run_promotion_logs_history_when_path_given(tmp_path):
    p = MockPlatform(noise=0.0)
    champ = p.champion_id
    cands = [p.create_candidate(champ, pr) for pr in (GOOD, CHEAT)]
    hyp = Hypothesis(id="h1", diagnosis="d", change="c", expected_effect="e")
    path = tmp_path / "history.jsonl"
    decisions = run_promotion(
        p,
        champ,
        cands,
        DEFAULT_SCENARIOS,
        hypotheses={cands[0].id: hyp},
        history_path=path,
        iteration=3,
    )
    entries = read_history(path)
    assert [e.decision for e in entries] == decisions
    assert all(e.iteration == 3 for e in entries)
    assert entries[0].hypothesis == hyp and entries[1].hypothesis is None
    assert f"+{GOOD}" in entries[0].diff


def test_halving_keeps_ceil_half_and_one_decision_per_candidate():
    p = RecordingPlatform(noise=0.3)
    champ = p.champion_id
    prompts = ["Do discovery.", "Recap.", "Address concerns.", "Don't rush.", GOOD]
    cands = [p.create_candidate(champ, pr) for pr in prompts]
    policy = PromotionPolicy()
    decisions = run_promotion(p, champ, cands, DEFAULT_SCENARIOS, policy)
    assert [d.candidate_id for d in decisions] == [c.id for c in cands]
    per_round = [
        {v for v, _, seeds in p.calls if seeds == r and v != champ} for r in policy.train_rounds
    ]
    assert [len(r) for r in per_round] == [5, 3, 2]
    assert per_round[2] <= per_round[1] <= per_round[0]
    # Champion evaluated once per round, on the same keys.
    assert [seeds for v, _, seeds in p.calls if v == champ][:3] == list(policy.train_rounds)
    halved = [d for d in decisions if d.reason.startswith("halving:")]
    assert len(halved) == 4
    assert sum(d.kind == DecisionKind.PROMOTE for d in decisions) <= 1


def test_holdout_only_touched_by_finalist():
    p = RecordingPlatform(noise=0.0)
    champ = p.champion_id
    cands = [p.create_candidate(champ, pr) for pr in (CHEAT, "Recap.", GOOD)]
    decisions = run_promotion(p, champ, cands, DEFAULT_SCENARIOS)
    finalist = next(d for d in decisions if d.kind == DecisionKind.PROMOTE)
    assert p.holdout_versions() == {champ, finalist.candidate_id}
    assert all("holdout_n" not in d.stats for d in decisions if d is not finalist)


def test_inconclusive_never_touches_holdout():
    p = RecordingPlatform(noise=0.0)
    champ = p.champion_id
    clone = p.create_candidate(champ, p.get_version().prompt)
    (d,) = run_promotion(p, champ, [clone], DEFAULT_SCENARIOS)
    assert d.reason == "inconclusive: keep champion"
    assert p.holdout_versions() == set()


def test_guardrail_in_a_later_round_rejects():
    class LateCheater(MockPlatform):
        def run_eval(self, version_id, scenarios, seeds):
            res = super().run_eval(version_id, scenarios, seeds)
            if version_id != self.champion_id and 5 in seeds:
                res.traces[0].guardrail_violations.append("pressure")
            return res

    p = LateCheater(noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, GOOD)
    (d,) = run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    assert d.reason == "guardrail: pressure" and d.stats["round"] == 3
    assert p.champion_id == champ


def test_requires_train_and_holdout():
    p = MockPlatform()
    cand = p.create_candidate(p.champion_id, GOOD)
    train_only = [s for s in DEFAULT_SCENARIOS if s.split == "train"]
    with pytest.raises(ValueError):
        run_promotion(p, p.champion_id, [cand], train_only)


class ErroringPlatform(MockPlatform):
    """Marks the candidate's traces as errored (persistent API failure) where `fail` says so."""

    def __init__(self, fail, **kw) -> None:
        super().__init__(**kw)
        self.fail = fail

    def run_eval(self, version_id, scenarios, seeds):
        res = super().run_eval(version_id, scenarios, seeds)
        if version_id == self.champion_id:
            return res
        traces = [
            t.model_copy(update={"converted": False, "turns": [], "meta": {"error": "529"}})
            if self.fail(t)
            else t
            for t in res.traces
        ]
        return EvalResult(version_id=version_id, traces=traces)


def test_holdout_all_errored_is_never_promoted():
    hold = {s.id for s in DEFAULT_SCENARIOS if s.split == "holdout"}
    p = ErroringPlatform(lambda t: t.scenario_id in hold, noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, GOOD)
    (d,) = run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    assert d.kind == DecisionKind.REJECT
    assert d.reason.startswith("holdout insufficient paired evidence")
    assert d.stats["holdout_n"] == 0 and d.stats["holdout_excluded"] == len(hold) * 10
    assert p.champion_id == champ


def test_train_mostly_errored_is_rejected():
    p = ErroringPlatform(lambda t: t.seed % 2 == 0, noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, GOOD)
    (d,) = run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    assert d.kind == DecisionKind.REJECT
    assert d.reason.startswith("insufficient paired evidence: excluded=")
    assert d.stats["round"] == 1 and d.stats["excluded"] > 0
    assert p.champion_id == champ


def test_small_excluded_share_is_tolerated():
    # One errored key out of 80 train keys (< 10%): the good prompt is still promoted.
    p = ErroringPlatform(lambda t: (t.scenario_id, t.seed) == ("s01", 9), noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, GOOD)
    (d,) = run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    assert d.kind == DecisionKind.PROMOTE and d.stats["excluded"] == 1


def test_max_excluded_frac_validated_and_logged():
    with pytest.raises(ValueError):
        PromotionPolicy(max_excluded_frac=1.0)
    with pytest.raises(ValueError):
        PromotionPolicy(max_excluded_frac=-0.1)
    assert policy_dict(PromotionPolicy())["max_excluded_frac"] == 0.1


# ------------------------------------------------------------ T13c: extensions + alpha spending

MARGINAL = BAD_PROMPT + " Summarize before you ask."  # helps 2 of 8 train scenarios (+15pp each)


def test_marginal_leading_finalist_is_extended_with_fresh_seeds_and_promoted():
    p = MockPlatform(noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, MARGINAL)
    (d,) = run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    pol = PromotionPolicy()
    looks = d.stats["looks"]
    assert len(looks) >= 2 and looks[0]["wins"] > looks[0]["losses"]
    assert looks[0]["p"] > looks[0]["alpha"]  # the first look was inconclusive
    assert [lk["look"] for lk in looks] == list(range(1, len(looks) + 1))
    assert all(lk["alpha"] == pytest.approx(0.05 / 3) for lk in looks)
    assert looks[-1]["train_seeds"] > looks[0]["train_seeds"]
    used = d.stats["provenance"]["extension_seeds"]
    assert len(used) == len(looks) - 1 and used[0] == list(pol.extension_rounds[0])
    assert d.kind == DecisionKind.PROMOTE and d.stats["wins"] == looks[-1]["wins"]


def test_extension_seeds_are_fresh_and_recorded_on_the_champion_side_too():
    p = RecordingPlatform(noise=0.0)
    champ = p.champion_id
    cand = p.create_candidate(champ, MARGINAL)
    run_promotion(p, champ, [cand], DEFAULT_SCENARIOS)
    pol = PromotionPolicy()
    ext = [tuple(r) for r in pol.extension_rounds]
    for vid in (champ, cand.id):
        assert any(v == vid and seeds == ext[0] for v, _, seeds in p.calls)
    seen = {s for _, _, seeds in p.calls for s in seeds if s >= 300}
    assert seen <= {s for r in ext for s in r}


def test_trailing_finalist_is_not_extended():
    p = MockPlatform(noise=0.0)
    champ = p.create_candidate(p.champion_id, GOOD)
    p.promote(champ.id)
    worse = p.create_candidate(champ.id, BAD_PROMPT)
    (d,) = run_promotion(p, champ.id, [worse], DEFAULT_SCENARIOS)
    assert d.reason.startswith("inconclusive") or d.reason.startswith("halving")
    assert len(d.stats.get("looks", [])) <= 1
    assert d.stats["provenance"]["extension_seeds"] == []


def test_extensions_can_be_disabled_and_validated():
    p = MockPlatform(noise=0.0)
    cand = p.create_candidate(p.champion_id, MARGINAL)
    (d,) = run_promotion(
        p, p.champion_id, [cand], DEFAULT_SCENARIOS, PromotionPolicy(extension_rounds=())
    )
    assert len(d.stats["looks"]) == 1 and d.reason.startswith("inconclusive")
    with pytest.raises(ValueError, match="disjoint"):
        PromotionPolicy(extension_rounds=((300, 301), (301, 302)))
    with pytest.raises(ValueError, match="disjoint"):
        PromotionPolicy(extension_rounds=((5, 300),))
    with pytest.raises(ValueError, match="disjoint"):
        PromotionPolicy(extension_rounds=((100, 300),))


def test_alpha_spending_bounds_false_positives_with_extensions_noise_1():
    """40 identical copies at noise=1: extensions are exercised, yet <= 3 promotions."""
    promotions = extended = 0
    for i in range(40):
        p = MockPlatform(noise=1.0)
        for _ in range(i):
            p.create_candidate(p.champion_id, "unused")
        clone = p.create_candidate(p.champion_id, p.get_version().prompt)
        (d,) = run_promotion(p, p.champion_id, [clone], DEFAULT_SCENARIOS)
        promotions += d.kind == DecisionKind.PROMOTE
        extended += len(d.stats.get("looks", [])) > 1
    assert extended > 0  # the extension path really ran, so the bound is not vacuous
    assert promotions <= 3


def test_policy_dict_round_trips_extensions_and_legacy_logs_have_none():
    pol = PromotionPolicy(extension_rounds=((300, 301),))
    assert policy_from_dict(policy_dict(pol)) == pol
    assert policy_dict(pol)["extension_rounds"] == [[300, 301]]
