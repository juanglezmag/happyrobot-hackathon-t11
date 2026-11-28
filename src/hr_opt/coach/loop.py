"""One coach iteration, end to end, with no human in the loop.

  1. OBSERVE      the champion's latest TRAIN calls (stored, or measured now).
  2. ANALYZE      Claude classifies each call: outcome, client segment, what went well/wrong.
  3. DIAGNOSE     code ranks failures by frequency; Claude traces the top ones to the prompt.
  4. HYPOTHESIZE  Claude writes ONE change (size-checked) + generality lint, one repair.
  5. TEST         fork a champion copy and the candidate off development, run the full bench on
                  both at the same time, `repeats` calls per buyer (train + holdout + synthetic).
  6. EVALUATE     core metrics (orders, price per order, avg orders, total sales) + the gate.
  7. DECIDE       PROMOTE (PR, approve, merge, deploy development) or REJECT; ROLLBACK when the
                  deployed champion, re-measured, fell clearly below its promotion record.
  8. LOG          CHANGELOG.md and runs/history.jsonl, with run ids.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from hr_opt.coach import brain
from hr_opt.coach.changelog import append_changelog
from hr_opt.coach.evidence import (
    Buyer,
    GatePolicy,
    Scored,
    build_bench,
    core_metrics,
    decide,
    lint_candidate,
    load_synthetic,
    needs_rollback,
    per_buyer,
    score,
)
from hr_opt.contracts import Decision, DecisionKind, Hypothesis
from hr_opt.happyrobot.outcome import CallOutcome
from hr_opt.history import HistoryEntry, append_history, prompt_diff

ROOT = Path(__file__).resolve().parents[3]
STATE_PATH = ROOT / "runs" / "coach_state.json"
EVIDENCE_DIR = ROOT / "runs" / "evidence"


@dataclass
class CoachConfig:
    repeats: int = 2  # run every buyer more than once so one lucky call is not a signal
    n_holdout: int = 8
    dry_run: bool = False  # evaluate and log, never promote
    freeze_hhmm: str = os.environ.get("HR_OPT_FREEZE", "15:45")
    gate: GatePolicy = field(default_factory=GatePolicy)
    # Synthetic buyers off by default (team call 14:20): iterate fast on the 20 public buyers,
    # bring the synthetic bench back (--synthetic) to confirm a big gain generalizes.
    synthetic: bool = False


@dataclass
class State:
    iteration: int = 0
    champion_branch: str | None = None  # kept coach branch of the deployed champion
    champion_prompt: str | None = None
    champion_record: dict[str, float] = field(
        default_factory=dict
    )  # per-buyer EUR it was promoted on
    previous_branch: str | None = None
    train_evidence: list[dict] = field(default_factory=list)  # CallOutcome dicts, latest champion
    lessons: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path | None = None) -> State:
        path = path or STATE_PATH
        if path.exists():
            return cls(**json.loads(path.read_text()))
        return cls()

    def save(self, path: Path | None = None) -> None:
        path = path or STATE_PATH
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=1))


def frozen(cfg: CoachConfig, now: datetime | None = None) -> bool:
    now = now or datetime.now()
    hh, mm = (int(x) for x in cfg.freeze_hhmm.split(":"))
    return (now.hour, now.minute) >= (hh, mm)


def ensure_synthetic(platform: Any, branch_id: str) -> None:
    have = {t.get("name", "").split(" ")[0] for t in platform.tests(branch_id)}
    for s in load_synthetic():
        if s.id not in have:
            platform.create_test(
                branch_id, f"{s.id} coach bench ({s.family})", s.persona, s.opening
            )


def evaluate(
    platform: Any, branch_id: str, cfg: CoachConfig
) -> tuple[list[Buyer], list[CallOutcome], list[Scored]]:
    from hr_opt.coach.evidence import load_synthetic as _ls

    bench = build_bench(platform.tests(branch_id), _ls(), cfg.n_holdout)
    if not cfg.synthetic:
        bench = [b for b in bench if b.split != "synthetic"]
    outcomes = platform.run_tests(
        branch_id, [(b.label, b.test_id) for b in bench], repeats=cfg.repeats
    )
    by_label = {b.label: b for b in bench}
    return bench, outcomes, [score(o, by_label[o.buyer]) for o in outcomes]


def _dump(name: str, outcomes: list[CallOutcome], scored: list[Scored]) -> Path:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    p = EVIDENCE_DIR / f"{name}.json"
    p.write_text(
        json.dumps(
            {
                "outcomes": [o.model_dump() for o in outcomes],
                "scored": [asdict(s) for s in scored],
            },
            indent=1,
            ensure_ascii=False,
        )
    )
    return p


def run_iteration(
    platform: Any, client: Any, cfg: CoachConfig, state: State | None = None, log=print
) -> dict:
    state = state or State.load()
    state.iteration += 1
    it = state.iteration
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dev = platform.ids.dev_branch

    # 1. Evidence for diagnosis --------------------------------------------------------------
    champion_prompt = platform.get_prompt(dev)
    train = (
        [CallOutcome(**d) for d in state.train_evidence]
        if state.champion_prompt == champion_prompt
        else []
    )
    if not train:
        log(f"[it{it}] measuring champion for diagnosis")
        champ_bid0 = platform.fork(dev, f"coach/champion-{stamp}-diag")
        _, outs0, scored0 = evaluate(platform, champ_bid0, cfg)
        _dump(f"it{it}-diag-champion", outs0, scored0)
        split = {s.label: s.split for s in scored0}
        train = [o for o in outs0 if split.get(o.buyer) == "train"]

    # 2. Analyze, 3. diagnose, 4. hypothesize ----------------------------------------------------
    salt = f"it{it}-{stamp}"
    log(f"[it{it}] analyzing {len(train)} train calls")
    analysis = brain.analyze(client, train, salt=salt)
    ranked = brain.rank_failures(analysis, train)
    diagnosis, call_ids = brain.diagnose(
        client, champion_prompt, train, ranked, analysis, state.lessons, salt=salt
    )
    candidate = brain.hypothesize(client, champion_prompt, diagnosis, state.lessons, salt=salt)
    utterances = [
        t["text"] for o in train for t in o.transcript if t["role"] == "buyer" and t.get("text")
    ]

    def problems(c: brain.Candidate) -> list[str]:
        errs = lint_candidate(c.prompt_md, utterances)
        n = brain.changed_lines(champion_prompt, c.prompt_md)
        if n > brain.max_changed_lines():
            errs.append(
                f"changes {n} lines (max {brain.max_changed_lines()}): one change per iteration"
            )
        if n == 0:
            errs.append("changes nothing")
        return errs

    errors = problems(candidate)
    if errors:
        log(f"[it{it}] candidate checks: {errors}; asking for one repair")
        candidate = brain.hypothesize(
            client, champion_prompt, diagnosis, state.lessons, salt=salt,
            lint_errors=errors, previous=candidate.prompt_md,
        )
        errors = problems(candidate)
    analysis_stats = {
        "ranked_failures": ranked[:10],
        "segments": brain.segments(analysis),
        "extra_signals": brain.extra_signals(analysis),
        "hypothesis": candidate.hypothesis,
        "target_failure": candidate.target_failure,
    }
    hyp = Hypothesis(
        id=f"it{it}-{stamp}",
        diagnosis=diagnosis.summary,
        change=f"{candidate.hypothesis} | " + "; ".join(c.principle for c in candidate.changes),
        expected_effect=candidate.expected_effect,
        evidence_trace_keys=[
            (call_ids.get(e, e), 0) for f in diagnosis.findings for e in f.evidence
        ],
    )
    rollback_due = bool(
        state.champion_record and state.champion_prompt == champion_prompt and state.previous_branch
    )
    if errors and not rollback_due:
        state.lessons.append(f"REJECTED it{it} before testing: {'; '.join(errors)[:300]}")
        return _record(
            state, cfg, it, hyp, diagnosis, candidate, champion_prompt, None, None,
            DecisionKind.REJECT, "candidate checks: " + "; ".join(errors),
            {"analysis": analysis_stats}, {}, log,
        )

    # 5. Test: fork, apply, evaluate both at the same time ----------------------------------------
    # The champion copy is measured even when the candidate failed its checks: the rollback
    # check on the deployed champion must not depend on this iteration's idea being any good.
    champ_bid = platform.fork(dev, f"coach/champion-{stamp}")
    if cfg.synthetic:
        ensure_synthetic(platform, champ_bid)
    cand_bid = None
    if not errors:
        cand_bid = platform.fork(dev, f"coach/candidate-{stamp}")
        if cfg.synthetic:
            ensure_synthetic(platform, cand_bid)
        platform.set_prompt(cand_bid, candidate.prompt_md, f"coach it{it}: " + hyp.change[:200])
        platform.commit(cand_bid, f"coach it{it}: {hyp.change}"[:512])
    _save_plan(it, stamp, champion_prompt, champ_bid, cand_bid, errors, rollback_due, hyp,
               diagnosis, candidate, analysis_stats)
    log(f"[it{it}] evaluating champion {champ_bid} and candidate {cand_bid}")
    with ThreadPoolExecutor(max_workers=2) as pool:
        fc = pool.submit(evaluate, platform, champ_bid, cfg)
        fk = pool.submit(evaluate, platform, cand_bid, cfg) if cand_bid else None
        _, champ_out, champ_scored = fc.result()
        cand_out, cand_scored = (fk.result()[1:] if fk else ([], []))
    return _conclude(platform, cfg, state, it, hyp, diagnosis, candidate, analysis_stats,
                     champion_prompt, champ_bid, cand_bid, errors, rollback_due,
                     champ_out, champ_scored, cand_out, cand_scored, log)


def _conclude(platform, cfg, state, it, hyp, diagnosis, candidate, analysis_stats,
              champion_prompt, champ_bid, cand_bid, errors, rollback_due,
              champ_out, champ_scored, cand_out, cand_scored, log) -> dict:
    """Everything after the evaluation: dump evidence, rollback check, gate, promote, log.
    Shared by a live iteration and `resume_iteration` (evidence recovered from the branches)."""
    _dump(f"it{it}-champion", champ_out, champ_scored)
    if cand_bid:
        _dump(f"it{it}-candidate", cand_out, cand_scored)

    # Rollback check on the deployed champion --------------------------------------------------
    if rollback_due:
        bad, rb_stats = needs_rollback(state.champion_record, per_buyer(champ_scored), cfg.gate)
        if bad and not cfg.dry_run:
            platform.rollback(state.previous_branch)
            state.lessons.append(
                f"Rolled back it{it - 1}'s champion: "
                f"re-measured {rb_stats['delta_eur']:+.2f} EUR vs its record"
            )
            _record(
                state,
                cfg,
                it,
                hyp,
                diagnosis,
                candidate,
                champion_prompt,
                champ_bid,
                None,
                DecisionKind.ROLLBACK,
                "deployed champion regressed against its promotion record",
                {"rollback": rb_stats},
                {"champion": champ_scored},
                log,
            )
            state.champion_branch, state.previous_branch = state.previous_branch, None
            state.champion_prompt, state.champion_record = None, {}
            state.save()
            return {"decision": "rollback", "stats": rb_stats}

    if errors:  # measured the champion for the rollback check only; the candidate never ran
        state.lessons.append(f"REJECTED it{it} before testing: {'; '.join(errors)[:300]}")
        return _record(
            state, cfg, it, hyp, diagnosis, candidate, champion_prompt, champ_bid, None,
            DecisionKind.REJECT, "candidate checks: " + "; ".join(errors),
            {"analysis": analysis_stats, "metrics": {"champion": core_metrics(champ_scored)}},
            {"champion": champ_scored}, log,
        )

    # 6. Evaluate, 7. decide --------------------------------------------------------------------
    verdict = decide(champ_scored, cand_scored, cfg.gate)
    verdict.stats["metrics"] = {
        "champion": core_metrics(champ_scored),
        "candidate": core_metrics(cand_scored),
    }
    verdict.stats["analysis"] = analysis_stats
    kind = DecisionKind.PROMOTE if verdict.promote else DecisionKind.REJECT
    reason = verdict.reason
    deploys = getattr(platform.ids, "deploys", True)  # the freeze only guards development
    if verdict.promote and (cfg.dry_run or (deploys and frozen(cfg))):
        kind, reason = (
            DecisionKind.REJECT,
            reason + (" | dry run" if cfg.dry_run else " | after freeze: not promoted"),
        )
    promo: dict = {}
    if kind == DecisionKind.PROMOTE:
        promo = platform.promote(cand_bid, f"coach it{it}: promote", _pr_body(hyp, verdict.stats))
        state.previous_branch = state.champion_branch or champ_bid
        state.champion_branch = cand_bid
        state.champion_prompt = candidate.prompt_md
        state.champion_record = per_buyer(cand_scored)
        state.train_evidence = [
            o.model_dump() for o, s in zip(cand_out, cand_scored, strict=True) if s.split == "train"
        ]
        state.lessons.append(f"PROMOTED it{it}: {hyp.change[:300]} -> {reason}")
    else:
        if state.champion_prompt in (None, champion_prompt):
            state.champion_prompt = champion_prompt
            state.train_evidence = [
                o.model_dump()
                for o, s in zip(champ_out, champ_scored, strict=True)
                if s.split == "train"
            ]
        state.lessons.append(f"REJECTED it{it}: {hyp.change[:300]} -> {reason}")
    verdict.stats["promotion"] = promo
    return _record(
        state,
        cfg,
        it,
        hyp,
        diagnosis,
        candidate,
        champion_prompt,
        champ_bid,
        cand_bid,
        kind,
        reason,
        verdict.stats,
        {"champion": champ_scored, "candidate": cand_scored},
        log,
    )


def _plan_path(it: int) -> Path:
    return EVIDENCE_DIR / f"it{it}-plan.json"


def _save_plan(it, stamp, champion_prompt, champ_bid, cand_bid, errors, rollback_due, hyp,
               diagnosis, candidate, analysis_stats) -> None:
    """Written BEFORE the evaluation starts, so a crash during it can be resumed (2026-11-28:
    a transient MCP error killed C0 after its brain calls, and the plan only lived in memory)."""
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    _plan_path(it).write_text(json.dumps({
        "iteration": it, "stamp": stamp, "champion_prompt": champion_prompt,
        "champ_bid": champ_bid, "cand_bid": cand_bid, "errors": errors,
        "rollback_due": rollback_due, "hyp": hyp.model_dump(mode="json"),
        "diagnosis": diagnosis.model_dump(), "candidate": candidate.model_dump(),
        "analysis_stats": analysis_stats,
    }, indent=1, ensure_ascii=False))


def resume_iteration(platform: Any, cfg: CoachConfig, state: State | None = None, log=print,
                     rerun: bool = False, redecide: bool = False) -> dict:
    """Finish the latest planned iteration from the runs already on its two branches, or with
    `rerun`, evaluate both planned branches again from scratch (same plan, no brain calls)."""
    state = state or State.load()
    plans = sorted(EVIDENCE_DIR.glob("it*-plan.json"), key=lambda p: int(p.name[2:].split("-")[0]))
    if not plans:
        raise SystemExit("nothing to resume: no it*-plan.json in " + str(EVIDENCE_DIR))
    plan = json.loads(plans[-1].read_text())
    it = plan["iteration"]
    if redecide:
        return _redecide(platform, cfg, state, plan, log)
    if (EVIDENCE_DIR / f"it{it}-champion.json").exists():
        raise SystemExit(f"iteration {it} already concluded")
    state.iteration = it
    hyp = Hypothesis(**plan["hyp"])
    diagnosis = brain.Diagnosis(**plan["diagnosis"])
    candidate = brain.Candidate(**plan["candidate"])

    def collect(bid):
        if not bid:
            return [], []
        bench = build_bench(platform.tests(bid), load_synthetic(), cfg.n_holdout)
        if not cfg.synthetic:
            bench = [b for b in bench if b.split != "synthetic"]
        by = {b.label: b for b in bench}
        outs = platform.collect(bid, [(b.label, b.test_id) for b in bench], cfg.repeats)
        return outs, [score(o, by[o.buyer]) for o in outs]

    if rerun:
        log(f"[it{it}] resuming from {plans[-1].name}: re-evaluating both planned branches")
        with ThreadPoolExecutor(max_workers=2) as pool:
            fc = pool.submit(evaluate, platform, plan["champ_bid"], cfg)
            fk = pool.submit(evaluate, platform, plan["cand_bid"], cfg) if plan["cand_bid"] else None
            _, champ_out, champ_scored = fc.result()
            cand_out, cand_scored = (fk.result()[1:] if fk else ([], []))
    else:
        log(f"[it{it}] resuming from {plans[-1].name}: collecting finished runs")
        champ_out, champ_scored = collect(plan["champ_bid"])
        cand_out, cand_scored = collect(plan["cand_bid"])
    return _conclude(platform, cfg, state, it, hyp, diagnosis, candidate, plan["analysis_stats"],
                     plan["champion_prompt"], plan["champ_bid"], plan["cand_bid"], plan["errors"],
                     plan["rollback_due"], champ_out, champ_scored, cand_out, cand_scored, log)


def _redecide(platform: Any, cfg: CoachConfig, state: State, plan: dict, log=print) -> dict:
    """Decide a concluded iteration again from its stored calls, under the current scoring and
    gate (no new calls, no brain calls). Used when the gate itself was corrected; the history
    gets a second, later entry for the same iteration."""
    it = plan["iteration"]
    spec = {s.id: s for s in load_synthetic()}

    def load(side: str):
        d = json.loads((EVIDENCE_DIR / f"it{it}-{side}.json").read_text())
        split = {s["label"]: s["split"] for s in d["scored"]}
        outs = [CallOutcome(**o) for o in d["outcomes"]]
        scored = []
        for o in outs:
            sp = split.get(o.buyer, "train")
            sy = spec.get(o.buyer)
            b = Buyer(o.buyer, "", sp, bool(sy and sy.dont_sell), sy.family if sy else "")
            scored.append(score(o, b))
        return outs, scored

    log(f"[it{it}] re-deciding from stored calls under the current gate")
    champ_out, champ_scored = load("champion")
    cand_out, cand_scored = load("candidate") if plan["cand_bid"] else ([], [])
    state.iteration = it
    return _conclude(platform, cfg, state, it, Hypothesis(**plan["hyp"]),
                     brain.Diagnosis(**plan["diagnosis"]), brain.Candidate(**plan["candidate"]),
                     plan["analysis_stats"], plan["champion_prompt"], plan["champ_bid"],
                     plan["cand_bid"], plan["errors"], plan["rollback_due"], champ_out,
                     champ_scored, cand_out, cand_scored, log)


def _pr_body(hyp: Hypothesis, stats: dict) -> str:
    return (
        f"Coach-generated change.\n\nDiagnosis: {hyp.diagnosis}\n\n"
        f"Change: {hyp.change}\n\nEvidence: {json.dumps(stats)}"
    )


def _record(
    state,
    cfg,
    it,
    hyp,
    diagnosis,
    candidate,
    old_prompt,
    champ_bid,
    cand_bid,
    kind,
    reason,
    stats,
    scored,
    log,
) -> dict:
    decision = Decision(
        kind=kind,
        champion_id=champ_bid or "development",
        candidate_id=cand_bid or "not-created",
        hypothesis_id=hyp.id,
        reason=reason,
        stats=stats,
    )
    diff = prompt_diff(old_prompt, candidate.prompt_md)
    append_history(
        HistoryEntry(
            decision=decision,
            hypothesis=hyp,
            diff=diff,
            iteration=it,
            data={"findings": diagnosis.model_dump()["findings"]},
        )
    )
    append_changelog(it, decision, hyp, diagnosis, candidate, diff, scored)
    state.save()
    log(f"[it{it}] {kind.value.upper()}: {reason}")
    return {"decision": kind.value, "reason": reason, "stats": stats, "candidate_branch": cand_bid}
