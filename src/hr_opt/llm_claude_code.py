"""`ClaudeCodeClient`: the `LLMClient` protocol on top of the `claude` CLI (no API key needed).

Findings from the real CLI (claude 2.1.332, checked with `claude --help` and live calls):
- Non-interactive: `claude -p [prompt] --output-format json` prints ONE JSON object on stdout
  (exit code 0 on success). The prompt may come on stdin (we use stdin: no argv length limit).
- Flags that exist and that we use: `--system-prompt <prompt>` (replaces the default system
  prompt), `--json-schema <schema>` (JSON schema, only with -p), `--tools ""` (no built-in
  tools), `--model <alias|full name>`, `--effort <low|medium|high|xhigh|max>`,
  `--no-session-persistence`, `--disable-slash-commands`.
- `--max-turns` is accepted but NOT listed in `--help`, so we do not rely on it. With no tools
  and a single stdin prompt the run is one turn anyway.
- There is no `--max-tokens` / `--temperature` flag: `max_tokens` is ignored (documented, not
  silently mapped). `--bare` would skip CLAUDE.md discovery but requires ANTHROPIC_API_KEY, so
  instead we run the CLI in a neutral temp cwd.
- Result JSON fields we read: `is_error` (bool), `subtype` ("success"), `result` (the text),
  `structured_output` (the parsed object when `--json-schema` was given; `result` then holds the
  same JSON as a string), `stop_reason` (with a schema it was "tool_use": the CLI delivers
  structured output through an internal tool, `num_turns` is 2; we therefore ignore it for
  structured calls), `api_error_status`, `total_cost_usd`, `usage`.
- Auth errors: NOT captured here (this environment IS authenticated and an emptied
  CLAUDE_CONFIG_DIR still authenticated). We therefore detect by shape: non-zero exit or
  `is_error: true` with `api_error_status` 401/403, or text mentioning login / authentication /
  invalid API key. Treat that classifier as a best guess to refine on first real failure.

Contract with `llm.py`: `client.messages.create(**kw)` takes the Anthropic-shaped kwargs
(model, max_tokens, system, messages, output_config={format:{schema}, effort}) and returns an
object with `.content=[text block]` and `.stop_reason`.

No temperature/seed control exists in the CLI, so sampling randomness is whatever the model
does per call. The disk cache would turn identical requests into identical conversations (A/A
noise ~ 0, collapsed seeds), so `create` accepts an optional `cache_salt` kwarg: it is part of
the cache key ONLY (never sent to the model nor to the CLI). Callers pass a salt per (version,
scenario, seed[, turn]) so distinct keys sample independently while re-running the SAME key
still hits the cache. Clients advertise this with `supports_cache_salt = True`.

Every successful response is cached on disk (`runs/cache_llm/`, keyed by the full request); a
cache hit spawns no subprocess. Concurrency is bounded (default 4, `HR_OPT_CLAUDE_CONCURRENCY`).
`discard(**kw)` evicts an entry; `structured_call` calls it before its validation retry so the
retry is not served the same bad answer from the cache.
"""

from __future__ import annotations

import atexit
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hr_opt.llm import RetryableError

DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[2] / "runs" / "cache_llm"
DEFAULT_CONCURRENCY = 4
CLI_EFFORTS = ("low", "medium", "high", "xhigh", "max")
CACHE_VERSION = 1


class ClaudeCodeError(RuntimeError):
    """The `claude` CLI failed in a non-retryable way."""


class ClaudeCodeNotFound(ClaudeCodeError):
    """The `claude` executable is not on PATH."""


class ClaudeCodeNotAuthenticated(ClaudeCodeError):
    """The CLI is not logged in."""


_AUTH_HINTS = ("login", "log in", "authenticat", "invalid api key", "unauthorized", "oauth")


def _is_auth_error(status: Any, text: str) -> bool:
    low = (text or "").lower()
    return status in (401, 403) or any(h in low for h in _AUTH_HINTS)


def _render_prompt(messages: list[dict]) -> str:
    """One stdin prompt from Anthropic-style messages (a single user message is sent as is)."""
    if len(messages) == 1 and messages[0]["role"] == "user":
        return str(messages[0]["content"])
    parts = [f"[{m['role']}]\n{m['content']}" for m in messages]
    return (
        "Below is a conversation so far. Reply with ONLY the next message of the assistant.\n\n"
        + "\n\n".join(parts)
    )


class _Messages:
    def __init__(self, owner: ClaudeCodeClient) -> None:
        self._owner = owner

    def create(self, **kw: Any) -> Any:
        return self._owner._create(**kw)

    def discard(self, **kw: Any) -> None:
        self._owner._cache_path(kw).unlink(missing_ok=True)


