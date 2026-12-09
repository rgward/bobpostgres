# Durable worker protocol and operational boundaries

## Approved demo-only durability exception

The user approved `full_page_writes=off` on both databases when no supported
HorizonDB enablement path was established. `DEMO_FULL_PAGE_WRITES` pins this
explicit demo policy in bootstrap and readiness. Both targets must still report
`fsync=on` and `synchronous_commit=on`; unknown or mismatched settings block runs.
This reduces ordinary PostgreSQL VM protection against torn pages after a crash
and is not production-safe. The dashboard and retained manifest disclosure carry
the warning, with actual settings retained in inventories.
See [BANK-001](backlog.md#bank-001-resolve-the-full-page-write-durability-exception).

Production state lives in the new storage account, `control` container. There
is no production local-disk/in-memory substitute. SDK access is MI/RBAC; raw
output contains no connection passwords/tokens.

| Blob | Purpose |
|---|---|
| `active.json` | Singleton paired-run ownership, manifest/cancel flag/phase |
| `runs/<UUID>/manifest.json` | Retained manifest, operator, config, topology disclosure |
| `runs/<UUID>/<target>.json` | Target phase, heartbeat, inventory, samples and verified result |
| `runs/<UUID>/<target>/<phase-UUID>-raw.json` | Backend summary, commit/error/latency samples and timestamps |
| `health/<target>.json` | Observed DB/client inventory, or explicit error; <=120s freshness required |
| `health/database.json` | Real self-host CPU, SKU, OS-visible memory, disk and heartbeat |
| `maintenance.json` | Durable approved bootstrap/seed/reset command and outcomes |
| `maintenance/<UUID>/<target>.json` | Owned maintenance state; interrupted work is not replayed |
| `bootstrap/<target>.json` | Loader/bootstrap status and exact package pin/error |
| `bootstrap/initialized-<target>.json` | Durable completed base initialization, preserved across native-tool preparation retries |
| `bootstrap/network.json` | Host validated against service-provided PE DNS metadata |
| `bootstrap/capabilities.json` | Observed provider capability evidence for nominal Horizon memory |
| `bootstrap/pin.json` | Observed `server_version_num` and exact selected PGDG package |

## Ownership, barriers and fencing

Warm-up defaults to 30 seconds and can explicitly be skipped with `warmup=0`
(dashboard **Skip warm-up**, CLI `-WarmupSeconds 0`). Both workers omit the
native warm-up invocation, record `warmup_skipped=true`, refresh inventory and
retain both coordination barriers and all measurement/history checks. No
zero-duration native process is launched. Existing caches are not cleared.

`active.json` is updated only under its Azure Blob lease. New runs are rejected
until **both** target states are terminal and reconciled. Controller restarts
do not reset this ownership. Every controller/worker may reconcile through the
same lease. Historical polling also triggers reconciliation. No background
App Service scheduler or process-local run singleton is necessary.

Each worker owns the **target state blob itself** with a renewable 60-second
lease. Its writes carry the lease ID, so old owners cannot overwrite new
owners. Renewal runs every 10 seconds. An independent watchdog fences the
owner 35 seconds after its last confirmed renewal, before Azure may grant
another 60-second owner. It signals the owned banking runner to stop and
cancels owned maintenance SQL; it does not depend on a hung SDK request
returning. A fenced owner may not commit a new status.

Linux workers launch one owned native pgbench process with the configured
native jobs (64 by default) and persistent libpq connections. The native
binary version/hash and libpq version must match between targets, with the
pgbench major/minor exactly matching the database. Python does not execute
the measured transactions. Pgbench executes its actual `--builtin=tpcb-like`;
the exported script must match `workloads/tpcb-like.sql`. Stock tables contain
no UUID/warm-up columns. Scale16,000 is required for video-workload readiness.
`--no-vacuum` preserves historical evidence; `--max-tries=1` disables retries.
Private verified TLS and an owner-only temporary pgpass file supply credentials
without placing passwords in argv or retained output.

Per-second native progress provides interval TPS and average latency. It does
not provide exact cumulative commits, so totals remain unavailable until the
native summary. No estimated commit counters or p95 values are published.
The bounded redacted native output is retained as `pgbench_output` in phase raw
evidence. Final TPS/latency/counts come from native output, and the successful
transaction count must exactly match stock history count after minus before
each exclusive phase. Baselines are collected before the synchronized start,
outside native timing, and advanced only after successful reconciliation.
Negative deltas, extra/missing rows or uncertain outcomes invalidate the result.
External writes are not supported during an exclusive comparison. Phase UUIDs
remain in Blob evidence, not in the stock transaction.
Native `-T` time includes separately reported initial connection time; TPS
excludes it. Estimated measurement starts use the native progress clock plus
that connection time, with this timing source explicitly recorded.

systemd uses `KillMode=control-group` and bounded stop. An independent watchdog
terminates only the owned pgbench process on stop/fencing or deadline, escalating
to kill after five seconds if necessary, even if no output arrives.
Cancellation never turns partial native output into verified success.
Lease takeover of an existing nonterminal phase marks the run **failed**,
never reruns it. This avoids replaying possibly committed business events.

Both workers publish fresh inventories and `ready`. Reconciliation validates
the pair and issues a common `warmup_at = now + 15s`. Each warm-up uses a distinct
warm-up UUID in Blob evidence, real banking execution and history-delta verification. Both workers then
publish `warmed` with fresh inventory. Only after both
pass again is `measure_at = now + 15s` issued. Final inventories must agree with
the pre-phase inventory. Final completion requires two verified results and
observed start skew <=2 seconds.

An individual failure sets the durable paired cancel flag. A missing worker
never means success. A stale worker's state does not relinquish ownership.
The healthy peer may cancel/finish; the failed/missing peer must return, acquire
its lease and reconcile before any new run can start.

## Failure/restart procedures

1. Inspect IP-restricted `/api/status`: `bootstrap`, `maintenance`, `health`,
   active phase, target heartbeat/errors and raw config.
2. Submit `04-stop -RunId <UUID>` if the run is not already cancelling.
   Wait for both terminal acknowledgements.
3. Inspect private VM `journalctl -u caldova`, cloud-init logs and instance view
   using your approved private admin access. **No public SSH or app backdoor**
   is provided. Approved Create updates use VM Run Command only to refresh the
   three named agents, preserving immutable cloud-init and existing resources.
   Other administrative repairs require separate approval.
4. Restore the missing agent's access/runtime and let its owned lease takeover
   mark the interrupted phase failed. Do **not** delete `active.json` or bypass
   lease ownership while a VM/process might still be running.
5. Interrupted seed/reset does not get replayed. A maintenance takeover records
   failed/unknown outcome. After both results reconcile, explicitly reset the
   isolated tables and seed again if required. A wait timeout is not proof of
   cancellation; keep inspecting the durable command.
6. Bootstrap errors are recorded by stage/type without secrets. Root bootstrap
   is retried by systemd with a new ownership lease; completed bootstrap is
   reused on ordinary worker restarts. Missing TLS/password secrets
   require the operator's separate approved secret process.

Under extreme VM/OS suspension, the watchdog cannot execute while suspended.
The systemd cgroup controls and status fencing reduce but do not
prove failure-detector behavior across every platform fault. Actual Blob
partition/restart/VM-suspend testing is still required after approved deployment;
no such live fault-injection validation is claimed by local unit tests.

## API inventory

App Service restricts every route, including health/static assets and SCM, to
the approved single public IPv4 `/32`; default Deny applies to other sources.
There is no separate application login, ticket, session or custom role.
Anyone sharing the allowed public IP can operate this demo. The app fails
closed unless `APP_ACCESS_MODE=ip-restricted` is configured. Mutations require
exact `Origin` and `X-Caldova-Control: 1`, reject cross-site Fetch metadata, and
do not enable CORS. Azure tokens and forwarded identity headers are not used as
an application authentication bypass. Scripts read the actual deployed
allowlist before issuing controls; they never expand it automatically.

| Method | Route | Function |
|---|---|---|
| GET | `/healthz` | Process liveness + configuration-present flag, no secrets |
| GET | `/` | Redirect to dashboard |
| GET | `/dashboard` | IP-restricted dashboard, no login code |
| GET | `/api/status` | Reconcile + live state, preflight, bootstrap and maintenance |
| POST | `/api/runs` | Checked paired start; body clients/threads/warmup/duration |
| GET | `/api/runs/<UUID>` | Reconcile + retained per-run snapshot |
| POST | `/api/runs/<UUID>/cancel` | Cancel only the specified current owned pair |
| POST | `/api/maintenance` | Explicit bootstrap/seed/reset with exact scoped confirmation |

Operator controls can mutate only this demo's commands/data. They are not an
infrastructure deployment or general database-admin UI. Raw stdout artifacts
are preserved in private Blob, not rendered as untrusted HTML.
