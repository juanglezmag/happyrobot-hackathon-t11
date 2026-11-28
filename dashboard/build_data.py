"""Build the dashboard's data files from what is in the repo. Read-only: it never changes the coach,
the sales agent, the evaluation or the scoring code.

  python dashboard/build_data.py            # writes dashboard/data/*.json

Sources
- dashboard/versions.json      which evidence file is which agent version (curated, editable)
- runs/evidence/*.json, runs/evals/*.json   one row per test call (outcome, transcript, split)
- runs/history.jsonl, CHANGELOG.md          the coach's decisions
- git history of main + GitHub pull requests merged into main
  (GitHub API with $GITHUB_TOKEN in the Action, else the `gh` CLI, else git only)

Behaviour signals come from rules/sales.toml (deterministic regexes, the same rails the coach uses).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hr_opt.coach.evidence import holdout_labels, load_synthetic, to_trace  # noqa: E402
from hr_opt.happyrobot.outcome import CallOutcome  # noqa: E402
from hr_opt.rails import apply_rules  # noqa: E402

OUT = ROOT / "dashboard" / "data"
REPO = os.environ.get("GITHUB_REPOSITORY", "juanglezmag/happyrobot-hackathon-t11")
PUBLIC = {"train", "holdout"}
SIGNALS = ["discovery_question", "recap", "objection", "objection_ack", "close_attempt", "next_step"]
POLICY_STEPS = {0.0, 5.0, 10.0, 15.0}  # steps valid at the time of the recorded runs


def read_json(p: Path):
    return json.loads(p.read_text())


def ceilings() -> dict[str, float]:
    out = {s.id: s.ceiling for s in load_synthetic()}
    base = sorted((ROOT / "runs").glob("baseline_public_*.json"))
    if base:
        for b in read_json(base[-1])["buyers"]:
            out[b["buyer"]] = b["ceiling_eur"]
    return out


def load_calls(entry: dict, ceil: dict[str, float]) -> list[dict]:
    data = read_json(ROOT / entry["file"])
    outcomes = data if isinstance(data, list) else data["outcomes"]
    scored = {} if isinstance(data, list) else {s["run_id"]: s for s in data.get("scored", [])}
    public = sorted({o["buyer"] for o in outcomes if o["buyer"].startswith("P-")})
    held = holdout_labels(public, 8) if public else set()
    rows = []
    for o in outcomes:
        co = CallOutcome(**o)
        hits = apply_rules(to_trace(co))
        sig = {h.rule_id for h in hits if h.kind == "signal"}
        s = scored.get(o["run_id"])
        if s:  # the coach's own scoring at the time of the run
            split, eur, viol = s["split"], s["eur"], list(s["violations"])
        else:
            split = "synthetic" if o["buyer"].startswith("SYN") else ("holdout" if o["buyer"] in held else "train")
            viol = sorted({h.rule_id for h in hits if h.kind == "guardrail"})
            eur = co.revenue_eur
            if co.order is not None and co.order.discount_pct not in POLICY_STEPS:
                viol.append("discount_off_policy")
                eur = 0.0
        order = o.get("order") or {}
        rows.append({
            "version": entry["id"], "buyer": o["buyer"], "split": split, "run_id": o["run_id"],
            "ordered": co.order is not None and not o.get("error"), "eur": round(float(eur), 2),
            "ceiling": ceil.get(o["buyer"]), "plan": order.get("plan_id", ""),
            "extras": ",".join(order.get("extra_ids") or []), "discount_pct": order.get("discount_pct"),
            "violations": viol, "signals": sorted(sig),
            "agent_turns": o.get("agent_turns"), "buyer_turns": o.get("buyer_turns"), "error": o.get("error"),
        })
    return rows


def metrics(rows: list[dict]) -> dict:
    n = len(rows)
    if not n:
        return {"calls": 0}
    orders = sum(r["ordered"] for r in rows)
    eur = sum(r["eur"] for r in rows)
    ceil = sum(r["ceiling"] or 0 for r in rows)
    obj = [r for r in rows if "objection" in r["signals"]]
    pct = lambda k: round(100 * sum(k in r["signals"] for r in rows) / n, 1)  # noqa: E731
    return {
        "calls": n, "orders": orders, "conversion": round(100 * orders / n, 1),
        "revenue": round(eur, 2), "aov": round(eur / orders, 2) if orders else 0,
        "capture": round(100 * eur / ceil, 1) if ceil else None,
        "red_lines": sum(len(r["violations"]) for r in rows),
        "red_line_calls": sum(bool(r["violations"]) for r in rows),
        "turns": round(sum((r["agent_turns"] or 0) + (r["buyer_turns"] or 0) for r in rows) / n, 1),
        "behaviors": {
            "needs_first": pct("discovery_question"), "tied_to_need": pct("recap"),
            "objection_handled": round(100 * sum("objection_ack" in r["signals"] for r in obj) / len(obj), 1) if obj else None,
            "objection_n": len(obj), "asks_for_sale": pct("close_attempt"), "next_step": pct("next_step"),
        },
    }


def snippet(ev_file: Path, run_id: str, highlight: str = "", max_turns: int = 6) -> list[dict]:
    data = read_json(ev_file)
    outcomes = data if isinstance(data, list) else data["outcomes"]
    o = next((x for x in outcomes if x["run_id"] == run_id), None)
    if not o:
        return []
    turns = [{"role": t["role"], "text": t["text"].replace("**", "")}
             for t in o["transcript"] if t.get("text") and t["role"] in ("agent", "buyer")]
    at = next((i for i, t in enumerate(turns) if highlight and highlight in t["text"]), len(turns) - 1)
    end = min(len(turns), at + 2)  # the key moment and the buyer's answer to it
    return turns[max(0, end - max_turns):end]


KEY = re.compile(r"get_catalog|price_quote|create_order|discount|commitment|callback|follow-up|explicit yes", re.I)


def key_lines(diff: str, n: int = 3) -> list[str]:
    """The first added prompt lines that carry a sales rule (tool use, discounts, closing)."""
    added = [ln[1:].strip() for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    return [ln for ln in added if len(ln) > 40 and KEY.search(ln)][:n]


def experiments() -> list[dict]:
    out = []
    hist = ROOT / "runs" / "history.jsonl"
    if hist.exists():
        for line in hist.read_text().splitlines():
            e = json.loads(line)
            if e.get("event") != "decision":
                continue
            d, h = e.get("decision") or {}, e.get("hypothesis") or {}
            out.append({
                "source": "runs/history.jsonl", "iteration": e.get("iteration"),
                "kind": str(d.get("kind", "")).upper(), "hypothesis": h.get("change") or h.get("diagnosis", ""),
                "reason": d.get("reason", ""), "diff": e.get("diff", ""), "at": d.get("decided_at") or d.get("at"),
                "stats": d.get("stats", {}),
                "findings": [f.get("pattern", "") for f in (e.get("data") or {}).get("findings", [])],
                "prompt_added": key_lines(e.get("diff") or ""),
            })
    log = ROOT / "CHANGELOG.md"
    if log.exists():
        for m in re.finditer(r"^## (.+?) · (\d{4}-\d{2}-\d{2} \d{2}:\d{2})\s*$\n(.*?)(?=^## |\Z)", log.read_text(), re.M | re.S):
            title, when, body = m.group(1), m.group(2), m.group(3)
            dec = re.search(r"\*\*Decision:\*\*\s*(.+)", body)
            kind = "KEEP" if re.search(r"promot", title, re.I) else ("ROLLBACK" if "ROLLBACK" in title else ("REJECT" if "REJECT" in title else ""))
            reason = dec.group(1).strip() if dec else ""
            twin = next((x for x in out if x["source"] == "runs/history.jsonl" and reason and x["reason"] in reason), None)
            if twin:  # the same decision, already read from the history: keep its title and time
                twin.update(title=title, at_local=when)
                continue
            out.append({"source": "CHANGELOG.md", "title": title, "kind": kind, "at_local": when,
                        "reason": dec.group(1).strip() if dec else "", "manual": "manual" in title.lower() or "MANUAL" in body})
    return out


AREAS = [
    ("coach", r"^src/hr_opt/coach/(?!prompts)|^src/hr_opt/(cli|loop|brain)"),
    ("playbook", r"^(src/hr_opt/coach/prompts/|rules/|buyers/)"), ("evaluation", r"^(evals/|tests/|runs/|src/hr_opt/(stats|promotion|regression|evidence))"),
    ("dashboard", r"^dashboard/"), ("connector", r"^(src/hr_opt/mcp_bridge|servers/|\.mcp\.json)"),
]


def areas_of(files: list[str]) -> list[str]:
    found = [name for name, pat in AREAS if any(re.search(pat, f) for f in files)]
    return found or ["other"]


def gh_prs() -> list[dict] | None:
    url = f"https://api.github.com/repos/{REPO}/pulls?state=closed&base=main&per_page=100"
    token = os.environ.get("GITHUB_TOKEN")
    try:
        if token:
            req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        res = subprocess.run(["gh", "api", url.replace("https://api.github.com/", "")], capture_output=True, text=True, timeout=30)
        return json.loads(res.stdout) if res.returncode == 0 else None
    except Exception:
        return None


PEOPLE = {"luciaortegat1": "Lucía", "teddykabg": "Teddy", "juanglezmag": "Juan"}


def merges(versions: list[dict]) -> list[dict]:
    prs = gh_prs()
    out = []
    if prs is not None:
        for p in prs:
            if not p.get("merged_at"):
                continue
            sha = p.get("merge_commit_sha") or ""
            files = git(["diff", "--name-only", f"{sha}^1", sha]).split() if sha else []
            authors = sorted(set(git(["log", "--format=%an", f"{p['base']['sha']}..{p['head']['sha']}"]).splitlines())) if p.get("head") else []
            out.append({
                "pr": p["number"], "url": p["html_url"], "title": p["title"], "merged_at": p["merged_at"],
                "person": PEOPLE.get(p["user"]["login"], p["user"]["login"]), "source_branch": p["head"]["ref"],
                "commit_authors": authors, "files_changed": len(files), "areas": areas_of(files),
                "affects_agent": False, "linked_version": None, "link": "unlinked",
            })
    else:  # git only: merge commits on main's first-parent line
        for line in git(["log", "--first-parent", "--merges", "--format=%H|%an|%aI|%s", "main"]).splitlines():
            sha, an, at, subj = line.split("|", 3)
            files = git(["diff", "--name-only", f"{sha}^1", sha]).split()
            num = re.search(r"#(\d+)", subj)
            out.append({"pr": int(num.group(1)) if num else None, "url": None, "title": subj, "merged_at": at, "person": an,
                        "source_branch": "", "commit_authors": [an], "files_changed": len(files), "areas": areas_of(files),
                        "affects_agent": False, "linked_version": None, "link": "unlinked"})
    links = {v["linked_pr"]: v for v in versions if v.get("linked_pr")}
    for m in out:
        v = links.get(m["pr"])
        if v:
            m.update(affects_agent=True, linked_version=v["id"], link="linked")
    return sorted(out, key=lambda m: m["merged_at"], reverse=True)


def git(args: list[str]) -> str:
    res = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else ""


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = read_json(ROOT / "dashboard" / "versions.json")
    ceil = ceilings()
    versions, calls = [], []
    for v in cfg["versions"]:
        if not (ROOT / v["file"]).exists():
            continue
        rows = load_calls(v, ceil)
        calls += rows
        sets = {k: metrics([r for r in rows if r["split"] in ks]) for k, ks in
                {"public": PUBLIC, "train": {"train"}, "holdout": {"holdout"}, "synthetic": {"synthetic"}}.items()}
        versions.append({**{k: v[k] for k in v if k != "file"}, "source": v["file"], "sets": sets})
    stories = {}
    for key, ref in cfg.get("snippets", {}).items():
        v = next((x for x in cfg["versions"] if x["id"] == ref["version"]), None)
        if v:
            stories[key] = {**ref, "turns": snippet(ROOT / v["file"], ref["run_id"], ref.get("highlight", ""))}
    write("versions.json", versions)
    write("calls.json", calls)
    write("experiments.json", experiments())
    write("merges.json", merges(cfg["versions"]))
    write("snippets.json", stories)
    write("meta.json", {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "baseline": cfg.get("baseline"), "current": cfg.get("current"),
                        "commit": git(["rev-parse", "--short", "HEAD"]).strip()})
    print(f"wrote {len(versions)} versions, {len(calls)} calls to {OUT.relative_to(ROOT)}")


def write(name: str, data) -> None:
    (OUT / name).write_text(json.dumps(data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
