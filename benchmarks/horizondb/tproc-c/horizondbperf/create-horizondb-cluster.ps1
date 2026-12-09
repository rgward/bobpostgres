<#
.SYNOPSIS
Reproduce the portal-created TPC-C HorizonDB configuration without overwriting an existing cluster.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [ValidateSet('Plan', 'Verify', 'Create')]
    [string]$Action = 'Plan',
    [guid]$SubscriptionId = [guid]::Empty,
    [ValidatePattern('^[a-zA-Z0-9_.()-]{1,90}$')]
    [string]$ResourceGroup = 'horizondb-tpcc-rg',
    [ValidatePattern('^[a-z][a-z0-9-]{2,62}$')]
    [string]$ClusterName = 'horizondb-tpcc',
    [ValidatePattern('^[a-z0-9]+$')]
    [string]$Location = 'centralus',
    [ValidateSet('ZoneRedundant', 'AnyZone')]
    [string]$HighAvailabilityMode = 'ZoneRedundant',
    [ValidateSet('Enabled', 'Disabled')]
    [string]$PublicAccess = 'Disabled',
    [ValidateNotNullOrEmpty()]
    [string]$OwnerTagValue = 'benchmark-owner',
    [string]$AdministratorLogin,
    [Security.SecureString]$AdministratorPassword,
    [switch]$ApproveAzureChanges,
    [ValidateRange(1, 180)]
    [int]$TimeoutMinutes = 60
)

$ErrorActionPreference = 'Stop'
$apiVersion = '2026-10-01-preview'
$subscription = $SubscriptionId.ToString()
$groupId = "/subscriptions/$subscription/resourceGroups/$ResourceGroup"
$clusterId = "$groupId/providers/Microsoft.HorizonDB/clusters/$ClusterName"
$poolId = "$clusterId/pools/defaultpool"
$templatePath = Join-Path $PSScriptRoot 'horizondb-cluster.template.json'
$template = Get-Content -LiteralPath $templatePath -Raw | ConvertFrom-Json
$script:armToken = $null
$script:tokenRefreshAt = [datetime]::MinValue

function Invoke-AzureJson {
    param([string[]]$Arguments)
    $raw = & az @Arguments --output json --only-show-errors
    if ($LASTEXITCODE -ne 0) {
        throw "Azure CLI failed: $($Arguments[0]) $($Arguments[1]) (exit $LASTEXITCODE)."
    }
    return ($raw -join "`n") | ConvertFrom-Json
}

function Invoke-ArmRequest {
    param([string]$Path, [string]$Method = 'GET', [string]$Body)
    if ([datetime]::UtcNow -ge $script:tokenRefreshAt) {
        $token = Invoke-AzureJson @('account', 'get-access-token', '--subscription', $subscription,
            '--resource', 'https://management.azure.com/')
        if ([string]::IsNullOrWhiteSpace($token.accessToken)) {
            throw 'Azure CLI did not return an ARM access token.'
        }
        $script:armToken = $token.accessToken
        $script:tokenRefreshAt = [datetime]::UtcNow.AddMinutes(40)
    }
    $request = @{
        Uri = "https://management.azure.com${Path}?api-version=$apiVersion"
        Method = $Method
        Headers = @{ Authorization = "Bearer $script:armToken" }
        TimeoutSec = 120
    }
    if ($Body) {
        $request.Body = $Body
        $request.ContentType = 'application/json'
    }
    return Invoke-RestMethod @request
}

