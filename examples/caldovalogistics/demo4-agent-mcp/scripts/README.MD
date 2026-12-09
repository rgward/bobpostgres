# Demo 4 orchestration scripts

- `00-preflight.ps1` prepares and verifies database security and rehearsal state.
- `01-deploy-remote-mcp.ps1` deploys the remote server with explicit approval.
- `02-connect-app.ps1` resolves the active hosted agent Responses endpoint.
- `Invoke-Demo4Security.py` and `Verify-ClosedLoop.py` support security and
  closed-loop verification.

Follow the [Demo 4 guide](../README.md). Preflight is not read-only: it can
repair objects, reset rehearsal artifacts, and synchronize the Function credential.
