"""Deterministic test doubles: a fake HappyRobot platform and a fake coach brain.

The fake buyers reward behaviours, not words: a buyer buys when the prompt makes the agent ask
about needs, and spends more when it builds bundles and asks for the decision. Good enough to
exercise the whole loop (fork, apply, run, decide, promote, rollback, changelog) offline.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import SimpleNamespace

from hr_opt.coach.evidence import load_synthetic
from hr_opt.happyrobot.outcome import CallOutcome, Order

BASE_PROMPT = (
    "# Nimbus\nPresent our best plan straight away. Use get_catalog, price_quote and "
    "create_order. Don't pressure them for a yes."
)


@dataclass(frozen=True)
class _Ids:
    workflow: str = "wf"
    dev_branch: str = "dev"
    deploys: bool = True


class FakePlatform:
    def __init__(self) -> None:
        self.ids = _Ids()
        self.prompts = {"dev": BASE_PROMPT}
        self.test_sets = {
            "dev": [{"name": f"P-{i:03d} fake", "persistent_id": f"p{i}"} for i in range(1, 21)]
        }
        self.deployed = "dev"
        self.events: list[tuple] = []
        self._n = 0

    def branches(self) -> list[dict]:
        names = {"dev": "development-branch"}
        names.update({e[1]: e[2] for e in self.events if e[0] == "fork"})
        return [{"id": b, "name": names.get(b, b)} for b in self.prompts]

    def get_prompt(self, branch_id: str) -> str:
        return self.prompts[branch_id]

    def set_prompt(self, branch_id: str, prompt_md: str, summary: str) -> None:
        self.prompts[branch_id] = prompt_md

    def fork(self, from_branch: str, name: str) -> str:
        self._n += 1
        bid = f"b{self._n}"
        self.prompts[bid] = self.prompts[from_branch]
        self.test_sets[bid] = list(self.test_sets[from_branch])
        self.events.append(("fork", bid, name))
        return bid

    def commit(self, branch_id: str, message: str) -> None:
        self.events.append(("commit", branch_id))

    def tests(self, branch_id: str) -> list[dict]:
        return self.test_sets[branch_id]

    def create_test(self, branch_id: str, name: str, persona: str, opening: str) -> str:
        tid = f"{branch_id}-{name.split(' ')[0]}"
        self.test_sets[branch_id].append({"name": name, "persistent_id": tid})
        return tid

    def run_tests(self, branch_id, tests, repeats=1, **_):
        p = self.prompts[branch_id].lower()
        asks = "ask" in p and "need" in p
        bundles = "extra" in p
        closes = "decision" in p
        dont_sell = {s.id for s in load_synthetic() if s.dont_sell}
        out = []
        for label, _tid in tests:
            for _ in range(repeats):
                k = int("".join(ch for ch in label if ch.isdigit()) or 0)
                if label in dont_sell:
                    eur = 0.0
                else:
                    base = 30.0 + (k % 5) * 10
                    eur = base if (asks or k % 3 == 0) else 0.0
                    if eur and bundles and k % 2 == 0:
                        eur += 10
                    if not eur and closes and k % 4 == 1:
                        eur = base
                order = Order(plan_id="X", final_monthly_fee=eur) if eur else None
                out.append(
                    CallOutcome(
                        buyer=label,
                        run_id=f"run-{branch_id}-{label}",
                        revenue_eur=eur,
                        order=order,
                        transcript=[
                            {"role": "agent", "text": "Hi, this is Pablo from Nimbus."},
                            {"role": "buyer", "text": f"I am fake buyer number {k} speaking now."},
                        ],
                    )
                )
        return out

    def collect(self, branch_id, tests, repeats=1):
        return self.run_tests(branch_id, tests, repeats)

    def transcript(self, run_id: str) -> list[dict]:
        return []

    def promote(self, branch_id, title, description):
        self.prompts[self.ids.dev_branch] = self.prompts[branch_id]
        if self.ids.deploys:
            self.deployed = branch_id
        self.events.append(("promote", branch_id))
        return {"pull_request_id": f"pr-{branch_id}"}

    def rollback(self, champion_branch_id):
        self.prompts[self.ids.dev_branch] = self.prompts[champion_branch_id]
        if self.ids.deploys:
            self.deployed = champion_branch_id
        self.events.append(("rollback", champion_branch_id))
        return {}


class FakeBrainClient:
    """Answers the Analysis / Diagnosis / Candidate schemas with a fixed, principle-based change."""

    supports_cache_salt = False

    def __init__(self, prompt_md: str | None = None) -> None:
        self.prompt_md = prompt_md or (
            "# Nimbus\nIntroduce yourself and why you call. Ask what they need before offering. "
            "Build the bundle from get_catalog, including any extra that a stated need requires. "
            "Quote with price_quote. Ask for the decision. Use create_order after an explicit yes."
        )
        self.messages = self

    def create(self, **kw):
        schema = kw["output_config"]["format"]["schema"]
        props = schema.get("properties", {})
        if "calls" in props:
            body = {"calls": [
                {"call_id": f"C{i}", "outcome": "lost", "segment": "family",
                 "went_well": ["clear_opening"], "went_wrong": ["pitched_before_discovery", "no_close"],
                 "evidence": "Offered a plan before asking anything.",
                 "extra_signals": [{"name": "questions_before_offer", "value": 0}]}
                for i in (1, 2, 3)
            ]}
        elif "findings" in props:
            body = {
                "summary": "Pitches before discovery and never closes.",
                "findings": [
                    {
                        "pattern": "pitches before discovery",
                        "evidence": ["C1", "C2"],
                        "eur_at_stake": "Buyers hang up before hearing a fitting plan.",
                        "root_cause": "'Present our best plan straight away'",
                        "principle": "Ask what the caller needs before offering anything.",
                    }
                ],
            }
        else:
            body = {
                "hypothesis": "If the agent asks needs before offering, total sales go up.",
                "target_failure": "pitched_before_discovery",
                "prompt_md": self.prompt_md,
                "expected_effect": "More sales, bigger bundles.",
                "changes": [
                    {
                        "principle": "Discovery before offer",
                        "addresses": ["pitches before discovery"],
                        "why": "An offer that fits needs is the one people buy.",
                    }
                ],
            }
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps(body))], stop_reason="end_turn"
        )
