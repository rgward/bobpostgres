# Knowledge Hub lifecycle scripts

- `00-preflight.ps1` prepares schema, pipeline, seed data, handbook, and app role.
- `01-run-local.ps1` starts the local app.
- `02-deploy-appservice.ps1` deploys to billable Azure App Service resources.
- `03-force-failover.ps1` triggers the failover scenario.
- `99-teardown.ps1` removes demo resources.
- `Invoke-KnowledgeHub.py` supports database operations.
- [record-gif](record-gif/README.MD) contains presentation recording tools.

Follow the [Knowledge Hub guide](../README.md). Preflight can mutate data;
failover and teardown are disruptive operations, not routine health checks.
