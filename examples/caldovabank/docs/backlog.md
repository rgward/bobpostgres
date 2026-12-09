# Caldova Bank backlog

## BANK-001: Resolve the full-page-write durability exception

- **Status:** Open
- **Priority:** High before any production or durability-comparable use
- **Approval:** The user explicitly approved the demo-only fallback on
  2026-10-24: if a supported way to enable `full_page_writes` on HorizonDB
  cannot be established, disable it on the PostgreSQL VM and track follow-up.

### Current state after HA activation (2026-10-25)

The ordinary PostgreSQL exception is removed: both data nodes now report
`full_page_writes=on`, with strict synchronous replication and three healthy
quorum voters. HorizonDB retains `full_page_writes=off` under the approved
service-aware storage policy. Both targets report `fsync=on` and
`synchronous_commit=on`; actual HTTP and independent HA readiness pass.
Historical results retain their original settings. No reset/reseed, new HA
benchmark or destructive failover/rejoin test was performed.

After activation, one separately approved direct30-second HA diagnostic passed
exact commit/history reconciliation and before/after HA checks. No-warm-up
results and interval ramp-up are recorded in the [runbook](../README.md).
This is functional/performance evidence, not a crash-durability test.
This issue remains open for authoritative service-guarantee follow-up, not
because the VM exception remains active.

### Historical exception investigation

HorizonDB SQL reported `full_page_writes=off`, context `sighup`, source
`configuration file`. Its linked `default_pg17` group could not be read as a
resource (404), and resource-group/regional parameter-group listings returned
no groups. This does not establish that the parameter is immutable; a supported
enablement path has not been established. No shared default group was modified.

### Acceptance criteria

1. Verify with the HorizonDB service team or supported parameter APIs whether
   `full_page_writes=on` is supported and how to apply it to this cluster alone.
2. Prefer restoring `on` on both systems. Alternatively, document authoritative
   HorizonDB storage guarantees and obtain approval for a service-aware policy
   while restoring `on` on the ordinary PostgreSQL VM.
3. Remove the demo-only exception and warning only after actual SQL observations,
   readiness tests, and a newly approved paired run verify the replacement.
4. Preserve exact version, dataset, private TLS, commit/history reconciliation,
   `fsync`, and `synchronous_commit` gates.

Reference: [HorizonDB parameter groups](https://learn.microsoft.com/en-us/azure/horizondb/parameters/concepts-parameter-groups).
