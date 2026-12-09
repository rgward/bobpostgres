<#
.SYNOPSIS
Create only an empty fixed-profile TPC-C database as a separate post-deploy action.
#>
[CmdletBinding(SupportsShouldProcess = $true, ConfirmImpact = 'High')]
param(
    [ValidateSet('Plan', 'Create')]
    [string]$Action = 'Plan',
    [guid]$SubscriptionId = [guid]::Empty,
    [string]$ResourceGroup = 'horizondb-tpcc-rg',
    [string]$ClusterName = 'horizondb-tpcc',
    [string]$Location = 'centralus',
    [string]$AdministratorLogin = 'tpccadmin',
    [ValidateSet('tpcc_smoke', 'tpcc')]
    [string]$DatabaseName = 'tpcc_smoke',
    [ValidatePattern('^[a-zA-Z0-9-]{3,30}$')]
    [string]$NamePrefix = 'hdb-tpcc',
    [ValidateNotNullOrEmpty()]
    [string]$OwnerTagValue = 'benchmark-owner',
    [string]$CaBundle = 'C:\hdbperf\certs\horizondb-trusted-ca.pem',
    [Security.SecureString]$AdministratorPassword,
    [switch]$ApproveDatabaseCreation
)

$ErrorActionPreference = 'Stop'
$subscription = $SubscriptionId.ToString()
$vmId = "/subscriptions/$subscription/resourceGroups/$ResourceGroup/providers/Microsoft.Compute/virtualMachines/$NamePrefix-client"
$clusterId = "/subscriptions/$subscription/resourceGroups/$ResourceGroup/providers/Microsoft.HorizonDB/clusters/$ClusterName"
$plan = [pscustomobject]@{
    cluster_resource_id = $clusterId
    vm_resource_id = $vmId
    location = $Location
    database = $DatabaseName
    operation = 'CREATE DATABASE only'
    schema = 'No schema loaded'
    benchmark = 'Not run'
}
if ($Action -eq 'Plan' -or $WhatIfPreference) { return $plan }
if ($SubscriptionId -eq [guid]::Empty) { throw 'Create requires an explicit -SubscriptionId.' }
if (-not $ApproveDatabaseCreation) {
    throw 'Creating the database requires a separate explicit -ApproveDatabaseCreation.'
}
if (-not $PSCmdlet.ShouldProcess("$clusterId/$DatabaseName",
    "Create one empty $DatabaseName database and verify that it contains no user tables")) {
    return $plan
}
if ($null -eq $AdministratorPassword) {
    $AdministratorPassword = Read-Host "Password for $AdministratorLogin (masked)" -AsSecureString
}
if ($AdministratorPassword.Length -eq 0) { throw 'The database password must not be empty.' }

$token = & az account get-access-token --subscription $subscription `
    --resource https://management.azure.com/ --query accessToken -o tsv --only-show-errors
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($token)) { throw 'Azure authentication failed.' }
$cluster = Invoke-RestMethod -Uri "https://management.azure.com${clusterId}?api-version=2026-10-01-preview" `
    -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 120
if ($cluster.name -ne $ClusterName -or $cluster.tags.owner -ne $OwnerTagValue -or
    $cluster.location -ne $Location -or $cluster.properties.postgreSqlVersion -ne '17' -or
    $cluster.properties.network.publicAccess -ne 'Disabled' -or
    $cluster.properties.provisioningState -ne 'Succeeded' -or $cluster.properties.state -ne 'Ready') {
    throw 'The service returned a cluster that differs from the configured target.'
}
$endpoints = Invoke-RestMethod -Uri "https://management.azure.com${clusterId}/endpoints?api-version=2026-10-01-preview" `
    -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 120
$primary = @($endpoints.value | Where-Object {
    $_.properties.scope -eq 'Cluster' -and $_.properties.role -eq 'ReadWrite'
})
if ($primary.Count -ne 1) { throw 'The API did not return exactly one read-write cluster endpoint.' }
$hostname = $primary[0].properties.fullyQualifiedDomainName
if ($hostname -notmatch '^[a-z0-9.-]+\.horizondb\.azure\.com$' -or
    -not $hostname.StartsWith("$ClusterName.", [StringComparison]::OrdinalIgnoreCase) -or
    $AdministratorLogin -cnotmatch '^[A-Za-z][A-Za-z0-9_]{0,62}$' -or
    $CaBundle -notmatch '^[A-Za-z]:\\[A-Za-z0-9 ._\\-]+\.pem$') {
    throw 'The endpoint, administrator login, or CA bundle path is invalid.'
}
$privateEndpointId = "/subscriptions/$subscription/resourceGroups/$ResourceGroup/providers/Microsoft.Network/privateEndpoints/$NamePrefix-pe"
$privateEndpoint = Invoke-RestMethod -Uri "https://management.azure.com${privateEndpointId}?api-version=2024-07-01" `
    -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 120
