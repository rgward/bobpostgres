# Windows HammerDB runner

- `start-workflow.ps1` is the workstation launcher for Plan, Preflight, Load,
  Benchmark, and Status.
- `workflow.ps1` runs the client-side workflow.
- `preflight.tcl` checks the HammerDB PostgreSQL environment.
- `centralus-smoke.config.example.json` illustrates a smoke configuration.
- `workflow.Tests.ps1` and `launcher-tests.ps1` exercise the runtime and launcher.

Follow the [package guide](../../../README.md) from the package root. Keep real
target profiles and credentials out of Git. The client runtime uses Windows
PowerShell 5.1; the workstation launcher uses PowerShell 7.
