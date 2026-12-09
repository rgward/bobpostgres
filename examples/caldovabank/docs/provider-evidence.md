# Provider evidence — read-only checks, 2026-10-24

These are schema/capability observations, not an allocation guarantee.

## Latest approved AzureSQL retry

After the Orcas app build exposed missing Authorization-write permissions, the
user explicitly requested an AzureSQL_bobward deployment, where the required
permissions passed. The proven January portal payload validated successfully
there, but reusing `caldova-bank` failed with `ClusterAlreadyExists`, not the old
immediate InternalServerError. The original group still contained only its vault.
That failed attempt's correlation is `811faae5-857c-4c1d-911c-27311c93bd55`.

After pausing, the user explicitly chose `caldova-bank-database`. Fresh official
validation passed; exact what-if shows only cluster and approved firewall Creates
and vault Ignore. Deployment `caldova-bank-database-allocation` was accepted at
2026-10-25T00:03:02Z, correlation `67fb1060-7155-4c71-a2d2-47bf1ad44c37`.
At 00:13:21Z it remained Running. Complete deployment Succeeded was observed at
2026-10-25T00:17:22Z. The actual runtime hardware function then verified Intel
Provisioned eight cores, nominal 64 GiB, exactly one healthy ReadWrite primary,
zero additional compute, public access Enabled and exactly the approved
Azure-services rule. Cluster GET does not expose a highAvailability flag;
actual replica enumeration provides the no-additional-compute evidence.
The original group contains exactly the existing vault and new cluster.
The working Orcas cluster was separately read back as Succeeded/eight cores and
is retained unchanged. No app/foundation writes were included in this stage.

## Schema references retrieved during implementation

