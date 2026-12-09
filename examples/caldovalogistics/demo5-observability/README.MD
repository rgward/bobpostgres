# Demo 5: Observability workloads

[pgbench scripts](pgbench/README.MD) generate recognizable primary and reader
traffic for the Caldova Logistics observability demo.

Prepare the database with the [Logistics guide](../README.md), then use the
VS Code PostgreSQL dashboard and Azure Monitor to inspect real activity.
These workload files are not a monitoring service or a benchmark result.
One primary workload writes a session-local temporary heartbeat table.