class ClaudeCodeClient:
    supports_cache_salt = True

    def __init__(
        self,
        *,
        cache_dir: Path | str = DEFAULT_CACHE_DIR,
        max_concurrency: int | None = None,
        claude_bin: str = "claude",
        timeout: float = 600.0,
    ) -> None:
        n = max_concurrency or int(os.environ.get("HR_OPT_CLAUDE_CONCURRENCY", DEFAULT_CONCURRENCY))
        if n < 1:
            raise ValueError("max_concurrency must be >= 1")
        self.cache_dir = Path(cache_dir)
        self.max_concurrency = n
        self.claude_bin = claude_bin
        self.timeout = timeout
        self._cwd = tempfile.mkdtemp(prefix="hr_opt_claude_")  # private neutral cwd
        atexit.register(self.close)
        self._sem = threading.BoundedSemaphore(n)
        self.messages = _Messages(self)

    def close(self) -> None:
        shutil.rmtree(self._cwd, ignore_errors=True)

    # ---- cache

    @staticmethod
    def _request_key(kw: dict) -> dict:
        oc = kw.get("output_config") or {}
        return {
            "v": CACHE_VERSION,
            "model": kw.get("model"),
            "system": kw.get("system"),
            "messages": kw.get("messages"),
            "schema": (oc.get("format") or {}).get("schema"),
            "effort": oc.get("effort"),
            "salt": kw.get("cache_salt"),
        }

    def _cache_path(self, kw: dict) -> Path:
        blob = json.dumps(self._request_key(kw), sort_keys=True, ensure_ascii=False)
        return self.cache_dir / (hashlib.sha256(blob.encode()).hexdigest() + ".json")

    # ---- CLI

    def _command(self, kw: dict) -> list[str]:
        cmd = [
            self.claude_bin,
            "-p",
            "--output-format",
            "json",
            "--tools",
            "",
            "--no-session-persistence",
            "--disable-slash-commands",
        ]
        if kw.get("system"):
            cmd += ["--system-prompt", kw["system"]]
        if kw.get("model"):
            cmd += ["--model", kw["model"]]
        oc = kw.get("output_config") or {}
        if oc.get("effort") in CLI_EFFORTS:  # unknown levels are not mapped, not guessed
            cmd += ["--effort", oc["effort"]]
        schema = (oc.get("format") or {}).get("schema")
        if schema is not None:
            cmd += ["--json-schema", json.dumps(schema)]
        return cmd

    def _run(self, kw: dict) -> dict:
        cmd = self._command(kw)
        with self._sem:
            try:
                proc = subprocess.run(
                    cmd,
                    input=_render_prompt(kw["messages"]),
                    capture_output=True,
                    text=True,
                    timeout=self.timeout,
                    cwd=self._cwd,
                )
            except FileNotFoundError as exc:
                raise ClaudeCodeNotFound(
                    f"`{self.claude_bin}` not found on PATH: install Claude Code and run "
                    "`claude` once to log in, or set HR_OPT_LLM_BACKEND=api with ANTHROPIC_API_KEY"
                ) from exc
            except subprocess.TimeoutExpired as exc:
                raise RetryableError(f"claude CLI timed out after {self.timeout}s") from exc
        try:
            data = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError):
            data = None
        if not isinstance(data, dict):
            msg = (proc.stderr or proc.stdout or "").strip()[:500]
            if _is_auth_error(None, msg):
                raise ClaudeCodeNotAuthenticated(self._auth_msg(msg))
            if proc.returncode != 0:
                raise RetryableError(f"claude CLI exit {proc.returncode}: {msg}")
            raise ClaudeCodeError(f"claude CLI returned non-JSON output: {msg}")
        if data.get("is_error") or proc.returncode != 0:
            status, text = data.get("api_error_status"), str(data.get("result") or "")
            if _is_auth_error(status, text):
                raise ClaudeCodeNotAuthenticated(self._auth_msg(text))
            if status == 429 or (isinstance(status, int) and status >= 500) or status is None:
                raise RetryableError(f"claude CLI error (status {status}): {text[:300]}")
            raise ClaudeCodeError(f"claude CLI error (status {status}): {text[:300]}")
        return data

    @staticmethod
    def _auth_msg(detail: str) -> str:
        return (
            "claude CLI is not authenticated: run `claude` interactively (or `claude /login`) "
            f"once, or set HR_OPT_LLM_BACKEND=api with ANTHROPIC_API_KEY. Detail: {detail[:200]}"
        )

    # ---- protocol

    def _create(self, **kw: Any) -> Any:
        path = self._cache_path(kw)
        cached = None
        if path.exists():
            try:
                cached = json.loads(path.read_text(encoding="utf-8"))
                text, stop = cached["text"], cached["stop_reason"]
            except (OSError, ValueError, KeyError, TypeError):
                cached = None
        if cached is None:
            data = self._run(kw)
            structured = data.get("structured_output")
            if structured is not None:
                text, stop = json.dumps(structured, ensure_ascii=False), "end_turn"
            else:
                text = str(data.get("result") or "")
                raw = data.get("stop_reason")
                stop = raw if raw in ("max_tokens", "refusal") else "end_turn"
            self._store(path, {"text": text, "stop_reason": stop})
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop)

    def _store(self, path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