if ($privateEndpoint.tags.owner -ne $OwnerTagValue -or
    $privateEndpoint.properties.privateLinkServiceConnections[0].properties.privateLinkServiceId -ine $clusterId) {
    throw 'The private endpoint does not belong to the configured owner and cluster.'
}
$endpointNic = Invoke-RestMethod -Uri "https://management.azure.com$($privateEndpoint.properties.networkInterfaces[0].id)?api-version=2024-07-01" `
    -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 120
$privateIps = @($endpointNic.properties.ipConfigurations | ForEach-Object { $_.properties.privateIPAddress })
if ($privateIps.Count -ne 1) {
    throw 'Expected exactly one private endpoint IP.'
}
$privateIp = [string]$privateIps[0]
$parsedPrivateIp = $null
if (-not [Net.IPAddress]::TryParse($privateIp, [ref]$parsedPrivateIp) -or
    $parsedPrivateIp.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork -or
    $privateIp -notmatch '^(10\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.)') {
    throw 'The selected private endpoint did not return a private IPv4 address.'
}
$commandId = "$vmId/runCommands/create-tpcc-database-" + [guid]::NewGuid().ToString('N')
$guest = @'
param([string]$DatabasePassword)
$ErrorActionPreference = 'Stop'
$env:PGPASSWORD = $DatabasePassword
$env:PGHOST = '__HOST__'
$env:PGHOSTADDR = '__PRIVATE_IP__'
$env:PGPORT = '5432'
$env:PGSSLMODE = 'verify-full'
$env:PGSSLROOTCERT = '__CA_BUNDLE__'
$psql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
try {
    if (-not (Test-Path -LiteralPath $env:PGSSLROOTCERT)) { throw 'The trusted CA bundle is missing on the client.' }
    $exists = & $psql -X -w -U '__USER__' -d postgres -v ON_ERROR_STOP=1 -Atc "SELECT 1 FROM pg_database WHERE datname='__DATABASE__'"
    if ($LASTEXITCODE -ne 0) { throw 'Database existence query failed.' }
    if ([string]::IsNullOrWhiteSpace($exists)) {
        & $psql -X -w -U '__USER__' -d postgres -v ON_ERROR_STOP=1 -c 'CREATE DATABASE __DATABASE__'
        if ($LASTEXITCODE -ne 0) { throw 'CREATE DATABASE failed.' }
    }
    $tableCount = & $psql -X -w -U '__USER__' -d __DATABASE__ -v ON_ERROR_STOP=1 -Atc "SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"
    if ($LASTEXITCODE -ne 0 -or [int]$tableCount -ne 0) {
        throw 'The selected TPC-C database is not empty; no schema or benchmark change was attempted.'
    }
    Write-Output 'TPCC_EMPTY_DATABASE_READY'
}
finally {
    Remove-Item Env:PGPASSWORD, Env:PGHOST, Env:PGHOSTADDR, Env:PGPORT, Env:PGSSLMODE, Env:PGSSLROOTCERT -ErrorAction SilentlyContinue
}
'@.Replace('__HOST__', $hostname).Replace('__PRIVATE_IP__', $privateIp).Replace('__CA_BUNDLE__', $CaBundle).Replace('__USER__', $AdministratorLogin).Replace('__DATABASE__', $DatabaseName)

$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($AdministratorPassword)
$payload = $null
try {
    $payload = @{
        location = $Location
        properties = @{
            source = @{ script = $guest }
            protectedParameters = @(@{
                name = 'DatabasePassword'
                value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
            })
            timeoutInSeconds = 300
            asyncExecution = $false
            treatFailureAsDeploymentFailure = $true
        }
    }
    $body = $payload | ConvertTo-Json -Depth 15 -Compress
    $result = Invoke-RestMethod -Method Put `
        -Uri "https://management.azure.com${commandId}?api-version=2024-11-01" `
        -Headers @{ Authorization = "Bearer $token" } `
        -ContentType 'application/json' -Body $body -TimeoutSec 360
    $deadline = [datetime]::UtcNow.AddMinutes(7)
    while ($result.properties.instanceView.executionState -in @('Pending', 'Creating', 'Running') -and
        [datetime]::UtcNow -lt $deadline) {
        Start-Sleep -Seconds 10
        $result = Invoke-RestMethod -Method Get `
            -Uri "https://management.azure.com${commandId}?api-version=2024-11-01&`$expand=instanceView" `
            -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 120
    }
    $output = [string]$result.properties.instanceView.output
    if ($result.properties.instanceView.executionState -ne 'Succeeded' -or
        $result.properties.instanceView.exitCode -ne 0 -or
        $output -notmatch 'TPCC_EMPTY_DATABASE_READY') {
        throw "Managed Run Command did not confirm an empty $DatabaseName database."
    }
    $plan | Add-Member NoteProperty state 'ReadyEmpty'
    return $plan
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
    $payload = $null
    $body = $null
    $token = $null
}
