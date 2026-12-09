# Caldova MCP tools

`tools.py` implements the logistics evidence, recovery proposal, and approved
recovery execution tools exposed by the remote server.

Database access uses curated views and guarded functions as `caldova_agent`.
The agent cannot approve its own proposal. Preserve this boundary and the
idempotent execution contract described in the
[Demo 4 guide](../../README.md).
