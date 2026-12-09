$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$deployScript = Join-Path $root 'deploy-centralus-windows.ps1'
$databaseScript = Join-Path $root 'create-centralus-tpcc-database.ps1'
$clusterScript = Join-Path $root 'create-horizondb-cluster.ps1'
$bicepPath = Join-Path $root 'infra\centralus-client.bicep'
$installerPath = Join-Path $root 'infra\scripts\install-windows-client.ps1'
$pgtclPath = Join-Path $root 'infra\scripts\preflight-pgtcl.tcl'
$passed = 0

function Assert {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-Parses {
    param([string]$Path)
    $tokens = $null
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseFile($Path, [ref]$tokens, [ref]$errors)
    Assert ($errors.Count -eq 0) "PowerShell syntax errors in $Path."
}

try {
    foreach ($path in @($deployScript, $databaseScript, $clusterScript, $installerPath)) {
        Assert-Parses $path
    }
    $passed++

    $oldAz = Get-Item Function:\az -ErrorAction SilentlyContinue
    function global:az { throw 'Offline Plan unexpectedly invoked Azure CLI.' }
    try {
        $plan = & $deployScript -Action Plan
        Assert ($plan.location -eq 'centralus') 'Default target must be Central US.'
        Assert ($plan.resource_group -eq 'horizondb-tpcc-rg') 'Plan used the wrong resource group.'
        Assert ($plan.cluster_name -eq 'horizondb-tpcc') 'Plan used the wrong cluster.'
        Assert ($plan.public_access -eq 'Disabled') 'Cluster public access must be disabled.'
        Assert ($plan.client_public_ip -eq $false) 'The Windows client must not receive a public IP.'
        Assert ($plan.client_size -eq 'Standard_D64ds_v5') 'The client VM size is not exact.'
        Assert ($plan.hammerdb -match '6\.1\.1 Windows x64') 'Plan did not select HammerDB 6.1.1 Windows x64.'
        $null = & $deployScript -Action Deploy -WhatIf
    }
    finally {
        Remove-Item Function:\az -ErrorAction SilentlyContinue
        if ($oldAz) { Set-Item Function:\global:az $oldAz.ScriptBlock }
    }
    $passed++

    $databasePlan = & $databaseScript -Action Plan
    Assert ($databasePlan.database -eq 'tpcc_smoke') 'Post-deploy target database is incorrect.'
    Assert ($databasePlan.schema -eq 'No schema loaded') 'Database plan must not load a schema.'
    Assert ($databasePlan.benchmark -eq 'Not run') 'Database plan must not run a benchmark.'
    $fullDatabasePlan = & $databaseScript -Action Plan -DatabaseName tpcc
    Assert ($fullDatabasePlan.database -eq 'tpcc') 'Full profile database plan is incorrect.'
    $unsafeDatabaseRejected = $false
    try { $null = & $databaseScript -Action Plan -DatabaseName 'tpcc; DROP DATABASE postgres' }
    catch { $unsafeDatabaseRejected = $true }
    Assert $unsafeDatabaseRejected 'Database creation must reject names outside the fixed profiles.'
    $dbSource = Get-Content -LiteralPath $databaseScript -Raw
    Assert ($dbSource -match 'ApproveDatabaseCreation') 'Database creation is not separately gated.'
    Assert ($dbSource -notmatch 'CREATE SCHEMA|buildschema|vurun|vucreate') 'Database action contains schema or benchmark behavior.'
    $passed++

    $template = Get-Content -LiteralPath (Join-Path $root 'horizondb-cluster.template.json') -Raw |
        ConvertFrom-Json
    Assert ($template.parameters.publicAccess.defaultValue -eq 'Disabled') 'Public access must remain disabled by default.'
    Assert ($template.resources[0].properties.network.publicAccess -eq "[parameters('publicAccess')]") 'Template is not reusable for private access.'
    $clusterSource = Get-Content -LiteralPath $clusterScript -Raw
    Assert ($clusterSource -match 'publicAccess -ne \$PublicAccess') 'Verify does not enforce the requested public-access mode.'
    $passed++

    $bicep = Get-Content -LiteralPath $bicepPath -Raw
    foreach ($required in @(
        'param location string = ''centralus''',
        "vmSize: 'Standard_D64ds_v5'",
        "sku: '2025-datacenter-azure-edition'",
        "securityType: 'TrustedLaunch'",
        "patchMode: 'AutomaticByPlatform'",
        "assessmentMode: 'AutomaticByPlatform'",
        'param ownerTagValue string',
        'owner: ownerTagValue',
        "defaultOutboundAccess: false",
        "name: 'privatelink.horizondb.azure.com'"
    )) {
        Assert ($bicep.Contains($required)) "Bicep is missing required setting: $required"
    }
    Assert ($bicep -notmatch 'publicIPAddresses.*clientNic') 'Bicep appears to attach a public IP to the client NIC.'
    $bicepJson = & az bicep build --file $bicepPath --stdout
    if ($LASTEXITCODE -ne 0) { throw 'Bicep compilation failed.' }
    $null = $bicepJson | ConvertFrom-Json
    $passed++

    $installer = Get-Content -LiteralPath $installerPath -Raw
    Assert ($installer -match 'HammerDB-6\.1\.1-Prod-Win-x64\.tar\.gz') 'Windows HammerDB archive is missing.'
    Assert ($installer -match '1E1E5206CD6ECFCDDE899A49C020E2CB0BF8C04B4DFC30FA07295936E535C85B') 'HammerDB SHA256 is not pinned.'
    Assert ($installer -match 'postgresql-17\.12-1-windows-x64\.exe') 'PostgreSQL 17 Windows client installer is missing.'
    Assert ($installer -match 'PGTCL_PACKAGE_READY') 'Installer does not run the local Pgtcl package check.'
    Assert (Test-Path -LiteralPath $pgtclPath) 'Pgtcl preflight asset is missing.'
    $pgtcl = Get-Content -LiteralPath $pgtclPath -Raw
    Assert ($pgtcl -match 'package require Pgtcl') 'Pgtcl asset does not load Pgtcl.'
    Assert ($pgtcl -notmatch 'buildschema|CREATE TABLE|CREATE DATABASE') 'Pgtcl preflight contains workload/schema behavior.'
    $passed++

    $dbSource = Get-Content -LiteralPath $databaseScript -Raw
    Assert ($dbSource -match "PGSSLMODE = 'verify-full'") 'Database creation must use certificate-verified TLS.'
    Assert ($dbSource -match 'PGSSLROOTCERT') 'Database creation must use the explicit trusted CA bundle.'
    $deploySource = Get-Content -LiteralPath $deployScript -Raw
    Assert ($deploySource -match 'export-horizondb-ca\.ps1') 'Deployment must prepare the CA bundle on the client.'
    Assert ($deploySource -match 'Endpoints_List|/endpoints') 'Deployment must discover the service-returned endpoint.'
    $assertClientReadyStart = $deploySource.IndexOf('function Assert-ClientReady {')
    $assertClientReadyEnd = $deploySource.IndexOf('function Install-WindowsClient {', $assertClientReadyStart)
    $assertClientReadySource = $deploySource.Substring(
        $assertClientReadyStart, $assertClientReadyEnd - $assertClientReadyStart)
    Assert ($assertClientReadySource -match "'RunPowerShellScript'") 'Client verification must check the guest readiness marker, not a retained installer command.'
    Assert ($assertClientReadySource -match 'client-ready\.json') 'Client verification must read the persistent readiness file.'
    Assert ($assertClientReadySource -notmatch 'install-hammerdb-611') 'Client verification must not depend on a Run Command record removed by patching.'

    . $deployScript -Action Plan | Out-Null
    $oldInvokeAzureJson = (Get-Item Function:\Invoke-AzureJson).ScriptBlock
    $oldRequestArm = (Get-Item Function:\Request-Arm).ScriptBlock
    $fixture = @{
        owner = $OwnerTagValue
        location = $Location
        install_record_exists = $false
        install_record_lookups = 0
        readiness_message = 'HORIZONDB_CLIENT_READY'
        guest_script = ''
    }
    try {
        Set-Item Function:\Invoke-AzureJson -Value ({
            param([string[]]$Arguments)
            switch ($Arguments[0]) {
                'group' { return [pscustomobject]@{ tags = [pscustomobject]@{ owner = $fixture.owner } } }
                'vm' {
                    if ($Arguments -contains 'show') {
                        return [pscustomobject]@{
                            location = $fixture.location
                            zones = @('1')
                            tags = [pscustomobject]@{ owner = $fixture.owner }
                            networkProfile = [pscustomobject]@{ networkInterfaces = @() }
                            hardwareProfile = [pscustomobject]@{ vmSize = 'Standard_D64ds_v5' }
                            storageProfile = [pscustomobject]@{ imageReference = [pscustomobject]@{
                                publisher = 'MicrosoftWindowsServer'
                                offer = 'WindowsServer'
                                sku = '2025-datacenter-azure-edition'
                            } }
                            securityProfile = [pscustomobject]@{
                                securityType = 'TrustedLaunch'
                                uefiSettings = [pscustomobject]@{ secureBootEnabled = $true; vTpmEnabled = $true }
                            }
                            osProfile = [pscustomobject]@{ windowsConfiguration = [pscustomobject]@{
                                patchSettings = [pscustomobject]@{
                                    patchMode = 'AutomaticByPlatform'
                                    assessmentMode = 'AutomaticByPlatform'
                                }
                            } }
                        }
                    }
                    if ($Arguments -contains 'run-command') {
                        $scriptIndex = [array]::IndexOf($Arguments, '--scripts')
                        if ($scriptIndex -lt 0) { throw 'Readiness Run Command did not include a guest script.' }
                        $fixture.guest_script = $Arguments[$scriptIndex + 1]
                        return [pscustomobject]@{ value = @([pscustomobject]@{ message = $fixture.readiness_message }) }
                    }
                    throw "Unexpected VM CLI arguments: $($Arguments -join ' ')"
                }
                'security' { return [pscustomobject]@{ pricingTier = 'Standard'; subPlan = 'P2' } }
                'network' { return [pscustomobject]@{ ipConfigurations = @() } }
                default { throw "Unexpected CLI arguments: $($Arguments -join ' ')" }
            }
        }.GetNewClosure())
        Set-Item Function:\Request-Arm -Value ({
            param(
                [string]$Path,
                [string]$Method = 'GET',
                [object]$Payload,
                [string]$Version,
                [switch]$InstanceView,
                [int]$TimeoutSec = 120
            )
            if ($Path -like '*/runCommands/install-hammerdb-611') {
                $fixture.install_record_lookups++
                if (-not $fixture.install_record_exists) { throw '404: installer Run Command record was deleted.' }
            }
            if ($Path -like '*/privateDnsZoneGroups/*') {
                return [pscustomobject]@{ properties = [pscustomobject]@{
                    privateDnsZoneConfigs = @([pscustomobject]@{ properties = [pscustomobject]@{
                        privateDnsZoneId = '/privateDnsZones/privatelink.horizondb.azure.com'
                    } })
                } }
            }
            if ($Path -like '*/privateEndpoints/*') {
                return [pscustomobject]@{
                    tags = [pscustomobject]@{ owner = $fixture.owner }
                    properties = [pscustomobject]@{
                        privateLinkServiceConnections = @([pscustomobject]@{ properties = [pscustomobject]@{
                            privateLinkServiceConnectionState = [pscustomobject]@{ status = 'Approved' }
                        } })
                    }
                }
            }
            return [pscustomobject]@{ tags = [pscustomobject]@{ owner = $fixture.owner } }
        }.GetNewClosure())

        $clientReady = Assert-ClientReady -ExpectedZone '1'
        Assert ($clientReady.hammerdb -eq '6.1.1 Windows x64') 'Guest readiness verification returned the wrong client profile.'
        Assert ($fixture.install_record_lookups -eq 0) 'Guest readiness verification queried the deleted installer record.'
        Assert ($fixture.guest_script -match 'client-ready\.json' -and
            $fixture.guest_script -match 'PGTCL_PACKAGE_READY') 'Guest verification did not check its persistent metadata and Pgtcl installation.'

        $fixture.readiness_message = ''
        $missingMarkerRejected = $false
        try { $null = Assert-ClientReady -ExpectedZone '1' }
        catch { $missingMarkerRejected = $_.Exception.Message -match 'persistent client readiness marker' }
        Assert $missingMarkerRejected 'Client verification must reject a missing guest readiness marker.'
        Assert ($fixture.install_record_lookups -eq 0) 'Client verification queried the deleted installer record after marker failure.'
    }
    finally {
        Set-Item Function:\Invoke-AzureJson -Value $oldInvokeAzureJson
        Set-Item Function:\Request-Arm -Value $oldRequestArm
    }
    $passed++

    Write-Host "PASS: $passed Central US offline test groups. No Azure resources were deployed."
}
finally {
    Remove-Item Function:\global:az -ErrorAction SilentlyContinue
}
