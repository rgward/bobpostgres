# Remote MCP tests

`test_server.py` covers server integration and `test_tools.py` covers the fixed
tool implementations.

These tests support the authorization, failure-handling, and recovery contracts
in the [Demo 4 guide](../../README.md). They are separate from the live database
security checks performed by the demo preflight.
