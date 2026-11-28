"""The coach's stages: YAML prompts, deterministic failure ranking, one-change rule, core metrics."""

from hr_opt.coach import brain
from hr_opt.coach import loop as loop_mod
from hr_opt.coach.evidence import Scored, core_metrics
from hr_opt.coach.fake import FakeBrainClient, FakePlatform
from hr_opt.happyrobot.outcome import CallOutcome, Order


def _calls(n):
    return [
        CallOutcome(buyer=f"P-{i:03d}", revenue_eur=40.0 if i % 2 else 0.0,
                    order=Order(final_monthly_fee=40.0) if i % 2 else None)
        for i in range(1, n + 1)
    ]


def _analysis(rows):
    return brain.Analysis(calls=[
        brain.CallAnalysis(call_id=c, outcome=o, segment=seg, went_well=[], went_wrong=tags,
                           evidence="", extra_signals=[brain.Signal(name="q", value=v)])
        for c, o, seg, tags, v in rows
    ])


def test_every_stage_prompt_loads_from_yaml_with_the_sales_manual():
    for stage in ("analyze", "diagnose", "hypothesize"):
        text = brain._system(stage)
        assert brain.prompt_file(stage)["system"].strip()[:40] in text
        assert "## Your sales manual" in text
    assert brain.max_changed_lines() > 0


def test_rank_failures_by_frequency_and_skips_correct_no_sales():
    a = _analysis([
        ("C1", "lost", "family", ["no_close", "monologue"], 1),
        ("C2", "lost", "single", ["no_close"], 3),
        ("C3", "correct_no_sale", "retired", ["no_close"], 0),
        ("C4", "won", "family", ["monologue", "no_close"], 2),
    ])
    ranked = brain.rank_failures(a, _calls(4))
    assert [r["tag"] for r in ranked] == ["no_close", "monologue"]
    assert ranked[0]["calls"] == 3 and "C3" not in ranked[0]["examples"]
    assert ranked[0]["eur_lost"] == 40.0  # C2 lost the typical won order (40)
    assert ranked == brain.rank_failures(a, _calls(4))  # deterministic
    assert brain.segments(a)["family"] == {"won": 1, "lost": 1, "correct_no_sale": 0}
    assert brain.extra_signals(a) == {"q": 1.5}


def test_rank_failures_puts_money_before_frequency():
    a = _analysis([
        ("C1", "won", "single", ["monologue"], 0),
        ("C2", "lost", "family", ["no_close"], 0),
        ("C3", "won", "single", ["monologue"], 0),
    ])
    ranked = brain.rank_failures(a, _calls(3))
    assert [r["tag"] for r in ranked] == ["no_close", "monologue"]  # 1 lost sale > 2 minor gripes


def test_changed_lines_counts_one_edit():
    old = "a\nb\nc\nd"
    assert brain.changed_lines(old, "a\nB\nc\nd") == 2
    assert brain.changed_lines(old, old) == 0


def test_core_metrics_are_the_four_agreed_numbers():
    rows = [Scored("P-1", "train", 40, 40), Scored("P-2", "train", 0, 0),
            Scored("P-3", "holdout", 60, 60), Scored("S-1", "synthetic", -50, 30, ["x"]),
            Scored("P-4", "train", 0, 0, error="timeout")]
    m = core_metrics(rows)
    assert m["all"] == {"calls": 4, "orders": 3, "total_sales": 130.0,
                        "price_per_order": 43.33, "avg_orders": 0.75}
    assert m["train"]["orders"] == 1 and m["train"]["calls"] == 2


def test_a_change_that_is_too_big_is_repaired_once_then_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    monkeypatch.setattr(loop_mod, "append_changelog", lambda *a, **k: None)
    monkeypatch.setattr(loop_mod, "append_history", lambda e: None)
    huge = "\n".join(f"line {i} use get_catalog price_quote create_order" for i in range(40))
    plat = FakePlatform()
    r = loop_mod.run_iteration(plat, FakeBrainClient(prompt_md=huge), loop_mod.CoachConfig(),
                               loop_mod.State(), log=lambda *_: None)
    assert r["decision"] == "reject" and "one change per iteration" in r["reason"]
    # The champion was measured for diagnosis, but no candidate was forked and nothing deployed.
    assert not any(e[0] == "fork" and "candidate" in e[2] for e in plat.events)
    assert not any(e[0] == "promote" for e in plat.events)


def test_ab_compares_two_branches_on_the_same_buyers(tmp_path, monkeypatch):
    from hr_opt.coach import ab

    monkeypatch.setattr(ab, "AB_DIR", tmp_path)
    plat = FakePlatform()
    a = plat.fork("dev", "champion/teddy")
    b = plat.fork("dev", "champion/juan")
    plat.set_prompt(b, FakeBrainClient().prompt_md, "better")
    r = ab.run_ab(plat, "champion/teddy", "champion/juan", repeats=2)
    assert r["metrics"]["b"]["all"]["total_sales"] > r["metrics"]["a"]["all"]["total_sales"]
    assert r["paired"]["public"]["delta_eur"] > 0 and a != b
    assert "B - A" in ab.report(r)


def test_a_crash_during_evaluation_can_be_resumed(tmp_path, monkeypatch):
    import pytest

    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    monkeypatch.setattr(loop_mod, "append_changelog", lambda *a, **k: None)
    monkeypatch.setattr(loop_mod, "append_history", lambda e: None)
    plat = FakePlatform()
    real_eval = loop_mod.evaluate
    calls = {"n": 0}

    def crashing(platform, branch_id, cfg):
        calls["n"] += 1
        if "diag" not in str(branch_id) and calls["n"] > 1:
            raise RuntimeError("MCPError: Server returned an error response")
        return real_eval(platform, branch_id, cfg)

    monkeypatch.setattr(loop_mod, "evaluate", crashing)
    with pytest.raises(RuntimeError):
        loop_mod.run_iteration(plat, FakeBrainClient(), loop_mod.CoachConfig(freeze_hhmm="23:59"),
                               loop_mod.State(), log=lambda *_: None)
    assert (tmp_path / "ev" / "it1-plan.json").exists()  # the plan survived the crash
    r = loop_mod.resume_iteration(plat, loop_mod.CoachConfig(freeze_hhmm="23:59"), loop_mod.State(),
                                  log=lambda *_: None)
    assert r["decision"] == "promote" and (tmp_path / "ev" / "it1-candidate.json").exists()
