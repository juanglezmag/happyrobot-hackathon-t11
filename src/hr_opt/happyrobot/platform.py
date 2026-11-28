"""The coach's hands: HappyRobot operations on top of Juan's MCP connector (`servers.happyrobot`).

Every call below was first exercised by hand through the same MCP tools on 2026-11-28, which
is where the response shapes come from. Shapes are parsed defensively all the same.

Safety rules enforced here, not by convention:
- Candidates live on `coach/*` branches forked from the champion; development is only written
  through `promote` / `rollback`, and both go through a PR merge so that development-branch
  always holds the deployed prompt.
- Tests always run on the candidate's own branch, never on development-branch.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from hr_opt.happyrobot.outcome import CallOutcome, parse_outcome


TRANSIENT_TOOL_ERROR = re.compile(
    r"fetch failed|timed? ?out|temporar|rate.?limit|too many requests|unavailable|ECONNRESET|"
    r"ECONNREFUSED|Eval API error|socket hang up|\b50[234]\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Ids:
    """`dev_branch` is the branch the coach improves: development-branch by default, or a
    personal champion branch (`hr-opt coach --champion champion/<you>`) with `deploys=False`."""

    workflow: str = "01a21eb2-2f68-7a2f-a924-f5b35286c898"
    dev_branch: str = "01a21eb2-2f6f-7502-8c10-6bf717136da6"
    deploys: bool = True  # False for a champion branch: merge only, never approve or deploy
    web_call_node: str = "01a21eb2-2f8c-75f1-8417-3ea68594dc76"
    agent_node: str = "01a21eb2-2f8c-75f1-8417-3ea307f9b7a1"
    prompt_node: str = "01a21eb2-2f8c-75f1-8417-3e9ff0310e82"


class HappyRobotPlatform:
    def __init__(self, ids: Ids | None = None, hr: Any = None, sleep: Callable = time.sleep,
                 retries: int = 6, start_gap_s: float = 0.25):
        if hr is None:
            from servers import happyrobot as hr  # generated wrappers (Juan's connector)
        self.hr = hr
        self.ids = ids or Ids()
        self.sleep = sleep
        self.retries = retries
        self.start_gap_s = start_gap_s
        self._session: str | None = None

    # ------------------------------------------------------------------ helpers
    def session(self) -> str:
        if self._session is None:
            out = self._call(self.hr.start_authoring_session, mode="classic")
            self._session = out["authoring_session_id"]
        return self._session

    def _target(self, branch_id: str) -> dict:
        return {"type": "branch", "use_case_id": self.ids.workflow, "branch_id": branch_id}

    # ------------------------------------------------------------------ prompt
    def get_prompt(self, branch_id: str) -> str:
        out = self._call(self.hr.get_node_schema, target=self._target(branch_id), node_id=self.ids.prompt_node)
        return out["current_values"]["prompt"]

    def set_prompt(self, branch_id: str, prompt_md: str, summary: str) -> None:
        self._call(
            self.hr.update_prompt,
            target=self._target(branch_id),
            prompt_node_id=self.ids.prompt_node,
            summary=summary[:300],
            newMarkdown=prompt_md,
            authoring_session_id=self.session(),
        )

    # ------------------------------------------------------------------ branches
    def branches(self) -> list[dict]:
        return self._call(self.hr.get_workflows, workflow_id=self.ids.workflow)["workflow"]["branches"]

    def head_commit(self, branch_id: str) -> str:
        return next(b["head_commit_id"] for b in self.branches() if b["id"] == branch_id)

    def fork(self, from_branch: str, name: str) -> str:
        out = self._call(
            self.hr.create_branch,
            use_case_id=self.ids.workflow,
            branch_id=from_branch,
            name=name,
            authoring_session_id=self.session(),
        )
        bid = _find_key(out, "id", within="branch") or _find_key(out, "branch_id")
        if not bid:  # fall back to a lookup by name
            bid = next(b["id"] for b in self.branches() if b["name"] == name)
        return bid

    def commit(self, branch_id: str, message: str) -> None:
        self.hr.commit_branch(
            use_case_id=self.ids.workflow,
            branch_id=branch_id,
            message=message[:512],
            authoring_session_id=self.session(),
        )

    # ------------------------------------------------------------------ tests
    def tests(self, branch_id: str) -> list[dict]:
        out = self._call(self.hr.get_adversarial_tests, useCaseId=self.ids.workflow, branchId=branch_id)
        return out.get("scenarios", [])

    def create_test(self, branch_id: str, name: str, persona: str, opening: str) -> str:
        test = {
            "targetUseCaseId": self.ids.workflow,
            "targetAgentNodePersistentId": self.ids.agent_node,
            "mode": "whole_run",
            "seeds": [{"data": {}, "kind": "trigger", "persistent_id": self.ids.web_call_node}],
            "targetEnvironment": "development",
            "name": name,
            "description": "Synthetic buyer (coach bench). Not a scorer test.",
            "adversarialPrompt": persona,
            "openingMessage": opening,
            "maxAdversaryMessages": 16,
            "timeoutSeconds": 600,
            "respectBusinessHours": False,
        }
        out = self.hr.create_adversarial_test(
            test=test, branchId=branch_id, authoring_session_id=self.session()
        )
        return _find_key(out, "persistent_id") or _find_key(out, "id")

    def _call(self, fn: Callable, /, **kw: Any) -> Any:
        """One platform call with bounded retries for transient transport errors.

        Each MCP call opens its own session; under load the server can refuse the handshake
        (2026-11-28: `MCPError` in `initialize` killed a 100-call measurement). A tool error the
        server reports for the call itself (`MCPToolError`) is not retried.
        """
        from hr_opt.mcp_bridge.client import MCPToolError

        for attempt in range(self.retries + 1):
            try:
                return fn(**kw)
            except MCPToolError as e:
                # A tool error is usually permanent (bad id, refused action) and is not retried,
                # unless the server says its own upstream call failed (2026-11-28: "fetch failed"
                # in run_adversarial_test crashed C1).
                if not TRANSIENT_TOOL_ERROR.search(str(e)) or attempt == self.retries:
                    raise
                self.sleep(min(60.0, 2.0 * 2**attempt))
            except Exception:
                if attempt == self.retries:
                    raise
                self.sleep(min(60.0, 2.0 * 2**attempt))
        raise AssertionError("unreachable")

    def _start(self, branch_id: str, test_id: str) -> str:
        out = self._call(
            self.hr.run_adversarial_test,
            testId=test_id,
            useCaseId=self.ids.workflow,
            branchId=branch_id,
            respectBusinessHours=False,
            authoring_session_id=self.session(),
        )
        return _find_key(out, "scenarioRunId") or _find_key(out, "id") or ""

    def _runs(self, branch_id: str, test_id: str) -> list[dict]:
        out = self._call(
            self.hr.get_adversarial_test_runs,
            testId=test_id, useCaseId=self.ids.workflow, branchId=branch_id,
        )
        runs = out.get("runs", {})
        return runs.get("runs", []) if isinstance(runs, dict) else runs

    def transcript(self, run_id: str) -> list[dict]:
        out = self._call(
            self.hr.view_run,
            run_id=run_id, use_case_id=self.ids.workflow, action="node", node_id=self.ids.agent_node,
        )
        return (out.get("transcript") or {}).get("messages", [])

    def _outcomes(self, jobs: list[tuple[str, str]], done: dict[str, dict]) -> list[CallOutcome]:
        """(label, run_id) jobs + finished e2e runs -> parsed outcomes; a failed fetch is an
        errored call, never a crash of the whole evaluation."""

        def fetch(job: tuple[str, str]) -> CallOutcome:
            label, run_id = job
            r = done.get(run_id)
            if not r or r.get("status") != "completed" or not r.get("target_run_id"):
                return CallOutcome(buyer=label, run_id=run_id, error=(r or {}).get("status", "timeout"))
            try:
                msgs = self.transcript(r["target_run_id"])
            except Exception as e:  # noqa: BLE001 - recorded on the call, counted by the error stop rule
                return CallOutcome(buyer=label, run_id=r["target_run_id"], error=f"fetch: {type(e).__name__}")
            return parse_outcome(label, msgs, r["target_run_id"])

        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(fetch, jobs))

    def run_tests(
        self,
        branch_id: str,
        tests: Iterable[tuple[str, str]],  # (buyer label, test persistent id)
        repeats: int = 1,
        timeout_s: float = 900,
        poll_s: float = 15,
        tail_share: float = 0.95,
        tail_grace_s: float = 120,
    ) -> list[CallOutcome]:
        """Start every (test x repeat) at once, wait for all, return parsed outcomes.

        Polls each test once per round (not once per repeat), and stops polling a test once all
        of its runs are finished. Straggler cutoff: once `tail_share` of the runs are finished,
        the rest get `tail_grace_s` more; any still running then count as errored (timeout),
        so one stuck call cannot hold the whole evaluation for `timeout_s`.
        """
        jobs: list[tuple[str, str, str]] = []
        n_failed = 0
        for label, tid in tests:
            for _ in range(repeats):
                try:
                    run_id = self._start(branch_id, tid)
                except Exception:  # noqa: BLE001 - retried inside _call; now an errored call
                    n_failed += 1
                    run_id = f"start-failed-{label}-{n_failed}"
                jobs.append((label, tid, run_id))
                if self.start_gap_s:
                    self.sleep(self.start_gap_s)
        want: dict[str, set[str]] = {}
        for _label, tid, run_id in jobs:
            if not run_id.startswith("start-failed-"):  # never started: nothing to wait for
                want.setdefault(tid, set()).add(run_id)
        n_live = sum(len(v) for v in want.values())
        done: dict[str, dict] = {}
        deadline = time.monotonic() + timeout_s
        tail_deadline: float | None = None
        while len(done) < n_live and time.monotonic() < deadline:
            if tail_deadline is None and len(done) >= tail_share * n_live:
                tail_deadline = time.monotonic() + tail_grace_s
            if tail_deadline is not None and time.monotonic() >= tail_deadline:
                break
            self.sleep(poll_s)
            for tid, ids in want.items():
                if ids <= done.keys():
                    continue
                try:
                    runs = self._runs(branch_id, tid)
                except Exception:  # noqa: BLE001 - retried inside _call; try again next round
                    continue
                for r in runs:
                    if r.get("id") in ids and r.get("status") in ("completed", "failed", "canceled"):
                        done[r["id"]] = r
        return self._outcomes([(label, run_id) for label, _tid, run_id in jobs], done)

    def collect(
        self, branch_id: str, tests: Iterable[tuple[str, str]], repeats: int = 1
    ) -> list[CallOutcome]:
        """Recover results already on a branch: the newest `repeats` finished runs per test.
        Used when an evaluation's calls ran but its process died before collecting them."""
        # The runs lookup returns a test's runs on EVERY branch that shares it (public tests have
        # the same id on all forks of development), newest first. Keep only this branch's runs.
        # (2026-11-28: without this, C0 and the start measurement collected a teammate's runs.)
        name = next((b.get("name") for b in self.branches() if b.get("id") == branch_id), None)
        if not name:
            raise RuntimeError(f"branch {branch_id} not found: cannot attribute its runs")
        jobs: list[tuple[str, str]] = []
        done: dict[str, dict] = {}
        for label, tid in tests:
            finished = [r for r in self._runs(branch_id, tid)
                        if r.get("branch_name") == name
                        and r.get("status") in ("completed", "failed", "canceled")][:repeats]
            for r in finished:
                done[r["id"]] = r
                jobs.append((label, r["id"]))
            jobs += [(label, f"missing-{label}-{i}") for i in range(repeats - len(finished))]
        return self._outcomes(jobs, done)

    # ------------------------------------------------------------------ promote / rollback
    def dev_target(self) -> str:
        out = self.hr.get_deployment_targets(use_case_id=self.ids.workflow)
        targets = out.get("targets") or out.get("deployment_targets") or []
        return next(t["id"] for t in targets if t.get("environment") == "development")

    def _dev_live_commit(self) -> str | None:
        out = self.hr.get_deployment_targets(use_case_id=self.ids.workflow)
        dev = next((t for t in out.get("targets", []) if t.get("environment") == "development"), {})
        return (dev.get("latest_deployment") or {}).get("commit_id")

    def promote(self, branch_id: str, title: str, description: str, wait_s: float = 90) -> dict:
        """PR candidate -> development-branch, approve, merge, make sure development deploys it.

        HappyRobot needs one approval on every PR into an environment branch, protected or not
        (docs: pipeline-and-rules, "Approvals apply to every pull request into the branch").
        development-branch's merge rule allows self-approval, so the coach approves its own PR.
        Development auto-deploys on PR merge; we only deploy explicitly if that did not happen.
        """
        pr = self.hr.create_pull_request(
            use_case_id=self.ids.workflow,
            source_branch_id=branch_id,
            target_branch_id=self.ids.dev_branch,
            title=title[:200],
            description=description,
            authoring_session_id=self.session(),
        )
        pr_id = _find_key(pr, "id", within="pull_request") or _find_key(pr, "pull_request_id")
        if not self.ids.deploys:
            return {"pull_request_id": pr_id, "merged": self._merge_champion(pr_id),
                    "auto_deployed": False, "deployment": None}
        self.hr.review_pull_request(
            use_case_id=self.ids.workflow,
            pull_request_id=pr_id,
            type="approve",
            authoring_session_id=self.session(),
        )
        merged = self.hr.merge_pull_request(
            use_case_id=self.ids.workflow,
            pull_request_id=pr_id,
            authoring_session_id=self.session(),
        )
        commit = self.head_commit(self.ids.dev_branch)  # merge result, may be a merge commit
        live = self._dev_live_commit()
        for _ in range(int(wait_s // 10)):  # bounded polls, so a stubbed sleep never spins
            if live == commit:
                break
            self.sleep(10)
            live = self._dev_live_commit()
        dep = None
        if live != commit:
            dep = self.hr.create_deployment(
                use_case_id=self.ids.workflow,
                target_id=self.dev_target(),
                authoring_session_id=self.session(),
            )
        return {"pull_request_id": pr_id, "merged": merged, "auto_deployed": dep is None, "deployment": dep}

    def _merge_champion(self, pr_id: str) -> Any:
        """Merge into a personal champion branch. It is not an environment branch, so no
        approval rule is expected; if the platform still asks for one, self-approve once."""
        from hr_opt.mcp_bridge.client import MCPToolError

        merge = lambda: self.hr.merge_pull_request(  # noqa: E731
            use_case_id=self.ids.workflow, pull_request_id=pr_id,
            authoring_session_id=self.session(),
        )
        try:
            return merge()
        except MCPToolError as e:
            if "approv" not in str(e).lower():
                raise
            self.hr.review_pull_request(
                use_case_id=self.ids.workflow, pull_request_id=pr_id, type="approve",
                authoring_session_id=self.session(),
            )
            return merge()

    def rollback(self, champion_branch_id: str) -> dict:
        """Restore a kept champion's prompt on development-branch, then deploy it.

        Redeploying the old branch alone is not enough: development-branch would keep the
        regressed prompt, and the next iteration forks its champion and candidate from there.
        So the rollback goes through the same path as a promotion (fork dev, write the old
        prompt, commit, PR, merge, deploy): development-branch and the deployment stay equal.
        """
        prompt = self.get_prompt(champion_branch_id)
        if prompt == self.get_prompt(self.ids.dev_branch):
            return {"skipped": "the target already runs that prompt"}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bid = self.fork(self.ids.dev_branch, f"coach/rollback-{stamp}")
        self.set_prompt(bid, prompt, "coach rollback: restore previous champion prompt")
        self.commit(bid, f"coach rollback: restore prompt of branch {champion_branch_id}")
        out = self.promote(
            bid,
            "coach rollback",
            f"Deployed champion regressed against its promotion record. Restores the prompt "
            f"of champion branch `{champion_branch_id}`.",
        )
        return {"rollback_branch": bid, **out}


def _find_key(obj: Any, key: str, within: str | None = None) -> str | None:
    """First string value for `key` (optionally inside a sub-object named `within`)."""
    if within and isinstance(obj, dict) and isinstance(obj.get(within), dict):
        v = obj[within].get(key)
        if isinstance(v, str):
            return v
    stack = [obj]
    while stack:
        cur = stack.pop(0)
        if isinstance(cur, dict):
            if isinstance(cur.get(key), str):
                return cur[key]
            stack.extend(cur.values())
        elif isinstance(cur, list):
            stack.extend(cur)
    return None
