"""`hr-opt`: the coach's command line.

  hr-opt coach    run coach iterations (observe -> analyze -> diagnose -> hypothesize -> test
                  -> evaluate -> promote/reject/rollback); --mock runs it offline
  hr-opt analyze  observe + analyze + diagnose only, on the champion's latest train calls;
                  prints the report and changes nothing
  hr-opt ab       A/B two HappyRobot branches (two champions) on the same buyers
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


def _seed_baseline(platform, state, path: Path) -> None:
    """Use the scorer's own baseline calls as the first diagnosis evidence (train split only)."""
    from hr_opt.coach.evidence import holdout_labels
    from hr_opt.happyrobot.outcome import parse_outcome

    data = json.loads(path.read_text())
    labels = [b["buyer"] for b in data["buyers"]]
    held = holdout_labels(sorted(labels), 8)
    train = []
    for b in data["buyers"]:
        if b["buyer"] in held:
            continue
        msgs = platform.transcript(b["run_id"])
        train.append(parse_outcome(b["buyer"], msgs, b["run_id"]).model_dump())
    state.champion_prompt = platform.get_prompt(platform.ids.dev_branch)
    state.train_evidence = train
    state.save()
    print(f"seeded {len(train)} train calls from {path.name}")


def _platform(mock: bool, champion: str | None = None):
    """The platform, aimed at development-branch or, with `champion`, at that HappyRobot branch."""
    if mock:
        from hr_opt.coach.fake import FakePlatform

        platform = FakePlatform()
    else:
        from hr_opt.happyrobot.platform import HappyRobotPlatform

        platform = HappyRobotPlatform()
    if champion:
        from dataclasses import replace

        from hr_opt.coach.ab import resolve_branch

        if mock and champion not in {b["name"] for b in platform.branches()}:
            platform.fork("dev", champion)  # offline: make the champion branch on the fake
        if champion in ("development-branch", "staging-branch", "production-branch"):
            raise SystemExit("--champion takes a personal branch (champion/<you>), not an environment")
        platform.ids = replace(platform.ids, dev_branch=resolve_branch(platform, champion), deploys=False)
    return platform


def _redirect_outputs(out_dir: Path) -> None:
    """Send state, evidence, changelog and history to `out_dir` instead of the main ones."""
    import hr_opt.coach.changelog as changelog
    import hr_opt.coach.loop as loop
    import hr_opt.history as history

    loop.STATE_PATH = out_dir / "state.json"
    loop.EVIDENCE_DIR = out_dir / "evidence"
    loop.append_changelog = lambda *a, **k: changelog.append_changelog(*a, path=out_dir / "CHANGELOG.md", **k)
    loop.append_history = lambda e: history.append_history(e, out_dir / "history.jsonl")


def champion_dir(champion: str) -> Path:
    import re

    return ROOT / "runs" / "champions" / re.sub(r"[^A-Za-z0-9_.-]+", "_", champion)


