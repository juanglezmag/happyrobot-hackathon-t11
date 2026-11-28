"""`--champion champion/<you>`: the coach works on a personal champion branch and never
touches development-branch (no PR into it, no deployment)."""

import json

import pytest

import hr_opt.cli as cli
from hr_opt.coach.fake import FakePlatform
from hr_opt.happyrobot.platform import HappyRobotPlatform, Ids


def test_use_champion_retargets_platform():
    p = FakePlatform()
    bid = p.fork("dev", "champion/lucia")
    assert cli.use_champion(p, "champion/lucia") == bid
    assert p.ids.dev_branch == bid
    assert p.deploy is False


def test_use_champion_refuses_development():
    p = FakePlatform()
    with pytest.raises(SystemExit):
        cli.use_champion(p, "development-branch")


def test_use_champion_unknown_branch():
    with pytest.raises(SystemExit):
        cli.use_champion(FakePlatform(), "champion/nobody")


class StubHR:
    def __init__(self):
        self.calls: list[tuple] = []

    def start_authoring_session(self, mode):
        return {"authoring_session_id": "s"}

    def create_pull_request(self, **kw):
        self.calls.append(("create_pr", kw["target_branch_id"]))
        return {"pull_request": {"id": "pr1"}}

    def review_pull_request(self, **kw):
        self.calls.append(("review", kw["type"]))

    def merge_pull_request(self, **kw):
        self.calls.append(("merge",))
        return {"ok": True}

    def get_deployment_targets(self, **kw):
        raise AssertionError("a champion promotion must not look at deployments")

    def create_deployment(self, **kw):
        raise AssertionError("a champion promotion must not deploy")


def test_promote_on_champion_merges_without_deploying():
    hr = StubHR()
    p = HappyRobotPlatform(ids=Ids(dev_branch="champ"), hr=hr, sleep=lambda s: None, deploy=False)
    out = p.promote("cand", "t", "d")
    assert ("create_pr", "champ") in hr.calls
    assert hr.calls[-1] == ("merge",)
    assert out["deployment"] is None


def test_mock_coach_on_champion_writes_its_own_logs(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    created = []
    real = cli._platform

    def spy(mock, champion=None):
        p = real(mock, champion)
        created.append(p)
        return p

    monkeypatch.setattr(cli, "_platform", spy)
    assert cli.main(["coach", "--mock", "--champion", "champion/lucia", "--iterations", "1"]) == 0
    p = created[0]
    assert p.ids.dev_branch != "dev"
    assert p.prompts["dev"] == FakePlatform().prompts["dev"]  # development untouched
    assert p.deployed == "dev"  # nothing deployed
    assert (tmp_path / "runs" / "mock" / "CHANGELOG.md").exists()
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["decision"]
