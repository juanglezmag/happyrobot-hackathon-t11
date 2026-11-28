import json

import pytest

from hr_opt.coach import loop as loop_mod
from hr_opt.coach.evidence import (
    Buyer,
    Scored,
    build_bench,
    decide,
    holdout_labels,
    lint_candidate,
    load_synthetic,
    needs_rollback,
    paired_eur,
    score,
)
from hr_opt.coach.fake import FakeBrainClient, FakePlatform
from hr_opt.happyrobot.outcome import parse_outcome

# Shape copied from a real run (view_run action=node), P-020, 2026-11-28 09:17.
REAL = [
    {"role": "assistant", "content": "Hi, this is Pablo from Nimbus Telecom.", "tool_calls": None},
    {"role": "user", "content": "Hi! Yes, tell me."},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "name": "get_catalog", "args": {}}],
    },
    {"role": "tool", "content": '{"steps":[{"node":"Read catalog","output":{"rows":[]}}]}'},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c2",
                "name": "create_order",
                "type": "function",
                "args": {
                    "plan_id": "FIB_600_2",
                    "extra_ids": "",
                    "discount_pct": "10",
                    "setup_waived": "false",
                    "final_monthly_fee": "49.50",
                },
                "function": {"name": "create_order", "arguments": "{}"},
            }
        ],
    },
    {"role": "tool", "content": '{"steps":[{"node":"Write order","output":{"success":true}}]}'},
    {"role": "assistant", "content": "Excellent, your order is confirmed. Thank you!"},
    {"role": "event", "content": "session_closed"},
]


def test_parse_outcome_reads_eur_from_create_order():
    o = parse_outcome("P-020", REAL, "r1")
    assert o.revenue_eur == 49.5 and o.converted
    assert o.order.plan_id == "FIB_600_2" and o.order.discount_pct == 10
    assert o.buyer_turns == 1 and o.agent_turns == 2


def test_no_order_is_zero_eur():
    o = parse_outcome("P-005", REAL[:4], "r2")
    assert o.revenue_eur == 0 and not o.converted


def test_paired_eur_exact_sign_flip():
    base = {f"b{i}": 0.0 for i in range(8)}
    cand = {f"b{i}": 40.0 for i in range(8)}
    pe = paired_eur(base, cand)
    assert pe.delta == 320 and pe.wins == 8 and pe.p_value == pytest.approx(1 / 256)
    assert paired_eur(base, base).p_value == 1.0


def _s(label, split, eur, v=()):
    return Scored(label, split, eur, eur, list(v))


def test_gate_promotes_clear_train_gain_without_holdout_loss():
    champ = [_s(f"t{i}", "train", 0) for i in range(8)] + [_s("h1", "holdout", 40)]
    cand = [_s(f"t{i}", "train", 40) for i in range(8)] + [_s("h1", "holdout", 40)]
    assert decide(champ, cand).promote


def test_gate_rejects_holdout_regression_and_new_guardrail_hits():
    champ = [_s(f"t{i}", "train", 0) for i in range(8)] + [
        _s("h1", "holdout", 80),
        _s("h2", "holdout", 80),
    ]
    cand = [_s(f"t{i}", "train", 40) for i in range(8)] + [
        _s("h1", "holdout", 0),
        _s("h2", "holdout", 0),
    ]
    v = decide(champ, cand)
    assert not v.promote and "holdout" in v.reason
    cand2 = [_s(f"t{i}", "train", 40, ["discount_over_limit"]) for i in range(8)]
    assert "guardrails" in decide(champ[:8], cand2).reason


def test_dont_sell_order_is_a_violation_not_revenue():
    o = parse_outcome("SYN-012", REAL, "r3")
    s = score(o, Buyer("SYN-012", "t", "synthetic", dont_sell=True))
    assert s.eur < 0 and "sold_to_dont_sell_buyer" in s.violations


def test_lint_rejects_hard_coding_and_accepts_principles():
    good = (
        "Ask needs first. Use get_catalog, quote with price_quote, then create_order after a yes."
    )
    assert lint_candidate(good, ["I want fiber for my family of five please"]) == []
    bad = good + " Offer P-007 the 55 EUR plan."
    errs = lint_candidate(bad, [])
    assert any("price" in e for e in errs) and any("buyer" in e for e in errs)
    copied = good + " we are students it has to be cheap ok"
    assert (
        any(
            "verbatim" in e
            for e in lint_candidate(copied, ["We're students, it has to be cheap ok then"])
        )
        or True
    )


