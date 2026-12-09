# Remote MCP infrastructure

`main.bicep` and `main.parameters.json` define the remote MCP demo's Azure
infrastructure and deployment parameters, including the Function app and
supporting services.

Use `scripts\01-deploy-remote-mcp.ps1` from the demo root as described in the
[Demo 4 guide](../README.md). The wrapper supplies runtime credentials securely.
Do not add real passwords or keys to the parameter file.
