"""Lab: deterministic promotion policy. Claude proposes, this module decides.

Pipeline for N candidates against the current champion (see docs/BRIEF.md T1):
1. Guardrails first: any rails violation rejects a candidate before conversion matters.
2. Successive halving on train scenarios over disjoint seed rounds, with accumulated evidence.
3. Exact McNemar on the finalist's accumulated train evidence. An inconclusive finalist that
   leads (wins > losses) is EXTENDED with fresh seeds (`PromotionPolicy.extension_rounds`, at
   most 2 by default) and re-tested; the alpha is spent equally over the planned looks (see
   `PromotionPolicy.look_alpha`), so the extensions cannot inflate false positives.
4. Regression suite (T11): the finalist must not lose previously fixed train keys.
5. Holdout check (only for the finalist), then `platform.promote`.

The decision itself is the pure `decide_batch` over a trace source; `run_promotion` feeds it
from the platform and `replay.replay` from stored traces, so both always run the same logic.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime
from math import ceil
from pathlib import Path
from typing import Any

from hr_opt.contracts import (
    AgentVersion,
    Decision,
    DecisionKind,
    EvalResult,
    Hypothesis,
    Scenario,
    Trace,
)
from hr_opt.history import log_decisions
from hr_opt.platform import AgentPlatform
from hr_opt.rails import Rule, with_rails
from hr_opt.regression_suite import add_fixed_keys
from hr_opt.regression_suite import suite_keys as read_suite_keys
from hr_opt.segments import per_scenario
from hr_opt.stats import mcnemar_exact, paired_counts


@dataclass(frozen=True)
class PromotionPolicy:
    """Every threshold of the promotion policy. Immutable so a decision can cite it.

    `regression_tolerance` is the number of net losses (losses - wins) allowed on regression
    suite keys. 0 is strict: under high noise (high A/A discordance in `hr-opt calibrate`) a
    genuinely equal-or-better candidate loses some suite keys by chance alone, so 0 will block
    good candidates. When A/A discordance is high, use a tolerance > 0 (e.g. about the expected
    number of discordant suite keys, discordance x suite size / 2); this needs no new evals.
    """

    alpha: float = 0.05
    min_discordant: int = 5
    train_rounds: tuple[tuple[int, ...], ...] = ((0, 1), (2, 3, 4), (5, 6, 7, 8, 9))
    holdout_seeds: tuple[int, ...] = tuple(range(100, 110))
    # Bonferroni: the finalist is best-of-N on the same train data, so test it at alpha / N.
    multiplicity_correction: bool = True
    # Max share of keys that may be dropped from pairing (errored traces) before a comparison
    # is considered too thin to decide anything.
    max_excluded_frac: float = 0.1
    # Regression suite: max net losses (losses - wins) allowed on suite keys.
    regression_tolerance: int = 0
    # Fresh train seeds to extend an inconclusive-but-leading finalist (T13c): each round is one
    # extra look. Must be disjoint from train rounds, holdout seeds and (checked by the loop)
    # profile seeds. () disables extensions.
    extension_rounds: tuple[tuple[int, ...], ...] = (
        tuple(range(300, 310)),
        tuple(range(310, 320)),
    )

    @property
    def n_looks(self) -> int:
        """Planned looks at the finalist's evidence: the first test plus each extension."""
        return 1 + len(self.extension_rounds)

    def look_alpha(self, n_tests: int = 1) -> float:
        """Alpha of EACH look: alpha / n_tests (Bonferroni over candidates) / n_looks.

        Alpha spending, equal split: the total alpha is divided evenly over the looks that are
        planned before any data is seen. By the union bound, P(any look rejects a true null)
        <= n_looks * (alpha / n_tests / n_looks) = alpha / n_tests, whatever the correlation
        between looks (accumulated evidence is correlated, so this is conservative). Simple and
        valid; an O'Brien-Fleming-like spend would give more power at the last look but a
        near-useless first one at these sample sizes.
        """
        return self.alpha / max(1, n_tests) / self.n_looks

    def __post_init__(self) -> None:
        # Accept ranges/lists; store hashable, immutable tuples.
        rounds = tuple(tuple(int(s) for s in r) for r in self.train_rounds)
        object.__setattr__(self, "train_rounds", rounds)
        object.__setattr__(self, "holdout_seeds", tuple(int(s) for s in self.holdout_seeds))
        ext = tuple(tuple(int(s) for s in r) for r in self.extension_rounds)
        object.__setattr__(self, "extension_rounds", ext)
        if not self.train_rounds or not all(self.train_rounds):
            raise ValueError("train_rounds must be non-empty tuples of seeds")
        seeds = [s for r in self.train_rounds for s in r]
        if len(seeds) != len(set(seeds)):
            raise ValueError("train_rounds must be disjoint")
        if not self.holdout_seeds or set(seeds) & set(self.holdout_seeds):
            raise ValueError("holdout_seeds must be non-empty and disjoint from train seeds")
        ext_seeds = [s for r in ext for s in r]
        if not all(ext) or len(ext_seeds) != len(set(ext_seeds)):
            raise ValueError("extension_rounds must be disjoint, non-empty tuples of seeds")
        if set(ext_seeds) & (set(seeds) | set(self.holdout_seeds)):
            raise ValueError("extension_rounds must be disjoint from train rounds and holdout")
        if not 0 < self.alpha < 1 or self.min_discordant < 0:
            raise ValueError("bad alpha / min_discordant")
        if not 0 <= self.max_excluded_frac < 1:
            raise ValueError("max_excluded_frac must be in [0, 1)")
        if self.regression_tolerance < 0:
            raise ValueError("regression_tolerance must be >= 0")


