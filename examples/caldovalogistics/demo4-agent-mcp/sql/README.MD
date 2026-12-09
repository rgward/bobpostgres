# Governed agent database API

`01-agent-api.sql` defines the curated database API used by the remote MCP
tools, including guarded recovery operations.

Apply and verify it through the [Demo 4 preflight](../README.md), which checks
the agent role's allowed and denied operations. Agent proposal/execution and
operator approval must remain separate authorization paths.
