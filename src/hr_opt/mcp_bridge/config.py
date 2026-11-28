"""MCP server connection settings, read from the environment (.env)."""

from __future__ import annotations

import os
import shlex
from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    transport: Literal["http", "stdio"]
    url: str | None = None
    command: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_env(cls, prefix: str = "HAPPYROBOT_MCP") -> MCPServerConfig:
        """Build from `<PREFIX>_*` env vars.

        TODO(api): confirm with the organizers the MCP URL, transport and auth scheme. Until
        then the auth header name and value prefix are configurable instead of guessed.
        """
        env = os.environ
        transport = env.get(f"{prefix}_TRANSPORT", "http")
        if transport not in ("http", "stdio"):
            raise ValueError(f"{prefix}_TRANSPORT must be 'http' or 'stdio', got {transport!r}")
        headers: dict[str, str] = {}
        token = env.get(f"{prefix}_TOKEN") or env.get("HAPPYROBOT_API_KEY")
        if token:
            header = env.get(f"{prefix}_AUTH_HEADER", "Authorization")
            scheme = env.get(f"{prefix}_AUTH_SCHEME", "Bearer")
            headers[header] = f"{scheme} {token}".strip()
        cfg = cls(
            name=env.get(f"{prefix}_NAME", "happyrobot"),
            transport=transport,  # type: ignore[arg-type]
            url=env.get(f"{prefix}_URL") or None,
            command=shlex.split(env.get(f"{prefix}_COMMAND", "")),
            headers=headers,
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.transport == "http" and not self.url:
            raise ValueError("HTTP transport needs a URL (set HAPPYROBOT_MCP_URL)")
        if self.transport == "stdio" and not self.command:
            raise ValueError("stdio transport needs a command (set HAPPYROBOT_MCP_COMMAND)")

    def to_env(self, prefix: str = "HAPPYROBOT_MCP") -> dict[str, str]:
        """Serialize back to env vars, so a sandboxed subprocess can reconnect."""
        out = {
            f"{prefix}_NAME": self.name,
            f"{prefix}_TRANSPORT": self.transport,
            f"{prefix}_URL": self.url or "",
            f"{prefix}_COMMAND": shlex.join(self.command),
        }
        return out