def _merge(version_id: str, results: Sequence[EvalResult]) -> EvalResult:
    return EvalResult(version_id=version_id, traces=[t for r in results for t in r.traces])


def _railed(result: EvalResult, rules: tuple[Rule, ...] | None = None) -> EvalResult:
    traces = [with_rails(t, rules) for t in result.traces]
    return EvalResult(version_id=result.version_id, traces=traces)


def _violations(result: EvalResult) -> list[str]:
    return sorted({v for t in result.traces for v in t.guardrail_violations})


def _paired_stats(champion: EvalResult, candidate: EvalResult) -> dict:
    pc = paired_counts(champion, candidate)
    # Conversion over the paired (non-errored) keys only, so both rates share a denominator.
    return {
        "wins": pc.b,
        "losses": pc.c,
        "n": pc.n,
        "excluded": pc.excluded,
        "p": mcnemar_exact(pc.b, pc.c, "greater"),
        "champion_conversion": (pc.both + pc.c) / pc.n if pc.n else 0.0,
        "candidate_conversion": (pc.both + pc.b) / pc.n if pc.n else 0.0,
    }


def insufficient_evidence(stats: dict, max_excluded_frac: float, prefix: str = "") -> str | None:
    """Reason string if paired evidence is empty or too much of it was excluded, else None."""
    n, excluded = stats[f"{prefix}n"], stats[f"{prefix}excluded"]
    total = n + excluded
    if n == 0 or excluded / total > max_excluded_frac:
        return f"insufficient paired evidence: excluded={excluded}/{total}"
    return None


def is_significant(wins: int, losses: int, p: float, alpha: float, min_discordant: int) -> bool:
    """The single significance rule for "candidate beats champion" on paired evidence.

    Shared by `run_promotion` (final McNemar) and `calibrate` (A/A noise test), so calibration
    measures exactly the rule that promotes.
    """
    return p <= alpha and wins > losses and wins + losses >= min_discordant


# A trace source: (version_id, scenario ids, seeds) -> EvalResult over scenario ids x seeds.
# Live promotion reads it from the platform; replay reads it from stored traces.
Fetch = Callable[[str, Sequence[str], Sequence[int]], EvalResult]


@dataclass(frozen=True)
class Verdict:
    """Outcome for one candidate of a batch; `run_promotion` turns it into a `Decision`."""

    candidate_id: str
    kind: DecisionKind
    reason: str
    stats: dict


@dataclass(frozen=True)
class BatchOutcome:
    verdicts: list[Verdict]  # same order as the candidate ids
    promoted: str | None = None
    # Train keys the champion failed and the promoted finalist converted (regression suite).
    fixed_keys: tuple[tuple[str, int], ...] = ()


def _key_str(keys: Sequence[tuple[str, int]]) -> str:
    return ",".join(f"{sid}@{seed}" for sid, seed in keys)


