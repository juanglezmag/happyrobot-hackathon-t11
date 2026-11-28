"""One-time interactive OAuth login to the HappyRobot MCP.

Run: uv run python -m hr_opt.mcp_bridge.login
Opens the authorization page, waits for the redirect on localhost:8765, stores the tokens.
"""

from __future__ import annotations

from dotenv import load_dotenv

from hr_opt.mcp_bridge.client import MCPClient
from hr_opt.mcp_bridge.config import MCPServerConfig


def main() -> None:
    load_dotenv()
    cfg = MCPServerConfig.from_env()
    tools = MCPClient(cfg, interactive=True).list_tools()
    print(f"Logged in. The MCP exposes {len(tools)} tools.")


if __name__ == "__main__":
    main()
