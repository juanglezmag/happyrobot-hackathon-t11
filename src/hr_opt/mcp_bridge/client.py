"""Thin synchronous facade over the MCP Python SDK (mcp>=2)."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any

import anyio
import httpx2
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from hr_opt.mcp_bridge.config import MCPServerConfig
from hr_opt.mcp_bridge.oauth import build_provider


class MCPToolError(RuntimeError):
    """The MCP server reported an error for a tool call."""


def _normalize(result: Any) -> Any:
    """CallToolResult -> plain Python: structured content if present, else parsed text."""
    if getattr(result, "is_error", False):
        texts = [getattr(c, "text", "") for c in result.content]
        raise MCPToolError("\n".join(t for t in texts if t) or "tool error")
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        # Servers that wrap scalar/list outputs use {"result": ...}
        if isinstance(structured, dict) and set(structured) == {"result"}:
            return structured["result"]
        return structured
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except json.JSONDecodeError:
            return texts[0]
    return texts


class MCPClient:
    """Opens a short-lived session per operation: simple and robust for batch-style scripts."""

    def __init__(
        self, config: MCPServerConfig, timeout: float = 120.0, interactive: bool = False
    ) -> None:
        self.config = config
        self.timeout = timeout
        self.interactive = interactive  # True only for the one-time browser login

    @asynccontextmanager
    async def _session(self):
        cfg = self.config
        if cfg.transport == "stdio":
            params = StdioServerParameters(command=cfg.command[0], args=cfg.command[1:])
            async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
                await s.initialize()
                yield s
        else:
            auth = build_provider(cfg.url, interactive=self.interactive) if cfg.oauth else None
            async with (
                httpx2.AsyncClient(headers=cfg.headers, timeout=self.timeout, auth=auth) as http,
                streamable_http_client(cfg.url, http_client=http) as streams,
            ):
                read, write = streams[0], streams[1]
                async with ClientSession(read, write) as s:
                    await s.initialize()
                    yield s

    async def alist_tools(self) -> list[dict[str, Any]]:
        async with self._session() as s:
            tools, cursor = [], None
            while True:
                params = {"cursor": cursor} if cursor else None
                page = await s.list_tools(params=params)
                tools.extend(page.tools)
                cursor = getattr(page, "next_cursor", None)
                if not cursor:
                    break
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.input_schema or {"type": "object", "properties": {}},
                "output_schema": t.output_schema,
            }
            for t in tools
        ]

    async def acall_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        async with self._session() as s:
            result = await s.call_tool(name, arguments or {}, read_timeout_seconds=self.timeout)
        return _normalize(result)

    def list_tools(self) -> list[dict[str, Any]]:
        return anyio.run(self.alist_tools)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        return anyio.run(self.acall_tool, name, arguments)