function Get-VerifiedCluster {
    $group = Invoke-AzureJson @('group', 'show', '--name', $ResourceGroup,
        '--subscription', $subscription)
    $cluster = Invoke-ArmRequest $clusterId
    $pool = Invoke-ArmRequest $poolId
    $nodes = @((Invoke-ArmRequest "$poolId/nodes").value)
    $properties = $cluster.properties
    $compute = $pool.properties.computeModel
    if ($group.tags.owner -ne $OwnerTagValue -or $cluster.tags.owner -ne $OwnerTagValue -or
        $cluster.location -ne $Location -or
        $properties.postgreSqlVersion -ne '17' -or
        $properties.provisioningState -ne 'Succeeded' -or $properties.state -ne 'Ready' -or
        $properties.aiModelManagement -ne 'Disabled' -or
        $properties.backup.retentionDays -ne 7 -or $properties.backup.geoRedundancy -ne 'Disabled' -or
        $properties.network.publicAccess -ne $PublicAccess -or
        $properties.readWritePool.designatedPoolResourceId -ine $poolId -or
        $pool.properties.provisioningState -ne 'Succeeded' -or $pool.properties.state -ne 'Ready' -or
        $compute.type -ne 'Provisioned' -or $compute.computeProcessor -ne 'Intel' -or
        $compute.computeGeneration -ne 1 -or $compute.vCores -ne 64 -or
        $pool.properties.highAvailability.mode -ne $HighAvailabilityMode -or
        $pool.properties.nodeCount -ne 2 -or $nodes.Count -ne 2) {
        throw 'Cluster or pool differs from the source configuration or is not Succeeded/Ready. No repair was attempted.'
    }
    $primary = @($nodes | Where-Object { $_.properties.role -eq 'ReadWrite' })
    $standby = @($nodes | Where-Object { $_.properties.role -eq 'ReadOnly' })
    if ($primary.Count -ne 1 -or $standby.Count -ne 1 -or
        $primary[0].properties.availabilityZone -notin @('1', '2', '3') -or
        $standby[0].properties.availabilityZone -notin @('1', '2', '3') -or
        ($HighAvailabilityMode -eq 'ZoneRedundant' -and
         $primary[0].properties.availabilityZone -eq $standby[0].properties.availabilityZone)) {
        throw 'Expected one primary and one standby with placement matching the selected HA mode.'
    }
    return [pscustomobject]@{
        resource_id = $clusterId
        state = 'Ready'
        primary_node = $primary[0].name
        primary_zone = $primary[0].properties.availabilityZone
        standby_node = $standby[0].name
        standby_zone = $standby[0].properties.availabilityZone
        endpoint_capture = 'Copy the primary hostname from portal Overview; do not construct it from the cluster name.'
    }
}

$plan = [pscustomobject]@{
    subscription_id = $subscription
    resource_group = $ResourceGroup
    cluster_name = $ClusterName
    location = $Location
    postgresql = '17'
    compute = $template.resources[1].properties.computeModel
    node_count = 2
    high_availability = $HighAvailabilityMode
    backup = $template.resources[0].properties.backup
    public_access = $PublicAccess
    owner_tag_value = $OwnerTagValue
    firewall_rules_created = 0
    template = $templatePath
    allocation = 'Zones, node names, hostname, and engine build are service-assigned; not pinned.'
}
if ($Action -eq 'Plan') {
    return $plan
}
if ($Action -eq 'Create') {
    if ($SubscriptionId -eq [guid]::Empty) {
        throw 'Create requires an explicit -SubscriptionId.'
    }
    if (-not $ApproveAzureChanges -and -not $WhatIfPreference) {
        throw 'Create requires -ApproveAzureChanges after explicit approval of cost and public-access configuration.'
    }
    if (-not $PSCmdlet.ShouldProcess($clusterId,
        "Create a billable 64-vCore zone-redundant cluster with public access $PublicAccess, password authentication, and no firewall rules")) {
        Write-Host 'No Azure changes made.'
        return $plan
    }
    if ([string]::IsNullOrWhiteSpace($AdministratorLogin)) {
        throw 'Create requires -AdministratorLogin. Do not supply a password in plaintext.'
    }
}
if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    throw 'Azure CLI is required. Install it and sign in before using Verify or Create.'
}

