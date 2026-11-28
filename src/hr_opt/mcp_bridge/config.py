"""MCP server connection settings, read from the environment (.env)."""

from __future__ import annotations

import json
import os
import shlex
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Literal


def exchange_api_key(token_url: str, api_key: str, timeout: float = 30.0) -> str:
    """Org API key -> short-lived MCP JWT (OAuth client_credentials, per HappyRobot docs)."""
    body = urllib.parse.urlencode(
        {"grant_type": "client_credentials", "client_secret": api_key}
    ).encode()
    req = urllib.request.Request(  # noqa: S310 - URL comes from our own config
        token_url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        payload = json.loads(resp.read())
    return payload["access_token"]


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    transport: Literal["http", "stdio"]
    url: str | None = None
    command: list[str] = field(default_factory=list)
    headers: dict[str, str] = field(default_factory=dict)
    oauth: bool = False  # no static credential: use the stored OAuth login

    @classmethod
    def from_env(cls, prefix: str = "HAPPYROBOT_MCP") -> MCPServerConfig:
        """Build from `<PREFIX>_*` env vars.

        Auth, in order of preference:
          1. `<PREFIX>_TOKEN`: a ready bearer token, used as is.
          2. `HAPPYROBOT_API_KEY` + `<PREFIX>_TOKEN_URL`: the key is exchanged for a short-lived
             JWT via client_credentials (docs: developer-tools/mcp, service-to-service).
          3. Neither: your own OAuth login (`python -m hr_opt.mcp_bridge.login`, see oauth.py).
        """
        env = os.environ
        transport = env.get(f"{prefix}_TRANSPORT", "http")
        if transport not in ("http", "stdio"):
            raise ValueError(f"{prefix}_TRANSPORT must be 'http' or 'stdio', got {transport!r}")
        headers: dict[str, str] = {}
        token = env.get(f"{prefix}_TOKEN")
        api_key = env.get("HAPPYROBOT_API_KEY")
        token_url = env.get(f"{prefix}_TOKEN_URL")
        if not token and api_key and token_url:
            token = exchange_api_key(token_url, api_key)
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
            oauth=transport == "http" and not token,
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
        if self.oauth:
            from hr_opt.mcp_bridge.oauth import store_path

            out["HAPPYROBOT_MCP_OAUTH_FILE"] = str(store_path())
        return out
