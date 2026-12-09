# Caldova remote MCP server

Azure Functions server exposing the fixed Caldova logistics tools.
`server.py` defines the server entry point; [caldova_mcp](caldova_mcp/README.MD)
contains tool implementations. `host.json`, `requirements.txt`, and
`pyproject.toml` define host and Python configuration.

[Tests](tests/README.MD) cover the server and tools. Follow the
[Demo 4 guide](../README.md) to deploy and configure the server rather than
exposing an independently configured endpoint.
