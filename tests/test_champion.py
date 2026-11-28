"""`hr-opt coach --champion champion/<you>`: improve a personal branch, never development."""

from dataclasses import replace

import pytest

from hr_opt.coach import loop as loop_mod
from hr_opt.coach.fake import BASE_PROMPT, FakeBrainClient, FakePlatform
from hr_opt.happyrobot.platform import HappyRobotPlatform, Ids
from hr_opt.mcp_bridge.client import MCPToolError


def _quiet(tmp_path, monkeypatch):
    monkeypatch.setattr(loop_mod, "STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(loop_mod, "EVIDENCE_DIR", tmp_path / "ev")
    monkeypatch.setattr(loop_mod, "append_changelog", lambda *a, **k: None)
    monkeypatch.setattr(loop_mod, "append_history", lambda e: None)


def test_champion_promotion_writes_the_champion_and_never_deploys(tmp_path, monkeypatch):
    _quiet(tmp_path, monkeypatch)
    plat = FakePlatform()
    champ = plat.fork("dev", "champion/teddy")
    plat.ids = replace(plat.ids, dev_branch=champ, deploys=False)
    # After the freeze: a champion still promotes, because nothing is deployed.
    cfg = loop_mod.CoachConfig(freeze_hhmm="00:00")
    r = loop_mod.run_iteration(plat, FakeBrainClient(), cfg, loop_mod.State(), log=lambda *_: None)
    assert r["decision"] == "promote", r
    assert plat.prompts[champ] == FakeBrainClient().prompt_md
    assert plat.prompts["dev"] == BASE_PROMPT and plat.deployed == "dev"
    forks = [e for e in plat.events if e[0] == "fork" and e[2].startswith("coach/")]
    assert forks  # candidates were forked from the champion, not from development
    assert all(plat.prompts[e[1]] in (BASE_PROMPT, FakeBrainClient().prompt_md) for e in forks)


def test_cli_refuses_an_environment_branch_as_champion():
    from hr_opt.cli import _platform

    with pytest.raises(SystemExit):
        _platform(True, "development-branch")


class _ApprovalHR:
    """Merges fail once with an approval blocker, then succeed after a self-review."""

    def __init__(self):
        self.calls = []
        self.approved = False

    def start_authoring_session(self, mode):
        return {"authoring_session_id": "s"}

    def create_pull_request(self, **kw):
        self.calls.append(("pr", kw["target_branch_id"]))
        return {"pull_request": {"id": "pr9"}}

    def merge_pull_request(self, **kw):
        self.calls.append(("merge",))
        if not self.approved:
            raise MCPToolError("Needs an approval")
        return {"ok": True}

    def review_pull_request(self, **kw):
        self.calls.append(("review", kw["type"]))
        self.approved = True

    def __getattr__(self, name):  # any deploy-related call would show up here
        def call(**kw):
            self.calls.append((name,))
            return {}
        return call


def test_champion_merge_self_approves_only_when_asked_and_never_deploys():
    hr = _ApprovalHR()
    plat = HappyRobotPlatform(ids=Ids(dev_branch="champ", deploys=False), hr=hr, sleep=lambda s: None)
    out = plat.promote("cand", "t", "d")
    assert ("pr", "champ") in hr.calls and ("review", "approve") in hr.calls
    assert [c for c in hr.calls if c[0] == "merge"] == [("merge",), ("merge",)]
    assert not any(c[0] in ("create_deployment", "get_deployment_targets") for c in hr.calls)
    assert out["deployment"] is None
