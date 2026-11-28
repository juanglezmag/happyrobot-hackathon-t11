import json
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from hr_opt.llm import (
    DEFAULT_MODEL,
    LLMCallError,
    RetryableError,
    RetryingClient,
    StructuredOutputError,
    call_with_retry,
    default_is_retryable,
    get_client,
    get_model,
    strict_schema,
    structured_call,
    text_call,
)


def resp(text: str, stop: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason=stop)


class FakeClient:
    """Returns scripted responses (or raises scripted exceptions) in order."""

    def __init__(self, *script):
        self.script = list(script)
        self.calls: list[dict] = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class Verdict(BaseModel):
    converted: bool
    reason: str


class Inner(BaseModel):
    name: str
    score: int = 0


class Outer(BaseModel):
    items: list[Inner]
    best: Inner | None = None
    label: str = "x"


MSGS = [{"role": "user", "content": "hi"}]


def test_get_model_env(monkeypatch):
    monkeypatch.delenv("HR_OPT_MODEL", raising=False)
    assert get_model() == DEFAULT_MODEL == "claude-opus-5-5"
    monkeypatch.setenv("HR_OPT_MODEL", "other")
    assert get_model() == "other"


def test_structured_call_parses_and_sends_schema():
    c = FakeClient(resp('{"converted": true, "reason": "signed"}'))
    out = structured_call(c, Verdict, system="judge", messages=MSGS, effort="low")
    assert out == Verdict(converted=True, reason="signed")
    (call,) = c.calls
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["additionalProperties"] is False
    assert call["output_config"]["effort"] == "low"
    assert call["model"] == get_model()
    for banned in ("temperature", "top_p", "top_k", "thinking"):
        assert banned not in call


def test_no_sampling_params_sent():
    c = FakeClient(resp("a"))
    text_call(c, system="s", messages=MSGS)
    assert set(c.calls[0]) == {"model", "max_tokens", "system", "messages"}


def test_structured_call_retries_once_then_succeeds():
    c = FakeClient(resp("not json"), resp('{"converted": false, "reason": "no"}'))
    assert structured_call(c, Verdict, system="s", messages=MSGS).converted is False
    assert len(c.calls) == 2


def test_structured_call_raises_after_second_failure():
    c = FakeClient(resp("nope"), resp('{"converted": "maybe"}'), resp("{}"))
    with pytest.raises(StructuredOutputError):
        structured_call(c, Verdict, system="s", messages=MSGS)
    assert len(c.calls) == 2


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_structured_call_refusal_or_truncation_not_retried(stop):
    c = FakeClient(resp('{"converted": true, "reason": "x"}', stop), resp("{}"))
    with pytest.raises(StructuredOutputError):
        structured_call(c, Verdict, system="s", messages=MSGS)
    assert len(c.calls) == 1


def test_text_call_returns_first_text_block():
    r = SimpleNamespace(
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text="hello")],
        stop_reason="end_turn",
    )
    assert text_call(FakeClient(r), system="s", messages=MSGS) == "hello"
    with pytest.raises(StructuredOutputError):
        text_call(FakeClient(resp("x", "refusal")), system="s", messages=MSGS)


def test_strict_schema_nested_models():
    schema = strict_schema(Outer)

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object" and "properties" in node:
                yield node
            for v in node.values():
                yield from objects(v)
        elif isinstance(node, list):
            for v in node:
                yield from objects(v)

    objs = list(objects(schema))
    assert len(objs) >= 2  # Outer + Inner (in $defs)
    for o in objs:
        assert o["additionalProperties"] is False
        assert sorted(o["required"]) == sorted(o["properties"])
    assert "default" not in json.dumps(schema)
    # Nested output still validates end to end.
    payload = {"items": [{"name": "a", "score": 1}], "best": None, "label": "y"}
    c = FakeClient(resp(json.dumps(payload)))
    assert structured_call(c, Outer, system="s", messages=MSGS).items[0].name == "a"


def test_call_with_retry_backoff_and_give_up():
    sleeps: list[float] = []
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise RetryableError("429")
        return "ok"

    assert call_with_retry(flaky, retries=4, base_delay=1.0, sleep=sleeps.append) == "ok"
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] * 0.9

    def always():
        raise RetryableError("down")

    with pytest.raises(LLMCallError):
        call_with_retry(always, retries=2, sleep=lambda _: None)

    def bug():
        raise TypeError("not retryable")

    with pytest.raises(TypeError):
        call_with_retry(bug, sleep=lambda _: None)


def test_retrying_client_wraps_create():
    inner = FakeClient(RetryableError("overloaded"), resp("fine"))
    c = RetryingClient(inner, sleep=lambda _: None)
    assert text_call(c, system="s", messages=MSGS) == "fine"
    assert len(inner.calls) == 2


class WithDefaultField(BaseModel):
    default: str
    other: int = 3


class FreeForm(BaseModel):
    data: dict


def test_strict_schema_keeps_property_named_default():
    schema = strict_schema(WithDefaultField)
    assert set(schema["properties"]) == {"default", "other"}
    assert schema["required"] == ["default", "other"]
    assert "default" not in schema["properties"]["other"]


def test_strict_schema_rejects_free_form_dict():
    with pytest.raises(ValueError, match="free-form object"):
        strict_schema(FreeForm)


def _http_error(cls, status):
    import httpx2

    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request)
    return cls("err", response=response, body=None)


def test_default_is_retryable_with_real_anthropic_errors():
    import anthropic
    import httpx2

    assert default_is_retryable(_http_error(anthropic.RateLimitError, 429))
    assert default_is_retryable(_http_error(anthropic.InternalServerError, 500))
    assert not default_is_retryable(_http_error(anthropic.BadRequestError, 400))
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    assert default_is_retryable(anthropic.APIConnectionError(request=request))
    assert default_is_retryable(RetryableError("x"))
    assert not default_is_retryable(ValueError("x"))


def test_get_client_disables_sdk_retries(monkeypatch):
    import anthropic

    seen = {}
    monkeypatch.setenv("HR_OPT_LLM_BACKEND", "api")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: seen.update(kw) or "client")
    assert get_client() == "client"
    assert seen == {"max_retries": 0}


def test_structured_retry_says_what_was_wrong():
    from types import SimpleNamespace

    from pydantic import BaseModel

    from hr_opt.llm import structured_call

    class Out(BaseModel):
        x: int

    seen = []

    class C:
        def __init__(self):
            self.messages = self

        def create(self, **kw):
            seen.append(kw["messages"][-1]["content"])
            text = "not json" if len(seen) == 1 else '{"x": 1}'
            return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], stop_reason="end_turn")

    assert structured_call(C(), Out, system="s", messages=[{"role": "user", "content": "q"}]).x == 1
    assert seen[0] == "q" and "could not be used" in seen[1]
