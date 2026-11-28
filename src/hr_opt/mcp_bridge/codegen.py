"""Generate a typed Python module + a compact catalog from MCP tool schemas.

Output layout (default `servers/<name>/`):
  __init__.py   one function per tool, calling hr_opt.mcp_bridge.runtime.call
  catalog.json  name, one-line summary and signature per tool (for search/read)
  tools.json    raw schemas snapshot (for diffs when the server changes)
"""

from __future__ import annotations

import json
import keyword
import re
from pathlib import Path
from typing import Any

_JSON_TO_PY = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "array": "list",
    "object": "dict",
    "null": "None",
}


def py_ident(name: str) -> str:
    ident = re.sub(r"\W+", "_", name).strip("_") or "tool"
    if ident[0].isdigit():
        ident = f"t_{ident}"
    if keyword.iskeyword(ident):
        ident += "_"
    return ident


def _py_type(schema: dict[str, Any]) -> str:
    t = schema.get("type")
    if isinstance(t, list):
        return " | ".join(_JSON_TO_PY.get(x, "Any") for x in t)
    if t is None and "anyOf" in schema:
        return " | ".join(_py_type(s) for s in schema["anyOf"])
    if t == "array" and isinstance(schema.get("items"), dict):
        return f"list[{_py_type(schema['items'])}]"
    return _JSON_TO_PY.get(t, "Any")


def _summary(description: str) -> str:
    first = description.strip().splitlines()[0] if description.strip() else ""
    return first[:160]


def signature(tool: dict[str, Any]) -> str:
    props: dict[str, Any] = tool["input_schema"].get("properties", {}) or {}
    required = set(tool["input_schema"].get("required", []) or [])
    parts = []
    ordered = [p for p in props if p in required] + [p for p in props if p not in required]
    for p in ordered:
        typ = _py_type(props[p])
        parts.append(
            f"{py_ident(p)}: {typ}" if p in required else f"{py_ident(p)}: {typ} | None = None"
        )
    params = ", ".join(parts)
    return f"{py_ident(tool['name'])}({'*, ' + params if params else ''}) -> Any"


def _docstring(tool: dict[str, Any]) -> str:
    lines = [tool["description"].strip() or tool["name"], ""]
    props = tool["input_schema"].get("properties", {}) or {}
    if props:
        lines.append("Args:")
        for p, s in props.items():
            desc = (s.get("description") or "").replace("\n", " ")
            enum = f" One of {s['enum']}." if "enum" in s else ""
            lines.append(f"    {py_ident(p)}: {desc}{enum}".rstrip())
    if tool.get("output_schema"):
        lines += ["", "Returns (schema):", "    " + json.dumps(tool["output_schema"])[:400]]
    return "\n".join(lines).replace('"""', "'''")


def render_module(server_name: str, tools: list[dict[str, Any]]) -> str:
    out = [
        f'"""Auto-generated wrappers for MCP server `{server_name}`. Do not edit by hand.',
        "",
        "Regenerate with: uv run python -m hr_opt.mcp_bridge.sync",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "from typing import Any",
        "",
        "from hr_opt.mcp_bridge.runtime import call",
        "",
        f"__all__ = {sorted(py_ident(t['name']) for t in tools)!r}",
    ]
    for tool in sorted(tools, key=lambda t: t["name"]):
        props = tool["input_schema"].get("properties", {}) or {}
        mapping = ", ".join(f"{p!r}: {py_ident(p)}" for p in props)
        doc = _docstring(tool).replace("\n", "\n    ")
        out += [
            "",
            "",
            f"def {signature(tool)}:",
            f'    """{doc}\n    """',
            f"    return call({tool['name']!r}, {{{mapping}}})",
        ]
    return "\n".join(out) + "\n"


def build_catalog(tools: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "name": t["name"],
            "function": py_ident(t["name"]),
            "summary": _summary(t["description"]),
            "signature": signature(t),
            "doc": _docstring(t),
        }
        for t in sorted(tools, key=lambda t: t["name"])
    ]


def generate(server_name: str, tools: list[dict[str, Any]], root: Path) -> Path:
    pkg = root / py_ident(server_name)
    pkg.mkdir(parents=True, exist_ok=True)
    (root / "__init__.py").touch()
    (pkg / "__init__.py").write_text(render_module(server_name, tools))
    (pkg / "catalog.json").write_text(json.dumps(build_catalog(tools), indent=2))
    (pkg / "tools.json").write_text(json.dumps(tools, indent=2, sort_keys=True))
    return pkg
