"""FAKE MCP server for tests. Tool names and shapes are invented placeholders, NOT HappyRobot's
real API. It only exists so the code-mode bridge can be tested end to end offline."""

from mcp.server.mcpserver import MCPServer

server = MCPServer(name="fake-happyrobot")

_AGENTS = {"a1": {"id": "a1", "name": "Sales bot", "prompt": "Pitch and close immediately."}}
_CALLS = [
    {"id": f"c{i}", "agent_id": "a1", "outcome": "sale" if i % 4 == 0 else "no_sale"}
    for i in range(20)
]


@server.tool()
def list_agents() -> list[dict]:
    """List agents in the workspace."""
    return [{"id": a["id"], "name": a["name"]} for a in _AGENTS.values()]


@server.tool()
def get_agent(agent_id: str) -> dict:
    """Get one agent, including its prompt."""
    return _AGENTS[agent_id]


@server.tool()
def list_calls(agent_id: str, limit: int = 50) -> list[dict]:
    """List recent calls for an agent with their outcome."""
    return [c for c in _CALLS if c["agent_id"] == agent_id][:limit]


@server.tool()
def update_agent_prompt(agent_id: str, prompt: str) -> dict:
    """Replace an agent's prompt."""
    _AGENTS[agent_id]["prompt"] = prompt
    return {"ok": True}


if __name__ == "__main__":
    server.run("stdio")