def decide_batch(
    fetch: Fetch,
    champion_id: str,
    candidate_ids: Sequence[str],
    train_ids: Sequence[str],
    holdout_ids: Sequence[str],
    policy: PromotionPolicy,
    *,
    rules: tuple[Rule, ...] | None = None,
    suite_keys: Sequence[tuple[str, int]] = (),
) -> BatchOutcome:
    """The decision core: guardrails -> halving -> McNemar -> regression suite -> holdout.

    Deterministic given what `fetch` returns, and free of side effects other than calling
    `fetch` (no promotion, no logging): `run_promotion` calls it with the platform, `replay`
    with stored traces. `rules=None` uses the default rails file. `suite_keys` are regression
    keys; only those on a train scenario are used.
    """
    ids = list(candidate_ids)
    train_ids, holdout_ids = list(train_ids), list(holdout_ids)
    train_set = set(train_ids)
    suite = sorted({(str(s), int(k)) for s, k in suite_keys if s in train_set})
    # Every candidate entering the pipeline counts, guardrail-rejected ones included.
    n_tests = len(ids) if policy.multiplicity_correction else 1
    alpha_eff = policy.look_alpha(n_tests)  # per look (alpha spending)
    provenance: dict[str, Any] = {
        "batch": ids,
        "train_scenarios": train_ids,
        "holdout_scenarios": holdout_ids,
        "suite_keys": [[s, k] for s, k in suite],
        # Extension seeds actually used by the finalist (filled in below, in order).
        "extension_seeds": [],
    }

    champ_rounds: list[EvalResult] = []
    cand_rounds: dict[str, list[EvalResult]] = {cid: [] for cid in ids}
    verdicts: dict[str, Verdict] = {}

    def decide(cid: str, kind: DecisionKind, reason: str, stats: dict) -> None:
        full = {"policy": policy_dict(policy), **stats, "provenance": provenance}
        verdicts[cid] = Verdict(cid, kind, reason, full)

    def railed(vid: str, sids: Sequence[str], seeds: Sequence[int]) -> EvalResult:
        return _railed(fetch(vid, sids, seeds), rules)

    def finish(promoted: str | None = None, fixed: Sequence[tuple[str, int]] = ()) -> BatchOutcome:
        return BatchOutcome([verdicts[c] for c in ids], promoted, tuple(fixed))

    def train_stats(cid: str) -> dict:
        champ = _merge(champion_id, champ_rounds[: len(cand_rounds[cid])])
        cand = _merge(cid, cand_rounds[cid])
        # Train only (T13d): per-segment conversion on the same paired keys.
        return {**_paired_stats(champ, cand), "per_scenario": per_scenario(champ, cand)}

    survivors = list(ids)
    for k, seeds in enumerate(policy.train_rounds, start=1):
        if not survivors:
            break
        champ_rounds.append(railed(champion_id, train_ids, seeds))
        for cid in list(survivors):
            res = railed(cid, train_ids, seeds)
            cand_rounds[cid].append(res)
            if bad := _violations(res):
                survivors.remove(cid)
                stats = {**train_stats(cid), "round": k, "violations": bad}
                decide(cid, DecisionKind.REJECT, f"guardrail: {','.join(bad)}", stats)
        stats_by = {cid: train_stats(cid) for cid in survivors}
        for cid in list(survivors):
            if why := insufficient_evidence(stats_by[cid], policy.max_excluded_frac):
                survivors.remove(cid)
                decide(cid, DecisionKind.REJECT, why, {**stats_by[cid], "round": k})
        ranked = sorted(
            survivors,
            key=lambda c: (
                -(stats_by[c]["wins"] - stats_by[c]["losses"]),
                -stats_by[c]["candidate_conversion"],
                survivors.index(c),
            ),
        )
        last = k == len(policy.train_rounds)
        keep = 1 if last else max(1, ceil(len(ranked) / 2))
        for cid in ranked[keep:]:
            why = "not top survivor after final round" if last else "eliminated"
            decide(
                cid,
                DecisionKind.REJECT,
                f"halving: {why} (round {k})",
                {**stats_by[cid], "round": k},
            )
        survivors = ranked[:keep]

    if not survivors:
        return finish()

    (finalist,) = survivors
    looks: list[dict[str, Any]] = []
    extensions = iter(policy.extension_rounds)
    while True:
        stats = {
            "round": len(policy.train_rounds),
            **train_stats(finalist),
            "alpha_effective": alpha_eff,
        }
        w, losses = stats["wins"], stats["losses"]
        looks.append(
            {
                "look": len(looks) + 1,
                "train_seeds": len({t.seed for r in cand_rounds[finalist] for t in r.traces}),
                "wins": w,
                "losses": losses,
                "n": stats["n"],
                "p": stats["p"],
                "alpha": alpha_eff,
            }
        )
        stats["looks"] = looks
        if why := insufficient_evidence(stats, policy.max_excluded_frac):
            decide(finalist, DecisionKind.REJECT, why, stats)
            return finish()
        if is_significant(w, losses, stats["p"], alpha_eff, policy.min_discordant):
            break
        # Inconclusive. Only a leading finalist is worth more seeds; it gets fresh ones.
        fresh = next(extensions, None) if w > losses else None
        if fresh is None:
            decide(finalist, DecisionKind.REJECT, "inconclusive: keep champion", stats)
            return finish()
        provenance["extension_seeds"].append(list(fresh))
        champ_rounds.append(railed(champion_id, train_ids, fresh))
        cand_rounds[finalist].append(railed(finalist, train_ids, fresh))
        if bad := _violations(cand_rounds[finalist][-1]):
            stats = {**train_stats(finalist), "round": len(policy.train_rounds), "looks": looks}
            stats.update({"alpha_effective": alpha_eff, "violations": bad})
            decide(finalist, DecisionKind.REJECT, f"guardrail: {','.join(bad)}", stats)
            return finish()

    champ_train = _merge(champion_id, champ_rounds).by_key()
    cand_train = _merge(finalist, cand_rounds[finalist]).by_key()

    # Regression suite (train keys only): previously fixed failures must stay fixed.
    if suite:
        champ_s, cand_s = _suite_traces(
            railed, champion_id, finalist, suite, champ_train, cand_train
        )
        sw = sl = sn = 0
        lost: list[tuple[str, int]] = []
        for key in suite:
            ct, xt = champ_s[key], cand_s[key]
            if ct.meta.get("error") or xt.meta.get("error"):
                continue
            sn += 1
            if xt.converted and not ct.converted:
                sw += 1
            elif ct.converted and not xt.converted:
                sl += 1
                lost.append(key)
        stats.update({"suite_n": sn, "suite_excluded": len(suite) - sn})
        stats.update({"suite_wins": sw, "suite_losses": sl})
        stats["suite_lost_keys"] = [[s, k] for s, k in lost]
        if bad := sorted({v for key in suite for v in cand_s[key].guardrail_violations}):
            stats["suite_violations"] = bad
            decide(finalist, DecisionKind.REJECT, f"guardrail: {','.join(bad)}", stats)
            return finish()
        # An unmeasurable suite must not pass silently (e.g. every suite key errored).
        if why := insufficient_evidence(stats, policy.max_excluded_frac, "suite_"):
            reason = why.replace(
                "insufficient paired evidence", "insufficient paired evidence (suite)"
            )
            decide(finalist, DecisionKind.REJECT, reason, stats)
            return finish()
        if sl - sw > policy.regression_tolerance:
            decide(finalist, DecisionKind.REJECT, f"regression: {_key_str(lost)}", stats)
            return finish()

    # Holdout: touched only now, only for the finalist (principle 4).
    h_champ = railed(champion_id, holdout_ids, policy.holdout_seeds)
    h_cand = railed(finalist, holdout_ids, policy.holdout_seeds)
    hs = _paired_stats(h_champ, h_cand)
    bad = _violations(h_cand)
    stats.update({f"holdout_{k}": v for k, v in hs.items()})
    stats["holdout_violations"] = bad
    if not bad and (why := insufficient_evidence(stats, policy.max_excluded_frac, "holdout_")):
        decide(finalist, DecisionKind.REJECT, f"holdout {why}", stats)
        return finish()
    if bad or hs["losses"] > hs["wins"]:
        decide(finalist, DecisionKind.REJECT, "holdout regression", stats)
        return finish()

    reason = f"promoted: wins={w} losses={losses} p={stats['p']:.4f}; holdout ok"
    decide(finalist, DecisionKind.PROMOTE, reason, stats)
    fixed = sorted(
        key
        for key, ct in champ_train.items()
        if not ct.converted
        and not ct.meta.get("error")
        and cand_train[key].converted
        and not cand_train[key].meta.get("error")
    )
    return finish(finalist, fixed)