def _analyze(mock: bool, champion: str | None = None) -> int:
    """Observe + analyze + diagnose, print the report, change nothing anywhere."""
    from hr_opt.coach import brain
    from hr_opt.coach.loop import CoachConfig, State, evaluate
    from hr_opt.happyrobot.outcome import CallOutcome

    if mock:
        from hr_opt.coach.fake import FakeBrainClient

        platform, client, state = _platform(True, champion), FakeBrainClient(), State()
    else:
        from hr_opt.llm import get_client

        if champion:
            _redirect_outputs(champion_dir(champion))
        platform, client, state = _platform(False, champion), get_client(), State.load()
    prompt = platform.get_prompt(platform.ids.dev_branch)
    train = [CallOutcome(**d) for d in state.train_evidence] if state.champion_prompt == prompt else []
    if not train:
        print("no stored train calls for the deployed prompt: measuring it on a coach/ branch")
        bid = platform.fork(platform.ids.dev_branch, f"coach/analyze-{time.strftime('%Y%m%d-%H%M%S')}")
        _, outs, scored = evaluate(platform, bid, CoachConfig(repeats=1))
        split = {s.label: s.split for s in scored}
        train = [o for o in outs if split.get(o.buyer) == "train"]
    analysis = brain.analyze(client, train, salt="analyze")
    ranked = brain.rank_failures(analysis, train)
    diagnosis, _ = brain.diagnose(client, prompt, train, ranked, analysis, state.lessons, salt="analyze")
    print(json.dumps({"ranked_failures": ranked[:10], "segments": brain.segments(analysis),
                      "extra_signals": brain.extra_signals(analysis),
                      "diagnosis": diagnosis.model_dump()}, indent=1, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(prog="hr-opt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("coach", help="run coach iterations")
    c.add_argument("--iterations", type=int, default=1)
    c.add_argument("--repeats", type=int, default=2, help="calls per buyer per side")
    c.add_argument("--synthetic", action="store_true",
                   help="also run the synthetic bench (default: the 20 public buyers only)")
    c.add_argument("--dry-run", action="store_true", help="never promote")
    c.add_argument("--mock", action="store_true", help="fake platform + fake brain (no network)")
    c.add_argument("--seed-baseline", type=Path, help="baseline json with scorer run ids")
    c.add_argument("--until", help="keep iterating until HH:MM (local), then stop")
    c.add_argument("--resume", action="store_true",
                   help="finish the latest planned iteration from the runs already on its branches")
    c.add_argument("--rerun", action="store_true",
                   help="with --resume: evaluate the planned branches again instead of collecting")
    c.add_argument("--redecide", action="store_true",
                   help="with --resume: decide the last iteration again from its stored calls")
    c.add_argument(
        "--champion",
        help="improve this HappyRobot branch (e.g. champion/teddy) instead of development: forks "
        "from it, promotes into it (merge only, never deploys); outputs in runs/champions/<name>/",
    )
    an = sub.add_parser("analyze", help="read-only: analyze + diagnose the champion's train calls")
    an.add_argument("--mock", action="store_true")
    an.add_argument("--champion", help="analyze this HappyRobot branch instead of development")
    ev = sub.add_parser("evals", help="evals of the coach itself (evals/coach-prereg.md)")
    ev.add_argument("which", choices=["local", "measure"],
                    help="local: decoys D1-D3, free or nearly free; measure: one branch on the full bench")
    ev.add_argument("--source", help="measure: HappyRobot branch to copy and measure")
    ev.add_argument("--label", default="start", help="measure: name of the reference point")
    ev.add_argument("--repeats", type=int, default=2)
    ev.add_argument("--recover", help="measure: collect finished runs from this coach/measure-* branch")
    ev.add_argument("--analyzer", action="store_true", help="also run D3/D3b (one Claude call)")
    ev.add_argument("--evidence", type=Path, help="local: stored evidence file whose train calls D3 analyzes")
    ab = sub.add_parser("ab", help="A/B two HappyRobot branches on the same buyers")
    ab.add_argument("--a", required=True, help="branch name or id (e.g. champion/teddy)")
    ab.add_argument("--b", required=True, help="branch name or id (e.g. champion/juan)")
    ab.add_argument("--repeats", type=int, default=2)
    ab.add_argument("--synthetic", action="store_true", help="also run the SYN-xxx bench")
    ab.add_argument("--mock", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "ab":
        from hr_opt.coach.ab import report, run_ab

        platform = _platform(args.mock)
        print(report(run_ab(platform, args.a, args.b, args.repeats, args.synthetic)))
        return 0
    if args.cmd == "evals" and args.which == "measure":
        from hr_opt.coach.measure import measure

        r = measure(_platform(False), args.source, args.label, args.repeats, args.recover)
        print(f"MEASURE: {args.label} source={args.source} all={r['metrics'].get('all')} -> {r['path']}")
        return 0
    if args.cmd == "evals":
        from hr_opt.coach.coach_evals import lines, run_local

        client = None
        if args.analyzer:
            from hr_opt.llm import get_client

            client = get_client()
        platform = None
        from hr_opt.coach.coach_evals import BASELINE_CALLS

        if not BASELINE_CALLS.exists():
            platform = _platform(False)
        r = run_local(platform, client, args.analyzer, args.evidence)
        print("\n".join(lines(r)))
        return 0 if all(r[k]["pass"] for k in ("d1", "d2", "d3") if k in r) else 1
    if args.cmd == "analyze":
        return _analyze(args.mock, args.champion)

    from hr_opt.coach.loop import CoachConfig, State, frozen, run_iteration

    cfg = CoachConfig(repeats=args.repeats, dry_run=args.dry_run, synthetic=args.synthetic)
    if args.mock:
        from hr_opt.coach.fake import FakeBrainClient

        platform, client = _platform(True, args.champion), FakeBrainClient()
        state = State()
        _redirect_outputs(ROOT / "runs" / "mock")
    else:
        from hr_opt.llm import get_client

        if args.champion:
            _redirect_outputs(champion_dir(args.champion))
        platform, client = _platform(False, args.champion), get_client()
        state = State.load()
        if args.seed_baseline:
            _seed_baseline(platform, state, args.seed_baseline)
    if args.champion:
        print(f"coach target: {args.champion} (merge only, never deploys)")

    import atexit

    from hr_opt.llm import USAGE

    def _usage_line() -> None:  # read by the eval spend ledger (evals/coach-prereg.md)
        usd = USAGE["input_tokens"] / 1e6 * 4 + USAGE["output_tokens"] / 1e6 * 20  # opus-5-5 $4/$20 per MTok
        print(f"LLM_USAGE: calls={USAGE['calls']} input_tokens={USAGE['input_tokens']} "
              f"output_tokens={USAGE['output_tokens']} est_usd={usd:.4f}")

    atexit.register(_usage_line)
    if args.resume:
        from hr_opt.coach.loop import resume_iteration

        result = resume_iteration(platform, cfg, state, rerun=args.rerun, redecide=args.redecide)
        print(json.dumps({k: result[k] for k in ("decision", "reason") if k in result}))
        return 0
    n = 0
    while True:
        result = run_iteration(platform, client, cfg, state)
        print(json.dumps({k: result[k] for k in ("decision", "reason") if k in result}))
        n += 1
        if args.until:
            hh, mm = (int(x) for x in args.until.split(":"))
            now = time.localtime()
            if (now.tm_hour, now.tm_min) >= (hh, mm) or frozen(cfg):
                break
        elif n >= args.iterations:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
