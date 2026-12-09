# Caldova Bank - Transaction Processing

## Orcas PM team paired dashboard - deployed and publicly accessible

Dashboard: https://caldova-bank-orcas-dashboard.azurewebsites.net/dashboard

Live checks returned HTTP200 for the dashboard, configured health endpoint and
status API, with paired-worker readiness true and scale13,333. Entra sign-in is
deferred at the user's request. Anyone with the URL can start/cancel bounded
demo runs; the database endpoints remain private. No new benchmark was run
during deployment.

The explicit `BANK_ENVIRONMENT=orcas-pmteam` scope is independent of the existing
`koreacentral` and Central US environments. Its controller is
`tools.orcas_dashboard`, not the original PowerShell deployment guard.
Fixed target: subscription `5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30`,
`caldovabank-krc-orcas-pl-rg`, Korea Central.

The isolated foundation creates exactly24 named ARM resources: a matched Intel
`Standard_E8s_v6` 8core/64GiB zone3 PostgreSQL runner, its private NIC,
one narrowly scoped PostgreSQL NSG rule,
four user-assigned identities, a Blob account/service/control container,
Key Vault, B1 App Service plan/dashboard, disabled FTP/SCM basic-publishing
policies, and nine scoped RBAC assignments. After SDK credential transfer,
adoption validates a separate two-Create template granting each worker read
access to its own now-existing secret; no secret values enter either template.
The existing shared
runner `caldova-bare-pgbench` (`10.74.3.4`) remains the HorizonDB client.
New PostgreSQL runner `caldova-orcas-postgres-runner` uses verified-unused
`10.74.3.5` on the **existing** `bare-client` subnet. Its Ubuntu image version
and libpq package are pinned to the original runner; its native binary must
match the retained PostgreSQL17.11 SHA256. Unavailable exact packages block
adoption rather than upgrading or substituting a database server.

No existing VM, subnet, PostgreSQL daemon, database, data disk or Horizon
resource is redeployed. Adoption only merges new user-assigned identities,
preserving policy-added system/user identities, and adds separate
`/opt/caldova-orcas-dashboard`, `/etc/caldova-orcas-dashboard` and
`caldova-orcas-dashboard-*` units. Read-only sidecars on the existing PG
primary/standby use their original local HA certificates to publish actual
guest and strict synchronous/quorum health; they never restart or reconfigure
PostgreSQL, Patroni or etcd. A separate adoption step adds only the new
`10.74.3.5/32` client to each data node's existing `hostssl`/SCRAM access
rules and signals a Patroni configuration reload. It preserves all existing
rules and verifies PostgreSQL start time and Patroni PID remain unchanged;
no database restart, data change or public database access is permitted.

Both workers use the real paired Blob protocol and native pgbench backend.
They retain the original CLI session advisory lock `746331333` for the whole
run, including barriers, warm-up and history reconciliation. A lost session
fences execution; occupied locks never cause lease breaking or native launch.
The existing exact scale13333 `caldova_bare` count/index proofs and reconciled
CLI runs (`f227c461-c35d-44d5-8d3c-7c2abd453e17` Horizon,
`b90f9a9a-e2c8-48d3-a736-793f529380cb` PG) are explicitly adopted.
Fresh readiness checks live schema/index hashes, history continuity at
adoption, connection headroom, private full-TLS routing, matching native/client
hashes/versions and actual HA in zones3/2. It does **not** invent a
`benchmark_profile` table or repeat billion-row counts. Reset/reload/seed/
bootstrap is blocked in this environment. No benchmark is implicit.

Original DPAPI credentials are read in-process and transferred directly through
the Key Vault SDK; no plaintext credential enters a VM command, CLI argument,
artifact or log. Each worker can read only its own password secret; the
dashboard and monitoring identities cannot read database passwords.
The dashboard uses `APP_ACCESS_MODE=public-demo`, accepted only for the explicit
Orcas environment, with origin/custom-header mutation checks retained.
SCM remains independently deny-all and FTP/SCM basic publishing stays disabled.
The original ARM OneDeploy failed during an unexpected remote build; its
ownership is retained. A dependency-complete ZIP recovery succeeded with both
remote-build flags disabled, using Azure bearer/RBAC authentication and temporary
SCM network access restored to deny-all after the attempt. No public packages
or publishing credentials are used.

Run from `caldovabank` in PowerShell:

```powershell
.\.venv\Scripts\python.exe -m tools.orcas_dashboard preflight
.\.venv\Scripts\python.exe -m tools.orcas_dashboard validate
.\.venv\Scripts\python.exe -m tools.orcas_dashboard status
.\.venv\Scripts\python.exe -m tools.orcas_dashboard verify
.\.venv\Scripts\python.exe -m tools.orcas_dashboard recovery-status
.\.venv\Scripts\python.exe -m tools.orcas_dashboard public-status
```

`validate` compiles the dedicated Bicep, performs provider validation/what-if and
requires the exact24 foundation creation-only resource IDs. The later
`korea-orcas-dashboard-secret-access.bicep` preview requires exactly the two
approved secret-scoped role assignments, after both secret scopes exist.
Existing resources, modifications,
deletions, unexpected creations and unknown previews fail closed. Deployment
requires that unchanged proof less than one hour old and exclusive ownership.
All submitted deployment/adoption/package stages retain new
`.azure/orcas-dashboard-*.local.json` ownership; interrupted operations are not
replayed. Inspect the original operation and plan narrowly scoped recovery
instead of deleting ownership or rerunning a completed phase.

The original foundation failed only on App Service creation; the guarded
three-Create app-only repair succeeded. Runner adoption and live private TLS/HA
verification completed, and the recovered ZIP is the successful active release.
No benchmark, reset, failover or database restart is authorized by infrastructure
approval. A measured pair needs fresh run approval.

## Orcas private PostgreSQL comparison - measured run verified

Actual deployment Succeeded with exactly14new resources; all three private VMs,
approved zones/data disks and Contact tags were verified. PostgreSQL17.11
package17.11-1.pgdg24.04+2 is installed on both data VMs. All three mTLS etcd
voters were configured and their health gate passed before primary start.
Strict PostgreSQL HA and the benchmark database are now live verified.
Private client TLS/SQL is also live verified through the repaired private LB.
The first scale13333 dataset load and its exact verification completed once.
The separately approved native64clients/64jobs/300second PostgreSQL run achieved
3413.18005TPS versus the prior private HorizonDB10675.161549TPS:3.1276x
Horizon/PostgreSQL in these single sequential same-client passes. Both runs
have zero errors/unknown and exact committed/history reconciliation.
This is not a simultaneous pair, statistical significance or a causal claim.

The initial metadata guard rejected IMDS region casing; a separately owned
pre-native recovery corrected it while retaining original failure records.
All preparations then succeeded. A downstream readiness check incorrectly
read the original failed preparation rather than its completed recovery;
another guarded continuation fixed that before any data-disk formatting.
The three new nodes subsequently configured successfully.

Primary Patroni start was submitted, but readiness polling encountered a
connection reset. Read-only diagnostics identified its bootstrap failure:
root-owned public directory /etc/postgresql/17 was0700 under restrictive
umask, preventing postgres from traversing to its own configuration files.
The primary was auto-restarting; no successful PGDATA/empty database proof.
The targeted public-parent permission correction was subsequently applied:
/etc/postgresql/17 is0755. Its original readiness wait terminated Failed,
revealing a missing external postgresql.conf. The shared adoption configuration
assumed an existing Debian configuration, but this isolated cluster is fresh.
The user approved using Patroni's standard configuration location inside PGDATA
and restarting only this never-ready primary, then starting the standby.
The separately owned resume-config-location correction preserves the failed
configuration, refuses retained nonempty PGDATA, and never resets data or DCS.
New standalone starts use native in-data configuration; existing deployments'
external adoption configuration is unchanged. That live correction succeeded;
primary and standby are now running on the same timeline/system identifier.
Read-only native SQL proved streaming/sync, strict synchronous settings and
all durability flags on. The original HA waiter nevertheless failed because
its client_addr::text returned10.74.4.5/32 instead of the expected plain IP.
The user approved correcting only the verifier to host(client_addr), then
continuing empty-database/HA/TLS verification without restarting either node.
The corrected live check passed strict synchronous streaming and three voters.
The isolated empty caldova_bare database and role were created once.
The client TLS check then timed out: read-only TCP proved both private data
nodes reachable directly, while10.74.4.10 timed out. Actual ARM readback found
the LB backend pool empty. The user approved populating only that existing
pool with10.74.4.4/10.74.4.5, retaining its primary-only probe and private route.
That separately owned repair succeeded. ARM readback verified both addresses
and unchanged frontend/probe/rule properties. The fresh client check Succeeded:
database.caldova.internal resolved to10.74.4.10, source10.74.3.4, sslmode
verify-full/certificateVerified=true, PG170011, caldova_bare empty.
Proofs: .azure/orcas-bare-postgres-backend-pool-repair-verified.local.json and
.azure/orcas-bare-postgres-ready-empty.local.json. No database or service restart
was needed for the address-verifier or load-balancer corrections.
The infrastructure template now emits the fixed two-address literal array
instead of the nested ARM property-copy that did not populate the live pool.
All original owners/results and protected credentials remain retained.
Latest focused readiness/HA tests76passed and Ruff passed; earlier broader
suite199passed. Corrected Bicep compiled, and its actual emitted backend array
was checked for both exact addresses/no nested property-copy.

The user approved new private PostgreSQL17.11 infrastructure and empty-database
HA setup in caldovabank-krc-orcas-pl-rg, Korea Central. Two Standard_E8s_v6
8core/64GiB data nodes in zones3/2, D2s_v5 witness in zone1, and two1024GiB
PremiumV2_LRS LUN0 disks at10000IOPS/600MBps/cacheNone. Reuse the existing
bare benchmark client sequentially; no additional client/Blob/Key Vault/
dashboard/role assignments. New dedicated10.74.4.0/24 subnet, private
Patroni-probed LB10.74.4.10 and database.caldova.internal DNS; no public IP,
inbound SSH or general public database access. New resources retain Contact
tags; preserve policy-added identities/agents.

