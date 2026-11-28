"""Introspect the MCP server and (re)generate `servers/<name>/` for the code-mode agent.

Run: uv run python -m hr_opt.mcp_bridge.sync [servers_root]
Reads connection settings from HAPPYROBOT_MCP_* env vars (see config.py).
"""

from __future__ import annotations

import sys
from pathlib import Path

from dotenv import load_dotenv

from hr_opt.mcp_bridge.client import MCPClient
from hr_opt.mcp_bridge.codegen import generate
from hr_opt.mcp_bridge.config import MCPServerConfig


def sync(config: MCPServerConfig, servers_root: Path = Path("servers")) -> Path:
    tools = MCPClient(config).list_tools()
    return generate(config.name, tools, servers_root)


def main() -> None:
    load_dotenv()
    root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("servers")
    cfg = MCPServerConfig.from_env()
    pkg = sync(cfg, root)
    print(f"generated {pkg}")


if __name__ == "__main__":
    main()
