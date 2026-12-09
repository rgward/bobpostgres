# HorizonDB HammerDB TPC-C (TPROC-C)

## Recorded full-scale test result

![New Orders per Minute: 462,650](https://img.shields.io/badge/NOPM-462%2C650-0078D4?style=for-the-badge)
![PostgreSQL Transactions per Minute: 1,064,274](https://img.shields.io/badge/PostgreSQL_TPM-1%2C064%2C274-00875A?style=for-the-badge)
![Successful virtual users: 513 of 513](https://img.shields.io/badge/Virtual_users-513_of_513-8250DF?style=for-the-badge)

**95,000 warehouses. 512 workload users. 45 measured minutes.**

The following is a historical HorizonDB result from **November 29, 2026**,
transcribed from the retained run summary and captured HammerDB result line.
It is not a new run or an end-to-end validation of the generalized scripts in
this package.

> [!IMPORTANT]
> One recorded run, not a repeated-run average or a performance guarantee.
> These figures are HammerDB NOPM and PostgreSQL TPM, **not audited TPC-C tpmC**.
> Original client logs and Azure Monitor history are no longer available.

### Outcome

| Measure | Recorded result |
| --- | --- |
| New Orders per Minute (NOPM) | **462,650** |
| PostgreSQL Transactions per Minute (TPM) | **1,064,274** |
| Successful virtual users | **513 of 513** |

The retained native result line is:

```text
TEST RESULT : System achieved 462650 NOPM from 1064274 PostgreSQL TPM
```

NOPM counts new orders per minute; TPM is the PostgreSQL driver's reported
transaction rate. Neither figure is an audited TPC-C `tpmC` result.

### Test conditions

| Setting | Recorded value |
| --- | --- |
| Region | Central US |
| Database engine | PostgreSQL 17.11, Azure HorizonDB build `532bbf654b7` |
| Database compute and HA | 64 provisioned vCores, two zone-redundant nodes |
| Client VM size | `Standard_D64ds_v5` |
| Benchmark tool | HammerDB 6.1.1, native PostgreSQL TPC-C timed driver |
| Dataset | 95,000 warehouses; all warehouses enabled |
| Concurrency | 512 workload virtual users plus one monitor |
| Timing | 15-minute ramp-up, followed by 45 measured minutes |
| Measured window | November 29, 2026, 19:33:00-20:18:00 UTC |
| Keying and thinking time | Disabled |

### Evidence and reproducibility limits

- This is one recorded run, not a repeated-run average or a performance
  guarantee for another deployment.
- The original resources were deleted on November 30, 2026. The retained
  summary and captured output preserve the reported figures, but the original
  client logs and Azure Monitor history are no longer available for a fresh
  audit.
- The historical client workflow differs from this PowerShell-only package.
  Its result does not establish that the current published procedure has been
  tested from a clean deployment.
- The historical run explicitly waived a missing Defender agentless
  assessment. This is not evidence that all current client-readiness gates
  were satisfied.
- No CPU, I/O, or latency claims are made here. The monitoring limitations
  documented below still apply to this package.

## Workflow overview

This package contains a Windows-only HammerDB 6.1.1 TPC-C workflow, plus
scripts to provision a reference HorizonDB cluster and its private Windows
benchmark client. The reference profile is PostgreSQL 17, Intel Generation 1,
64 provisioned vCores, two zone-redundant nodes, and a Windows Server 2025
`Standard_D64ds_v5` client placed in the observed read-write node's zone.

The full profile is 95,000 warehouses, 64 load users, 512 benchmark users,
15-minute ramp-up and 45-minute measurement. Each phase has one additional
HammerDB monitor user. These are
HammerDB workload settings, not a claim of audited TPC-C compliance.

## How the package works

You run every command from **this folder** on your own Windows workstation in
PowerShell 7. The workstation uses Azure CLI, Azure Resource Manager, and Azure
VM Run Command to drive the benchmark client. You do not need RDP, Bastion, or a
public IP on the client. HammerDB itself runs on the client VM under the
built-in Windows PowerShell 5.1, in a detached process that keeps running if you
close your terminal.

| Path | Purpose |
| --- | --- |
| `horizondbperf\deploy-centralus-windows.ps1` | Plans, deploys, and verifies the cluster, private network, and Windows client |
| `horizondbperf\create-horizondb-cluster.ps1` | Cluster-only create/verify, called by the deployment script |
| `horizondbperf\infra\` | Client Bicep template and client bootstrap/TLS scripts |
| `horizondbperf\create-centralus-tpcc-database.ps1` | Creates the empty `tpcc` database |
| `horizondbperf\hammerdb\windows\start-workflow.ps1` | Launcher for `Plan`, `Preflight`, `Load`, `Benchmark`, and `Status` |
| `horizondbperf\*.tcl`, `horizondbperf\hammerdb\windows\workflow.ps1` | HammerDB load/benchmark scripts and the client-side runtime |
| `tools\benchmark-client\` | Required client patch workflow and its launch gate |
| `horizondbperf\tests\`, `*.Tests.ps1`, `launcher-tests.ps1` | Offline tests; no Azure access needed |

On the client, each run's private files are under
`C:\ProgramData\HorizonDBHammerDB\<target-slug>` (`state`, `logs`, and a
HammerDB runtime copy). Workstation-side patch records are written to
`tools\benchmark-client\.private-records`. Both are excluded from Git.

## Important limitations

- The deployment script is a **reference Central US profile**, not a general
  Azure architecture generator. Check regional HorizonDB capability, VM
  availability, quota, policy, and private networking before use.
- There is no cost estimate in this package. The 64-vCore database, large
  Windows VM and disk, private endpoint, NAT gateway/public IP, backups, and
  Defender for Servers Plan 2 can incur substantial ongoing charges. Estimate
  and approve the exact resources before deployment.
- Deployment enables Defender for Servers Plan 2 and its agentless assessment
  setting at **subscription scope**. Review that change and its cost first.
- The timed runner does **not** collect database-node or client CPU/I/O metrics.
  Benchmarking is blocked unless `-AcceptMonitoringLimitations` is explicitly
  supplied. That switch records acceptance of this gap; it does not collect
  metrics. Do not present an unmonitored run as a fully instrumented benchmark.
- Apart from the sanitized historical result below, this package excludes raw
  run logs, credentials, private target profiles, patch records, and Azure
  deployment evidence.

## Prerequisites

- A Windows workstation with Git, PowerShell 7, and Azure CLI signed in to the
  intended subscription (`az login`, then `az account set`).
- Azure Bicep support through Azure CLI.
- Pester 5 if you run the offline tests.
- A subscription permitted to create HorizonDB, networking, Windows VM, and
  security resources; the required providers must already be registered.
- An estimate and approval for all billable resources and subscription-level
  Defender changes.
- HammerDB 6.1.1 and PostgreSQL 17 client packages are downloaded by the
  Windows-client bootstrap. Their pinned hashes/signatures are checked.
- No Python on the benchmark client. Its workflow uses built-in Windows
  PowerShell 5.1.

The scripts do not register providers, open database firewall rules, enable
public database access, install packages locally, reset data, or retry failed
operations automatically.

## 1. Review the deployment plan

From a clone of this repository, change to this folder and set a resource-owner
tag value that is meaningful in your environment:

```powershell
Set-Location <path-to-clone>\benchmarks\horizondb\tproc-c
$subscription = '<your-subscription-guid>'
$ownerTag = '<your-owner-tag-value>'

pwsh -NoProfile -File .\horizondbperf\deploy-centralus-windows.ps1 `
    -Action Plan -SubscriptionId $subscription -OwnerTagValue $ownerTag
```

`Plan` is local-only. Review the selected subscription, resource group, cluster,
region, client VM size, private endpoint, NAT resources, and Defender settings.
Check current pricing and quota separately; plan output is not a cost estimate
or a capacity reservation.

The defaults are resource group `horizondb-tpcc-rg`, cluster `horizondb-tpcc`,
region `centralus`, cluster administrator `tpccadmin`, client administrator
`hdbadmin`, and name prefix `hdb-tpcc` (client VM `hdb-tpcc-client`, private
endpoint `hdb-tpcc-pe`). Override them with `-ResourceGroup`, `-ClusterName`,
`-Location`, `-AdministratorLogin`, `-ClientAdministratorLogin`, and
`-NamePrefix`. Pass the same values to every later command, including `Verify`
and the database script.

## 2. Provision the HorizonDB cluster and client

Only after you approve the exact cost and resource scope:

```powershell
pwsh -NoProfile -File .\horizondbperf\deploy-centralus-windows.ps1 `
    -Action Deploy -SubscriptionId $subscription -OwnerTagValue $ownerTag `
    -ApproveAzureChanges
```

The script prompts securely for new cluster and Windows administrator
passwords. It creates a new cluster if absent, or verifies a matching existing
cluster. It then refuses to redeploy client resources if the selected network
prefix or HorizonDB private DNS zone already exists.

The deployment uses private database access, a private endpoint and DNS, and a
Windows VM NIC without a public IP; the NAT public IP is for outbound setup
traffic only. It installs HammerDB 6.1.1 and PostgreSQL 17 client tools, checks
the native Pgtcl package, discovers the service-returned read-write endpoint,
and creates a CA bundle on the client after validating the TLS certificate
chain against Windows trust. It also runs the required client patch workflow,
which can install updates, remove Python, and reboot the VM.

No database, schema, workload data, or benchmark is created or run by this
deployment. A failed stage leaves resources in place for inspection; do not
blindly rerun it. Use read-only verification:

```powershell
pwsh -NoProfile -File .\horizondbperf\deploy-centralus-windows.ps1 `
    -Action Verify -SubscriptionId $subscription -OwnerTagValue $ownerTag
```

Confirm both database replicas show `Succeeded` in the Azure portal. `Verify`
returns the observed read-write zone as `cluster.primary_zone`. Read the
service-returned endpoint FQDN and the private endpoint IP; do not construct a
hostname or assume a zone:

```powershell
$rg = 'horizondb-tpcc-rg'
$clusterId = "/subscriptions/$subscription/resourceGroups/$rg/providers/Microsoft.HorizonDB/clusters/horizondb-tpcc"
$endpoints = az rest --method get `
    --url "https://management.azure.com$clusterId/endpoints?api-version=2026-10-01-preview" |
    ConvertFrom-Json
$endpoints.value |
    Where-Object { $_.properties.scope -eq 'Cluster' -and $_.properties.role -eq 'ReadWrite' } |
    ForEach-Object { $_.properties.fullyQualifiedDomainName }

$nicId = az network private-endpoint show --subscription $subscription `
    --resource-group $rg --name hdb-tpcc-pe --query 'networkInterfaces[0].id' -o tsv
az network nic show --ids $nicId --query 'ipConfigurations[0].privateIPAddress' -o tsv
```

`Verify` checks the guest's persistent `client-ready.json` marker and reruns the
local Pgtcl package check. It does not depend on the completed installer
Run Command record, which client patching may remove while disabling hotpatching.

## 3. Create only the empty workload database

This is a separate, explicitly gated action. It creates only the empty
`tpcc` database for the full profile, and verifies
it has no user tables. It does not load data:

```powershell
pwsh -NoProfile -File .\horizondbperf\create-centralus-tpcc-database.ps1 `
    -Action Plan -SubscriptionId $subscription -OwnerTagValue $ownerTag `
    -DatabaseName tpcc
```

Review the plan, then explicitly approve the empty database creation:

```powershell
pwsh -NoProfile -File .\horizondbperf\create-centralus-tpcc-database.ps1 `
    -Action Create -SubscriptionId $subscription -OwnerTagValue $ownerTag `
    -DatabaseName tpcc -ApproveDatabaseCreation
```

The script uses the discovered endpoint, private endpoint IP, and CA bundle with
`sslmode=verify-full`. It refuses to proceed if the database contains user
tables. It does not reset or repair an existing database.

## 4. Configure and run the full load

Save this full-scale profile as
`horizondbperf\hammerdb\windows\tpcc.private.json`, a private file ignored by Git:

```json
{
  "owner": "REPLACE-WITH-OWNER-TAG-VALUE",
  "subscription_id": "REPLACE-WITH-SUBSCRIPTION-GUID",
  "resource_group": "horizondb-tpcc-rg",
  "cluster_name": "horizondb-tpcc",
  "client_vm_name": "hdb-tpcc-client",
  "network_prefix": "hdb-tpcc",
  "hostname": "REPLACE-WITH-ENDPOINTS-LIST-FQDN",
  "private_ip": "REPLACE-WITH-PRIVATE-ENDPOINT-IP",
  "administrator_login": "REPLACE-WITH-CLUSTER-ADMIN-LOGIN",
  "client_zone": "REPLACE-WITH-SERVICE-READ-WRITE-ZONE",
  "location": "REPLACE-WITH-AZURE-REGION",
  "run_id": "REPLACE-WITH-FRESH-RUN-ID",
  "ca_bundle": "C:\\hdbperf\\certs\\horizondb-trusted-ca.pem",
  "hammerdb_home": "C:\\HammerDB-6.1.1",
  "psql_exe": "C:\\Program Files\\PostgreSQL\\17\\bin\\psql.exe",
  "database_name": "tpcc",
  "warehouse_count": 95000,
  "load_vu_count": 64,
  "benchmark_vu_count": 512,
  "rampup_minutes": 15,
  "duration_minutes": 45
}
```

Fill in every `REPLACE-WITH-...` value and keep the rest consistent with your
deployment:

| Field | Value |
| --- | --- |
| `owner` | The `-OwnerTagValue` used for deployment |
| `subscription_id` | Your subscription GUID |
| `resource_group`, `cluster_name` | Deployment `-ResourceGroup` and `-ClusterName` |
| `client_vm_name`, `network_prefix` | `<NamePrefix>-client` and `<NamePrefix>` |
| `hostname` | Endpoint FQDN from step 2 |
| `private_ip` | Private endpoint IP from step 2 |
| `administrator_login` | Deployment `-AdministratorLogin` (default `tpccadmin`) |
| `client_zone` | `cluster.primary_zone` from `Verify` |
| `location` | Deployment `-Location` (default `centralus`) |
| `run_id` | A new ID for every attempt: lowercase letter, then up to 31 lowercase letters, digits, or hyphens |

The cluster/pool/VM resource IDs are derived and checked from those names. Keep
this file private; it must not contain a password, and unknown fields are
rejected. Leave `ca_bundle`, `hammerdb_home`, and `psql_exe` at the paths the
client bootstrap installs. Keep the full-scale workload settings together as
shown; do not change the fixed load user count.

Start with offline validation, then the read-only connectivity/TLS preflight:

```powershell
$launcher = '.\horizondbperf\hammerdb\windows\start-workflow.ps1'
$config = '.\horizondbperf\hammerdb\windows\tpcc.private.json'

pwsh -NoProfile -File $launcher -ConfigPath $config -Action Plan
pwsh -NoProfile -File $launcher -ConfigPath $config -Action Preflight
pwsh -NoProfile -File $launcher -ConfigPath $config -Action Status
```

Preflight prompts for the database password and verifies the exact cluster,
client VM, private endpoint, and Defender plan in Azure, then checks native
HammerDB `verify-full` TLS, the PostgreSQL version, and that the selected
database is absent or empty. It never loads or benchmarks. Preflight starts a
detached process, so confirm success with `Status`: the `phase` must be
`preflight-succeeded-no-data-writes`.

For a load, use a **new private profile and fresh `run_id`**. Load and
Benchmark also require a [recent clean client patch record](#keep-the-client-patched).
Loading writes the selected database, may take a long time (the full
95,000-warehouse load can run for days), and has no automatic retry or cleanup:

```powershell
pwsh -NoProfile -File $launcher -ConfigPath <fresh-load-profile.json> `
    -Action Load -ApproveDataLoad
```

Check that exact run with `-Action Status`. During a load it reports the phase,
finished/failed virtual users, and a stock-phase progress lower bound (not
overall completion). A successful load reports
`load-workers-succeeded-validation-pending` after all 65 virtual users finish.
A process start or partial rows are not successful load evidence. Do not
benchmark until the load completed successfully.

## 5. Run the timed benchmark only after readiness

Create another private profile: copy the successful load profile, set a **new**
`run_id`, and add `"completed_load_run_id": "<successful-load-run-id>"`.
Before it starts HammerDB, the benchmark re-runs preflight and bounded readiness
checks: matching successful-load evidence, exact warehouse and item counts,
valid indexes, analyzed table estimates within 2%, and no other database
clients. These are not row-level consistency checks, so you must accept them
explicitly. Also confirm both replicas show `Succeeded` in the portal. The
package currently has no CPU/I/O collectors, so explicitly accepting that
monitoring limitation is also required:

```powershell
pwsh -NoProfile -File $launcher -ConfigPath <fresh-benchmark-profile.json> `
    -Action Benchmark -ApproveBenchmark -AcceptBoundedValidation `
    -ConfirmReplicaReadiness -AcceptMonitoringLimitations
```

The last switch is a waiver for missing database/client CPU and I/O metrics,
not evidence that monitoring ran. Without telemetry work, do not describe these
results as fully instrumented benchmark results. The script does
not reset, resume, or automatically retry workloads.

### Read the result

Run `Status` with the benchmark profile. While running, `phase` is
`benchmark-running`. A successful benchmark reports
`benchmark-workers-succeeded` after every workload user and the monitor finish,
and includes HammerDB's native result:

```powershell
pwsh -NoProfile -File $launcher -ConfigPath <fresh-benchmark-profile.json> -Action Status
```

| Status field | Meaning |
| --- | --- |
| `native_result` | HammerDB's own `TEST RESULT` line, unchanged |
| `nopm`, `postgresql_tpm` | The two numbers parsed from that line |
| `completed_virtual_users`, `failed_virtual_users` | Must be workload users + 1 and 0 |
| `benchmark_window.driver_launch_utc` | When the timed driver started; measurement begins after the ramp-up |

The driver-launch time is not an exact measured-window boundary. A benchmark
whose workers succeed but print no `TEST RESULT` line is marked failed.

## Keep the client patched

Deployment patches the client once. After that, Load and Benchmark refuse to
start unless the workstation has a clean patch record for that VM from the last
7 days. To renew it, run this from this folder while no workload is running:

```powershell
Import-Module .\tools\benchmark-client\BenchmarkClientPatch.psm1
Invoke-BenchmarkClientPatch -VmResourceId `
    "/subscriptions/$subscription/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.Compute/virtualMachines/hdb-tpcc-client"
```

It refuses to run while HammerDB or psql is active. Otherwise it installs
Windows updates (rebooting only when an update requires it), turns off
hotpatching, removes any Python, updates the PostgreSQL client minor version
and Microsoft Edge, and records the result. Load and Benchmark also block on
Defender software findings that the patch workflow can fix. If Defender
assessments are not available for your client yet, the launcher's
`-AcceptMissingAgentlessAssessment` switch skips only that Defender check; the
patch record is still required.

## Stop a run

There is no stop action, and closing the terminal does not stop a started run.
To interrupt a run, restart the dedicated benchmark VM; this terminates its
complete process tree. Do not stop only the PowerShell PID shown by `Status`:
HammerDB is launched through child processes that can outlive that wrapper.

```powershell
$resourceGroup = 'horizondb-tpcc-rg'
$namePrefix = 'hdb-tpcc'
az vm restart --subscription $subscription --resource-group $resourceGroup `
    --name "$namePrefix-client"
```

Use the resource group and prefix selected during deployment. A restart
interrupts any load or benchmark without completing it. Check the run with
`Status` after the VM is available; preserve the resulting logs and partial
database for inspection. The scripts never resume, retry, drop, truncate, or
repair a run, and a later load refuses a non-empty database.

## Clean up

The cluster, client VM, NAT gateway, and disks keep charging until you delete
them. Deleting the resource group removes everything the deployment created in
it, including all benchmark data:

```powershell
az group delete --subscription $subscription --name horizondb-tpcc-rg
```

Deleting the resource group does **not** turn off Defender for Servers Plan 2,
because deployment enabled it at subscription scope. Turn it off only if nothing
else in the subscription relies on it, for example with
`az security pricing create --subscription $subscription --name VirtualMachines --tier Free`.

## Private data and local tests

Git ignores `*.private*.json`, the patch module's `.private-records`, and
`results`, `logs`, and `state` directories. Keep passwords, private profiles,
patch/load evidence and full benchmark logs out of source control. The curated
historical result above does not include those private artifacts.

Run the included offline checks from PowerShell 7 with Pester 5; these tests
mock Azure and create no cloud resources or benchmark workload:

```powershell
pwsh -NoProfile -File .\horizondbperf\tests\create-horizondb-cluster.tests.ps1
pwsh -NoProfile -File .\horizondbperf\tests\centralus-windows-deployment.tests.ps1
pwsh -NoProfile -File .\horizondbperf\hammerdb\windows\launcher-tests.ps1
pwsh -NoProfile -Command "Invoke-Pester -Path '.\horizondbperf\hammerdb\windows\workflow.Tests.ps1'"
pwsh -NoProfile -Command "Invoke-Pester -Path '.\tools\benchmark-client\BenchmarkClientPatch.Tests.ps1'"
```