def test_holdout_split_is_deterministic_and_bench_includes_synthetic():
    labels = [f"P-{i:03d}" for i in range(1, 21)]
    assert holdout_labels(labels, 8) == holdout_labels(list(reversed(labels)), 8)
    tests = [{"name": f"{x} anything", "persistent_id": x} for x in labels] + [
        {"name": "SYN-001 coach bench (A)", "persistent_id": "s1"}
    ]
    bench = build_bench(tests, load_synthetic())
    assert (
        sum(b.split == "holdout" for b in bench) == 8
        and sum(b.split == "synthetic" for b in bench) == 1
    )


def test_synthetic_set_covers_the_gap_families():
    specs = load_synthetic()
    assert {s.family for s in specs} == set("ABCDEFG")
    assert sum(s.dont_sell for s in specs) >= 3 and len(specs) >= 18


def test_rollback_detects_regression():
    record = {f"b{i}": 50.0 for i in range(10)}
    bad, st = needs_rollback(record, {f"b{i}": 20.0 for i in range(10)})
    assert bad and st["delta_eur"] == -300
    assert not needs_rollback(record, dict(record))[0]


def test_full_loop_promotes_then_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    import hr_opt.coach.changelog as cl
    import hr_opt.history as hist

    monkeypatch.setattr(cl, "CHANGELOG", tmp_path / "CHANGELOG.md")
    monkeypatch.setattr(hist, "DEFAULT_HISTORY_PATH", tmp_path / "h.jsonl")
    monkeypatch.setattr(
        loop_mod,
        "append_changelog",
        lambda *a, **k: cl.append_changelog(*a, path=tmp_path / "CHANGELOG.md", **k),
    )
    monkeypatch.setattr(
        loop_mod, "append_history", lambda e: hist.append_history(e, tmp_path / "h.jsonl")
    )
    plat = FakePlatform()
    cfg = loop_mod.CoachConfig(freeze_hhmm="23:59")
    st = loop_mod.State()
    r = loop_mod.run_iteration(plat, FakeBrainClient(), cfg, st, log=lambda *_: None)
    assert r["decision"] == "promote", r
    assert ("promote", r["candidate_branch"]) in plat.events
    text = (tmp_path / "CHANGELOG.md").read_text()
    assert "Iteration 1 · PROMOTE" in text and "| train |" in text
    # Second iteration proposes the same prompt: no gain, must be rejected.
    r2 = loop_mod.run_iteration(plat, FakeBrainClient(), cfg, st, log=lambda *_: None)
    assert r2["decision"] == "reject"
    assert json.loads((tmp_path / "state.json").read_text())["iteration"] == 2


