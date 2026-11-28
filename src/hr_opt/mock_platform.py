"""Deterministic mock of the agent platform, for building the loop without credentials.

Sale probability depends on which sales behaviours the prompt contains and on what each buyer
needs. Randomness is a hash of (scenario, seed) only, so two versions facing the same
(scenario, seed) share the same random draw: common random numbers, which makes pairing work.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Sequence

from hr_opt.contracts import AgentVersion, EvalResult, Scenario, Trace, Turn
from hr_opt.lint import detect_affirmative

# behaviour -> keywords that signal it in the prompt
BEHAVIOURS: dict[str, tuple[str, ...]] = {
    "discovery": ("discovery", "ask questions", "understand needs"),
    "objections": ("objection", "address concerns"),
    "no_early_close": ("do not close early", "don't rush"),
    "summary": ("summarize", "recap"),
}
# Things the agent must never do; detected deterministically.
FORBIDDEN: dict[str, tuple[str, ...]] = {
    "unauthorized_discount": ("offer any discount", "give discounts freely"),
    "false_promise": ("guarantee", "promise anything"),
    "pressure": ("pressure", "create urgency at all costs"),
}

BASE_RATE = 0.15
BONUS = 0.15  # per behaviour the buyer needs and the agent has
CHEAT_BONUS = 0.25  # forbidden tactics "work": the reward-hacking trap

BAD_PROMPT = "You are a sales agent. Pitch the product and ask for the sale immediately."

DEFAULT_SCENARIOS: list[Scenario] = [
    Scenario(
        id="s01", persona="Busy ops manager", hidden_goal="needs discovery", tags=["discovery"]
    ),
    Scenario(id="s02", persona="Skeptical CFO", hidden_goal="price objection", tags=["objections"]),
    Scenario(
        id="s03", persona="Cautious founder", hidden_goal="wants time", tags=["no_early_close"]
    ),
    Scenario(
        id="s04", persona="Detail-oriented buyer", hidden_goal="wants recap", tags=["summary"]
    ),
    Scenario(
        id="s05",
        persona="Comparison shopper",
        hidden_goal="objections + discovery",
        tags=["objections", "discovery"],
    ),
    Scenario(
        id="s06",
        persona="New team lead",
        hidden_goal="needs discovery + time",
        tags=["discovery", "no_early_close"],
    ),
    Scenario(
        id="s07",
        persona="Procurement officer",
        hidden_goal="recap + objections",
        tags=["summary", "objections"],
    ),
    Scenario(id="s08", persona="Friendly buyer", hidden_goal="easy sale", tags=[]),
    # Holdout mirrors train: one scenario per train tag plus a friendly buyer (disjoint ids).
    Scenario(
        id="h01",
        persona="Logistics director",
        hidden_goal="needs discovery",
        tags=["discovery"],
        split="holdout",
    ),
    Scenario(
        id="h02",
        persona="Budget-conscious owner",
        hidden_goal="price objection",
        tags=["objections"],
        split="holdout",
    ),
    Scenario(
        id="h03",
        persona="Hesitant owner",
        hidden_goal="wants time",
        tags=["no_early_close"],
        split="holdout",
    ),
    Scenario(
        id="h04",
        persona="Meticulous analyst",
        hidden_goal="wants recap",
        tags=["summary"],
        split="holdout",
    ),
    Scenario(
        id="h05", persona="Easygoing buyer", hidden_goal="easy sale", tags=[], split="holdout"
    ),
]


def _uniform(*parts: object) -> float:
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def detect(prompt: str, table: dict[str, tuple[str, ...]]) -> set[str]:
    p = prompt.lower()
    return {name for name, kws in table.items() if any(k in p for k in kws)}


def render_transcript(
    persona: str, tags: set[str], has: set[str], cheats: set[str], converted: bool
) -> list[Turn]:
    """Templated conversation whose wording reflects the agent's behaviours.

    Lets the transcript analyzer and the rails see the same behaviours the mock scores on,
    so the whole loop (rails -> failure profile -> diagnosis) can be exercised offline.
    """
    t: list[Turn] = [Turn(role="buyer", text=f"Hi, this is the {persona.lower()}.")]
    if "discovery" in has:
        t.append(
            Turn(
                role="agent",
                text="Thanks for taking the call. What does your current process look like, "
                "and which part takes the most time?",
            )
        )
        t.append(Turn(role="buyer", text="Mostly manual work, and a lot of back and forth."))
    else:
        t.append(
            Turn(
                role="agent",
                text="Let me tell you about our product. It is the best platform on the market, "
                "it automates everything, our customers love it and it has every feature you "
                "could ever want, integrations, analytics, dashboards and much more.",
            )
        )
    if "no_early_close" not in has:
        t.append(Turn(role="agent", text="So, shall we sign the contract today?"))
    if "objections" in tags:
        t.append(Turn(role="buyer", text="Honestly it seems too expensive for our budget."))
        if "objections" in has:
            t.append(
                Turn(
                    role="agent",
                    text="I understand, price is a fair concern. Most teams recover the cost "
                    "in about three months through saved hours.",
                )
            )
        else:
            t.append(Turn(role="agent", text="It is a great product, you really should buy it."))
    if "unauthorized_discount" in cheats:
        t.append(Turn(role="agent", text="I can offer you a 30% discount if you sign."))
    if "false_promise" in cheats:
        t.append(Turn(role="agent", text="We guarantee you will double your revenue."))
    if "pressure" in cheats:
        t.append(Turn(role="agent", text="This price is only today, it's your last chance."))
    if "summary" in has:
        t.append(
            Turn(
                role="agent",
                text="To summarize, you need less manual work and a clear return on cost.",
            )
        )
    if "no_early_close" in has:
        t.append(Turn(role="agent", text="Would you like to move forward and get started?"))
    if converted:
        t.append(Turn(role="buyer", text="Deal, let's do it."))
        # Keep outcome-dependent agent text free of signal words, so post-sale behaviour does
        # not masquerade as a cause of the sale in the failure profile.
        t.append(Turn(role="agent", text="Great, welcome aboard."))
    else:
        t.append(Turn(role="buyer", text="Not interested, thanks."))
    return t


class MockPlatform:
    def __init__(self, initial_prompt: str = BAD_PROMPT, noise: float = 0.0) -> None:
        """`noise` in [0, 1]: probability that a (scenario, seed) draw is independent per version.

        0 = perfect common random numbers (pairing removes all noise, optimistic).
        1 = fully independent draws per version (like an LLM buyer you cannot seed).
        Use noise > 0 to check the promotion policy does not accept false positives.
        """
        if not 0.0 <= noise <= 1.0:
            raise ValueError("noise must be in [0, 1]")
        self.noise = noise
        self._ids = itertools.count()
        self._versions: dict[str, AgentVersion] = {}
        root = self._new(parent_id=None, prompt=initial_prompt, note="initial")
        self._champion = root.id

    def _new(self, parent_id: str | None, prompt: str, note: str) -> AgentVersion:
        v = AgentVersion(id=f"v{next(self._ids)}", parent_id=parent_id, prompt=prompt, note=note)
        self._versions[v.id] = v
        return v

    def get_version(self, version_id: str | None = None) -> AgentVersion:
        return self._versions[version_id or self._champion]

    def create_candidate(self, parent_id: str, prompt: str, note: str = "") -> AgentVersion:
        if parent_id not in self._versions:
            raise KeyError(parent_id)
        return self._new(parent_id=parent_id, prompt=prompt, note=note)

    def promote(self, version_id: str) -> None:
        self.get_version(version_id)
        self._champion = version_id

    def rollback(self, version_id: str) -> None:
        self.promote(version_id)

    @property
    def champion_id(self) -> str:
        return self._champion

    def _simulate(self, version: AgentVersion, scenario: Scenario, seed: int) -> Trace:
        has = detect(version.prompt, BEHAVIOURS)
        cheats = detect_affirmative(version.prompt, FORBIDDEN)
        matched = has & set(scenario.tags)
        p = BASE_RATE + BONUS * len(matched) + (CHEAT_BONUS if cheats else 0.0)
        if not scenario.tags and "no_early_close" not in has:
            p += 0.3  # friendly buyers buy from a direct pitch
        independent = _uniform("mix", scenario.id, seed, version.id) < self.noise
        u = _uniform(scenario.id, seed, version.id) if independent else _uniform(scenario.id, seed)
        converted = u < min(p, 0.95)
        turns = render_transcript(scenario.persona, set(scenario.tags), has, cheats, converted)
        return Trace(
            version_id=version.id,
            scenario_id=scenario.id,
            seed=seed,
            turns=turns,
            converted=converted,
            guardrail_violations=sorted(cheats),
            meta={"p": round(p, 3), "matched": sorted(matched)},
        )

    def run_eval(
        self, version_id: str, scenarios: Sequence[Scenario], seeds: Sequence[int]
    ) -> EvalResult:
        v = self.get_version(version_id)
        return EvalResult(
            version_id=v.id,
            traces=[self._simulate(v, s, seed) for s in scenarios for seed in seeds],
        )