`tools.orcas_bare_postgres validate` performs read-only provider validation/
creation-only what-if; `deploy --approve` creates exactly14new resources.
`setup --approve` prepares exact packages, safely formats only new blank
persistent NVMe LUN0, configures three mTLS etcd voters and strict synchronous
Patroni, then creates ONLY an empty caldova_bare database and verifies private
full-hostname/CA TLS from the existing client. No native banking initialization
or measured benchmark is implicit in setup.
The user separately approved the first scale13333 PostgreSQL data load.
`initialize-data --approve` launches it once on the existing client, with its
own UUID, private postgres-data code/state directory and systemd unit; it does
not overwrite HorizonDB client state or change the native binary.
The first pre-launch attempt hit the original one-time inventory owner before
a load UUID/request/unit existed. The separately approved correction uses a
read-only client scope/hardware inspection, preserving that inventory owner;
the load worker independently checks the native binary/workload again.
`data-status` reads that original operation without replay. Native generation,
stock initialization vacuum/primary keys, and exact read-only count/index
verification are separate reported phases. While native initialization is
running, status also reads existing PostgreSQL vacuum/index progress views;
block progress is specific to the reported stage, not total-job completion.
These metadata queries do not add table-count scans or change the native unit.
Native work has a6hour watchdog,
the exact count query a2hour statement bound, and the whole unit a9hour cap.
No separate warm-up/manual vacuum or automatic reset/reload is performed.
Only terminal native exit0, exact four table counts, three valid/ready primary
keys and post-load strict synchronous HA establish data-ready.
Each measured run remains separately gated; empty-HA readiness is not
banking-data or benchmark readiness. The actual first load UUID is
790e50d6-247d-4f6e-ac71-a590e1a50b91; its startup proved nativePID184481,
unitMainPID184468 active, verify-full peer10.74.4.10/source10.74.3.4.
The load is now complete: native exit0/no timeout, exact accounts1333300000,
branches13333/tellers133330/history0, three valid/ready primary keys,
inactive/dead unit with MainPID0, and post-load strict synchronous HA verified.
The separately persisted data-ready proof exists; do not replay initialization.
The live non-running benchmark-check also passed: PostgreSQL/pgbench17.11,
matching native/workload hashes, verify-full private TLS and168available
connections. The separately approved measured run is verified below.

`benchmark-check` requires completed data-ready and performs fresh hardware,
strict-sync, native/version/hash, private-TLS and64clients+8spare capacity checks.
It never starts pgbench. Only after that passes and a fresh exact run is approved:
`run --approve --run-id <new-UUID>` launches exactly
`pgbench -c64 -j64 -T300 -P15 --no-vacuum`, without PGOPTIONS, warm-up,
reset/reseed, manual vacuum, restart or server-setting changes.
The native watchdog is360seconds and its separately owned unit cap900seconds.
Before/after native history delta must equal committed transactions, with zero
errors/unknown, substantiated native duration and inactive/MainPID0 terminal proof.
Full SQL/streaming HA is checked before/after; during-run checks use only
Patroni REST primary/synchronous health and mTLS quorum, not extra SQL probes.
Actual interval samples/min/max/arithmetic mean and redacted native log persist
separately.144focused tests and Ruff passed.
Approved run b90f9a9a-e2c8-48d3-a736-793f529380cb completed Succeeded:
3413.18005nativeTPS,18.748ms average latency,291.020ms initial connection,
1023103commits/history delta, zero errors/unknown, exit0/no timeout/no stop.
Its20actual15second interval samples have min3216.9/max4993.4/mean3410.125TPS;
the interval arithmetic mean is distinct from native final TPS.
Before/during/after HA samples1/4/1 all passed; private verify-full TLS and
inactive/dead/MainPID0 terminal proof passed. Evidence is retained in
.azure/orcas-bare-postgres-run-b90f9a9a-e2c8-48d3-a736-793f529380cb-verified.local.json.
No automatic repeat is approved; every future measured run needs fresh approval.
This was a sequential same-client comparison to the prior Horizon pass,
not a simultaneous pair or a causal network claim.
Runtime HA/disk helpers are shared with existing demos using explicit isolated
node parameters, never global retargeting. Protected local DPAPI credentials
and per-VM RSA/AES-GCM authenticated transport avoid the blocked cloud secret/
role-assignment dependency; persistent PostgreSQL/etcd service keys/configs
remain owner-restricted on the owned VMs. Never print/export private bundles.
Retain all deployment/remote ownership evidence; do not replay submitted stages.

Live quota/catalog and creation-only provider validation passed; infrastructure
was allocated, but empty HA activation is blocked as detailed above.
Full scale13333 initial data load and each measured run
require separate approval. Existing HorizonDB data/result and every other demo
remain unchanged. PostgreSQL full_page_writes=on remains required; HorizonDB
service-managed storage/WAL is architecturally different.

## Orcas bare private benchmark - first run completed

The approved private HorizonDB-only run
`f227c461-c35d-44d5-8d3c-7c2abd453e17` completed successfully:
64clients/64jobs/300seconds, stock pgbench17.11, scale13333.
Native final TPS10675.161549 excluding initial connection time,
3181764commits, zero failed/unknown transactions, average latency5.995ms,
initial connection1972.813ms, native exit0/no timeout. Exact history increased
from0to3181764. Final unit inactive/dead/MainPID0; private/HA checks passed
before/during/after. No warm-up, reload, vacuum or configuration changes.
Full proof: `.azure/orcas-bare-run-f227c461-c35d-44d5-8d3c-7c2abd453e17-verified.local.json`
and corresponding `-ha.local.json`; remote UUID log/result retained.
This is one HorizonDB-only private baseline, not a paired comparison or proof
that Private Link caused the difference from earlier public-route results.

The user approved HorizonDB-only native preparation first, deferring the full
dashboard and PostgreSQL comparison while RBAC is pending. A separate
caldova-bare-pgbench VM is deployed in caldovabank-krc-orcas-pl-rg:
Standard_E8s_v6, zone3, eight CPUs, nominal64GiB (62.7866GiB guest-visible),
Ubuntu24.04, NVMe OS disk, private10.74.3.4 on dedicated10.74.3.0/24 subnet.
It reuses the proven private endpoint/DNS and outbound NAT/deny-inbound NSG,
without modifying the existing ACI subnet or original Korea environment.
No inbound public IP/SSH is exposed. VM/NIC/OSdisk have Contact=Bob Ward.

Use tools/orcas_bare_benchmark.py for this separately owned scope. Do not
retarget the original paired non_app_benchmark controller: it requires the
existing Blob/worker/HA infrastructure. Native17.11 is extracted from the
signed PGDG17.11 package without installing a PostgreSQL server on this client;
the built-in workload hash matches workloads/tpcb-like.sql. Tenant policy
adds managed identities/agents to VMs; preserve them, but this standalone
workflow does not use them or request role assignments, Blob or Key Vault.

Allocation Succeeded, correlation abadda37-9227-485f-b01d-c9fee0d582aa.
Original bootstrap failed before native/credential setup because its restrictive
umask made the public apt signing key unreadable to the apt sandbox. A guarded
dependency-only repair corrected public repository-file permissions and
installed gnupg; original ownership/failure evidence is retained. The client
is now native/version/DNS/workload verified. Do not replay provision or repair.

The empty caldova_bare database was created once over verify-full private TLS:
source10.74.3.4, peer10.74.1.4, PG170011 writer. No tables, initialization or
benchmark ran. Existing DPAPI credentials stay local; a VM-generated RSA-OAEP
transport key encrypts the credential before ARM Run Command, and only the
owned VM decrypts it in memory. No plaintext secret in scripts/arguments/logs,
no credential rotation. Retain the protected local credential and owned VM key.
Proofs: .azure/orcas-bare-client-verified.local.json and
.azure/orcas-bare-database-verified.local.json.

The user separately approved the initial stock scale13333 load
(1333300000accounts, potentially hours/storage growth). Native initialization
completed in1396.43seconds including vacuum/primary keys; initial nativePID8804,
private verified source10.74.3.4/peer10.74.1.4, fsync/synchronous_commit on.
The loader requires an empty database, holds an advisory exclusion, uses an
owner-only temporary pgpass, and saves durable progress/result on the VM.
The original native initialization limit was6hours and whole-unit limit7hours.
Its subsequent exact account count was canceled after the configured30minute
verification timeout. Original initialization is recorded Failed; do not
mistake successful native generation for complete data verification.
No existing data is dropped or replaced:
the native stock drop steps run only after proving this isolated DB empty.
Original initialization ownership prevents replay even after failure.
An initial pre-launch ARM read failed before an owner/job existed; exact
trusted reads verified no launch before the successful submission.

The user explicitly approved verification-only recovery, not a reload.
`verify-data --approve` submitted the separately owned caldova-bare-verify
unit once. Its retained result is Succeeded: exact accounts1333300000,
branches13333/tellers133330/history0, all three valid/ready primary keys,
database209070612480bytes. The user subsequently requested stopping the
count; it had already completed before the stop reached the VM. Read-only
inspection confirmed inactive/dead, MainPID0. No data was reloaded.
Original failed initialization evidence is retained, not rewritten.

The user approved one64client/64job/300second native stock run on this private
HorizonDB only. The standalone controller's `run --run-id <new-uuid> --approve`
phase enforces completed data verification, exact native/workload hashes,
private verified TLS/PG17.11 writer/durability, live primary keys and connection
capacity including eight spare (global/database/role limits). It uses the
same advisory exclusion, exclusive UUID ownership, durable systemd with15minute
cap and native360second watchdog. Command is exactly
`pgbench -c64 -j64 -T300 -P15 --no-vacuum`, without warm-up/configuration changes.
Existing native process/pgpass/summary helpers are reused without loading
dashboard/Blob dependencies. Per-run raw redacted log and terminal result stay
on the VM; local `.azure/orcas-bare-run-<uuid>-*` evidence retains approval,
source hashes, private/HA samples and exact before/after history reconciliation.
Local validation passed97focused tests and Ruff. The first result is above;
every additional measured run needs fresh approval.
Never replay an owned UUID, initialization or verification.
Use `python -m tools.orcas_bare_benchmark status` for retained dataset proof;
remote `benchmark-status --run-id <uuid>` inspects an owned run. This is a
HorizonDB-only private baseline, not a public/private or PostgreSQL comparison.
Original latency comparisons remain paused. Dashboard RBAC remains pending.

## Requested full Korea Private Link demo - permission blocker

The user stopped the public/private route comparison and requested a separate
full performance demo around the working Orcas private cluster below. Preserve
the original AzureSQL Korea demo, all existing data and the original diagnostic
owners. Do not resume route comparisons automatically.

The intended full environment adds matched PostgreSQL primary/standby,
two eight-core/64GiB workers, a witness, isolated control storage/credentials
and the restricted dashboard. HorizonDB stays private-only with verified TLS.
Initial scale13333 data loading and measured runs remain separately gated.
Existing Korea controllers/defaults must not be retargeted to this subscription.

