"""Code-mode bridge to an MCP server (HappyRobot).

Instead of exposing every MCP tool to the model, we:
1. introspect the server once and generate a typed Python module (one function per tool),
2. let the agent *read* those signatures on demand,
3. let the agent *write and run Python* that calls them, returning only what it prints.
"""
