# HorizonDB benchmark workflow

Provisioning and HammerDB runtime files for the [TPROC-C package](../README.md).
Run workstation commands from that package's root, not this folder.

- `deploy-centralus-windows.ps1` plans, deploys, or verifies the reference environment.
- `create-horizondb-cluster.ps1` manages cluster creation and verification.
- `create-centralus-tpcc-database.ps1` creates an empty workload database separately.
- `load-tpcc.tcl`, `benchmark-tpcc.tcl`, and `hammerdb-common.tcl` implement workloads.
- [Windows runner](hammerdb/windows/README.MD), [infrastructure](infra/README.MD),
  and [tests](tests/README.MD) contain the supporting components.

Deployment, data loading, and benchmarking are separate operations. Follow the
package's approval gates and monitoring limitations.
