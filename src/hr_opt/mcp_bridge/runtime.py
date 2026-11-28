"""Runtime used by generated tool modules. Reconnects from env inside the sandbox."""

from __future__ import annotations

from functools import cache
from typing import Any

from hr_opt.mcp_bridge.client import MCPClient
from hr_opt.mcp_bridge.config import MCPServerConfig


@cache
def _client(prefix: str) -> MCPClient:
    return MCPClient(MCPServerConfig.from_env(prefix))


def call(tool_name: str, arguments: dict[str, Any], prefix: str = "HAPPYROBOT_MCP") -> Any:
    """Call an MCP tool, dropping arguments left as None so server defaults apply."""
    args = {k: v for k, v in arguments.items() if v is not None}
    return _client(prefix).call_tool(tool_name, args)
