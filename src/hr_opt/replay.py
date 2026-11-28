"""Replay (T11, Cerebro): recompute every logged decision from stored traces, no new calls.

For each promotion batch in `history.jsonl` (grouped by `stats["provenance"]["batch_id"]`), the
same pure core that decided it live (`promotion.decide_batch`) is re-run with:
- the policy logged in `stats["policy"]`;
- the batch, train/holdout scenario ids and regression-suite keys logged in
  `stats["provenance"]` (the suite as it was at that moment, not as it is now);
- traces read from `runs/traces/`: the latest record of each key recorded between the batch's
  start (`provenance.started_at`) and its last decision, i.e. the trace the decision used and
  never one of another run that reused the same version id; re-railed with the given rules.

Each batch is replayed against its logged champion and evidence: replay answers "would this
decision change under these rules, with the same evidence?". It cannot simulate a different
history (a flipped promotion would have changed later champions), so later batches of a run
where a promotion appears, disappears or becomes unreplayable are flagged `stale`. Effects
across runs (a shared regression suite fed by a promotion that flips) are NOT flagged: each
batch uses the suite keys it logged. If the new rules need traces that
were never recorded (e.g. a different finalist reaching holdout), the batch is `unreplayable`.
Non-decision events (calibration, skipped, iteration, loop_end, ...) are ignored as decisions.

Failure profiles: for each `iteration` event, the champion's profile is rebuilt with the given
rules from its stored traces on the logged train scenarios x profile seeds (never holdout), and
its top patterns are compared with the ones logged live.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from hr_opt.contracts import Decision, DecisionKind, EvalResult, Scenario, Trace
from hr_opt.history import DEFAULT_HISTORY_PATH, HistoryEntry, read_history
from hr_opt.promotion import decide_batch, policy_from_dict
from hr_opt.rails import DEFAULT_RULES_PATH, load_rules
from hr_opt.recording import DEFAULT_TRACES_DIR, read_trace_records
from hr_opt.transcript import failure_profile

Status = Literal["same", "changed", "unreplayable"]


class MissingTraces(LookupError):
    pass


class TraceStore:
    """Read-only view of `traces_dir`: (version, scenario, seed) -> recorded traces in order."""

    def __init__(self, traces_dir: Path) -> None:
        self.traces_dir = Path(traces_dir)
        self._cache: dict[str, dict[tuple[str, int], list[tuple[datetime, Trace]]]] = {}

    def _index(self, version_id: str) -> dict[tuple[str, int], list[tuple[datetime, Trace]]]:
        if version_id not in self._cache:
            idx: dict[tuple[str, int], list[tuple[datetime, Trace]]] = {}
            for r in read_trace_records(self.traces_dir, version_id):
                idx.setdefault(r.trace.key, []).append((r.recorded_at, r.trace))
            self._cache[version_id] = idx
        return self._cache[version_id]

    def fetch(
        self,
        version_id: str,
        scenario_ids: Sequence[str],
        seeds: Sequence[int],
        cutoff: datetime,
        since: datetime | None = None,
    ) -> EvalResult:
        """Latest trace per key recorded in [`since`, `cutoff`]; MissingTraces if any is absent.

        `since` (the batch's start) excludes traces of another run that reused the same version
        id (a fresh MockPlatform restarts at v0) before this batch started."""
        idx = self._index(version_id)
        traces, missing = [], []
        for sid in scenario_ids:
            for seed in seeds:
                hits = [
                    t
                    for at, t in idx.get((sid, int(seed)), [])
                    if at <= cutoff and (since is None or since <= at)
                ]
                if hits:
                    traces.append(hits[-1])
                else:
                    missing.append((sid, int(seed)))
        if missing:
            shown = ",".join(f"{s}@{k}" for s, k in missing[:5])
            more = f" (+{len(missing) - 5} more)" if len(missing) > 5 else ""
            raise MissingTraces(f"no stored traces for {version_id}: {shown}{more}")
        return EvalResult(version_id=version_id, traces=traces)


@dataclass
class ReplayedDecision:
    iteration: int
    run_id: str
    champion_id: str
    candidate_id: str
    old_kind: str
    old_reason: str
    new_kind: str | None = None
    new_reason: str | None = None
    new_stats: dict = field(default_factory=dict)
    status: Status = "same"
    stale: bool = False  # an earlier promotion of the same run changes under replay
    note: str = ""


@dataclass
class ReplayedProfile:
    """Champion failure profile of one loop iteration, rebuilt from stored traces."""

    iteration: int
    run_id: str
    champion_id: str
    old_top: list[str]
    new_top: list[str] = field(default_factory=list)
    new_violations: dict[str, int] = field(default_factory=dict)
    status: Status = "same"
    note: str = ""


@dataclass
class ReplayReport:
    rules_path: str
    decisions: list[ReplayedDecision] = field(default_factory=list)
    ignored_events: dict[str, int] = field(default_factory=dict)
    profiles: list[ReplayedProfile] = field(default_factory=list)

    @property
    def changed(self) -> list[ReplayedDecision]:
        return [d for d in self.decisions if d.status == "changed"]

    @property
    def unreplayable(self) -> list[ReplayedDecision]:
        return [d for d in self.decisions if d.status == "unreplayable"]

    def to_markdown(self) -> str:
        n = len(self.decisions)
        same = n - len(self.changed) - len(self.unreplayable)
        lines = [
            "# Replay",
            "",
            f"Rules: `{self.rules_path}`. Decisions: {n} (same {same}, "
            f"changed {len(self.changed)}, unreplayable {len(self.unreplayable)}).",
        ]
        if self.ignored_events:
            ign = ", ".join(f"{k}={v}" for k, v in sorted(self.ignored_events.items()))
            lines.append(f"Ignored non-decision events: {ign}.")
        if self.changed:
            lines += ["", "## Decisions that would change", ""]
            lines += ["| iter | champion | candidate | old | new |", "|---|---|---|---|---|"]
            for d in self.changed:
                stale = " (stale)" if d.stale else ""
                lines.append(
                    f"| {d.iteration} | {d.champion_id}{stale} | {d.candidate_id} | "
                    f"{d.old_kind}: {d.old_reason} | {d.new_kind}: {d.new_reason} |"
                )
        if self.unreplayable:
            lines += ["", "## Unreplayable", ""]
            for d in self.unreplayable:
                lines.append(f"- iter {d.iteration} {d.candidate_id}: {d.note}")
        stale = [d for d in self.decisions if d.stale and d.status != "changed"]
        if stale:
            lines += ["", "## Stale (an earlier promotion of the same run changes)", ""]
            lines += [f"- iter {d.iteration} {d.candidate_id} vs {d.champion_id}" for d in stale]
        if self.profiles:
            lines += ["", "## Failure profiles (champion, train only)", ""]
            for p in self.profiles:
                head = f"- iter {p.iteration} {p.champion_id}: {p.status}"
                if p.status == "unreplayable":
                    lines.append(f"{head} ({p.note})")
                elif p.status == "changed":
                    lines.append(f"{head}, top {p.old_top} -> {p.new_top}")
                else:
                    lines.append(f"{head}, top {p.new_top}")
        if not self.decisions:
            lines += ["", "No decisions in history."]
        elif not self.changed and not self.unreplayable:
            lines += ["", "Every decision reproduces exactly."]
        return "\n".join(lines)


def _group(entries: Sequence[HistoryEntry]) -> tuple[list[list[HistoryEntry]], Counter[str]]:
    """Decision entries grouped by batch (history order); counts of ignored events."""
    batches: dict[str, list[HistoryEntry]] = {}
    ignored: Counter[str] = Counter()
    for i, e in enumerate(entries):
        if e.event != "decision" or e.decision is None:
            ignored[e.event] += 1
            continue
        prov = e.decision.stats.get("provenance") or {}
        bid = prov.get("batch_id") or f"__no_provenance_{i}"
        batches.setdefault(bid, []).append(e)
    return list(batches.values()), ignored


def _replay_batch(
    batch: Sequence[HistoryEntry], store: TraceStore, rules: tuple
) -> list[ReplayedDecision]:
    decisions: list[Decision] = [e.decision for e in batch if e.decision is not None]
    out = [
        ReplayedDecision(
            iteration=e.iteration,
            run_id=str(e.data.get("run_id", "")),
            champion_id=d.champion_id,
            candidate_id=d.candidate_id,
            old_kind=str(d.kind),
            old_reason=d.reason,
        )
        for e, d in zip(batch, decisions, strict=True)
    ]
    first = decisions[0]
    prov = first.stats.get("provenance")
    if not prov or "policy" not in first.stats:
        for r in out:
            r.status, r.note = "unreplayable", "no provenance in stats (logged before T11)"
        return out
    cutoff = max(d.decided_at for d in decisions)
    since = datetime.fromisoformat(prov["started_at"]) if prov.get("started_at") else None
    # Decisions logged before T13c had no extensions: replay them with none (same alpha/looks).
    policy = policy_from_dict({"extension_rounds": [], **first.stats["policy"]})

    def fetch(vid: str, sids: Sequence[str], seeds: Sequence[int]) -> EvalResult:
        return store.fetch(vid, sids, seeds, cutoff, since)

    try:
        outcome = decide_batch(
            fetch,
            first.champion_id,
            prov["batch"],
            prov["train_scenarios"],
            prov["holdout_scenarios"],
            policy,
            rules=rules,
            suite_keys=[(s, int(k)) for s, k in prov.get("suite_keys", [])],
        )
    except MissingTraces as e:
        for r in out:
            r.status, r.note = "unreplayable", str(e)
        return out
    verdicts = {v.candidate_id: v for v in outcome.verdicts}
    for r in out:
        v = verdicts.get(r.candidate_id)
        if v is None:
            r.status, r.note = "unreplayable", "candidate not in the logged batch"
            continue
        r.new_kind, r.new_reason, r.new_stats = str(v.kind), v.reason, v.stats
        r.status = "same" if (r.new_kind, r.new_reason) == (r.old_kind, r.old_reason) else "changed"
    return out


def replay(
    history_path: Path = DEFAULT_HISTORY_PATH,
    traces_dir: Path = DEFAULT_TRACES_DIR,
    rules_path: Path | None = None,
) -> ReplayReport:
    """Recompute every decision of `history_path` from `traces_dir` only (no platform)."""
    rules_file = rules_path if rules_path is not None else DEFAULT_RULES_PATH
    rules = load_rules(Path(rules_file))
    store = TraceStore(traces_dir)
    entries = read_history(history_path)
    batches, ignored = _group(entries)
    iterations = [e for e in entries if e.event == "iteration"]
    report = ReplayReport(rules_path=str(rules_file), ignored_events=dict(ignored))
    # Runs where a promotion appears, disappears or can no longer be verified: later batches
    # of that run may have had another champion.
    diverged: set[str] = set()
    promote = DecisionKind.PROMOTE.value
    for batch in batches:
        replayed = _replay_batch(batch, store, rules)
        for r in replayed:
            r.stale = r.run_id in diverged
        for r in replayed:
            if r.status == "changed" and promote in (r.old_kind, r.new_kind):
                diverged.add(r.run_id)
            if r.status == "unreplayable" and r.old_kind == promote:
                diverged.add(r.run_id)
        report.decisions.extend(replayed)
    report.profiles = [_replay_profile(e, store, rules) for e in iterations]
    return report


def _replay_profile(entry: HistoryEntry, store: TraceStore, rules: tuple) -> ReplayedProfile:
    """Rebuild one iteration's champion failure profile (train only) from stored traces."""
    d = entry.data
    out = ReplayedProfile(
        iteration=entry.iteration,
        run_id=str(d.get("run_id", "")),
        champion_id=str(d.get("champion_before", "")),
        old_top=list(d.get("profile_top", [])),
    )
    needed = ("profile_seeds", "profile_scenarios", "profile_window", "profile_top")
    if not all(k in d for k in needed) or not out.champion_id:
        out.status, out.note = "unreplayable", "no profile provenance (logged before T11)"
        return out
    since, cutoff = (datetime.fromisoformat(x) for x in d["profile_window"])
    # Only the train scenario ids the loop profiled; failure_profile rejects anything else.
    train = [
        Scenario(id=sid, persona="", hidden_goal="", split="train")
        for sid in d["profile_scenarios"]
    ]
    try:
        res = store.fetch(out.champion_id, [s.id for s in train], d["profile_seeds"], cutoff, since)
    except MissingTraces as e:
        out.status, out.note = "unreplayable", str(e)
        return out
    profile = failure_profile(res, train, rules)
    out.new_top = [p.pattern for p in profile.patterns[: len(out.old_top) or 3]]
    out.new_violations = profile.violations
    out.status = "same" if out.new_top == out.old_top else "changed"
    return out
