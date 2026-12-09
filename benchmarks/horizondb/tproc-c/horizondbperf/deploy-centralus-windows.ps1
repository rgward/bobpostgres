<#
.SYNOPSIS
Prepare or deploy the Central US HorizonDB side as a separate, private target.
.DESCRIPTION
Plan and Verify are noncreating. Deploy first uses the existing cluster creation
script, observes the service-assigned read-write zone, then deploys the private
Windows client in that zone. It never creates a database or runs HammerDB.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [ValidateSet('Plan', 'Deploy', 'Verify')]
    [string]$Action = 'Plan',
    [guid]$SubscriptionId = [guid]::Empty,
    [ValidatePattern('^[a-zA-Z0-9_.()-]{1,90}$')]
    [string]$ResourceGroup = 'horizondb-tpcc-rg',
    [ValidatePattern('^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$')]
    [string]$ClusterName = 'horizondb-tpcc',
    [string]$Location = 'centralus',
    [string]$AdministratorLogin = 'tpccadmin',
    [Security.SecureString]$AdministratorPassword,
    [string]$ClientAdministratorLogin = 'hdbadmin',
    [Security.SecureString]$ClientAdministratorPassword,
    [ValidateNotNullOrEmpty()]
    [string]$OwnerTagValue = 'benchmark-owner',
    [ValidatePattern('^[a-zA-Z0-9-]{3,30}$')]
    [string]$NamePrefix = 'hdb-tpcc',
    [switch]$ApproveAzureChanges
)

$ErrorActionPreference = 'Stop'
$apiVersion = '2026-10-01-preview'
$subscription = $SubscriptionId.ToString()
$resourceGroupId = "/subscriptions/$subscription/resourceGroups/$ResourceGroup"
$clusterId = "$resourceGroupId/providers/Microsoft.HorizonDB/clusters/$ClusterName"
$vmName = "$NamePrefix-client"
$vmId = "$resourceGroupId/providers/Microsoft.Compute/virtualMachines/$vmName"
$namePrefix = $NamePrefix
$clusterScript = Join-Path $PSScriptRoot 'create-horizondb-cluster.ps1'
$clientBicep = Join-Path $PSScriptRoot 'infra\centralus-client.bicep'
$script:armToken = $null

function Invoke-AzureJson {
    param([string[]]$Arguments)
    $raw = & az @Arguments --output json --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed: $($Arguments[0]) $($Arguments[1])." }
    return ($raw -join "`n") | ConvertFrom-Json
}

function Request-Arm {
    param(
        [string]$Path,
        [string]$Method = 'GET',
        [object]$Payload,
        [string]$Version = $apiVersion,
        [switch]$InstanceView,
        [int]$TimeoutSec = 120
    )
    $uri = "https://management.azure.com${Path}?api-version=$Version"
    if ($InstanceView) { $uri += '&$expand=instanceView' }
    $request = @{
        Uri = $uri
        Method = $Method
        Headers = @{ Authorization = "Bearer $script:armToken" }
        TimeoutSec = $TimeoutSec
    }
    if ($null -ne $Payload) {
        $request.Body = $Payload | ConvertTo-Json -Depth 30 -Compress
        $request.ContentType = 'application/json'
    }
    try { return Invoke-RestMethod @request }
    finally { $request.Body = $null }
}

function Get-PrimaryZone {
    $poolId = "$clusterId/pools/defaultpool"
    $nodes = @((Request-Arm "$poolId/nodes").value)
    $primary = @($nodes | Where-Object { $_.properties.role -eq 'ReadWrite' })
    $standby = @($nodes | Where-Object { $_.properties.role -eq 'ReadOnly' })
    if ($nodes.Count -ne 2 -or $primary.Count -ne 1 -or $standby.Count -ne 1 -or
        $primary[0].properties.availabilityZone -notin @('1', '2', '3') -or
        $primary[0].properties.availabilityZone -eq $standby[0].properties.availabilityZone) {
        throw 'The HorizonDB service did not return one cross-zone primary and one standby.'
    }
    return [string]$primary[0].properties.availabilityZone
}