- [HorizonDB cluster 2026-10-01-preview](https://learn.microsoft.com/en-us/azure/templates/microsoft.horizondb/2026-10-01-preview/clusters):
  `postgreSqlVersion`, `network.publicAccess`, backup `geoRedundancy` and
  `retentionDays`.
- [HorizonDB pool 2026-10-01-preview](https://learn.microsoft.com/en-us/azure/templates/microsoft.horizondb/2026-10-01-preview/clusters/pools):
  `computeModel.type/computeProcessor/computeGeneration/vCores`,
  `nodeCount`, `highAvailability.mode`, parameter group association and system
  maintenance. **This schema is different from the older explicit-replica API.**
- [HorizonDB Entra administrator 2026-10-01-preview](https://learn.microsoft.com/en-us/azure/templates/microsoft.horizondb/2026-10-01-preview/clusters/microsoftentraadministrators):
  resource name = principal object UUID; `principalName`, `principalType`,
  `tenantId`. No Entra directory object is generated.
- [HA configuration](https://learn.microsoft.com/en-us/azure/horizondb/high-availability/how-to-configure-high-availability)
  and [HA/durability](https://learn.microsoft.com/en-us/azure/horizondb/high-availability/concepts-high-availability-failover):
  compute replicas differ from service-managed storage durability.
- [Private Endpoint DNS requirements](https://learn.microsoft.com/en-us/azure/private-link/private-endpoint-dns):
  generic private DNS integration rules; **no unverified HorizonDB DNS-zone name
  or Private Link group ID has been copied into this scaffold**. Runtime reads
  `privateLinkResources` and PE `customDnsConfigs`; absence/ambiguity blocks.

Current installed Bicep 0.47.16 does not ship HorizonDB preview types. Compile
success does not validate its properties against live ARM. All three
HorizonDB resource types emit BCP081. Microsoft Learn references are newer than
the bundled type cache. Actual ARM validation/allocation remain a deployment
gate, not a local-build claim.

## Observed Azure reads

Subscription: `0efc44aa-c965-420f-aac4-fff305dbcc97`.

```powershell
az provider show -n Microsoft.HorizonDB --subscription <subscription>
az rest --method get --url 'https://management.azure.com/subscriptions/<subscription>/providers/Microsoft.HorizonDB/locations/centralus/capabilities?api-version=2026-10-01-preview'
az vm list-skus -l centralus --size Standard_E8ds_v5 --all
az vm list-skus -l centralus --size Standard_D8ds_v5 --all
az vm list-usage -l centralus
```

- Provider advertises cluster APIs `2026-10-01-preview`, `2026-05-01-preview`,
  `2026-01-20-preview`; capabilities specifically require `2026-10-01-preview`.
  The older capabilities GET returned `NoRegisteredProviderFound` and was
  corrected rather than used as schema evidence.
- Historical westus3 capability response: PostgreSQL 17/18; Intel generation 1,
  provisioned 8 vCores, 8,192 MB per vCore = nominal 64 GiB.
- Historical westus3 `Standard_E8ds_v5`: x64, 8 vCPUs, 64 GB;
  no SKU restrictions at discovery.
- Historical westus3 `Standard_D8ds_v5`: 8 vCPUs, 32 GB;
  no SKU restrictions at discovery.
- Latest centralus reads: Intel generation 1, provisioned 8 vCores,
  8,192 MB per vCore. VM quota: EDSv5 family 0/100; DDSv5 family 0/100;
  regional vCPU 76/136, leaving 60. Extended preflight verified both E8ds_v5
  (8 cores/64 GiB) and D8ds_v5 (8 cores/32 GiB), without restrictions and with
  zone 1 support.
  Required additional VM CPU = 8 EDSv5 + 16 DDSv5 = 24.
- `caldovabank-rg` contains the isolated credentials vault, deployed successfully.
  No live banking database/app comparison has yet been verified.
- The prior West US 3 allocation returned InternalServerError without a visible
  cluster, then was canceled at the user's request. Central US retry was
  explicitly approved; preserve the credentials vault in West US 3. Regional
  capability and VM quota do not prove HorizonDB allocation capacity.
- The approved Central US retry using `caldova-bank-centralus` also reported
  InternalServerError, tracking ID `952e0e34-00d6-44eb-82ae-2bd57f52bec8`,
  while ARM still marked it Running. No bank cluster was visible in resource
  inventory. The error is not proven to be a quota or subscription issue.

### Activity Log comparison, 2026-10-24

Read-only queries were filtered by exact cluster resource ID and
`Microsoft.HorizonDb/clusters/write`, distinguishing PUT creates from later
PATCH updates:

- Successful `caldova-logistics` creation, 2026-09-12 UTC:
  Started PUT at 15:46:35.814, Accepted/Created at 15:46:36.924, Succeeded
  at 15:58:49.798 (about 12 minutes 14 seconds).
  Correlation: `c2882699-2326-4c4e-84eb-edd8f9268d4a`.
  None of its 17 exact cluster-write events returned within the 90-day query
  showed InternalServerError. Later PATCH updates are not original creates.
- Bank West US 3: first PUT Started at 2026-10-24T20:05:53.273Z, then
  Failed/InternalServerError at 20:05:53.664Z. Observed 24 failed PUT events
  and no Accepted/Succeeded cluster writes in the returned bank history.
  Correlation: `8d8af8cf-fd8a-4f27-9003-262d4cc37ff8`.
- Bank Central US: first PUT Started at 2026-10-24T21:05:55.212Z, then
  Failed/InternalServerError at 21:05:55.727Z. Observed 20 failed PUT events
  and no Accepted/Succeeded cluster writes in the returned bank history.
  Correlation: `e67cb2cf-6701-47e1-a558-7d1e8bc43bc0`.
- No cluster-write events for `bw-horizondb` were returned by the 90-day
  Activity Log query, so its original creation sequence cannot be compared.

The bank pattern is repeated immediate provider failure, not the successful
create/accepted/wait/succeeded sequence observed for Logistics. ARM deployment
state Running alone must not be described as progressing database allocation.
These logs do not establish the request-schema, capacity, or service-side root
cause; compare successful create configuration before further deployment changes.

### Approved alternate-subscription allocation probe

At 2026-10-24T21:35:13Z, an isolated Central US test was submitted in Orcas PM
team (`5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30`), group `caldovabank-probe-rg`,
cluster `caldova-bank-subtest`. It used the same 2026-05-01-preview API,
PostgreSQL 17, Intel eight cores, replicaCount 1 and BestEffort placement.
Only resource group and cluster creation were previewed; no app/VM/firewall/RBAC
resources. Password stayed in the existing vault via secure ARM reference.

Official validation, Bicep build, ARM validate and what-if passed. Actual cluster
create nevertheless returned InternalServerError with tracking ID
`472d081d-9f43-4b4f-8672-e18d00a2d3ee`, correlation
`737ff106-e0f2-4e9d-99b0-b23570d644fd`. No cluster was visible.
The approved failure cancellation left nested `caldova-bank-subtest-allocation`
Canceled and parent `caldova-bank-subscription-probe` Failed; final group
inventory was empty. Empty test group remains; deletion was not authorized.
Original subscription/deployment, vault secrets and CLI default were unchanged.

Reproducing the failure in another subscription weakens a limit specific to the
original subscription as the explanation, but does not rule out HorizonDB
capacity, common configuration/API problems or a provider-side defect.

### User-created portal test: accepted, then cluster Succeeded

Read-only inspection at 2026-10-24T21:58:32Z of deployment
`HorizonDBCluster_b80bb1a1cff411f1ae8661d038748e73` in the Orcas PM probe group:

- Cluster `caldova-bank-portaltest`, Central US, is visible and Provisioning;
  deployment Running. Started PUT 21:49:01.986Z, Accepted/Created
  21:49:02.626Z, correlation `4a37cbed-0bae-4bb4-a730-e35c557242e6`.
  This differs from the immediate HTTP 500 on the automated tests.
- Whitelisted submitted parameters: API `2026-01-20-preview`, PostgreSQL 17,
  two vCores, replicaCount 1, network publicNetworkAccess Enabled,
  highAvailability mode Disabled. Template additionally sets createMode Default.
  One firewall rule is requested by the parameters; creation of that rule is
  not yet verified. Password parameters were not printed or persisted.
- Automated request instead uses API `2026-05-01-preview`, eight vCores,
  processorType Intel and zonePlacementPolicy BestEffort, with no explicit
  createMode/network/highAvailability objects. Multiple differences prevent
  attributing the prior failure to one field or API version.
- GET using the portal API reports two vCores, replicaCount 1 and network Enabled.
  GET using the May API translated replicaCount to 0; do not use cross-version
  field equivalence as topology proof. October replica enumeration returned
  ResourceNotFound while provisioning; actual primary inventory remains unproven.

The portal cluster is not yet Succeeded or SQL-verified, is not the eight-core
private banking target, and was not modified/canceled by this inspection.

Follow-up after the user's 17:01 CDT status request: GET with API
2026-01-20-preview now reports provisioningState Succeeded and two vCores.
The enclosing portal deployment remained Running, with the cluster operation
Running/Created and no reported error at that read. The cluster has therefore
provisioned successfully, but enclosing deployment completion, SQL connectivity
and final topology/networking remain separate, unverified checks.

### Portal-backed eight-core private replacement

The user explicitly approved deleting only `caldova-bank-portaltest` and creating
`caldova-bank-demo8` in the same Orcas PM group/Central US. The old cluster was
deleted and confirmed absent before submitting `caldova-bank-demo8-allocation`
at 2026-10-24T22:13:00Z, correlation
`5bea7c2c-ec50-4e1e-8608-f7b470f7ee2d`.

The actual demo allocation template now uses the portal's 2026-01-20-preview
schema: createMode Default, PostgreSQL 17, eight vCores, replicaCount 1,
explicit Disabled highAvailability and network.publicNetworkAccess. No processor
or zone-placement fields from the other API are carried over. No firewall
resources are created. Existing secure bank vault reference is reused without
export/rotation. Default production name/subscription remain unchanged; only
the approved diagnostic deployment overrides clusterName.

ARM validation passed and exact what-if predicted one cluster Create, with no
modifications/deletions. Actual create reports Created, no error; initial GET
confirms a visible eight-core cluster, Provisioning and public access Disabled.
Target-subscription capability read reports an unambiguous Intel Gen1
Provisioned eight-core size, 8192 MB per core (64 GiB). Final allocation and
actual pool/replica verification remain pending.

The user subsequently abandoned the AzureSQL_bobward workload attempt and chose
Orcas PM team going forward. `caldova-bank-horizon-centralus` in the original
subscription was canceled and verified Canceled; inventory still contains only
the preserved bank credentials vault. No corrected retry was submitted there.
The Orcas eight-core replacement remains the active target.

### Recreate with the user's portal networking

The first private eight-core Intel cluster reached Succeeded, confirming that
eight-core allocation works with the corrected portal API/schema. The user then
explicitly approved deleting it and recreating with public access and Allow Azure
services included from the start, rather than updating after provisioning.

The private cluster was deleted and confirmed absent. Fresh validation passed;
exact what-if showed two Creates: the cluster and its DefaultPool firewall rule.
The corrected demo template creates PostgreSQL 17, eight cores, replicaCount 1,
HA Disabled and network.publicNetworkAccess Enabled using 2026-01-20-preview.
Its one rule has startIpAddress/endIpAddress both 0.0.0.0 and depends on the cluster.
This is the same checkbox/rule pattern captured from the successful user portal
template, not a general internet range. Credentials are unchanged and remain a
secure Key Vault reference.

Deployment `caldova-bank-demo8-public` submitted 2026-10-24T22:36:22Z, correlation
`f379ee6c-c170-47bf-8bbf-cc4c0983e3de`. Initial operation Created, no error; GET
confirms eight cores, version 17, public access Enabled, Provisioning. Firewall
creation and final actual primary/hardware verification are still pending.
Local validation: 124 pytest passed, one optional local PostgreSQL smoke skipped,
Ruff/syntax/four Bicep builds passed. Runtime guards now verify precisely the
approved Azure-services rule and reject additional/general-internet IP ranges.

Final control-plane verification: cluster and deployment Succeeded. The actual
demo `app.discovery.hardware()` ran against live ARM and the target subscription's
current capability response, returning Intel Provisioned eight cores, nominal
64 GiB, zero additional replicas, compute_ha false, publicAccess Enabled and
azureServicesAllowed true. Its live checks independently require one healthy
ReadWrite primary and only the 0.0.0.0-to-0.0.0.0 firewall rule. This is allocation
and topology proof, not SQL connectivity, exact minor-version or benchmark proof.

The user requested renaming after success. HorizonDB provider operation discovery
reported 40 operations and no rename operation; no resource name was changed.
An application label/tag is not an ARM resource rename. Do not destroy this
working cluster for naming without explicit replacement approval.

The user then explicitly approved creating `caldova-bank` with identical settings,
verifying it and only then deleting demo8, after disclosure of temporary double
allocation. Official validation passed using the same source/compiled template
and existing secure vault reference; only clusterName changes. Exact what-if:
new cluster and Azure-services rule Create, existing demo8 Ignore.
Submission `caldova-bank-horizon` at 2026-10-24T22:54:47Z, correlation
`f43dd679-57ff-4279-9588-69bc52707bb7`. New cluster is visible, Provisioning,
eight cores, public access Enabled. The verified demo8 instance is retained
until new deployment success and live runtime hardware/firewall verification.

Clean-name completion: `caldova-bank-horizon` observed Succeeded at
2026-10-24T23:08:39Z. Cluster `caldova-bank` Succeeded, version 17. The actual
runtime hardware() check passed again using live Azure evidence: Intel
Provisioned eight cores, nominal 64 GiB, one healthy ReadWrite primary, no extra
compute/HA, public access Enabled and only the Azure-services firewall rule.
After verification, the approved exact `caldova-bank-demo8` resource was deleted.
Final group inventory contains only `caldova-bank`; post-delete GET confirms it
remains Succeeded/eight cores/Enabled public access. Original vault and other
demos untouched. No SQL readiness or banking benchmark claim is implied.

## Service observations superseding the initial schema proposal

- The bank allocation template now uses the successful portal cluster API
  `2026-01-20-preview`, password authentication, and `replicaCount: 1`.
  The old API counts total compute, including the primary. Runtime independently
  enumerates `pools/DefaultPool/replicas` with the newer API and requires exactly
  one healthy `ReadWrite` resource; it never defaults missing node/HA fields.
- Existing resource reads show pool `computeModel` with Intel/type/vCores but
  no computeGeneration/nodeCount/HA fields. Memory is resolved only from an
  unambiguous regional capability match, not a guessed generation.
- The installed CLI's service-computed public-access description did not match
  the explicit network field submitted by the working portal template. Allocate
  now explicitly sets network.publicNetworkAccess Enabled and HA mode Disabled,
  with createMode Default and only the user-approved Allow Azure services rule.
  Cluster reads use the same API
  version to avoid the observed cross-version replica-count translation.
  Create/runtime require observed Enabled public access and exactly that rule;
  additional IP rules or general internet ranges block readiness.
- Entra database authentication explicitly reports unavailable for this
  region/subscription. Database passwords stay in Key Vault, accessed by VM MI.
- Observed Private Link metadata: group `DefaultPool`, required members `rw`/`ro`,
  zone `privatelink.horizondb.azure.com`. Bootstrap still discovers and validates
  these values and the service-provided primary FQDN for the actual bank cluster.

Refresh with `00-preflight.ps1`; do not treat this dated document as live
preflight. Capability support must never silently choose another CPU,
region, replica topology or engine minor.