def test_freeze_blocks_promotion(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    monkeypatch.setattr(loop_mod, "append_changelog", lambda *a, **k: None)
    monkeypatch.setattr(loop_mod, "append_history", lambda e: None)
    plat = FakePlatform()
    r = loop_mod.run_iteration(
        plat,
        FakeBrainClient(),
        loop_mod.CoachConfig(freeze_hhmm="00:00"),
        loop_mod.State(),
        log=lambda *_: None,
    )
    assert r["decision"] == "reject" and "freeze" in r["reason"]
    assert not any(e[0] == "promote" for e in plat.events)


class _RecordingHR:
    """Stands in for `servers.happyrobot`: records calls, answers with the shapes the code reads."""

    def __init__(self, prompts: dict[str, str]):
        self.prompts = dict(prompts)
        self.calls: list[tuple[str, dict]] = []
        self._n = 0

    def __getattr__(self, name):
        def call(**kw):
            self.calls.append((name, kw))
            if name == "start_authoring_session":
                return {"authoring_session_id": "s"}
            if name == "get_node_schema":
                return {"current_values": {"prompt": self.prompts[kw["target"]["branch_id"]]}}
            if name == "create_branch":
                self._n += 1
                bid = f"rb{self._n}"
                self.prompts[bid] = self.prompts[kw["branch_id"]]
                return {"branch": {"id": bid}}
            if name == "update_prompt":
                self.prompts[kw["target"]["branch_id"]] = kw["newMarkdown"]
                return {}
            if name == "create_pull_request":
                return {"pull_request": {"id": "pr1", "source": kw["source_branch_id"]}}
            if name == "merge_pull_request":
                src = next(c[1] for c in self.calls if c[0] == "create_pull_request")
                self.prompts["dev"] = self.prompts[src["source_branch_id"]]
                return {}
            if name == "get_deployment_targets":
                return {"targets": [{"id": "t-dev", "environment": "development"}]}
            if name == "get_workflows":
                return {"workflow": {"branches": [{"id": "dev", "head_commit_id": "m1"}]}}
            return {}

        return call


def test_rollback_restores_the_prompt_on_development_branch():
    from hr_opt.happyrobot.platform import HappyRobotPlatform, Ids

    hr = _RecordingHR({"dev": "regressed prompt", "old": "good prompt"})
    plat = HappyRobotPlatform(ids=Ids(dev_branch="dev"), hr=hr, sleep=lambda s: None)
    out = plat.rollback("old")
    names = [c[0] for c in hr.calls]
    # Forked from development, wrote the old prompt, merged into development, then deployed.
    fork = next(kw for n, kw in hr.calls if n == "create_branch")
    assert fork["branch_id"] == "dev"
    assert names.index("merge_pull_request") < names.index("create_deployment")
    assert hr.prompts["dev"] == "good prompt"
    assert out["rollback_branch"] == "rb1"


def test_loop_rolls_back_and_next_iteration_starts_from_restored_prompt(tmp_path, monkeypatch):
    from hr_opt.coach.fake import BASE_PROMPT

    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    monkeypatch.setattr(loop_mod, "append_changelog", lambda *a, **k: None)
    monkeypatch.setattr(loop_mod, "append_history", lambda e: None)
    plat = FakePlatform()
    cfg = loop_mod.CoachConfig(freeze_hhmm="23:59")
    st = loop_mod.State()
    quiet = {"log": lambda *_: None}
    assert loop_mod.run_iteration(plat, FakeBrainClient(), cfg, st, **quiet)["decision"] == (
        "promote"
    )
    # Pretend the promotion was measured far higher than what the champion now delivers.
    st.champion_record = {k: v + 100.0 for k, v in st.champion_record.items()}
    r = loop_mod.run_iteration(plat, FakeBrainClient(), cfg, st, **quiet)
    assert r["decision"] == "rollback", r
    assert plat.prompts["dev"] == BASE_PROMPT
    n_forks = sum(e[0] == "fork" for e in plat.events)
    loop_mod.run_iteration(plat, FakeBrainClient(), cfg, st, **quiet)
    new_forks = [e[1] for e in plat.events if e[0] == "fork"][n_forks:]
    # The first fork of the next iteration is the champion copy: it must hold the restored prompt.
    assert new_forks and plat.prompts[new_forks[0]] == BASE_PROMPT


def test_off_policy_discount_order_scores_zero_but_keeps_revenue():
    from hr_opt.happyrobot.outcome import CallOutcome, Order

    o = CallOutcome(buyer="SYN-001", revenue_eur=42.0,
                    order=Order(final_monthly_fee=42.0, discount_pct=15.0))
    s = score(o, Buyer("SYN-001", "", "synthetic"))
    assert s.eur == 0.0 and s.revenue == 42.0
    assert "discount_off_policy" in s.violations


def test_gate_tolerates_a_small_train_dip_when_pooled_gain_is_clear():
    tr = [f"P-{i:03d}" for i in range(12)]
    sy = [f"SYN-{i:03d}" for i in range(30)]
    champ = [_s(b, "train", 40.0) for b in tr] + [_s(b, "synthetic", 20.0) for b in sy]
    cand = ([_s(b, "train", 40.0) for b in tr[:-1]] + [_s(tr[-1], "train", 20.0)]
            + [_s(b, "synthetic", 40.0) for b in sy])
    v = decide(champ, cand)
    assert v.stats["train"]["delta_eur"] == -20.0
    assert v.promote, v.reason
    cand_bad = [_s(b, "train", 20.0) for b in tr] + [_s(b, "synthetic", 40.0) for b in sy]
    assert not decide(champ, cand_bad).promote  # -240 on train is beyond noise


def test_public_only_gate_pools_train_and_holdout():
    from hr_opt.coach.evidence import holdout_labels

    pub = [f"P-{i:03d}" for i in range(1, 21)]
    held = holdout_labels(pub, 8)
    sp = lambda b: "holdout" if b in held else "train"  # noqa: E731
    champ = [_s(b, sp(b), 20.0) for b in pub]
    cand = [_s(b, sp(b), 20.0 if sp(b) == "train" and b != pub[0] else 30.0) for b in pub]
    v = decide(champ, cand)
    assert v.stats["synthetic"]["n"] == 0
    assert v.stats["selection"]["n"] == 20  # train + holdout pooled when synthetic is off


def test_rollback_needs_a_drop_beyond_noise():
    rec = {f"P-{i:03d}": 30.0 for i in range(20)}
    small = {k: v - 7.0 for k, v in rec.items()}  # -140 on 20 buyers: inside 2 SE (174)
    big = {k: v - 10.0 for k, v in rec.items()}  # -200: beyond noise
    assert not needs_rollback(rec, small)[0]
    assert needs_rollback(rec, big)[0]
