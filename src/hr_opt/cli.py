"""`hr-opt coach`: run the coach loop on the real platform (or a fake one with --mock)."""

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


def main(argv: list[str] | None = None) -> int:
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser(prog="hr-opt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("coach", help="run coach iterations")
    c.add_argument("--iterations", type=int, default=1)
    c.add_argument("--repeats", type=int, default=1, help="calls per buyer per side")
    c.add_argument("--dry-run", action="store_true", help="never promote")
    c.add_argument("--mock", action="store_true", help="fake platform + fake brain (no network)")
    c.add_argument("--seed-baseline", type=Path, help="baseline json with scorer run ids")
    c.add_argument("--until", help="keep iterating until HH:MM (local), then stop")
    args = ap.parse_args(argv)

    from hr_opt.coach.loop import CoachConfig, State, frozen, run_iteration

    cfg = CoachConfig(repeats=args.repeats, dry_run=args.dry_run)
    if args.mock:
        from hr_opt.coach.fake import FakeBrainClient, FakePlatform

        platform, client = FakePlatform(), FakeBrainClient()
        state = State()
        import hr_opt.coach.changelog as changelog
        import hr_opt.coach.loop as loop
        import hr_opt.history as history

        mock_dir = ROOT / "runs" / "mock"
        loop.STATE_PATH = mock_dir / "state.json"
        loop.EVIDENCE_DIR = mock_dir / "evidence"
        loop.append_changelog = lambda *a, **k: changelog.append_changelog(
            *a, path=mock_dir / "CHANGELOG.md", **k
        )
        loop.append_history = lambda e: history.append_history(e, mock_dir / "history.jsonl")
    else:
        from hr_opt.happyrobot.platform import HappyRobotPlatform
        from hr_opt.llm import get_client

        platform, client = HappyRobotPlatform(), get_client()
        state = State.load()
        if args.seed_baseline:
            _seed_baseline(platform, state, args.seed_baseline)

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