function Assert-ClientReady {
    param([string]$ExpectedZone)
    $group = Invoke-AzureJson @('group', 'show', '--subscription', $subscription, '--name', $ResourceGroup)
    if ($group.tags.owner -ne $OwnerTagValue) { throw "The resource group is missing owner=$OwnerTagValue." }
    $privateEndpointId = "$resourceGroupId/providers/Microsoft.Network/privateEndpoints/$namePrefix-pe"
    $privateEndpoint = Request-Arm $privateEndpointId -Version '2024-07-01'
    $privateConnection = @($privateEndpoint.properties.privateLinkServiceConnections)
    if ($privateEndpoint.tags.owner -ne $OwnerTagValue -or $privateConnection.Count -ne 1 -or
        $privateConnection[0].properties.privateLinkServiceConnectionState.status -ne 'Approved') {
        throw 'The HorizonDB private endpoint is missing its owner tag or approved connection.'
    }
    foreach ($resource in @(
        @{
            id = "$resourceGroupId/providers/Microsoft.Network/natGateways/$namePrefix-nat"
            version = '2024-07-01'
        },
        @{
            id = "$resourceGroupId/providers/Microsoft.Network/publicIPAddresses/$namePrefix-nat-pip"
            version = '2024-07-01'
        },
        @{
            id = "$resourceGroupId/providers/Microsoft.Network/virtualNetworks/$namePrefix-vnet"
            version = '2024-07-01'
        },
        @{
            id = "$resourceGroupId/providers/Microsoft.Network/privateDnsZones/privatelink.horizondb.azure.com"
            version = '2024-06-01'
        }
    )) {
        $networkResource = Request-Arm $resource.id -Version $resource.version
        if ($networkResource.tags.owner -ne $OwnerTagValue) {
            throw "A networking resource is missing owner=${OwnerTagValue}: $($resource.id)"
        }
    }
    $dnsGroup = Request-Arm "$privateEndpointId/privateDnsZoneGroups/$namePrefix-dns" `
        -Version '2024-07-01'
    if (@($dnsGroup.properties.privateDnsZoneConfigs).Count -ne 1 -or
        $dnsGroup.properties.privateDnsZoneConfigs[0].properties.privateDnsZoneId -notlike
            "*/privateDnsZones/privatelink.horizondb.azure.com") {
        throw 'The private endpoint is not linked to the HorizonDB private DNS zone.'
    }
    $vm = Invoke-AzureJson @('vm', 'show', '--ids', $vmId)
    $nicIds = @($vm.networkProfile.networkInterfaces.id)
    if ($vm.location -ne $Location -or @($vm.zones).Count -ne 1 -or
        $vm.zones[0] -ne $ExpectedZone -or
        $vm.hardwareProfile.vmSize -ne 'Standard_D64ds_v5' -or
        $vm.storageProfile.imageReference.publisher -ne 'MicrosoftWindowsServer' -or
        $vm.storageProfile.imageReference.offer -ne 'WindowsServer' -or
        $vm.storageProfile.imageReference.sku -ne '2025-datacenter-azure-edition' -or
        $vm.tags.owner -ne $OwnerTagValue -or
        $vm.securityProfile.securityType -ne 'TrustedLaunch' -or
        -not $vm.securityProfile.uefiSettings.secureBootEnabled -or
        -not $vm.securityProfile.uefiSettings.vTpmEnabled -or
        $vm.osProfile.windowsConfiguration.patchSettings.patchMode -ne 'AutomaticByPlatform' -or
        $vm.osProfile.windowsConfiguration.patchSettings.assessmentMode -ne 'AutomaticByPlatform') {
        throw 'Windows client configuration differs from the approved hardened target.'
    }
    foreach ($nicId in $nicIds) {
        $nic = Invoke-AzureJson @('network', 'nic', 'show', '--ids', $nicId)
        if (@($nic.ipConfigurations | Where-Object { $null -ne $_.publicIpAddress }).Count -ne 0) {
            throw 'The Windows client NIC has a public IP address.'
        }
    }
    $pricing = Invoke-AzureJson @(
        'security', 'pricing', 'show',
        '--subscription', $subscription,
        '--name', 'VirtualMachines'
    )
    if ($pricing.pricingTier -ne 'Standard' -or $pricing.subPlan -ne 'P2') {
        throw 'Defender for Servers Plan 2 is not enabled for the subscription.'
    }
    $guestReadiness = @'
$ErrorActionPreference = 'Stop'
$readyPath = 'C:\hdbperf\client-ready.json'
if (-not (Test-Path -LiteralPath $readyPath -PathType Leaf)) { throw 'Client readiness file is missing.' }
$client = Get-Content -LiteralPath $readyPath -Raw | ConvertFrom-Json
if ($client.hammerdb -ne '6.1.1' -or $client.hammerdb_root -ne 'C:\HammerDB-6.1.1' -or
    $client.postgresql_client -notmatch 'PostgreSQL\) 17\.' -or $client.python -ne 'absent' -or
    $client.schema_loaded -ne $false -or $client.benchmark_run -ne $false) {
    throw 'Client readiness metadata differs from the prepared HammerDB profile.'
}
$psql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
$hammerdb = Join-Path $client.hammerdb_root 'hammerdbcli.exe'
if (-not (Test-Path -LiteralPath $psql -PathType Leaf) -or
    -not (Test-Path -LiteralPath $hammerdb -PathType Leaf) -or
    -not (Test-Path -LiteralPath $client.pgtcl_script -PathType Leaf) -or
    -not (Test-Path -LiteralPath 'C:\hdbperf\certs\horizondb-trusted-ca.pem' -PathType Leaf)) {
    throw 'A required PostgreSQL, HammerDB, Pgtcl, or CA-bundle file is missing.'
}
Remove-Item Env:PGHOST, Env:PGHOSTADDR, Env:PGDATABASE, Env:PGUSER, Env:PGPASSWORD, `
    Env:PGSSLMODE, Env:PGSSLROOTCERT -ErrorAction SilentlyContinue
$env:PATH = "C:\Program Files\PostgreSQL\17\bin;$($client.hammerdb_root);$env:PATH"
$pgtcl = & $hammerdb auto $client.pgtcl_script
if ($LASTEXITCODE -ne 0 -or ($pgtcl -join "`n") -notmatch 'PGTCL_PACKAGE_READY') {
    throw 'HammerDB Pgtcl package verification failed.'
}
Write-Output 'HORIZONDB_CLIENT_READY'
'@
    $readiness = Invoke-AzureJson @(
        'vm', 'run-command', 'invoke', '--ids', $vmId,
        '--command-id', 'RunPowerShellScript', '--scripts', $guestReadiness
    )
    $readinessOutput = [string](@($readiness.value | ForEach-Object { $_.message }) -join "`n")
    if ($readinessOutput -notmatch 'HORIZONDB_CLIENT_READY') {
        throw 'The Windows guest did not confirm its persistent client readiness marker.'
    }
    return [pscustomobject]@{
        vm_resource_id = $vmId
        client_zone = $ExpectedZone
        public_ip = $null
        trusted_launch = $true
        patching = 'AutomaticByPlatform'
        defender = 'Plan2/Agentless'
        hammerdb = '6.1.1 Windows x64'
        database_created = $false
        benchmark_run = $false
    }
}

