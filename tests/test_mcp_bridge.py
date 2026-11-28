import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from hr_opt.mcp_bridge.agent import CodeModeAgent
from hr_opt.mcp_bridge.client import MCPClient
from hr_opt.mcp_bridge.codegen import generate, signature
from hr_opt.mcp_bridge.config import MCPServerConfig
from hr_opt.mcp_bridge.sandbox import run_python

FAKE = Path(__file__).parent / "fixtures" / "fake_hr_mcp.py"
CFG = MCPServerConfig(name="happyrobot", transport="stdio", command=[sys.executable, str(FAKE)])


@pytest.fixture(scope="module")
def tools():
    return MCPClient(CFG).list_tools()


@pytest.fixture
def servers(tmp_path, tools):
    generate(CFG.name, tools, tmp_path / "servers")
    return tmp_path / "servers"


def test_list_and_call(tools):
    assert {t["name"] for t in tools} >= {"list_agents", "get_agent", "list_calls"}
    assert MCPClient(CFG).call_tool("get_agent", {"agent_id": "a1"})["name"] == "Sales bot"


def test_signature_required_vs_optional(tools):
    sig = signature(next(t for t in tools if t["name"] == "list_calls"))
    assert sig == "list_calls(*, agent_id: str, limit: int | None = None) -> Any"


def test_generated_module_runs_in_sandbox(servers, tmp_path):
    code = (
        "from servers.happyrobot import list_calls\n"
        "calls = list_calls(agent_id='a1')\n"
        "print(sum(c['outcome'] == 'sale' for c in calls), len(calls))\n"
    )
    res = run_python(code, servers_root=servers, workdir=tmp_path / "w", extra_env=CFG.to_env())
    assert res.returncode == 0, res.stderr
    assert res.stdout.split() == ["5", "20"]


def test_sandbox_reports_errors_and_truncates(tmp_path):
    res = run_python("print('x'*20000); 1/0", servers_root=tmp_path, workdir=tmp_path)
    out = res.for_model()
    assert "ZeroDivisionError" in out and "truncated" in out


class _FakeClaude:
    """Scripted stand-in for anthropic.Anthropic: describe -> describe -> perform -> answer."""

    def __init__(self):
        script = "from servers.happyrobot import list_agents\nprint(len(list_agents()))"
        self._turns = [
            [_tool("1", "describe", {"query": "agent"})],
            [_tool("2", "describe", {"query": "list_agents"})],
            [_tool("3", "perform", {"code": script})],
            [SimpleNamespace(type="text", text="There is 1 agent.")],
        ]
        self.seen: list = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.seen.append(kw["messages"][-1])
        content = self._turns.pop(0)
        stop = "tool_use" if content[0].type == "tool_use" else "end_turn"
        return SimpleNamespace(content=content, stop_reason=stop)


def _tool(id_, name, input_):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


def test_agent_loop_uses_code_not_direct_mcp(servers, tmp_path):
    fake = _FakeClaude()
    agent = CodeModeAgent(CFG, servers_root=servers, workdir=tmp_path / "w", client=fake)
    run = agent.run("How many agents are there?")
    assert run.final_text == "There is 1 agent."
    assert [s["tool"] for s in run.steps] == ["describe", "describe", "perform"]
    assert run.steps[2]["output"].strip() == "1"
    assert "def list_agents" in run.steps[1]["output"]
    assert not any(s["error"] for s in run.steps)
    catalog = json.loads((servers / "happyrobot" / "catalog.json").read_text())
    assert {c["name"] for c in catalog} >= {"update_agent_prompt"}


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("HAPPYROBOT_MCP_URL", "https://example.invalid/mcp")
    monkeypatch.setenv("HAPPYROBOT_MCP_TOKEN", "k")
    cfg = MCPServerConfig.from_env()
    assert cfg.transport == "http" and cfg.headers == {"Authorization": "Bearer k"}
    monkeypatch.delenv("HAPPYROBOT_MCP_URL")
    with pytest.raises(ValueError):
        MCPServerConfig.from_env()


def test_api_key_is_exchanged_for_token(monkeypatch):
    from hr_opt.mcp_bridge import config

    seen = {}

    def fake_exchange(url, key, timeout=30.0):
        seen.update(url=url, key=key)
        return "jwt"

    monkeypatch.setattr(config, "exchange_api_key", fake_exchange)
    monkeypatch.setenv("HAPPYROBOT_MCP_URL", "https://example.invalid/mcp")
    monkeypatch.delenv("HAPPYROBOT_MCP_TOKEN", raising=False)
    monkeypatch.setenv("HAPPYROBOT_API_KEY", "sk_live_x")
    assert MCPServerConfig.from_env().oauth  # key without token URL: fall back to OAuth login
    monkeypatch.setenv("HAPPYROBOT_MCP_TOKEN_URL", "https://example.invalid/api/mcp/token")
    cfg = MCPServerConfig.from_env()
    assert cfg.headers == {"Authorization": "Bearer jwt"}
    assert seen == {"url": "https://example.invalid/api/mcp/token", "key": "sk_live_x"}


def test_no_credentials_means_oauth_login(monkeypatch):
    for v in ("HAPPYROBOT_MCP_TOKEN", "HAPPYROBOT_API_KEY", "HAPPYROBOT_MCP_TOKEN_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("HAPPYROBOT_MCP_URL", "https://example.invalid/mcp")
    cfg = MCPServerConfig.from_env()
    assert cfg.oauth and not cfg.headers


def test_file_token_storage_roundtrip(tmp_path):
    import anyio
    from mcp.shared.auth import OAuthToken

    from hr_opt.mcp_bridge.oauth import FileTokenStorage

    store = FileTokenStorage(tmp_path / "sub" / "oauth.json")

    async def go():
        assert await store.get_tokens() is None
        await store.set_tokens(OAuthToken(access_token="a", token_type="Bearer"))
        return await store.get_tokens()

    assert anyio.run(go).access_token == "a"
    assert (tmp_path / "sub" / "oauth.json").stat().st_mode & 0o777 == 0o600


def test_oauth_store_path_survives_cwd_change(monkeypatch, tmp_path):
    monkeypatch.delenv("HAPPYROBOT_MCP_OAUTH_FILE", raising=False)
    monkeypatch.setenv("HAPPYROBOT_MCP_URL", "https://example.invalid/mcp")
    monkeypatch.delenv("HAPPYROBOT_MCP_TOKEN", raising=False)
    monkeypatch.delenv("HAPPYROBOT_API_KEY", raising=False)
    env = MCPServerConfig.from_env().to_env()
    monkeypatch.chdir(tmp_path)
    assert Path(env["HAPPYROBOT_MCP_OAUTH_FILE"]).is_absolute()