Read-only Orcas preflight confirmed the cluster/pool Ready, public Disabled
and zero firewall rules. Regional vCPU usage is44/100; Esv6 usage32/100,
with no reported Standard_E8s_v6 SKU restrictions. These are quota facts,
not allocation guarantees. Full provisioning is blocked because effective
subscription/group permissions exclude Microsoft.Authorization/*/Write.
The existing managed-identity/Blob/Key Vault design requires role assignments.
An authorized administrator must grant the operator Role Based Access Control
Administrator (or equivalent role-assignment permission) scoped only to
caldovabank-krc-orcas-pl-rg before full deployment can proceed. Do not replace
managed identity with shared keys, embed credentials, or bypass this blocker.
No full-demo resources have been provisioned.

## Current proof target - Orcas PM team (authenticated private SQL verified)

The user selected subscription `5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30`,
where the HorizonDB private-endpoint preview is already Registered.
A separately approved empty `caldova-bank-krc-orcas-pl` / `benchmark` pool in
`caldovabank-krc-orcas-pl-rg`, Korea Central: eight-core Intel, two-node HA,
PG17 and public access Disabled is now Ready/Succeeded. Actual writer zone3,
standby zone2. All existing environments are preserved.

Use `python -m tools.korea_private_proof validate --target orcas-pmteam`.
The explicit target selects isolated resource names and proof/ownership files;
it does not change the default `azure-sql` target or shared Azure CLI context.
`provision --target orcas-pmteam --approve` already submitted this approved
allocation successfully; do not replay it. `observe --target orcas-pmteam`
is read-only. The cluster now advertises its own writer Private Link group,
`caldova-bank-krc-orcas-pl`, with the same required member and required zone
`privatelink.horizondb.azure.com`. The separately approved private endpoint,
DNS and one-shot TLS proof are now complete. The separately approved
new-cluster authentication and private read-only SQL proof also succeeded.
No existing colleague network, VM or credentials are implicitly reused.
Local validation passed98focused tests and Ruff; provider validation/what-if
passed with only the new group, cluster and pool as Creates. The subsequent
isolated Private Link network/TLS and authenticated SQL proofs below also passed.
See the [deployment plan](.azure/deployment-plan.md) for current scope/approval.

### Isolated Private Link connectivity proof (completed)

`python -m tools.orcas_private_link validate network` passed provider validation
and an exact eight-Create preview in this Orcas proof group only. Local checks:
120focused tests, Ruff, both new Bicep templates and build-script syntax passed.
The user separately approved the exact two-stage network/client scope.

The deployed proof adds `caldova-proof-vnet` (`10.74.0.0/16`), a writer endpoint,
its required private DNS zone/link, a deny-inbound client NSG, and NAT with an
outbound-only public IP. NAT supports pulling the pinned Microsoft client image;
it does not enable public access to HorizonDB or expose an inbound client port.
After verifying the actual Approved endpoint/NIC/group/IP, the `probe`
stage passed its exact five-Create provider preview using that address.
It added only the narrow generated writer DNS zone,
two writer A records/link, and a one-shot private ACI client (one CPU/two GiB,
restart Never). No existing VNet, worker, colleague resource or identity/grant
is reused or changed.

Both approved `provision` stages Succeeded and must not be replayed. Each
retains its original exclusive ownership. `observe network` / `observe probe`
are read-only. Actual private ACI source `10.74.2.4` resolved
`rw.e29a367db587.koreacentral.horizondb.azure.com` to the ARM-verified writer
`10.74.1.4` and connected to that exact peer. PostgreSQL SSLRequest was accepted;
system-root certificate/hostname verification passed with TLS1.3 /
TLS_AES_256_GCM_SHA384. ACI terminated with exit0. Public access remained Disabled.
Saved proof: `.azure/orcas-private-probe-verified.local.json`.

The client sent no login, password or SQL. Private TLS success is not
authenticated SQL connectivity or performance proof. Existing banking and
colleague resources remain unchanged. Resources remain provisioned; deletion
needs separate approval.

### Authenticated private SQL proof (completed)

Use `python -m tools.orcas_private_sql` for this new Orcas cluster only.
Local validation passed139focused tests, Ruff, both new Bicep compilations and
build-script syntax. The private HorizonDB types lack public Bicep type metadata
(BCP081); actual provider validation/what-if passed the exact passwordMethod
Modify, with all other resources ignored. This is not a cluster redeployment.
The service already exposes default password/Entra methods; inspected recent
history contains no authentication write. Configure only this new cluster's
password method with `caldovaadmin`; no existing banking credentials are rotated.

The generated password is protected using Windows current-user DPAPI in the
operator's local application-data CaldovaBank directory, outside the repository.
It is transmitted only in HTTPS ARM secure parameters and the new ACI client's
`secureValue`; never in command arguments, plaintext files, proof JSON or logs.
Retain this original encrypted credential: it is Windows user/machine bound,
not recoverable from ARM GET, and loss must not trigger an implicit rotation.
No new Key Vault, identity, Azure role assignment or public exposure is needed.

Auth configuration Succeeded once. The SQL stage's exact single-Create
provider preview passed, and only `caldova-private-sql-probe` was deployed:
one-shot private 1CPU/2GiB. Its first job failed before connecting because the
pinned image lacks pip. The original owner/logs were preserved, not replayed.
A guarded `sql-repair` preview passed only Modify of this same owned client.
That repair restored python3-pip with the image's verified tdnf manager before
restoring declared pinned psycopg; password environment is removed before both
dependency subprocesses. No auth/password or network was changed by the repair.

Actual repaired job terminated exit0 and proved:

- Canonical writer DNS and socket peer `10.74.1.4`, private source `10.74.2.4`.
- System-root `sslmode=verify-full`, certificate/hostname verified.
- `SELECT 1 = 1`, database `postgres`, user `caldovaadmin`.
- PostgreSQL `170011`, `17.11 (Azure HorizonDB (db6747ebce5)(release))`.
- Writer `inRecovery=false`, transaction read-only `on`, then rollback.
- Public database access still Disabled.

Saved proof: `.azure/orcas-private-sql-repair-verified.local.json`.
No database/schema/table creation, data load, benchmark or worker change.
All auth/sql/repair original owners remain retained. Do not replay `provision`
or reuse the repair except for its exact guarded original failure.
`observe auth` / `observe sql-repair` are read-only. Stop at this completed gate;
banking workers/dataset and measured runs are not approved.

### Approved read-only public/private latency diagnostic

The proposed A/B uses the same new Orcas cluster and fixed client, not old-vs-new
cluster numbers. Read-only preflight confirmed public access Disabled, no
firewall rules and dedicated NAT egress `52.141.1.16`. The service-generated
writer hostname has public address `52.141.3.8`; its private NIC is `10.74.1.4`.
The short TLS alias is not publicly resolvable. Both paths must use the same
observed service hostname with full certificate verification.

The user explicitly approved this first gate: temporary public access limited
to that NAT /32, a new private1CPU/2GiB client,20alternating paired blocks of
1000SELECT1 per route (20000each), and a hard three-minute measurement limit.
Restore Disabled and remove only the owned temporary rule afterward.
Use `python -m tools.orcas_route_latency validate` for source/compiled-bound,
read-only provider validation, then the approved single `run --approve`.
Original ownership prevents replay. The `close --approve` recovery command
inspects the owned state; it refuses to replay an uncertain submitted operation.
Full raw query timings must be retained live: ACI truncates stopped logs.
No successful latency result is claimed until both routes, all40000samples,
exit0 and private-only restoration are verified.

The first approved attempt is blocked, not a latency result. Azure reported
the route-open deployment Succeeded (correlation
`bc0286d6-cc54-48bb-9ae9-25eb95e97816`), but the subsequent live public-mode
readiness gate failed. No diagnostic client was created and no queries ran.
The original owner records verified restoration: public access Disabled and
the owned temporary rule removed. A separate read-only inspection confirmed
Ready PG17/eight-core HA, the original private endpoint and zero firewall rules.
The owner contains no close deployment: Disabled was already observed during
restoration. Do not infer that the accepted open deployment enabled public
traffic, or attribute the failure to a specific transient condition.
Do not replay `run` or delete its owner. Investigate the supported network
update behavior before any explicitly inspected continuation.

It is not a TPS result. Full TPS preparation then needs its own fixed native
client and initial isolated scale13333 dataset (1,333,300,000accounts), which
may take hours. Each measured64client/64job/300second public/private pair needs
fresh approval, native/history verification and repeated alternating order to
address noise/cache effects. Do not repurpose the existing app/non-app paired
VM runner or relax its guards. No dataset or TPS run is approved.

## New Korea Private Link proof - cluster allocated, feature registration Pending

Keep the useful existing Korea environment. The separately approved first gate
deployed the empty `caldova-bank-krc-pl` cluster / `benchmark` pool in `caldovabank-krc-pl-rg`:
Korea Central, API2026-10-01-preview, PG17, eight-core Intel provisioned compute,
two-node zone-redundant HA and public access Disabled.
Actual cluster/pool are Ready/Succeeded; writer zone1 and reader zone2.
Do not replay allocation. No private endpoint, DNS, authentication or data was
deployed. The advertised Private Link contract is still the legacy pool rw/ro
shape, so the post-create contract check stopped.

Read-only inspection confirmed `Microsoft.HorizonDB/enableHorizonDBPrivateEndpoints_private`
is `NotRegistered` in this subscription but `Registered` in the colleague's.
Registering this subscription-wide preview needs separate approval and may
require Microsoft approval. It is not yet a proven fix. Re-inspect actual writer
Private Link resources after registration; never guess a group. Connectivity
and verified-TLS SQL proof remain pending.
The user separately approved the feature request; it was submitted once and
returned `Pending`. No provider refresh or endpoint/DNS/authentication deployment
followed. The HorizonDB team must confirm/approve activation before continuing;
do not treat the submitted request as an enabled feature.

`python -m tools.korea_private_proof validate` performs only local compilation,
source-bound provider validation and strict creation-only preview.
After separate scoped approval, `provision --approve` submits this allocation
exactly once and saves original ownership before the request. Failed, timed-out
or uncertain creation must not be replayed. `observe` is read-only and records
actual cluster/pool/nodes/endpoints/Private Link metadata. First verify the actual allocated cluster, then inspect its
generated writer endpoint and advertised Private Link group. Only after that
may the exact endpoint/DNS/authentication scope be validated and approved.
The final gate is private resolution plus verified-TLS SQL connectivity; stop
there. No banking data, worker migration, benchmark or deletion is included.

The previous existing-cluster endpoint attempt failed with a HorizonDB
InternalServerError. Its partial endpoint is Failed and DNS is unlinked; the
original public connection and HA remain verified. That migration is paused,
with its original owned exclusions still held. Do not retry it or break leases.
See the [current deployment plan](.azure/deployment-plan.md) for proof boundaries.

## Additional build: Japan East

User approved finishing Japan alongside Australia on2026-10-26, without
the dashboard or teardown. Reuse the existing Ready8-core Horizon writer
in zone3 and standby in zone1; PostgreSQL HA will match those zones with a
zone2 quorum witness. Foundation controller `tools.japan_foundation` accepts
`--without-dashboard` on validate/provision. It creates no App Service or
app identity/grant when selected; existing defaults remain dashboard-enabled.
HA activation, exact scale16000 data and actual readiness remain separate gates.
No Japan measured run or deletion is authorized.
The benchmark-only foundation is deployed: primary and two load workers,
private network/storage/identities, no web app. Explicit Japan TLS runtime
publication and actual Horizon17.11 TLS proof completed. The original
empty-schema bootstrap completed successfully on all3agents, with exact
17.11 tools pinned. HA infrastructure is deployed and actually verified:
E8ds_v5 standby zone1, D2s_v5 witness zone2, matching PremiumV2 standby
disk, private LB frontend and both backend members. Original infrastructure
exclusions released/read back unlocked after policy extensions settled.
Database HA activation completed and was independently read back: strict
synchronous streaming,3healthy mTLS voters, preserved empty physical cluster,
both exact17.11 worker TLS/native-binary proofs, and original activation
exclusions released/read back unlocked. No destructive failover was attempted.
The original native scale16000 operation
`e89d5b3b-94d7-4f6f-a01b-4d617a401efe` completed done=true/success=true,
both native exits0 and exact population verification/profile publication.
PostgreSQL finished09:29CDT (34.2minutes); Horizon finished10:14CDT
(79.8minutes),2026-10-26. Both targets have1.6b accounts.
Fresh independent non-app check passed for64clients/64threads/300seconds:
matching17.11/scale16000/hashes, healthy actual multi-zone HA/TLS, connection
headroom168/990 exceeding64plus8spare. No measured benchmark started.
Fresh per-run approval is still required. Do not replay data initialization.
`tools.korea_runtime`, `tools.korea_ha` and `tools.korea_ha_activate` retain
Korea defaults and accept explicit `--environment japaneast` with isolated
proofs/ownership and Japan zones3/1/2. Fresh-empty adoption still checks exact
empty data/version/system identifier; historical recovery remains Korea-only.
Do not replay the completed runtime/bootstrap/foundation stages.

## Next build: Australia East

The separately approved next benchmark-only environment is Australia East,
`caldovabank-aue-rg` / `caldova-bank-aue`. Preserve existing regions.
The first stage reuses the guarded allocation controller:
`python -m tools.korea validate --environment australiaeast`, then only after
validation and deployment approval `bootstrap --environment australiaeast --approve`
and `allocate --environment australiaeast --approve`; `observe` verifies
actual allocation HA separately from SQL connectivity. The module's historical
name/default remain Korea; selection and validation proofs are explicitly isolated.
Uses HorizonDB API2026-10-01-preview. No Australia benchmark or dashboard is ready.
The isolated bootstrap is deployed. The original allocation is now ARM Failed
(2026-10-26), with provider InternalServerError and tracking ID
701abec8-cf0b-4f26-8075-71eed0f3e2f5. The local CLI also timed out after1800s;
the Azure failure was independently read back, not inferred from that timeout.
Earlier pool GET reported provisioningStateSucceeded, but the actual new-API
node-list endpoint returned Not Implemented; replicas/HA remain unverified.
Do not replay the allocation.
PostgreSQL/workers/HA/data are not yet built; actual allocation proof is the gate.
See the [deployment plan](.azure/deployment-plan.md) for phase gates.

## Active rebuild: Korea Central, colleague-video profile

The original first data load completed successfully. Both targets have
1,333,300,000 accounts and have completed separately approved native comparisons.
The [saved handoff](.azure/devbox-handoff.md) describes an earlier pause, not
current readiness. Never resubmit initialization or automatically start a benchmark.

### Historical Korea private-route migration preparation (attempt failed; paused)

Read-only diagnostics found roughly 1.02ms sequential-query median latency on
Korea's public connection versus 0.11ms on the colleague's private connection.
Build and 15 effective settings matched; this supports investigating the network
path, not a promise of equivalent TPS.

The Korea runtime now requires its exact canonical writer over verified-TLS
Private Link. Japan and other regional routes are unchanged. Do not publish this
package to the existing public-route workers outside the staged migration.
Use `python -m tools.korea_private validate` for source-bound provider validation
and an exact creation-only preview. After explicit scoped deployment approval:

1. `python -m tools.korea_private endpoint --approve` creates the advertised
   `DefaultPool` endpoint and required private DNS zone/group **without a VNet
   DNS link**. Its approved service, subnet, writer member and canonical hostname
   must verify; otherwise stop with the existing public route unchanged.
2. `python -m tools.korea_private cutover --approve` previews only the narrow
   canonical writer zone, observed-address A record and VNet link. Under original
   saved infinite exclusions it records read-only database/profile/history/sample
   evidence, pauses only the two load agents, changes DNS and refreshes both
   agents with the same hash-verified package while preserving their HA configs.
3. Actual endpoint/DNS/TLS/HA inventories and independent read-only checks must
   pass; before/after preservation evidence must match. A three-by-100 `SELECT 1`
   latency probe reports the new connection path, not benchmark TPS. Failed or uncertain
   cutover retains original exclusions for inspection, not automatic rollback,
   lease breaking, DNS fallback or replay.

Existing data, database services, eight-core HA topology, durability, public
Azure-services access rule and all other regions are preserved. No benchmark,
seed/reset, database restart or dashboard publication is included. Each phase's
local ownership/evidence is saved under `.azure/korea-private-*.local.json`.

Read the current [deployment plan](.azure/deployment-plan.md) for live evidence.
Code built, resources deployed, database HA ready and benchmark ready are
separate milestones. The original Korea group was completely deleted at the
user's request, without preserving its data or archiving its cloud evidence.
Its purge-protected old vault remains soft-deleted; the fresh vault is
`cdb-krc2-bobward`. The new group/vault and operator's scoped secret role have
been deployed and read back. The one new Horizon allocation completed using
API2026-10-01-preview: actual poolReady, writerzone1 and readerzone2.
Never replay it.

The fresh target is four `Standard_E8s_v6` VMs (PostgreSQL primary/standby and
both clients, eight cores/64GiB each), a `Standard_D2s_v5` quorum witness,
PG/pgbench17.11, and scale13333 (1,333,300,000 accounts). PostgreSQL retains
strict synchronous Patroni HA and ordinary full-page writes. Disks remain
matched1024GiB PremiumV2/10000IOPS/600MBps/cacheNone; the colleague's exact
disk configuration is unknown. No dashboard or measured benchmark is implied.
Actual Horizon allocation zones, HA and SQL must be verified before
foundation/runtime publication. The replacement API endpoint's DNS CNAME
was read back as `rw.bf62e08ac11c.koreacentral.horizondb.azure.com` and pinned
in the runtime scope; the old writer host is rejected. Host discovery alone
is not proof of SQL/TLS readiness.

Korea's v6 profile is explicit in `app/environment.py`; other regions retain
their v5/scale16000 profiles. NVMe VMs use Azure's stable persistent
`/dev/disk/azure/data/by-lun/0`, supplied by azure-vm-utils in the Ubuntu24.04
Gen2 image. Bootstrap refuses missing mappings, partitions and OS/temp/other
mounts rather than guessing an NVMe device. Existing SCSI regions retain their
LUN mapping. Fresh Korea ownership files use the `korea-v6` prefix.

| Phase | Completion gate | Korea status |
| --- | --- | --- |
| 1. Prove HorizonDB | Actual eight-core HA nodes, authenticated SQL and verified TLS | Complete: actual Ready HA nodes and170011 writer/verify-full TLS proof |
| 2. Build infrastructure | v6 primary/workers/storage/identities/network verified | Deployed primary/two workers; NVMe/SKU/private IPs/live roles verified |
| 3. Bootstrap | Matching PostgreSQL/pgbench17.11 and empty banking schema verified | Complete: original4c36918b-8e2e-4e16-b3ae-3de0a244210e succeeded |
| 4. Activate PostgreSQL HA | Strict synchronous standby, three voters, durability and worker routing verified | Complete: preserved empty baseline, both TLS/native client proofs and original exclusions released/unlocked |
| 5. Initialize data | Scale13333 loaded and exact counts/hashes verified on both targets | Complete: original e7949b0b-c02b-4dcf-b42a-124d595b819f succeeded; do not replay |
| 6. Independent benchmark | Live check passes and specifically approved native run produces verified results | Approved runs completed; each new run still requires fresh approval |
| 7. Dashboard | Published and verified against live comparison data | Not part of this headless rebuild |

Finish HA before loading data, avoiding a large subsequent standby clone.
The dashboard is not a prerequisite for phases4-6. Do not declare benchmark
readiness merely because a runner was built or a VM was provisioned.

### Retired Korea deployment: historical results

The results and build narrative below describe the deleted v5/scale16000
deployment, not the new v6 build. Its original control storage no longer exists.
Backup/archive work was explicitly waived; do not claim those cloud logs survive.

**Historical Korea comparison verified (2026-10-26):** independent native run
`473af6ee-46af-4f7f-ab5e-be6c96bec186`,64clients/64threads/300s,
`pgbench -c64 -j64 -T300 -P15 --no-vacuum`, no separate warm-up,
restart, reseed or configuration changes. PostgreSQL3363.452980TPS,
1,008,390 verified commits,19.026ms average latency; HorizonDB7047.461619TPS,
2,104,738 verified commits,9.080ms average latency. Both exits0, errors0,
unknown0 and exact history deltas. Launch-skew estimate0.085s; before/after
HA and all20 sampled health checks passed. Original exclusions released and
read back unlocked. Horizon delivered2.0953x native TPS in this single run;
this does not establish statistical significance or identical architectures.
Raw evidence originally used control `direct-tests/473af6ee-46af-4f7f-ab5e-be6c96bec186/`;
that storage was deleted. This approval is exhausted.

**Korea two-second reporting comparison (2026-10-26):** separately approved
run `68c3c6d3-aaf5-47cc-bef2-bd27d4aee0d9` changed only native reporting
to `-P2`, retaining64clients/64threads/300s and no warm-up or server changes.
PostgreSQL3351.833721TPS/1,004,936 commits/19.091ms;
Horizon6969.958108TPS/2,081,249 commits/9.181ms.
Both exits0/errors0/unknown0, exact history deltas,19 clean HA samples,
launch-skew estimate0.176s and original exclusions released/read back unlocked.
Raw logs confirm150/149 progress reports at two-second intervals.
TPS differed from the earlier `-P15` run by-0.35%/-1.10%; single sequential
runs do not establish that reporting cadence caused the difference.
This run approval is exhausted; default reporting remains15seconds.

A business-facing dashboard around **native pgbench**, running the stock
**TPC-B (sort of)** built-in transaction. Not a compliant TPC-B benchmark or
production banking system.
The approved [prototype](prototype.html) contains explicitly
synthetic data; the actual app never uses its numbers.

The user approved implementation, HorizonDB allocation, remaining foundation,
bootstrap and initial seed in chat, plus a 4-client/15-second paired smoke run
with 5 seconds excluded warm-up.
Multi-zone HA readiness, a short diagnostic and five-minute direct comparisons
at64 and128 clients are verified. These bypassed the application run path;
a full application comparison remains separate.

**Normal startup:** Run checks the persisted initialization profile (scale and
seed/schema hashes), fresh inventory, connectivity and HA without recounting
the accounts, tellers or branches. Exact full-population counts remain in
explicit initialization/maintenance, which publishes the profile only after
validation. Normal runs still count transaction history before and after each
phase to verify actual commits. Warm-up and synchronization barriers remain;
removing population scans does not make measurement start instantaneously.

**Cancellation:** workers observe the owned run's cancellation independently of
native progress output. Cancellation interrupts active preparation, inventory and
history-verification SQL and signals the native-process watchdog even before its
first progress report. Each worker acknowledges only after its owned operation
has exited; the Run button stays blocked until both workers are terminal.
Cancelled native output is retained as unverified evidence, never a completed
comparison. Credential/network acquisition must first return within its existing
timeouts; cancellation does not reset data or stop Azure resources.

**Earlier verified deployment:** AzureSQL_bobward
(`0efc44aa-c965-420f-aac4-fff305dbcc97`), `caldovabank-rg`, Central US cluster
`caldova-bank-database`. The user explicitly resumed deployment in this owned
subscription and selected that name after `caldova-bank` was rejected as already
in use. Deployment `caldova-bank-database-allocation` Succeeded; live runtime
checks verified Intel eight cores / nominal 64 GiB per replica, one healthy
primary plus one cross-zone standby, public access and only the approved
Allow Azure services rule.
The existing `cdb-dcsdempcnmyig` vault remains unchanged in West US 3.

## Independent non-app benchmark

The CLI accepts `--progress SECONDS` to select native `-P` reporting cadence
(integer1-600, default15). For an explicitly approved two-second comparison,
use `--progress 2` on check/run; all other workload settings stay unchanged.
The interval is retained in the request and exact native command evidence.

Use the separate
[non-app benchmark skill](../.github/skills/caldova-bank-non-app-benchmark/SKILL.md)
and [CLI controller](tools/non_app_benchmark.py) for a native comparison without
the dashboard, application run API, warm-up or app run state machine.

```powershell
Set-Location .\caldovabank
.\.venv\Scripts\python.exe -m tools.non_app_benchmark check `
  --environment koreacentral --clients 64 --threads 64 --duration 300
```

This checks actual worker/database readiness read-only; it never provisions,
seeds or silently switches environments. A measured `run` additionally requires
fresh approval, a new exact UUID and regional database confirmation. Default
native flags are exactly `-c64 -j64 -T300 -P15 --no-vacuum`, with no PGOPTIONS
or extra native options. Both workers must already have matching deployed
PG/pgbench17.11, scale16000 and healthy approved multi-zone HA.

The standalone controller shares credential/TLS, inventory, native parsing and
process-watchdog helpers, not application-run orchestration. It holds original
infinite run/maintenance exclusions, gates paired launch and live headroom,
samples existing HA reports, verifies history deltas, preserves raw output and
only releases owned exclusions after both persisted native-exit/terminal proofs.
Missing proof retains leases for inspected recovery rather than allowing an
overlapping run. Control evidence is under `direct-tests/<uuid>/`.
No new benchmark is authorized merely by adding this skill. Korea must complete
HA/data readiness first; local tests are not live TPS evidence.
The complete local release passed387 tests with1 optional DB skip, lint,
syntax and Bicep validation. A live Korea `check` correctly refused the
pre-HA deployment without launching pgbench. A completed measured run remains
pending readiness and its own approval; the new release is not yet published.

## Parallel Japan East environment

### Korea Central allocation proof

The user authorized proving HorizonDB in Korea before any full-environment build.
The isolated scope is `caldovabank-krc-rg`, `cdb-krc-bobward` and
`caldova-bank-krc` in AzureSQL_bobward. Japan, Central US and Orcas are preserved.
The allocation-only [controller](tools/korea.py) reuses the tested
[new-API template](infra/japan-horizon.bicep): PG17, two Intel generation1
eight-core nodes, ZoneRedundant HA, secure vault-referenced authentication and
only the approved Azure-services firewall rule. The retained template filename
reflects its first deployment; it now explicitly allows Korea as well.

`python -m tools.korea validate` creates a source-bound creation-only bootstrap
proof. `bootstrap --approve` and `allocate --approve` require user approval,
refuse existing/attempted provisioning and never publish application code.
`observe` verifies actual service nodes, pool health, authentication, firewall
and writer endpoint, recording separate SQL-connectivity status.
Actual SQL connectivity/minor version are not inferred from ARM readiness.
No app, workers, database initialization, benchmark or deletion is authorized.

Korea allocation completed Succeeded: actual pool Ready, two eight-core Intel
nodes, writer zone1/reader zone2, ZoneRedundant. The generated friendly writer
alias does not match the certificate, but its actual service DNS CNAME target
`rw.abe083572f11.koreacentral.horizondb.azure.com` does. A read-only SQL
connection to that canonical target passed `sslmode=verify-full`, authenticated
and verified PostgreSQL17.11 (`170011`) with `pg_is_in_recovery()=false`.
No DNS overrides, IP pinning or firewall changes were used. This proves the
current canonical connection path, not a provider repair of the friendly alias
or routing during failover. Client libpq confirmed TLS in use; backend
`pg_stat_ssl.ssl=false` is recorded separately and does not describe client TLS.
The allocation proof retains both the original alias issue and working
canonical connection evidence. No application deployment has been performed.

The user subsequently approved the full Korea build: matched PostgreSQL
primary1/standby2/witness3, two workers, private TLS networking, fresh scale16000
data and P1v3 dashboard. Japan/Central/Orcas remain unchanged; no benchmark.
`BANK_ENVIRONMENT=koreacentral` selects only `caldovabank-krc-rg`,
`cdb-krc-bobward` and `cdbkrcbobward`; cross-environment vault/storage/ARM
access is rejected. The [foundation controller](tools/korea_foundation.py)
requires a matching release and fresh creation-only proof before provisioning.
It refuses existing resources or a prior attempt and never replays allocation.
The original private-endpoint requirement was subsequently superseded by the
explicit public Azure-services routing revision below. Public SQL proof is
not private routing proof.

Korea foundation is now deployed: E8ds_v5 database and two D8ds_v5 workers in
zone1, Premium SSDv2 1024GiB/10000IOPS/600MBps, P1v3 app host, isolated storage
and verified managed-identity roles. Worker cloud-init and first bootstrap
completed; standby/witness and scale16000 data are not initialized.
The separate Private Link deployment passed validation/creation-only preview
but failed in HorizonDB's connection-proxy operation with InternalServerError.
The endpoint is Failed, the Horizon connection remains Pending and NIC rw/ro
DNS names are empty. One documented new-API approval request returned no body;
readback still Pending. Never replay the foundation/allocation/endpoint or
approval blindly or invent DNS records. Public worker routing was subsequently
explicitly approved and verified as described below, not used as a fallback.
See the current [deployment plan](.azure/deployment-plan.md) for exact operation
and provider tracking IDs. The app has no published code yet and retains its
approved /24 allowlist, default Deny and SCM inheritance; current shell access
returns403. The full demo is not ready. A complete reusable deployment skill is
an explicitly requested follow-up once the remaining stages are proven.

**Korea routing revision:** the user explicitly removed the Private Link
requirement and chose the existing Allow Azure services rule. Korea alone now
permits the exact observed certificate-valid public writer
`rw.abe083572f11.koreacentral.horizondb.azure.com`, resolving exclusively to
global addresses, with `sslmode=verify-full`. No IP pinning, guessed DNS,
general-internet firewall rule or automatic public fallback. Central/Japan and
self-host PostgreSQL retain their private-route checks. Inventory/readiness and
saved disclosure identify Korea Horizon routing as public Azure-services,
never private. The rule allows Azure-origin access beyond this subscription;
database authentication remains mandatory. Failed Private Link resources are
left in place, not implicitly deleted. This revision is now deployed to the
three Korea agents after a365-test release build. A read-only connection from
the actual Horizon worker verified the canonical public writer, PostgreSQL17.11
and full TLS verification. Evidence is retained in control Blob
`bootstrap/public-sql-proof.json`. No bootstrap, seed or benchmark ran during
that routing-verification stage.

**Korea first bootstrap completed:** the original maintenance operation
`565014af-5d28-47ee-afe0-03b86888ee53` completed successfully on all three
agents. Refreshing the database VM's PGDG metadata allowed its existing retry
to finish; no bootstrap replay or disk reformat. The source now refreshes
metadata before exact package installation for future builds.
Subsequent read-only SQL from both actual workers verified `caldova_bank`,
PostgreSQL17.11, verified client TLS and zero accounts. Both have identical
native pgbench17.11 binary/workload hashes and libpq180006. This is successful
fresh schema setup, not initialized scale16000 or measured TPS.
**Korea HA infrastructure deployed:** the zone2 E8ds_v5 standby, zone3 D2s_v5
witness, matching1024GiB/10000IOPS/600MBps PremiumV2 disk and private load
balancer at10.42.1.10 now exist. Actual hardware/storage/frontend and both
backend members were verified. The existing backend-only template completed
membership omitted by the LB parent deployment; no foundation replay.
Original infrastructure exclusion leases were released and read back unlocked.
**Korea database HA is now live verified:** strict synchronous streaming across
zones1/2, three healthy authenticated voters and all four PostgreSQL durability
settings on after the approved restart. Exact empty data and physical system
identifier were preserved on primary/standby. Private DNS now uses10.42.1.10;
both actual workers verified PG17.11 writers with full TLS and identical native
pgbench binary/libpq/workload hashes. Original activation exclusions were
released and independently read back unlocked. This completes phase4, not
benchmark readiness: data initialization and independent TPS remain next,
with dashboard publication after the comparison is proven.

**Korea first data load is running:** original durable maintenance
`31957e91-034c-415f-8c08-4c6e5c4d0c5d` initializes scale16000
(1.6 billion accounts per target) through native pgbench on both workers.
Both workers acknowledged `working` with native initialization progress.
Only the independently verified empty benchmark tables were selected;
this is not a TPS run. Observe this exact operation, never resubmit/reset
partial data. Readiness remains blocked until exact counts, profile/hashes
and post-load HA are verified on both sides. The load runs under the existing
durable worker services and does not depend on an open CLI or dashboard.

**Restart requested with the new API (2026-10-25).** The earlier attempt was
cancelled and its Japan resource group and active resources deleted. The user
then explicitly authorized rebuilding Japan with `2026-10-01-preview`.
Central US remains unchanged. The original purge-protected vault
`cdb-jpe-bobward` remains soft-deleted, with scheduled purge on 2027-01-23.
The renewed build uses independent vault `cdb-jpe2-bobward`; no purge/recovery.

Any future Japan build must use the
[HorizonDB 2026-10-01-preview API](https://github.com/Azure/azure-rest-api-specs/tree/main/specification/horizondb/resource-manager/Microsoft.HorizonDb/HorizonDb/preview/2026-10-01-preview),
including creation. Its cluster, compute-pool and password-authentication
contracts are separate. Japan allocation uses
[japan-horizon.bicep](infra/japan-horizon.bicep), with Intel generation1/eight
cores per node, two nodes and ZoneRedundant HA. The old Central allocation
template is preserved and must not be used for Japan. Actual pool allocation
completed Ready/Succeeded with its writer in zone3 and standby in zone1.
The user approved matching Japan's VM placement to these observed zones:
primary and workers3, standby1, quorum witness2. Central remains1/2/3.
The new API does not expose writable node zones.
Local tests/compilation do not establish regional allocation or app readiness.

Japan East was planned as a separate build, not a move or replacement of Central US.
The explicit [environment manifest](environments/japaneast.json) selects
`caldovabank-jpe-rg`, independent vault/storage and cluster `caldova-bank-jpe`,
the same database/worker sizes and Premium v3 (`P1v3`) dashboard hosting.
Cost is not a sizing constraint. Shared templates retain all Central US defaults.

`BANK_ENVIRONMENT=japaneast` selects the explicit runtime scope. Foreign ARM
resources, vaults and control storage are rejected rather than silently using
Central US. Database reset/reinitialization confirmation becomes
`caldovabank-jpe-rg/caldova_bank`. Legacy lifecycle/recovery scripts remain
Central US only and must not be used for Japan.

The first-stage controller is deliberately gated:

```powershell
Set-Location .\caldovabank
.\.venv\Scripts\python.exe -m tools.japan inspect
.\.venv\Scripts\python.exe -m tools.japan validate-bootstrap
# Only after deployment approval and azure-validate/azure-deploy handoff:
.\.venv\Scripts\python.exe -m tools.japan provision-bootstrap --approve
.\.venv\Scripts\python.exe -m tools.japan allocate --approve
```

Bootstrap creates only the new regional group, RBAC-enabled/purge-protected
vault and operator secret access. Allocation uses a secure vault reference,
checks absence of existing clusters and independently validates/previews the
new Horizon cluster, two-node pool, password authentication and firewall;
never replay an interrupted allocation. Requested pool HA must be live-verified;
it does not establish application readiness or authorize a benchmark. Subsequent private
network/foundation, exact-version bootstrap, data initialization and HA
activation need their own verified stages. See the current
[deployment plan](.azure/deployment-plan.md) for actual progress.

The next creation-only foundation stage is separate from the legacy Central US
scripts:

```powershell
.\.venv\Scripts\python.exe -m tools.japan_foundation validate
# Only after the foundation validation/deployment handoff:
.\.venv\Scripts\python.exe -m tools.japan_foundation provision --approve
```

It requires an actually healthy Japan Intel eight-core zone-3 writer and zone-1
standby in the new API's node inventory, verifies
release source/archive hashes, reuses only the approved operator's public SSH
key from ARM metadata, and binds provider validation/what-if to exact source and
parameters. It refuses an existing or previously attempted foundation rather
than replaying templates over policy-managed VM identities. Credentials are
generated or retained only in the Japan vault; no values are exported.
The new foundation selects Premium v3, matching disk performance and private
workers. `publish --approve` can publish a missing content-addressed worker
archive after a successful foundation; it does not restart agents, initialize
data, publish dashboard code or start a benchmark.

**Multi-zone HA activated and verified (2026-10-25).** Existing datasets and
PG/pgbench17.11 are preserved. Each database now has an eight-core primary and
eight-core standby in zones1/2. PostgreSQL uses strict synchronous Patroni
replication and three authenticated quorum voters, with its witness in zone3.
PostgreSQL `full_page_writes=on`; HorizonDB retains its service-specific off
setting. This supersedes the earlier no-standby requirement and VM durability
exception.
See the [migration plan](.azure/deployment-plan.md).

**Live HA evidence:** zone2 `caldova-database-standby`
has the same Xeon8573C/eight cores as the original primary, with a matching
1024GiB/10000IOPS/600MB/s Premium SSD v2 disk. Zone3 `caldova-quorum`,
private rules and the internal primary LB are active. Physical clone and exact
population/history/sample/system-identifier checks passed. The existing private
TLS hostname now routes through the LB at10.42.1.10. Both workers and the actual
dashboard API pass HA-v3 readiness; independent `00-preflight.ps1 -RequireReady`
passed. Original benchmark exclusions were released and verified unlocked.
No benchmark, reset or destructive failover test was performed during activation.

HorizonDB's zone2 standby is healthy, although its ARM wrapper deployment
`caldova-horizon-ha` remains Failed because the provider returned empty/invalid
content after creating the replica. Do not replay replica creation. Dashboard
OneDeploy also failed; after that outcome was settled, standard ZIP deployment
`f49e2c32-98d6-4dc0-8372-261212c0f8ab` completed RuntimeSuccessful and live
HTTP verification passed.

The additive infrastructure workflow below is historical provisioning guidance,
not a command to replay against the now-active topology:

```powershell
.\caldovabank\scripts\06-ha.ps1 -Phase Inspect
.\caldovabank\scripts\06-ha.ps1 -Phase Validate
# Only after azure-validate/azure-deploy handoff and approved execution:
.\caldovabank\scripts\06-ha.ps1 -Phase Provision -Target Foundation -Approve
# Defer until the PostgreSQL migration is ready for paired HA activation:
.\caldovabank\scripts\06-ha.ps1 -Phase Provision -Target Horizon -Approve
```

Inspect is read-only. Validate compiles the two scoped templates, performs
provider-level ARM validation and saves what-if evidence, refusing modification
or deletion. Provision accepts only the exact fresh validated templates and
adds only the selected target: Foundation creates OS-only standby/witness VMs,
a matching standby disk, narrow private NSG rules and an internal primary-routing
LB; Horizon adds the HorizonDB zone-2 Read replica. Foundation is the default,
so preparation does not prematurely invalidate the existing paired topology.
It never replays the original allocation/foundation, changes DNS, formats data,
copies PostgreSQL or claims HA readiness. All application HA gates remain
unchanged during infrastructure preparation; the completed activation applies
the separate HA runtime checks.
The PostgreSQL witness supplies quorum, not another durable database copy:
strict synchronous writes with two data nodes must wait if the standby is lost.

### Approved HA activation

After the foundation stage, the user explicitly approved completing activation.
The original activation entry point is shown for reference, not replay:

```powershell
Set-Location .\caldovabank
.\.venv\Scripts\python.exe -m tools.ha_activate --approve
```

Activation is complete; do not rerun bootstrap or either recovery flag.
For a separately approved fresh activation, run only after a fresh full build and completed azure-validate/azure-deploy
handoff for the activation stage. It adopts the existing primary, physically
clones only onto the new standby, configures three mutual-TLS quorum voters,
and requires actual synchronous streaming before routing/paired HA activation.
The dataset is not reset. Before/after history, sample balances, exact copied
population counts and physical system identifier are retained in control storage.

During the controlled maintenance window, durable leases exclude all benchmark
and reset activity. Incomplete/unknown outcomes retain the exclusion leases:
inspect the private activation state and remote operation before resuming;
never break/replay automatically. For an inspected failure specifically between
primary adoption and standby startup, `--resume-after-primary-adoption` renews
the original lease IDs, preserves and rechecks the original data baseline,
refreshes the validated package and proceeds without replaying primary adoption.
It must not be used for unknown remote outcomes or later-stage failures.
For an inspected Horizon-create failure after saved exact-count verification,
`--resume-after-data-verification` checks that preserved proof, original
baseline, original leases and current synchronous health before proceeding.
It does not repeat the database copy, primary adoption/restart or count scans.
Private keys/passwords stay in per-node Key
Vault bundles and owner-restricted VM files, never command arguments or logs.
HorizonDB is changed only by adding its approved zone2 child replica.

The explicit `COMPARISON_TOPOLOGY=multi-zone-ha` runtime gate expects HA protocol
v3, one healthy cross-zone standby on each target, strict synchronous PostgreSQL
streaming and three healthy quorum voters. It requires PostgreSQL full-page
writes on while retaining HorizonDB's service-specific off setting. It does
not assume storage architectures are identical. Strict two-data-node PostgreSQL
can promote its standby, but writes wait until a synchronous peer is available;
the witness supplies consensus, not another durable database copy.

**Preserved fallback:** Orcas PM / `caldovabank-probe-rg` / `caldova-bank`
remains Succeeded/eight cores and was not deleted or modified. Both database
clusters are currently provisioned. The earlier demo8 instance remains deleted.

**Stock-workload release deployed; larger initialization completed and readiness verified.**
Durable operation `2223aabe-8501-495d-9972-de9f022016e7` completed successfully
on both targets, with exact initialization row counts verified before recording
profiles. Both report scale 16,000 / 1.6 billion accounts and matched stock-script
hashes. Actual database sizes: VM 250,889,647,795 bytes; HorizonDB
250,889,527,296 bytes (about 251 GB each).

### Higher-concurrency direct HA comparison (2026-10-25)

The user approved one128-client/64-thread five-minute run after the64-client
baseline, collecting resource metrics without changing server settings:

```text
pgbench -c128 -j64 -T300 -P15 --no-vacuum
```

Test `d63dd12a-5445-4e06-a44b-ff11459800e9` completed:

| Target | 64-client TPS | 128-client TPS | TPS change | Average latency, 64 -> 128 |
| --- | ---: | ---: | ---: | ---: |
| PostgreSQL HA | 3,338.16 | 3,410.80 | +2.18% | 19.170 -> 37.520 ms |
| HorizonDB HA | 7,021.10 | 7,474.69 | +6.46% | 9.114 -> 17.121 ms |

Verified commits/history increases:1021601 and2220251 respectively. Both
native exits0/errors0/unknown0, twenty15-second intervals, and exact stock
history reconciliation. Launch skew2.078ms; twelve sampled in-run plus
before/after HA checks passed. Original exclusions were released and unlocked.
No restart, separate warm-up, reset, manual vacuum, additional PGOPTIONS or
server-setting changes. Raw proof and both64/128 resource metric captures are
retained in control `direct-tests/d63dd12a-5445-4e06-a44b-ff11459800e9/`.

Connection gates observed PostgreSQL max180/reserved3/existing9/available168;
Horizon max1024/reserved15/existing18/available991. Both exceeded128 clients
plus8 spare. Do not jump to256 without separately reviewing/changing limits.

Worker whole-run average CPU busy was10.87%/22.51% on eight logical CPUs;
native pgbench used7.17%/15.00% of total machine CPU respectively. These
do not establish absence of every per-thread bottleneck.
Existing Azure Monitor complete-minute samples showed primary PostgreSQL
disk queue mean25.16->49.55 and latency2.91->5.27ms, with100% data-disk IOPS
consumption in some samples in both runs. Available primary CPU samples were
about27% on PostgreSQL and72% on HorizonDB, whose observed CPU maximum reached
98.65%. Metric coverage is3-4 complete-minute samples, not a full-run trace.
These observations support investigating storage/commit-path pressure before
adding clients; they do not prove a specific replication/checkpoint cause.
Horizon wait-type samples were captured, but no PostgreSQL in-run SQL probes
or configuration/instrumentation changes were added.

Concurrency doubled while throughput changed little and latency almost doubled.
These are single passes, not statistically established scaling gains. Approval
is exhausted; no further benchmark or application run is authorized.

### 64-client video-parameter direct HA comparison (2026-10-25)

The user confirmed the same visible command for both targets and explicitly
approved executing it on the running instances, without restart or separate
warm-up:

```text
pgbench -c64 -j64 -T300 -P15 --no-vacuum
```

Test `4446d6af-dae9-4508-9154-83ddc51f9205` completed on the original workers,
bypassing the dashboard/app run path. No additional command flags or PGOPTIONS
were added; connection details used existing private verified TLS and credentials.
Native output confirmed the default built-in TPC-B-like workload, simple protocol
and actual scale16000.

| Target | Native TPS | Verified commits/history increase | Average latency |
| --- | ---: | ---: | ---: |
| PostgreSQL HA | 3,338.159723 | 1,000,959 | 19.170 ms |
| HorizonDB HA | 7,021.104828 | 2,094,676 | 9.114 ms |

HorizonDB delivered2.1033x the native final TPS in this run. Both exits0,
errors0, unknown0; exact history deltas matched commits. Each raw output contains
twenty15-second progress intervals. Process launch skew was2.391ms; initial
connection times301.211ms/1696.829ms are excluded from native final TPS.
Before/after and all twelve sampled in-run HA checks passed; both original
exclusion leases were released and verified unlocked.
Raw output/configuration/results are retained at
`control/direct-tests/4446d6af-dae9-4508-9154-83ddc51f9205/`.

PostgreSQL's first interval was4391.6TPS, then approximately3000-3358TPS;
HorizonDB's first interval was2516.3TPS, then approximately6799-8200TPS.
These are measured observations, not proof of a cache/checkpoint/replication
cause. Existing caches and prior workload history were retained, not controlled
cold starts. No configuration, reset, manual vacuum or failover was performed.
This completes only the approved run; no repeat or application run is authorized.

### Earlier direct HA diagnostic (2026-10-25)

After activation, the user separately approved a direct native pgbench check
without the dashboard/application run path:64 clients/64 jobs,30 seconds,
no warm-up, stock scale16000, matching17.11 binaries and script hashes.
Test `8f6781ca-c0cc-4b8d-ac31-53a1ba3f3add` completed:

| Target | Native TPS | Verified commits/history increase | Average latency |
| --- | ---: | ---: | ---: |
| PostgreSQL HA | 8,530.102534 | 253,824 | 7.494 ms |
| HorizonDB HA | 4,818.127700 | 136,482 | 13.266 ms |

Both native processes exited0, with zero failed/unknown transactions and exact
history reconciliation. Launch skew was about0.5ms; initial connection times
were294.206ms and1734.512ms respectively and are excluded from native final TPS.
Fresh before/after inventories pass HA-v3 readiness. Strict synchronous streaming
and three PostgreSQL voters remain healthy; original exclusions were released
and verified unlocked. Raw output/configuration/results are retained at
`control/direct-tests/8f6781ca-c0cc-4b8d-ac31-53a1ba3f3add/`.

HorizonDB interval TPS ramped from36.2(first5s) to7358.4(last5s), with intermediate
647.4/5637.4/5978.8/7627.8. This short no-warm-up diagnostic is not a steady-state
performance claim, nor does it prove the cause of that ramp. A longer comparison
with excluded warm-up needs separate approval. No additional run is authorized.
An earlier preparation attempt failed before either native process started:
the temporary harness omitted normal `bootstrap/network.json` endpoint lookup.
It was corrected without changing deployed configuration or replaying writes.

### Historical single-primary direct test

A user-requested **direct native CLI test**, bypassing the app's run path,
completed as `354527ac-18a2-407c-99f2-ba1826320546`: 64 clients/64 jobs,
30 seconds, no warm-up, stock scale 16,000. VM: 8,706.028631 TPS,
258,877 verified commits, 7.345 ms average. HorizonDB: 10,718.487870 TPS,
303,890 verified commits, 5.965 ms average. Both exit 0 with zero failed/unknown
transactions and exact before/after stock-history equality. Native output is
retained under `direct-tests/<id>/` in control storage. Exclusive control leases
were released after both commands completed. This short test is not a full
five-minute benchmark or a claim of maximum throughput.
These are historical single-primary results, not measurements of the current HA
topology.
The previously verified tagged workload used PostgreSQL **17.11** (`170011`)
and ten million accounts per database. The user subsequently approved replacing
only the isolated benchmark tables with stock pgbench scale 16,000
(1.6 billion accounts per database), keeping existing infrastructure and versions.
No full benchmark is automatically authorized. Retain historical Blob results.
The user explicitly approved the app/SCM shared-egress allowlist
`4.255.188.0/24` and subsequently a temporary single-IP exception,
`66.169.187.67/32`, for external-browser access. All other sources remain denied.

**Current service-aware durability policy:** PostgreSQL reports
`full_page_writes=on`; HorizonDB reports `off` with its shared durable
storage/WAL architecture. Both retain `fsync=on` and `synchronous_commit=on`.
The earlier demo-only VM exception is removed; historical results keep their
original settings. The diagnostic and remaining service-guarantee follow-up
are tracked in
[BANK-001](docs/backlog.md#bank-001-resolve-the-full-page-write-durability-exception).

The earlier tagged-workload smoke `402a9b1f-73c3-460f-beea-247087b75836` completed with four
clients/native jobs per target, five seconds excluded warm-up, and `-T 15`.
Both native history counts exactly matched commits; zero failed or uncertain
transactions; estimated native measurement-start skew 0.178 seconds.
Both workers have the same pgbench 17.11 binary SHA-256 and libpq 18.6.
This is a small functional smoke,
not the full benchmark:

| Target | Verified commits/history rows | Measured TPS |
| --- | ---: | ---: |
| PostgreSQL VM | 13,136 | 877.7 |
| HorizonDB | 22,512 | 1,514.8 |

The stock release passed **208 tests**, one optional local database test
skipped, all 20 Node interaction tests, lint/syntax and five Bicep builds.
Initial seed-script execution now uses a parameterized psycopg ClientCursor
instead of splitting valid SQL at semicolons in comments.
Dashboard-only ARM validation passed; its structured preview changes only two
existing web-app configuration resources, preserving all VM/policy settings.
Python uses extracted prebuilt ZIP dependencies and explicit PYTHONPATH, not
unsupported Python run-from-package mounting or a deployment-time rebuild.

## Architecture and comparison

- Linux Python 3.12 App Service B1: FastAPI controls, Jinja HTML, plain CSS/JS.
  No frontend framework, CDN, ORM or per-transaction web request.
- Two identical Intel `Standard_D8ds_v5` worker VMs, eight vCPUs / nominal 32 GiB.
  Each runs native pgbench with 64 jobs for the default 64 sessions, matching
  the original video's client/thread counts (even on an eight-core worker).
  Pgbench owns persistent libpq connections; Python only handles control,
  progress parsing, inventory, maintenance and final history verification.
- Self-host PostgreSQL: two Intel `Standard_E8ds_v5` data nodes in zones1/2,
  eight vCPUs / 64 GiB each, each with persistent Premium SSD v2 LUN0
  (1,024 GiB / 10,000 IOPS / 600 MB/s, no cache). Strict synchronous Patroni
  replication; three mTLS quorum voters, including a zone3 D2s_v5 witness.
- HorizonDB: Intel eight-vCore / nominal 64-GiB primary and matching zone2
  standby sharing service-managed storage/WAL. Actual healthy replica
  enumeration, not the historical allocation flag, proves compute HA.
- **Different durability:** HorizonDB retains service-managed zone-redundant
  storage/WAL; self-host synchronously replicates between separate data disks.
  Equal cores do not mean identical hardware or durability. PostgreSQL
  full-page writes are on, HorizonDB off; both retain `fsync=on` and
  `synchronous_commit=on`. Losing the PostgreSQL synchronous peer blocks writes;
  a witness is not another data copy. Destructive failover/rejoin is untested.
- Approved workload subscription `AzureSQL_bobward` /
  `0efc44aa-c965-420f-aac4-fff305dbcc97`; group `caldovabank-rg`, workload
  region `centralus`. The existing credentials vault stays in the same
  subscription/group, `westus3`; it is not moved or recreated.
- Active HorizonDB name: `caldova-bank-database`; allocation deployment
  `caldova-bank-database-allocation`. Earlier failed/canceled attempts are
  historical; do not replay them. Orcas is preserved separately.
- Workers retain private database routing; no public VM IP/SSH/worker HTTP.
  At the user's explicit request, HorizonDB public access is Enabled with only
  the Allow Azure services rule (0.0.0.0 to 0.0.0.0), not a general internet
  range. This permits Azure-origin connections beyond this subscription;
  database authentication remains required. Disclose this security difference.

The original Python-threaded generator showed a common client ceiling: about
1.8 of eight worker cores busy, with most database sessions waiting on ClientRead.
The user approved replacing it with native pgbench. Both workers use
`--protocol=simple --max-tries=1 --no-vacuum`, identical seeds and scale, and the
native `--builtin=tpcb-like`. The binary's exported script is checked against
`workloads/tpcb-like.sql`. No Python transaction loop
is selected at runtime. Still measure worker/database utilization before claiming
either database is saturated or promising a winner.

Bootstrap extracts only the exact pgbench executable from the matching PGDG
server package and installs its missing system `libpq5` dependency; it does not
install or start a database server on either load worker. Readiness observes
the native version, binary hash and libpq version on both workers.

## Transaction and population

In one explicit database transaction:

1. Update account balance.
2. Read that account's balance.
3. Update teller total.
4. Update branch total.
5. Insert history.
6. Commit.

The schema uses `pgbench_accounts`, `pgbench_tellers`, `pgbench_branches`, and
`pgbench_history`: ordinary logged tables, stock column sizes/fillfactor, and
primary keys on the three population tables. A separate profile table records
schema/seed hashes; it is not part of the timed transaction. Stock history has
no run UUID/warmup columns or additional index. Uniform independent account,
teller and branch IDs; delta uniformly selected from -5000 through 5000.

Scale 16,000 means **1.6 billion accounts**, 160,000 tellers and 16,000 branches,
roughly the video's 200-GB data population, plus indexes and operational headroom.
Actual database bytes are recorded rather than assumed. Branch/teller
contention is intentional, as in the default pgbench banking pattern.

Dashboard defaults: 64 concurrent generated sessions and 64 native jobs **on each
database**, **Skip warm-up** checked, and 300 seconds of measurement.
Uncheck **Skip warm-up** to include 30 seconds of separately excluded warm-up on
both targets. CLI/API defaults remain 30 seconds; use
`03-run.ps1 -WarmupSeconds 0` to skip it from the script. Skipping does not
clear existing caches or guarantee a cold-cache test; preparation, synchronized
start and final history verification still apply. The saved configuration records
zero warm-up, and an active run cannot be changed.
These are not signed-in customers. The browser observes; closing it does not
stop the workers. Both targets use the same code, SQL, seed, scale and settings.

### Approved stock dataset replacement

Only after explicit destructive approval, while no run/maintenance is active:

```powershell
.\caldovabank\scripts\02-deploy.ps1 -Phase Reinitialize -Approve `
  -Rows 1600000000 -Confirmation caldovabank-rg/caldova_bank -TimeoutSeconds 25200
```

This drops/recreates only pgbench's four benchmark tables on both databases using
native `--initialize --init-steps=dtgvp --fillfactor=100 --scale=16000 --quiet`.
It invalidates the old profile first and records a new profile only after exact
account/teller/branch/history row-count verification. The bounded native process
is fenced by the maintenance lease, with six-hour initialization timeout.
Failure/interruption is explicit and is never automatically replayed.
It does not reset the database server, VM, credentials or retained Blob results.

The current VM has a 1-TiB persistent disk; a read-only check before replacement
observed 1,023,632,855,040 bytes available. HorizonDB storage grows automatically.
No storage expansion or new replica is authorized by this change.

### Differences from the original video

The user confirmed both visible commands as
`pgbench -c64 -j64 -T300 -P15 --no-vacuum`. The direct comparison above used
exactly those five flags, no separate warm-up and no restart. Native output
proved stock built-in transaction/schema and scale16000.
Both targets retain PostgreSQL/pgbench17.11, whereas the video used
PostgreSQL17.9 and pgbench14.22. Cross-zone HA is now active, including strict
synchronous Patroni on PostgreSQL. Our measured dataset is about251GB rather
than the video's stated200GB. We have not established the video's prior cache
state or complete server configuration.
The dashboard defaults to skipped warm-up and per-second progress; uncheck
**Skip warm-up** to include 30s excluded warm-up. Its run path is not the
direct five-flag reproduction. `--no-vacuum` preserves history between phases.
Exact history verification uses stock-table counts before and after each exclusive
phase, outside native timing; concurrent external writers would invalidate it.
This is a workload match, not an identical environment or promised TPS result.

Live TPS and average transaction latency come directly from pgbench's per-second
progress. No per-transaction Python callback, database polling counter, or
per-transaction log is added to the measured path. Cumulative commit totals stay
unavailable until the final native summary rather than being estimated.
Final TPS is pgbench's reported TPS excluding initial connection time.
Native measured elapsed time is commits / native TPS; the requested `-T` window
also includes the separately reported initial connection time.
The dashboard reports average latency, not an invented p95.
Measurement-start timestamps are estimates from the native progress clock plus
reported connection time; this timing source is retained with results.
Final history counts must exactly match reported commits. No replay after an
uncertain COMMIT, and no verified result for an uncertain outcome.

The dashboard shows observed core counts above the database columns and a
right-aligned HorizonDB gain column beside each metric. Percentage gains use
actual telemetry only: higher TPS/final committed totals or lower average latency/errors.
Ties, regressions, zero baselines, stale data and invalid comparisons do not
show a gain.

Exact `server_version_num` matching is mandatory. Bootstrap observes HorizonDB,
installs the exact matching PGDG server package on the VM, verifies it and holds
the server/client packages. Unavailable exact minor versions block deployment.

## Build and preflight

From `C:\bobpgdemos`:

```powershell
.\caldovabank\scripts\01-build.ps1
.\caldovabank\scripts\00-preflight.ps1
```

Requires Python 3.11+, PowerShell 7, Node, Azure CLI and Bicep. The folder-local
venv is restored only when tooling/dependencies are missing. Build runs pytest,
Ruff, Python/JS/PowerShell syntax checks, Bicep compilation and Linux cp312 ZIP
packaging. `-SkipPackage` validates without fresh deployment packages.
Do not deploy old ZIPs after source changes.

Preflight is Azure-read-only. It does not mint app sessions, provision, repair,
seed or reset. `-RequireReady` fails unless observed runtime checks pass.
Per-command CLI limit is 180 seconds, overall CLI budget 600 seconds. Orcas SKU
discovery was observed taking 104 seconds; shorter explicit limits still fail
closed and terminate only the owned subprocess tree.
Missing deployment is not an empty successful comparison.
The report separates `resourceGroupExists` from `foundationDeployed` / `deployed`
and `readyForBenchmark`. An existing group containing only HorizonDB is
undeployed application infrastructure, not a reason to skip VM quota checks.
Missing foundation permissions block Create, not normal operation of an already
deployed demo; runtime/auth/data readiness checks remain independent.

Local tests do not prove live Azure/PostgreSQL behavior. Optional local database
tests use `BANK_TEST_DSN`, accept loopback hosts only, and create/drop a uniquely
owned schema. If unset, that test is explicitly skipped.

## Approved phased deployment

Review [deployment plan](.azure/deployment-plan.md) and
[provider evidence](docs/provider-evidence.md). Validate before execution.
Each write phase requires `-Approve`; that switch is not approval by itself.

```powershell
# Allocation is already complete. Do NOT replay Allocate or recreate caldova-bank.
# Create preserves that cluster and the original credentials vault.

# infra/parameters.local.json: existing approved operator ID and SSH PUBLIC key,
# optionally dataDiskGiB/dataDiskIops/dataDiskMBps. No passwords/private keys.
.\caldovabank\scripts\02-deploy.ps1 -Phase Create -Approve `
  -ParametersFile C:\bobpgdemos\caldovabank\infra\parameters.local.json `
  -OperatorIpCidr '<approved-public-IPv4>/32'

# Only to recover the inspected original custom-role quota failure:
# add -ResumeFailedFoundation. Other failures remain blocked.
# Repair writes web configuration only. Existing VM cloud-init is preserved;
# current agent packages are refreshed
# through authenticated VM Run Command, without public SSH or VM recreation.

# Use the FQDN actually returned by the new cluster, never guess a suffix.
.\caldovabank\scripts\02-deploy.ps1 -Phase Bootstrap -Approve `
  -HorizonHost '<observed-primary-FQDN>'
.\caldovabank\scripts\02-deploy.ps1 -Phase Seed -Approve -Rows 10000000
.\caldovabank\scripts\02-deploy.ps1 -Phase Verify -Approve
```

The retained Allocate phase refuses an existing cluster before accessing
credentials. For a separately approved fresh allocation it reuses the original
vault and uses a Key Vault ARM parameter reference, not a plaintext password
file/argument. It never creates another vault. Existing secrets are not rotated:
`db-password`,
`horizon-db-password`, `db-tls-ca`, `db-tls-cert`, `db-tls-key`.
The demo CA/leaf support verified TLS to `database.caldova.internal`; the leaf
expires after one year. Partial TLS bundles block automatic repair.
HorizonDB uses its service certificate and verified system CA trust.

HorizonDB database Entra authentication is unavailable for this subscription;
database passwords are retrieved by VM managed identities from Key Vault.
Managed identities still authenticate Blob/Key Vault/ARM access.
Allocation uses the successful portal request format with `createMode: Default`,
explicit `highAvailability.mode: Disabled` and `network.publicNetworkAccess:
Enabled`. It includes exactly one explicitly approved Allow Azure services rule.
Create/runtime verify Enabled public access and exactly that rule, rejecting
additional IP rules or a general internet range. Intel hardware/memory are verified from
the allocated pool and regional capabilities, not inferred from omitted fields.
Private Link group/zone/FQDN come from service metadata.

Allocate can take significant time. Do not replay it over an existing cluster:
inspect ARM deployment/resource state first. Regional capabilities are not
quota/allocation proof. Create requires an actually healthy single primary.
Bootstrap/Seed are durable commands and may outlive the waiting shell.
Never replay interrupted seeding or automatically reset data.

## Open, run, cancel

```powershell
.\caldovabank\scripts\05-open.ps1
.\caldovabank\scripts\03-run.ps1 -Wait
# Small real paired smoke, after readiness passes:
.\caldovabank\scripts\03-run.ps1 -Clients 4 -Threads 4 `
  -WarmupSeconds 5 -DurationSeconds 15 -Wait
.\caldovabank\scripts\04-stop.ps1 -RunId '<actual-run-UUID>' -Wait
```

`05-open` verifies the deployed IP restrictions and app health, then opens the
dashboard directly. No login code, session, custom role, Entra registration or
client secret is required. App Service restricts both dashboard and deployment
SCM to the explicitly approved shared-egress `4.255.188.0/24` plus the
user-approved temporary browser IP `66.169.187.67/32`, with default Deny.
Anyone sharing an allowed public address can operate the demo. A single public IPv4 `/32` is
also supported when explicitly selected. Changing networks requires
an explicit allowlist update; scripts never open access automatically.
All mutations require the exact deployed Origin and `X-Caldova-Control: 1`;
cross-site browser requests are rejected. `APP_ACCESS_MODE=ip-restricted`
is required or the application fails closed. Azure CLI still uses the approved
operator for deployment and Blob operations; managed identities access the
private control/package containers and credentials vault.
Unused auth containers/grants from the partial attempt are left untouched,
not used by the app, and are not prerequisites for operation.

Dashboard: compact business steps use 40% of desktop width, performance uses
60% with larger numbers/chart. Architecture and technical details are collapsed.
Actual metrics appear on the right, with both TPS lines overlaid
on the same zero-based scale. Banking icons represent account, balance, teller,
branch, receipt and posted commit. A gentle illustrative pulse follows each step
for three seconds, then pauses six seconds before repeating (24 seconds total).
It stops outside measurement or on stale telemetry and respects reduced motion.
It never represents individual transaction timing or TPS.
Missing/stale telemetry stays explicit.
Green percentage badges show HorizonDB improvements relative to PostgreSQL:
increases for TPS/committed totals, reductions for average latency/errors. Three times the
TPS is +200%, not +300%. No badge for ties, regressions, zero baselines or
stale/invalid comparisons.
Warmup, measurement, verification, cancellation and failure remain distinct.
No preselected winner or fixed ratio in live results.

Cancellation stops the owned run, **not Azure billing or resources**.
Final completion requires both workers' history verification and start skew
at most two seconds. Raw backend summaries, samples and manifests stay in Blob.

## Explicit data reset

Only after separate destructive approval, with no active run:

```powershell
.\caldovabank\scripts\99-reset.ps1 -Approve `
  -Confirmation 'caldovabank-rg/caldova_bank'
```

This truncates only isolated benchmark tables on both targets. Run archives
remain. Explicit Seed is required afterward. No other demo/database is in scope.
See [durable protocol](docs/protocol.md) for ownership, cancellation and recovery.
