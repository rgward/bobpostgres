# Bank PowerShell entry points

The numbered scripts cover preflight, build, deployment, execution, stopping,
opening the dashboard, HA operations, and reset. `Common.ps1` provides shared
PowerShell support.

Run them from the Bank demo folder following the [demo guide](../README.md).
Some environments use dedicated Python controllers in `tools` instead.
Review the selected environment before any mutation; `99-reset.ps1` is not a
routine readiness check.
