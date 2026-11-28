"""Code-mode agent: Claude reads tool signatures and writes Python; it never calls MCP directly.

The model sees two local tools only:
  describe(query)  -> what exists: names + summaries, or full signatures/docstrings
  perform(code)    -> runs Python that imports `servers.<name>`; returns what it printed
Everything else (filtering, aggregation, chaining calls, writes) is code the model writes.

Large intermediate data stays inside Python (or files in the workdir), not in the context.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import anthropic

from hr_opt.mcp_bridge.codegen import py_ident
from hr_opt.mcp_bridge.config import MCPServerConfig
from hr_opt.mcp_bridge.sandbox import run_python

MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = """\
You operate a HappyRobot voice/sales agent through Python code.

The platform's MCP tools are available as plain Python functions in the module
`servers.{module}` (e.g. `from servers.{module} import get_agent`). You do not call them as
tools. You have exactly two tools:
1. `describe` finds the functions you need and their exact signatures. Pass '' to list all,
   keywords to search, or exact function names to read their full signature and docstring.
   Describe before you call; never guess argument names.
2. `perform` executes a script that imports and calls them. Chain several calls in
   one script, filter and aggregate in Python, and print only the compact result you need
   (counts, ids, short excerpts). Never print whole transcripts or large payloads.
3. Scripts run in a persistent working directory: save large intermediate data to JSON files
   there and load it in later scripts instead of printing it.

Rules:
- Read-only exploration is fine. Any call that changes the live agent (update, publish,
  deploy, delete) must be stated explicitly in your final answer with its arguments.
- If a function raises, read the error, fix the script and retry; do not invent functions.
- Finish with a short answer: what you did, what you found, and any changes made.
"""

TOOLS: list[dict[str, Any]] = [
    {
        "name": "describe",
        "description": (
            "Inspect the generated HappyRobot function catalog. '' lists every function with a "
            "one-line summary; keywords search; exact function names (space or comma separated) "
            "return full signatures and docstrings. Few matches also include full signatures."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Keywords, names, or ''."}},
            "required": ["query"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "name": "perform",
        "description": (
            "Execute a Python script. It can import the generated functions from "
            "`servers.<module>`. Returns stdout (truncated) and, on failure, stderr."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"code": {"type": "string", "description": "Full Python script."}},
            "required": ["code"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


@dataclass
class AgentRun:
    final_text: str
    steps: list[dict[str, Any]] = field(default_factory=list)


class CodeModeAgent:
    def __init__(
        self,
        config: MCPServerConfig,
        servers_root: Path = Path("servers"),
        workdir: Path = Path("runs/workspace"),
        client: Any | None = None,
        model: str = MODEL,
        effort: str = "high",
        max_turns: int = 25,
    ) -> None:
        self.config = config
        self.module = py_ident(config.name)
        self.servers_root = servers_root
        self.workdir = workdir
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort
        self.max_turns = max_turns
        catalog_path = servers_root / self.module / "catalog.json"
        if not catalog_path.exists():
            raise FileNotFoundError(
                f"{catalog_path} missing. Run `uv run python -m hr_opt.mcp_bridge.sync` first."
            )
        self.catalog: list[dict[str, str]] = json.loads(catalog_path.read_text())

    # --- local tools -------------------------------------------------------------------
    FULL_DOC_LIMIT = 5

    def _full(self, c: dict[str, str]) -> str:
        return f"def {c['signature']}:\n    {c['doc']}"

    def describe(self, query: str) -> str:
        by_name = {c["function"]: c for c in self.catalog} | {c["name"]: c for c in self.catalog}
        tokens = query.replace(",", " ").split()
        if tokens and all(t in by_name for t in tokens):
            body = "\n\n".join(self._full(by_name[t]) for t in tokens)
            return f"from servers.{self.module} import ...\n\n{body}"
        words = query.lower().split()
        hits = [
            c
            for c in self.catalog
            if all(w in f"{c['name']} {c['summary']}".lower() for w in words)
        ]
        if not hits:
            return f"No matches for {query!r}. {len(self.catalog)} functions exist; try ''."
        if len(hits) <= self.FULL_DOC_LIMIT and words:
            body = "\n\n".join(self._full(c) for c in hits)
            return f"from servers.{self.module} import ...\n\n{body}"
        return "\n".join(f"{c['function']}: {c['summary']}" for c in hits)

    def perform(self, code: str) -> str:
        res = run_python(
            code,
            servers_root=self.servers_root,
            workdir=self.workdir,
            extra_env=self.config.to_env(),
        )
        return res.for_model()

    def _dispatch(self, name: str, args: dict[str, Any]) -> tuple[str, bool]:
        try:
            if name == "describe":
                return self.describe(args["query"]), False
            if name == "perform":
                return self.perform(args["code"]), False
            return f"Unknown tool {name}", True
        except Exception as e:  # report to the model, don't crash the loop
            return f"{type(e).__name__}: {e}", True

    # --- loop --------------------------------------------------------------------------
    def run(self, task: str) -> AgentRun:
        messages: list[dict[str, Any]] = [{"role": "user", "content": task}]
        steps: list[dict[str, Any]] = []
        system = SYSTEM_PROMPT.format(module=self.module)
        for _ in range(self.max_turns):
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                tools=TOOLS,
                messages=messages,
                thinking={"type": "adaptive"},
                output_config={"effort": self.effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            messages.append({"role": "assistant", "content": response.content})
            if response.stop_reason == "refusal":
                return AgentRun("Request refused by the model.", steps)
            if response.stop_reason == "max_tokens":
                return AgentRun("Stopped: max_tokens reached.", steps)
            if response.stop_reason == "pause_turn":
                continue
            calls = [b for b in response.content if b.type == "tool_use"]
            if not calls:
                text = "\n".join(b.text for b in response.content if b.type == "text")
                return AgentRun(text, steps)
            results = []
            for b in calls:
                out, is_error = self._dispatch(b.name, b.input)
                steps.append({"tool": b.name, "input": b.input, "output": out, "error": is_error})
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": b.id,
                        "content": out,
                        "is_error": is_error,
                    }
                )
            messages.append({"role": "user", "content": results})
        return AgentRun(f"Stopped after {self.max_turns} turns without finishing.", steps)
