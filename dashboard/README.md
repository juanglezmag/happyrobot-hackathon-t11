# Results dashboard

Static site that shows how much the Coach improved the Sales Agent, from real data only.

- Open it locally: `uv run python dashboard/build_data.py`, then `cd dashboard && python3 -m http.server 8765`
  and open http://localhost:8765.
- Online: `.github/workflows/dashboard.yml` rebuilds the data and publishes this folder on GitHub
  Pages on every push to `main` (an admin enables Pages once: Settings → Pages → Source: GitHub Actions).
- Edit the wording in `story.json`. Map evidence files to agent versions in `versions.json`.
- `build_data.py` only reads the repo (runs/, CHANGELOG.md, git history, GitHub PRs). It never
  changes the coach, the agent, the evaluation or the scoring.
- Coverage: the experiment log (every coach iteration up to C5, the C6/C7 tool variants and the model
  change) comes from `CHANGELOG.md`. Per-call views (behaviours, before and after) only cover the agent
  versions that have an evidence file in `runs/`, currently v1 and v2. Add a file and a row in
  `versions.json` to extend them.
- Missing metrics show "No data yet" with the field to log: segment, budget band, call stage,
  loss reason per call, and tokens per call.
- Presentation mode: press P (or the button), arrows to move, Esc to exit.
