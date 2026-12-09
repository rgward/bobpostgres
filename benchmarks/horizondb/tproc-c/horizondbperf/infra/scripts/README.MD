# Windows client bootstrap scripts

- `install-windows-client.ps1` prepares the benchmark client's software.
- `export-horizondb-ca.ps1` prepares the HorizonDB CA bundle.
- `windows-postgres-preflight.ps1` and `preflight-pgtcl.tcl` check PostgreSQL
  client and native Tcl integration prerequisites.

These are deployment helpers, not standalone workload launchers. Use the
[package workflow](../../../README.md), which supplies their configuration and
checks readiness before loading or benchmarking.
