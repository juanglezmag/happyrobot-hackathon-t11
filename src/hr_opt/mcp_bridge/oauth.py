"""OAuth 2.1 (PKCE + dynamic client registration) for the HappyRobot MCP, using your own login.

For workspace members who cannot create org API keys. One interactive login
(`uv run python -m hr_opt.mcp_bridge.login`) stores tokens in a git-ignored file; later runs,
including the agent's sandboxed scripts, reuse and refresh them without a browser.
"""

from __future__ import annotations

import json
import os
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import anyio
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.oauth2 import TokenStorage
from mcp.shared.auth import (
    AuthorizationCodeResult,
    OAuthClientInformationFull,
    OAuthClientMetadata,
    OAuthToken,
)

CALLBACK_PORT = 8765
REDIRECT_URI = f"http://localhost:{CALLBACK_PORT}/callback"
DEFAULT_STORE = Path(".hr_opt/oauth.json")
LOGIN_HINT = "Not logged in to the HappyRobot MCP. Run: uv run python -m hr_opt.mcp_bridge.login"


class FileTokenStorage(TokenStorage):
    """Tokens and registered client info in one JSON file, readable only by the owner."""

    def __init__(self, path: Path = DEFAULT_STORE) -> None:
        self.path = path

    def _read(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {}

    def _write(self, key: str, value: dict) -> None:
        data = self._read() | {key: value}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data))
        os.chmod(self.path, 0o600)

    async def get_tokens(self) -> OAuthToken | None:
        raw = self._read().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self._write("tokens", tokens.model_dump(mode="json", exclude_none=True))

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw = self._read().get("client_info")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self._write("client_info", client_info.model_dump(mode="json", exclude_none=True))


def _wait_for_callback(timeout: float) -> dict[str, str]:
    """Serve one request on localhost:CALLBACK_PORT and return its query parameters."""
    got: dict[str, str] = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            if "code" in q or "error" in q:
                got.update(q)
                done.set()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"HappyRobot login complete. You can close this tab.")

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", CALLBACK_PORT), Handler)
    server.timeout = 1.0
    deadline = threading.Timer(timeout, done.set)
    deadline.start()
    try:
        while not done.is_set():
            server.handle_request()
    finally:
        deadline.cancel()
        server.server_close()
    return got


def store_path() -> Path:
    """Absolute token file path, so subprocesses with another cwd find the same login."""
    return Path(os.environ.get("HAPPYROBOT_MCP_OAUTH_FILE") or DEFAULT_STORE).resolve()


def build_provider(
    server_url: str, *, interactive: bool, store: Path | None = None
) -> OAuthClientProvider:
    storage = FileTokenStorage(store or store_path())
    metadata = OAuthClientMetadata(
        client_name="hr-opt",
        redirect_uris=[REDIRECT_URI],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope="mcp:full",
    )

    async def redirect(url: str) -> None:
        if not interactive:
            raise RuntimeError(LOGIN_HINT)
        print(f"Open this URL to authorize:\n\n{url}\n", flush=True)
        webbrowser.open(url)

    async def callback() -> AuthorizationCodeResult:
        if not interactive:
            raise RuntimeError(LOGIN_HINT)
        q = await anyio.to_thread.run_sync(_wait_for_callback, 300.0)
        if "code" not in q:
            raise RuntimeError(f"Authorization failed: {q.get('error', 'timed out')}")
        return AuthorizationCodeResult(code=q["code"], state=q.get("state"), iss=q.get("iss"))

    return OAuthClientProvider(
        server_url=server_url,
        client_metadata=metadata,
        storage=storage,
        redirect_handler=redirect,
        callback_handler=callback,
    )
