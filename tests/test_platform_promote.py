"""promote() must approve before merging: HappyRobot requires one approval on every PR into an
environment branch, even an unprotected one (regression: 2026-11-28, 'Needs an approval')."""

from hr_opt.happyrobot.platform import HappyRobotPlatform, Ids


class StubHR:
    def __init__(self, auto_deploy: bool):
        self.calls: list[str] = []
        self.auto_deploy = auto_deploy
        self.approved = False
        self.dev_head = "c0"
        self.live = "c0"

    def start_authoring_session(self, mode):
        return {"authoring_session_id": "s"}

    def create_pull_request(self, **kw):
        self.calls.append("create_pr")
        return {"pull_request": {"id": "pr1", "source_commit_id": "c1"}}

    def review_pull_request(self, **kw):
        self.calls.append(f"review:{kw['type']}")
        self.approved = kw["type"] == "approve"

    def merge_pull_request(self, **kw):
        self.calls.append("merge")
        if not self.approved:
            raise RuntimeError("Needs an approval")
        self.dev_head = "m1"
        if self.auto_deploy:
            self.live = "m1"
        return {"ok": True}

    def get_workflows(self, **kw):
        return {"workflow": {"branches": [{"id": "dev", "head_commit_id": self.dev_head}]}}

    def get_deployment_targets(self, **kw):
        return {"targets": [{"id": "t-dev", "environment": "development",
                             "latest_deployment": {"commit_id": self.live}}]}

    def create_deployment(self, **kw):
        self.calls.append("deploy")
        self.live = self.dev_head
        return {"ok": True}


def _platform(hr):
    return HappyRobotPlatform(ids=Ids(dev_branch="dev"), hr=hr, sleep=lambda s: None)


def test_promote_approves_before_merge_and_relies_on_auto_deploy():
    hr = StubHR(auto_deploy=True)
    out = _platform(hr).promote("cand", "t", "d", wait_s=0)
    assert hr.calls == ["create_pr", "review:approve", "merge"]
    assert out["auto_deployed"] is True


def test_promote_deploys_explicitly_when_auto_deploy_does_not_happen():
    hr = StubHR(auto_deploy=False)
    out = _platform(hr).promote("cand", "t", "d", wait_s=0)
    assert hr.calls[-1] == "deploy" and hr.live == "m1" and out["auto_deployed"] is False