function Install-WindowsClient {
    $install = [Convert]::ToBase64String([IO.File]::ReadAllBytes(
        (Join-Path $PSScriptRoot 'infra\scripts\install-windows-client.ps1')))
    $preflight = [Convert]::ToBase64String([IO.File]::ReadAllBytes(
        (Join-Path $PSScriptRoot 'infra\scripts\windows-postgres-preflight.ps1')))
    $pgtcl = [Convert]::ToBase64String([IO.File]::ReadAllBytes(
        (Join-Path $PSScriptRoot 'infra\scripts\preflight-pgtcl.tcl')))
    $caExporter = [Convert]::ToBase64String([IO.File]::ReadAllBytes(
        (Join-Path $PSScriptRoot 'infra\scripts\export-horizondb-ca.ps1')))
    $endpoints = @((Request-Arm "$clusterId/endpoints").value | Where-Object {
        $_.properties.scope -eq 'Cluster' -and $_.properties.role -eq 'ReadWrite'
    })
    if ($endpoints.Count -ne 1 -or
        $endpoints[0].properties.fullyQualifiedDomainName -notmatch '^[a-z0-9.-]+\.horizondb\.azure\.com$') {
        throw 'HorizonDB did not return exactly one verified read-write endpoint FQDN.'
    }
    $hostname = $endpoints[0].properties.fullyQualifiedDomainName
    $guest = @"
`$ErrorActionPreference = 'Stop'
`$path = 'C:\hdbperf\install-windows-client.ps1'
New-Item -ItemType Directory -Force -Path (Split-Path `$path) | Out-Null
[IO.File]::WriteAllText(`$path, [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('$install')))
& `$path -WindowsPreflightBase64 '$preflight' -PgtclBase64 '$pgtcl'
`$caPath = 'C:\hdbperf\export-horizondb-ca.ps1'
[IO.File]::WriteAllText(`$caPath, [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('$caExporter')))
& `$caPath -Hostname '$hostname'
Write-Output 'HAMMERDB_WINDOWS_CLIENT_READY'
"@
    $payload = @{
        location = $Location
        properties = @{
            source = @{ script = $guest }
            timeoutInSeconds = 1800
            asyncExecution = $true
            treatFailureAsDeploymentFailure = $true
        }
    }
    $commandId = "$vmId/runCommands/install-hammerdb-611"
    $null = Request-Arm $commandId -Method 'PUT' -Payload $payload -Version '2024-11-01' -TimeoutSec 300
    $deadline = [datetime]::UtcNow.AddMinutes(40)
    do {
        Start-Sleep -Seconds 15
        $command = Request-Arm $commandId -Version '2024-11-01' -InstanceView
        $state = $command.properties.instanceView.executionState
        if ($state -in @('Failed', 'TimedOut', 'Canceled')) {
            throw 'Windows guest bootstrap failed. Inspect the Managed Run Command output; no cleanup or retry was attempted.'
        }
    } while ($state -ne 'Succeeded' -and [datetime]::UtcNow -lt $deadline)
    if ($state -ne 'Succeeded' -or $command.properties.instanceView.exitCode -ne 0) {
        throw 'Windows guest bootstrap timed out or exited unsuccessfully.'
    }
    if ([string]$command.properties.instanceView.output -notmatch 'HAMMERDB_WINDOWS_CLIENT_READY') {
        throw 'Windows guest bootstrap did not return the expected readiness marker.'
    }
}

$plan = [pscustomobject]@{
    subscription_id = $subscription
    resource_group = $ResourceGroup
    cluster_name = $ClusterName
    location = $Location
    postgresql = '17'
    cluster_compute = 'Intel Generation 1, Provisioned 64 vCores'
    high_availability = 'ZoneRedundant, 2 nodes'
    owner_tag_value = $OwnerTagValue
    name_prefix = $NamePrefix
    public_access = 'Disabled'
    cluster_creator = $clusterScript
    client_bicep = $clientBicep
    client = 'Windows Server 2025 Datacenter Azure Edition'
    client_size = 'Standard_D64ds_v5'
    client_zone = 'Observed read-write zone after cluster creation'
    client_public_ip = $false
    private_endpoint = $true
    private_dns = $true
    outbound = 'NAT Gateway public IP; no VM public IP'
    defender = 'Defender for Servers P2 and agentless assessment'
    hammerdb = '6.1.1 Windows x64, PostgreSQL 17 client, local Pgtcl preflight'
    database_creation = 'Separate post-deploy action; tpcc_smoke remains absent until then'
}
if ($Action -eq 'Plan' -or $WhatIfPreference) {
    return $plan
}

if ($SubscriptionId -eq [guid]::Empty) {
    throw "$Action requires an explicit -SubscriptionId."
}
if ($Action -eq 'Deploy' -and -not $ApproveAzureChanges) {
    throw 'Deploy requires -ApproveAzureChanges after explicit approval of the exact billable Central US target.'
}
if ($Action -eq 'Deploy' -and -not $PSCmdlet.ShouldProcess($resourceGroupId,
    'Create HorizonDB, private networking, NAT, and the hardened Windows benchmark client')) {
    return $plan
}
if (-not (Get-Command az -ErrorAction SilentlyContinue)) { throw 'az is required.' }

$script:armToken = & az account get-access-token --subscription $subscription `
    --resource https://management.azure.com/ --query accessToken -o tsv --only-show-errors
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($script:armToken)) {
    throw 'Azure authentication failed.'
}
if ($Action -eq 'Verify') {
    $cluster = & $clusterScript -Action Verify -SubscriptionId $SubscriptionId `
        -ResourceGroup $ResourceGroup -ClusterName $ClusterName -Location $Location `
        -PublicAccess Disabled -OwnerTagValue $OwnerTagValue
    $client = Assert-ClientReady -ExpectedZone $cluster.primary_zone
    return [pscustomobject]@{ cluster = $cluster; client = $client }
}

if ($null -eq $ClientAdministratorPassword) {
    $ClientAdministratorPassword = Read-Host 'New Windows client administrator password (masked)' -AsSecureString
}
if ($ClientAdministratorPassword.Length -eq 0) {
    throw 'The Windows client administrator password is required and must be nonempty.'
}
& $clusterScript -Action Plan -SubscriptionId $SubscriptionId `
    -ResourceGroup $ResourceGroup -ClusterName $ClusterName -Location $Location `
    -PublicAccess Disabled -OwnerTagValue $OwnerTagValue | Out-Null
& az bicep build --file $clientBicep --stdout | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'The Windows client Bicep did not compile; nothing was deployed.' }

$existingCluster = & az resource show --ids $clusterId --api-version $apiVersion `
    --output json --only-show-errors 2>$null
if ($LASTEXITCODE -eq 0) {
    $cluster = & $clusterScript -Action Verify -SubscriptionId $SubscriptionId `
        -ResourceGroup $ResourceGroup -ClusterName $ClusterName -Location $Location `
        -PublicAccess Disabled -OwnerTagValue $OwnerTagValue
} else {
    if ($null -eq $AdministratorPassword) {
        $AdministratorPassword = Read-Host 'New HorizonDB administrator password (masked)' -AsSecureString
    }
    if ($AdministratorPassword.Length -eq 0) {
        throw 'The HorizonDB administrator password is required for a new cluster.'
    }
    $cluster = & $clusterScript -Action Create -SubscriptionId $SubscriptionId `
        -ResourceGroup $ResourceGroup -ClusterName $ClusterName -Location $Location `
        -HighAvailabilityMode ZoneRedundant -PublicAccess Disabled `
        -OwnerTagValue $OwnerTagValue `
        -AdministratorLogin $AdministratorLogin -AdministratorPassword $AdministratorPassword `
        -ApproveAzureChanges -Confirm:$false
}
$primaryZone = [string]$cluster.primary_zone
if ($primaryZone -notin @('1', '2', '3')) { throw 'The created cluster returned an invalid primary zone.' }

$existingResources = @(Invoke-AzureJson @(
    'resource', 'list', '--subscription', $subscription, '--resource-group', $ResourceGroup
))
$conflicts = @($existingResources | Where-Object {
    $_.name -like "$namePrefix-*" -or
    $_.id -ieq "$resourceGroupId/providers/Microsoft.Network/privateDnsZones/privatelink.horizondb.azure.com"
})
if ($conflicts.Count -ne 0) {
    throw "Resources already exist for client prefix '$namePrefix' or the HorizonDB private DNS zone. Verify them and choose a new prefix; no client resource was redeployed."
}

$securitySettings = @{
    kind = 'AzureServersSetting'
    properties = @{ selectedProvider = 'MdeTvm' }
} | ConvertTo-Json -Compress
$null = & az security pricing create --subscription $subscription `
    --name VirtualMachines --tier Standard --subplan P2 --output none --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'Unable to enable Defender for Servers Plan 2.' }
$securitySettings | az rest --method put `
    --url "https://management.azure.com/subscriptions/$subscription/providers/Microsoft.Security/serverVulnerabilityAssessmentsSettings/AzureServersSetting?api-version=2023-05-01" `
    --headers 'Content-Type=application/json' --body '@-' --output none --only-show-errors
if ($LASTEXITCODE -ne 0) { throw 'Unable to configure Defender vulnerability management.' }

$clientPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($ClientAdministratorPassword)
try {
    $parameters = @{
        parameters = @{
            location = @{ value = $Location }
            clientZone = @{ value = $primaryZone }
            clusterResourceId = @{ value = $clusterId }
            namePrefix = @{ value = $namePrefix }
            ownerTagValue = @{ value = $OwnerTagValue }
            adminUsername = @{ value = $ClientAdministratorLogin }
            adminPassword = @{ value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($clientPointer) }
        }
    } | ConvertTo-Json -Depth 10 -Compress
    $parameters | az deployment group validate --subscription $subscription `
        --resource-group $ResourceGroup --template-file $clientBicep `
        --parameters '@-' --output none --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'ARM validation for the private Windows client failed.' }
    $parameters | az deployment group create --subscription $subscription `
        --resource-group $ResourceGroup --name $vmName `
        --template-file $clientBicep --parameters '@-' --mode Incremental `
        --output none --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'The private Windows client deployment failed.' }
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($clientPointer)
    $parameters = $null
}

Install-WindowsClient
$client = Assert-ClientReady -ExpectedZone $primaryZone
# A new client must be patched, PowerShell-only and recorded before any run.
Import-Module (Join-Path $PSScriptRoot '..\tools\benchmark-client\BenchmarkClientPatch.psm1') -Force
$null = Invoke-BenchmarkClientPatch -VmResourceId $vmId
[pscustomobject]@{
    cluster = $cluster
    client = $client
    next_step = 'Run create-centralus-tpcc-database.ps1 separately if empty database creation is explicitly approved.'
}