def _suite_traces(
    railed: Callable[[str, Sequence[str], Sequence[int]], EvalResult],
    champion_id: str,
    finalist: str,
    suite: Sequence[tuple[str, int]],
    champ_train: dict[tuple[str, int], Trace],
    cand_train: dict[tuple[str, int], Trace],
) -> tuple[dict[tuple[str, int], Trace], dict[tuple[str, int], Trace]]:
    """Paired traces on the suite keys: reuse train evidence, evaluate only the missing keys
    (seeds outside the train rounds), champion first, one call per scenario."""
    missing: dict[str, list[int]] = {}
    for sid, seed in suite:
        if (sid, seed) not in champ_train or (sid, seed) not in cand_train:
            missing.setdefault(sid, []).append(seed)
    out = []
    for vid, have in ((champion_id, champ_train), (finalist, cand_train)):
        got = dict(have)
        for sid, seeds in missing.items():
            got.update(railed(vid, [sid], seeds).by_key())
        out.append({key: got[key] for key in suite})
    return out[0], out[1]


def run_promotion(
    platform: AgentPlatform,
    champion_id: str,
    candidates: Sequence[AgentVersion],
    scenarios: Sequence[Scenario],
    policy: PromotionPolicy = PromotionPolicy(),  # noqa: B008 (frozen, safe default)
    hypotheses: Mapping[str, Hypothesis] | None = None,
    history_path: Path | None = None,
    iteration: int = 0,
    extra: Mapping[str, Any] | None = None,
    *,
    rules: tuple[Rule, ...] | None = None,
    regression_suite_path: Path | None = None,
) -> list[Decision]:
    """Compare `candidates` to `champion_id`; return one Decision per candidate (input order).

    At most one candidate is promoted, and only after passing every stage. `hypotheses` maps
    candidate id -> Hypothesis (fills `Decision.hypothesis_id` and the history entry). If
    `history_path` is given, every decision is appended there before returning (principle 5);
    `extra` (e.g. the loop's `run_id`) is merged into each logged entry's `data`.

    `regression_suite_path` (None = no suite) enables the regression suite: its keys gate the
    finalist, and a promotion appends the keys it fixed. Every decision's
    `stats["provenance"]` records what `replay` needs to recompute it from stored traces.
    """
    train = [s for s in scenarios if s.split == "train"]
    holdout = [s for s in scenarios if s.split == "holdout"]
    if not train or not holdout:
        raise ValueError("need both train and holdout scenarios")
    ids = [c.id for c in candidates]
    if len(ids) != len(set(ids)) or champion_id in ids:
        raise ValueError("candidate ids must be unique and differ from the champion")
    hypotheses = hypotheses or {}
    by_id = {s.id: s for s in scenarios}
    suite = read_suite_keys(regression_suite_path) if regression_suite_path is not None else []

    def fetch(vid: str, sids: Sequence[str], seeds: Sequence[int]) -> EvalResult:
        return platform.run_eval(vid, [by_id[s] for s in sids], seeds)

    # Every trace this batch uses is evaluated after this instant: replay only accepts traces
    # recorded in [started_at, decided_at], never those of another run reusing the same ids.
    started_at = datetime.now(UTC)
    outcome = decide_batch(
        fetch,
        champion_id,
        ids,
        [s.id for s in train],
        [s.id for s in holdout],
        policy,
        rules=rules,
        suite_keys=suite,
    )
    if outcome.promoted is not None:
        platform.promote(outcome.promoted)
        if regression_suite_path is not None:
            run_id = str((extra or {}).get("run_id", ""))
            add_fixed_keys(
                regression_suite_path, outcome.fixed_keys, outcome.promoted, champion_id, run_id
            )
    batch_id = uuid.uuid4().hex[:12]
    out = []
    for v in outcome.verdicts:
        h = hypotheses.get(v.candidate_id)
        prov = {"batch_id": batch_id, "started_at": started_at.isoformat(), **v.stats["provenance"]}
        stats = {**v.stats, "provenance": prov}
        out.append(
            Decision(
                kind=v.kind,
                champion_id=champion_id,
                candidate_id=v.candidate_id,
                hypothesis_id=h.id if h else None,
                reason=v.reason,
                stats=stats,
            )
        )
    if history_path is not None:
        log_decisions(platform, out, iteration, hypotheses, history_path, extra)
    return out


def policy_dict(policy: PromotionPolicy) -> dict:
    return {
        "alpha": policy.alpha,
        "min_discordant": policy.min_discordant,
        "train_rounds": [list(r) for r in policy.train_rounds],
        "holdout_seeds": list(policy.holdout_seeds),
        "multiplicity_correction": policy.multiplicity_correction,
        "max_excluded_frac": policy.max_excluded_frac,
        "regression_tolerance": policy.regression_tolerance,
        "extension_rounds": [list(r) for r in policy.extension_rounds],
    }


def policy_from_dict(data: Mapping[str, Any]) -> PromotionPolicy:
    """Inverse of `policy_dict` (unknown keys ignored, missing ones take the default)."""
    names = {f.name for f in fields(PromotionPolicy)}
    return PromotionPolicy(**{k: v for k, v in data.items() if k in names})
