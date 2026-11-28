"""A transient MCP failure must not kill an evaluation (2026-11-28: one refused session handshake
lost a 100-call measurement), and finished runs must be recoverable without new calls."""

from hr_opt.happyrobot.platform import HappyRobotPlatform, Ids
from hr_opt.mcp_bridge.client import MCPToolError

ORDER_MSGS = [
    {"role": "assistant", "content": "", "tool_calls": [{"id": "c", "name": "create_order",
     "args": {"plan_id": "FIB_300", "final_monthly_fee": "29"}}]},
    {"role": "tool", "content": '{"success":true}'},
]


class FlakyHR:
    def __init__(self, fail_every: int = 3):
        self.n = 0
        self.fail_every = fail_every
        self.started: list[str] = []

    def _maybe_fail(self):
        self.n += 1
        if self.n % self.fail_every == 0:
            raise RuntimeError("MCPError: Server returned an error response")  # transport-level

    def start_authoring_session(self, mode):
        return {"authoring_session_id": "s"}

    def run_adversarial_test(self, **kw):
        self._maybe_fail()
        rid = f"r{len(self.started)}"
        self.started.append(rid)
        return {"scenarioRunId": rid}

    def get_adversarial_test_runs(self, **kw):
        self._maybe_fail()
        return {"runs": {"runs": [{"id": r, "status": "completed", "target_run_id": f"t-{r}",
                                   "branch_name": "mine"} for r in self.started]}}

    def get_workflows(self, **kw):
        return {"workflow": {"branches": [{"id": "b", "name": "mine"}, {"id": "o", "name": "other"}]}}

    def view_run(self, **kw):
        self._maybe_fail()
        return {"transcript": {"messages": ORDER_MSGS}}


def _plat(hr):
    return HappyRobotPlatform(ids=Ids(dev_branch="b"), hr=hr, sleep=lambda s: None)


def test_transient_errors_are_retried_and_the_evaluation_completes():
    hr = FlakyHR(fail_every=3)
    outs = _plat(hr).run_tests("b", [("P-001", "t1"), ("P-002", "t2")], repeats=2, poll_s=0)
    assert len(outs) == 4 and all(o.error is None for o in outs)
    assert all(o.revenue_eur == 29 for o in outs)


def test_tool_errors_are_not_retried():
    class Bad(FlakyHR):
        def run_adversarial_test(self, **kw):
            self.n += 1
            raise MCPToolError("test not found")

    hr = Bad()
    try:
        _plat(hr).run_tests("b", [("P-001", "t1")], repeats=1, poll_s=0)
    except MCPToolError:
        pass
    assert hr.n == 1


def test_collect_recovers_finished_runs_without_starting_new_ones():
    hr = FlakyHR(fail_every=1000)
    hr.started = ["old1", "old2", "old3"]
    outs = _plat(hr).collect("b", [("P-001", "t1")], repeats=2)
    assert len(outs) == 2 and all(o.error is None for o in outs)
    assert hr.started == ["old1", "old2", "old3"]  # nothing was started


def test_collect_ignores_runs_from_other_branches():
    hr = FlakyHR(fail_every=1000)

    def runs(**kw):  # newest first: another branch's runs come before ours
        return {"runs": {"runs": [
            {"id": "x1", "status": "completed", "target_run_id": "tx1", "branch_name": "other"},
            {"id": "x2", "status": "completed", "target_run_id": "tx2", "branch_name": "other"},
            {"id": "m1", "status": "completed", "target_run_id": "tm1", "branch_name": "mine"},
        ]}}

    hr.get_adversarial_test_runs = runs
    outs = _plat(hr).collect("b", [("P-001", "t1")], repeats=2)
    assert [o.run_id for o in outs if o.error is None] == ["tm1"]
    assert sum(o.error is not None for o in outs) == 1  # the missing second run is reported, not borrowed


def test_server_side_fetch_failures_are_retried():
    class Fetchy(FlakyHR):
        def run_adversarial_test(self, **kw):
            self.n += 1
            if self.n == 1:
                raise MCPToolError("fetch failed")  # the server's own upstream call failed
            return super().run_adversarial_test(**kw)

    hr = Fetchy(fail_every=1000)
    outs = _plat(hr).run_tests("b", [("P-001", "t1")], repeats=1, poll_s=0)
    assert len(outs) == 1 and outs[0].error is None


def test_a_run_that_cannot_start_is_an_errored_call_not_a_crash():
    class Refused(FlakyHR):
        def run_adversarial_test(self, **kw):
            if kw["testId"] == "t2":
                raise MCPToolError('{"error": "Eval API error: Error: connect ECONNREFUSED 10.0.0.1:8088"}')
            return super().run_adversarial_test(**kw)

    hr = Refused(fail_every=1000)
    outs = _plat(hr).run_tests("b", [("P-001", "t1"), ("P-002", "t2")], repeats=1, poll_s=0)
    by = {o.buyer: o for o in outs}
    assert by["P-001"].error is None and by["P-002"].error is not None
