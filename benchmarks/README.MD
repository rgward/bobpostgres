# PostgreSQL benchmarks

Benchmark packages and supporting deployment tools.

## HorizonDB HammerDB TPROC-C results

![New Orders per Minute: 462,650](https://img.shields.io/badge/NOPM-462%2C650-0078D4?style=for-the-badge)
![PostgreSQL Transactions per Minute: 1,064,274](https://img.shields.io/badge/PostgreSQL_TPM-1%2C064%2C274-00875A?style=for-the-badge)

**462,650 new orders/minute | 1,064,274 PostgreSQL transactions/minute**

Recorded November 29, 2026, on Azure HorizonDB: **64 provisioned vCores**,
two zone-redundant nodes, **95,000 warehouses**, and **512 workload users**
plus one monitor. All **513 virtual users** succeeded during a run with a
15-minute ramp-up and **45 measured minutes**.

> [!IMPORTANT]
> A single historical HammerDB run, not an audited TPC-C tpmC result or a
> performance guarantee. Original client logs and Azure Monitor history are
> no longer available.

See the [full results, test conditions, and reproducibility limits](horizondb/tproc-c/README.md#recorded-full-scale-test-result)
and the [workflow overview](horizondb/tproc-c/README.md#workflow-overview)
to run the benchmark yourself.

Each package documents prerequisites, resource costs, workload settings, and
limitations. Review those before provisioning resources or running a workload.
