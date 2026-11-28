"""Shared helpers for calling Claude: model choice, structured output, retries.

Everything takes an injected `client` (anything with `messages.create(**kwargs)`), so tests use a
fake and never touch the network. Notes for current models (claude-opus-5-5):
- No `temperature`/`top_p`/`top_k`: current models reject them (400) and the installed SDK's
  `Messages.create` (anthropic 2.14) does not even accept a `temperature` argument.
- Do not send `thinking: {type: "disabled"}` (400). Use `effort` to trade quality for cost.
"""

from __future__ import annotations

import copy
import json
import os
import random
import time
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

DEFAULT_MODEL = "claude-opus-5-5"
T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")


class _Messages(Protocol):
    def create(self, **kwargs: Any) -> Any: ...


class LLMClient(Protocol):
    """The only surface of the Anthropic client we use (and what tests fake)."""

    @property
    def messages(self) -> _Messages: ...


class StructuredOutputError(RuntimeError):
    """The model did not return valid structured output (after one retry), or refused."""


class RetryableError(Exception):
    """Generic transient failure. Fakes raise it to simulate rate limits / outages."""


class LLMCallError(RuntimeError):
    """A call kept failing with retryable errors after every backoff attempt."""


def get_model() -> str:
    return os.environ.get("HR_OPT_MODEL", DEFAULT_MODEL)


def get_backend() -> str:
    """`HR_OPT_LLM_BACKEND` = `api` | `claude-code`; default `claude-code` without an API key."""
    raw = os.environ.get("HR_OPT_LLM_BACKEND", "").strip().lower()
    if not raw:
        return "api" if os.environ.get("ANTHROPIC_API_KEY") else "claude-code"
    if raw not in ("api", "claude-code"):
        raise ValueError(f"HR_OPT_LLM_BACKEND must be 'api' or 'claude-code', got {raw!r}")
    return raw


def get_client() -> LLMClient:
    """Client for the chosen backend, imported lazily so tests never need a key or the CLI."""
    if get_backend() == "claude-code":
        from hr_opt.llm_claude_code import ClaudeCodeClient

        return ClaudeCodeClient()
    import anthropic

    # SDK retries off: `call_with_retry` is the single retry layer (bounded, injectable sleep).
    return anthropic.Anthropic(max_retries=0)


# ---------------------------------------------------------------- strict JSON schema


def strict_schema(model: type[BaseModel]) -> dict:
    """`model_json_schema()` made compatible with strict structured outputs.

    Every object (nested models live in `$defs`) gets `additionalProperties: false` and all of its
    properties listed in `required`; `default` keywords are dropped (the model must emit every
    field). Free-form objects (`dict` fields, no `properties`) cannot be strict and raise.
    """
    schema = copy.deepcopy(model.model_json_schema())

    def walk(node: Any, path: str) -> None:
        if isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
            return
        if not isinstance(node, dict):
            return
        node.pop("default", None)
        if node.get("type") == "object":
            if "properties" not in node:
                raise ValueError(
                    f"{model.__name__}: free-form object at {path or '/'} is not allowed in a "
                    "strict schema; use a nested model instead of dict"
                )
            node["additionalProperties"] = False
            node["required"] = list(node["properties"])
        for key, v in node.items():
            if key in ("properties", "$defs"):
                # Mappings of name -> schema: names (even "default") are not keywords.
                for name, sub in v.items():
                    walk(sub, f"{path}/{key}/{name}")
            else:
                walk(v, f"{path}/{key}")

    walk(schema, "")
    return schema


# ---------------------------------------------------------------- retries


def default_is_retryable(exc: BaseException) -> bool:
    """Rate limits, 5xx, connection errors, and the generic `RetryableError` hook."""
    if isinstance(exc, RetryableError):
        return True
    try:
        import anthropic
    except ImportError:  # pragma: no cover - anthropic is a hard dependency
        return False
    if isinstance(exc, anthropic.RateLimitError | anthropic.APIConnectionError):
        return True
    return isinstance(exc, anthropic.APIStatusError) and exc.status_code >= 500


def call_with_retry(
    fn: Callable[[], R],
    *,
    retries: int = 4,
    base_delay: float = 1.0,
    max_delay: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    is_retryable: Callable[[BaseException], bool] = default_is_retryable,
) -> R:
    """Run `fn`, retrying retryable errors with exponential backoff (+ jitter).

    Raises `LLMCallError` once `retries` extra attempts are exhausted; non-retryable errors
    propagate immediately.
    """
    for attempt in range(retries + 1):
        try:
            return fn()
        except Exception as exc:
            if not is_retryable(exc):
                raise
            if attempt == retries:
                raise LLMCallError(f"gave up after {retries + 1} attempts: {exc!r}") from exc
            delay = min(max_delay, base_delay * 2**attempt)
            sleep(delay * (0.5 + random.random() / 2))
    raise AssertionError("unreachable")  # pragma: no cover