try {
    if ($SubscriptionId -eq [guid]::Empty) {
        throw 'Verify requires an explicit -SubscriptionId.'
    }
    $account = Invoke-AzureJson @('account', 'show', '--subscription', $subscription)
    if ($account.id -ine $subscription -or $account.state -ne 'Enabled') {
        throw 'The explicitly selected subscription is not enabled or does not match the requested ID.'
    }
    Write-Host "Subscription: $($account.name) ($subscription)"
    if ($Action -eq 'Verify') {
        return Get-VerifiedCluster
    }
    $provider = Invoke-AzureJson @('provider', 'show', '--namespace', 'Microsoft.HorizonDB',
        '--subscription', $subscription)
    if ($provider.registrationState -ne 'Registered') {
        throw 'Microsoft.HorizonDB is not registered. No provider registration was attempted.'
    }
    $capabilities = @((Invoke-ArmRequest "/subscriptions/$subscription/providers/Microsoft.HorizonDB/locations/$Location/capabilities").value)
    $supported = @($capabilities | Where-Object { $_.location -eq $Location } |
        ForEach-Object {
            if ($_.clusterCapabilities.supportedPostgreSqlVersions.name -contains '17') {
                $_.poolCapabilities.supportedProcessors | Where-Object name -eq 'Intel' |
                    ForEach-Object { $_.supportedGenerations } | Where-Object computeGeneration -eq 1 |
                    ForEach-Object { $_.supportedComputeModels } | Where-Object type -eq 'Provisioned' |
                    ForEach-Object { $_.supportedComputeSizes } | Where-Object vCores -eq 64
            }
        })
    if ($supported.Count -eq 0) {
        throw 'The subscription capabilities do not list PostgreSQL 17 and the required 64-vCore Intel provisioned configuration.'
    }
    $groupExists = Invoke-AzureJson @('group', 'exists', '--name', $ResourceGroup, '--subscription', $subscription)
    if ($groupExists -isnot [bool]) {
        throw 'Azure CLI did not return a boolean resource-group existence result.'
    }
    if ($groupExists) {
        $group = Invoke-AzureJson @('group', 'show', '--name', $ResourceGroup,
            '--subscription', $subscription)
        if ($group.tags.owner -ne $OwnerTagValue) {
            throw "Existing resource group is missing required tag owner=$OwnerTagValue."
        }
        $clusters = @(Invoke-AzureJson @('resource', 'list', '--resource-group', $ResourceGroup,
            '--resource-type', 'Microsoft.HorizonDB/clusters', '--subscription', $subscription))
        if (@($clusters | Where-Object { $_.id -ieq $clusterId -or $_.name -ieq $ClusterName }).Count -gt 0) {
            throw 'The target cluster already exists. Use -Action Verify; this script never overwrites or resets it.'
        }
    }
    if ($null -eq $AdministratorPassword) {
        $AdministratorPassword = Read-Host 'New cluster administrator password' -AsSecureString
    }
    if ($AdministratorPassword.Length -eq 0) {
        throw 'The administrator password must not be empty.'
    }
    if (-not $groupExists) {
        $null = Invoke-AzureJson @('group', 'create', '--name', $ResourceGroup,
            '--location', $Location, '--tags', "owner=$OwnerTagValue", '--subscription', $subscription)
    }

    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($AdministratorPassword)
    $body = $null
    $deployment = $null
    try {
        $deployment = @{
            properties = @{
                mode = 'Incremental'
                template = $template
                parameters = @{
                    clusterName = @{ value = $ClusterName }
                    location = @{ value = $Location }
                    ownerTagValue = @{ value = $OwnerTagValue }
                    highAvailabilityMode = @{ value = $HighAvailabilityMode }
                    publicAccess = @{ value = $PublicAccess }
                    administratorLogin = @{ value = $AdministratorLogin }
                    administratorPassword = @{ value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
                }
            }
        }
        $body = $deployment | ConvertTo-Json -Depth 30 -Compress
        $deploymentName = 'horizondb-tpcc-' + [guid]::NewGuid().ToString('N')
        $deploymentId = "$groupId/providers/Microsoft.Resources/deployments/$deploymentName"
        # Deployment requests use the ARM deployment API, not the HorizonDB resource API.
        $resourceApiVersion = $apiVersion
        $apiVersion = '2022-09-01'
        $validation = Invoke-ArmRequest "$deploymentId/validate" 'POST' $body
        if ($validation.error -or $validation.properties.error) {
            throw 'ARM validation reported an error. The cluster deployment was not submitted.'
        }
        $null = Invoke-ArmRequest $deploymentId 'PUT' $body
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $body = $null
        $deployment = $null
    }
    Write-Host "Deployment submitted: $deploymentName"
    $deadline = [datetime]::UtcNow.AddMinutes($TimeoutMinutes)
    do {
        $status = Invoke-ArmRequest $deploymentId
        $state = $status.properties.provisioningState
        if ($state -in @('Failed', 'Canceled', 'Cancelled')) {
            throw "Deployment $deploymentName ended in $state. Inspect its operations in the portal; no cleanup or retry was attempted."
        }
        if ($state -eq 'Succeeded') { break }
        if ([datetime]::UtcNow -ge $deadline) {
            throw "Timed out waiting for $deploymentName. It may still be running; inspect the portal before any retry."
        }
        Start-Sleep -Seconds 15
    } while ($true)
    $apiVersion = $resourceApiVersion
    return Get-VerifiedCluster
}
finally {
    $script:armToken = $null
}
