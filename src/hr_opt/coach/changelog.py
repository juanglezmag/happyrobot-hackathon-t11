"""CHANGELOG.md: one entry per coach decision, written by the coach, never by hand."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CHANGELOG = ROOT / "CHANGELOG.md"
HEADER = (
    "# CHANGELOG\n\n"
    "Written by the coach (`hr-opt coach`). "
    "Every entry is one decision on the Nimbus sales agent,\n"
    "with the evidence it was made on. Humans change the coach, never the agent.\n"
)


def _row(name: str, s: dict) -> str:
    if not s or not s.get("n"):
        return f"| {name} | - | - | - | - | - |"
    return (
        f"| {name} | {s['champion_eur']:.2f} | {s['candidate_eur']:.2f} | {s['delta_eur']:+.2f} "
        f"| {s['wins']}/{s['losses']} | {s['p_value']} |"
    )


def append_changelog(
    it, decision, hyp, diagnosis, candidate, diff, scored, path: Path = CHANGELOG
) -> None:
    if not path.exists():
        path.write_text(HEADER)
    st = decision.stats or {}
    lines = [
        "",
        f"## Iteration {it} · {decision.kind.value.upper()} · {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"**Decision:** {decision.reason}",
        f"**Candidate branch:** `{decision.candidate_id}` · "
        f"**champion copy:** `{decision.champion_id}`",
        "",
        "**What the coach found** (from train calls only):",
        f"{diagnosis.summary}",
    ]
    for f in diagnosis.findings:
        lines.append(
            f"- *{f.pattern}* ({', '.join(f.evidence)}): {f.eur_at_stake} "
            f"Root cause: {f.root_cause}"
        )
    lines += ["", "**Change (principles):**"]
    lines += [f"- {c.principle} — {c.why}" for c in candidate.changes]
    if any(k in st for k in ("train", "holdout", "synthetic")):
        lines += [
            "",
            "**Evidence** (monthly EUR, paired per buyer):",
            "",
            "| set | champion | candidate | delta | wins/losses | p |",
            "|---|---|---|---|---|---|",
            _row("train", st.get("train", {})),
            _row("holdout", st.get("holdout", {})),
            _row("synthetic", st.get("synthetic", {})),
            "",
            f"Guardrail hits: {st.get('violations', {})}",
        ]
    if "rollback" in st:
        lines.append(f"Rollback evidence: {st['rollback']}")
    runs = []
    for side, items in (scored or {}).items():
        runs += [f"{side}:{s.label}={s.run_id}" for s in items if s.run_id]
    if runs:
        lines += ["", "<details><summary>Run ids</summary>", "", " ".join(runs), "", "</details>"]
    lines += [
        "",
        "<details><summary>Prompt diff</summary>",
        "",
        "```diff",
        diff[:12000],
        "```",
        "",
        "</details>",
    ]
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