class RetryingClient:
    """Wraps a client so every `messages.create` goes through `call_with_retry`."""

    def __init__(self, inner: LLMClient, **retry_kwargs: Any) -> None:
        self._inner = inner
        self._retry_kwargs = retry_kwargs

    @property
    def messages(self) -> RetryingClient:
        return self

    def create(self, **kwargs: Any) -> Any:
        return call_with_retry(lambda: self._inner.messages.create(**kwargs), **self._retry_kwargs)

    def discard(self, **kwargs: Any) -> None:
        """Evict a cached answer if the inner client caches (no-op otherwise)."""
        if (fn := getattr(self._inner.messages, "discard", None)) is not None:
            fn(**kwargs)


# ---------------------------------------------------------------- calls


def _first_text(response: Any) -> str:
    for block in getattr(response, "content", None) or []:
        if getattr(block, "type", None) == "text":
            return block.text
    raise StructuredOutputError("response has no text block")


def _check_stop(response: Any) -> None:
    stop = getattr(response, "stop_reason", None)
    if stop == "refusal":
        raise StructuredOutputError("model refused")
    if stop == "max_tokens":
        raise StructuredOutputError("output truncated (stop_reason=max_tokens)")


def _kwargs(
    *,
    model: str | None,
    max_tokens: int,
    system: str,
    messages: list[dict],
    effort: str | None,
    fmt: dict | None = None,
    cache_salt: str | None = None,
) -> dict:
    output_config: dict[str, Any] = {}
    if fmt is not None:
        output_config["format"] = fmt
    if effort:
        output_config["effort"] = effort
    kw: dict[str, Any] = {
        "model": model or get_model(),
        "max_tokens": max_tokens,
        "system": system,
        "messages": messages,
    }
    if output_config:
        kw["output_config"] = output_config
    if cache_salt is not None:  # only for caching clients (`supports_cache_salt`); never sent
        kw["cache_salt"] = cache_salt
    return kw


# Token usage of every structured call in this process, for the eval spend ledger.
USAGE: dict[str, int] = {"input_tokens": 0, "output_tokens": 0, "calls": 0}


def _record_usage(response: Any) -> None:
    u = getattr(response, "usage", None)
    if u is None:
        return
    get = (lambda k: u.get(k, 0)) if isinstance(u, dict) else (lambda k: getattr(u, k, 0) or 0)
    USAGE["input_tokens"] += int(get("input_tokens") or 0) + int(get("cache_read_input_tokens") or 0) + int(get("cache_creation_input_tokens") or 0)
    USAGE["output_tokens"] += int(get("output_tokens") or 0)
    USAGE["calls"] += 1


RETRY_NOTE = (
    "Your previous answer could not be used: {error}\n"
    "Return the same answer again as one JSON object that matches the schema exactly: every "
    "required field present, no extra fields, no text outside the JSON."
)


def _with_retry_note(messages: list[dict], note: str) -> list[dict]:
    """Append the retry note to the last user message (keeps roles alternating)."""
    out = [dict(m) for m in messages]
    for m in reversed(out):
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            m["content"] = m["content"] + "\n\n" + note
            return out
    return out + [{"role": "user", "content": note}]


def structured_call(
    client: LLMClient,
    output: type[T],
    *,
    system: str,
    messages: list[dict],
    model: str | None = None,
    max_tokens: int = 4096,
    effort: str | None = None,
    cache_salt: str | None = None,
) -> T:
    """Call Claude with a JSON-schema output format and validate it with `output`.

    Invalid JSON / validation errors are retried once (same request), then raise
    `StructuredOutputError`. Refusals and truncation raise immediately.
    """
    fmt = {"type": "json_schema", "schema": strict_schema(output)}
    kw = _kwargs(
        model=model,
        max_tokens=max_tokens,
        system=system,
        messages=messages,
        effort=effort,
        fmt=fmt,
        cache_salt=cache_salt,
    )
    last: Exception | None = None
    for attempt in range(2):
        if attempt and last is not None:
            # The retry says what was wrong instead of repeating the same failure at the same price.
            kw = {**kw, "messages": _with_retry_note(kw["messages"], RETRY_NOTE.format(error=str(last)[:500]))}
        response = client.messages.create(**kw)
        _record_usage(response)
        _check_stop(response)
        text = _first_text(response)
        try:
            return output.model_validate_json(text)
        except (ValidationError, json.JSONDecodeError, ValueError) as exc:
            last = exc
            # A caching client must not serve the same bad answer to the retry.
            if (discard := getattr(client.messages, "discard", None)) is not None:
                discard(**kw)
    raise StructuredOutputError(f"invalid {output.__name__} output after retry: {last}")


def text_call(
    client: LLMClient,
    *,
    system: str,
    messages: list[dict],
    model: str | None = None,
    max_tokens: int = 1024,
    effort: str | None = None,
    cache_salt: str | None = None,
) -> str:
    """Free-text call. Refusal raises; truncated text is returned as is."""
    response = client.messages.create(
        **_kwargs(
            model=model,
            max_tokens=max_tokens,
            system=system,
            messages=messages,
            effort=effort,
            cache_salt=cache_salt,
        )
    )
    if getattr(response, "stop_reason", None) == "refusal":
        raise StructuredOutputError("model refused")
    return _first_text(response)
