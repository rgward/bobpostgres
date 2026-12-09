$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$scriptPath = Join-Path $root 'create-horizondb-cluster.ps1'
$subscription = '11111111-2222-4333-8444-555555555555'
$owner = 'benchmark-owner'
$groupId = "/subscriptions/$subscription/resourceGroups/horizondb-tpcc-rg"
$clusterId = "$groupId/providers/Microsoft.HorizonDB/clusters/horizondb-tpcc"
$oldAz = Get-Item Function:\az -ErrorAction SilentlyContinue
$oldRest = Get-Item Function:\Invoke-RestMethod -ErrorAction SilentlyContinue
$passed = 0

function Assert {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw $Message }
}

function Assert-Throws {
    param([scriptblock]$Operation, [string]$Pattern)
    $thrown = $false
    try { $null = & $Operation }
    catch {
        if ($_.Exception.Message -notmatch $Pattern) { throw }
        $thrown = $true
    }
    Assert $thrown "Expected an error matching: $Pattern"
}

function Reset-Fixture {
    $global:HorizonClusterTest = @{
        Calls = [Collections.Generic.List[string]]::new()
        GroupExists = $true
        ClusterExists = $true
        ValidationFails = $false
        DeploymentFails = $false
        SubmittedBody = $null
        Cluster = [pscustomobject]@{
            location = 'centralus'
            tags = @{ owner = $owner }
            properties = @{
                postgreSqlVersion = '17'
                provisioningState = 'Succeeded'
                state = 'Ready'
                aiModelManagement = 'Disabled'
                backup = @{ retentionDays = 7; geoRedundancy = 'Disabled' }
                network = @{ publicAccess = 'Disabled' }
                readWritePool = @{ designatedPoolResourceId = "$clusterId/pools/defaultpool" }
            }
        }
        Pool = [pscustomobject]@{
            properties = @{
                provisioningState = 'Succeeded'
                state = 'Ready'
                nodeCount = 2
                computeModel = @{ type = 'Provisioned'; computeProcessor = 'Intel'; computeGeneration = 1; vCores = 64 }
                highAvailability = @{ mode = 'ZoneRedundant' }
            }
        }
        Nodes = @(
            @{ name = 'node-1'; properties = @{ role = 'ReadWrite'; availabilityZone = '1' } },
            @{ name = 'node-0'; properties = @{ role = 'ReadOnly'; availabilityZone = '2' } }
        )
    }
}

function global:az {
    $arguments = @($args)
    $command = $arguments[0..1] -join ' '
    $global:HorizonClusterTest.Calls.Add("CLI $command")
    $global:LASTEXITCODE = 0
    switch ($command) {
        'account show' { return '{"id":"11111111-2222-4333-8444-555555555555","name":"Offline fixture","state":"Enabled"}' }
        'account get-access-token' { return '{"accessToken":"offline-fixture-token"}' }
        'provider show' { return '{"registrationState":"Registered"}' }
        'group exists' { return $global:HorizonClusterTest.GroupExists.ToString().ToLowerInvariant() }
        'group show' { return '{"name":"horizondb-tpcc-rg","tags":{"owner":"benchmark-owner"}}' }
        'resource list' {
            if ($global:HorizonClusterTest.ClusterExists) { return '[{"name":"horizondb-tpcc"}]' }
            return '[]'
        }
        'group create' { return '{}' }
        default { throw "Unexpected Azure CLI call: $command" }
    }
}

function global:Invoke-RestMethod {
    param($Uri, $Method, $Headers, $TimeoutSec, $Body, $ContentType)
    $path = ([uri]$Uri).AbsolutePath
    $global:HorizonClusterTest.Calls.Add("$Method $path")
    if ($path -like '*/capabilities') {
        return @{ value = @(@{
            location = 'centralus'
            clusterCapabilities = @{ supportedPostgreSqlVersions = @(@{ name = '17' }) }
            poolCapabilities = @{ supportedProcessors = @(@{
                name = 'Intel'
                supportedGenerations = @(@{
                    computeGeneration = 1
                    supportedComputeModels = @(@{
                        type = 'Provisioned'
                        supportedComputeSizes = @(@{ vCores = 64 })
                    })
                })
            }) }
        }) }
    }
    if ($path -like '*/validate') {
        Assert ($Method -eq 'POST') 'Validation must be a POST.'
        if ($global:HorizonClusterTest.ValidationFails) { throw 'Simulated ARM validation failure.' }
        return @{ properties = @{ provisioningState = 'Succeeded' } }
    }
    if ($path -like '*/deployments/*') {
        Assert ($Uri -like '*api-version=2022-09-01') 'Deployment API version is incorrect.'
        if ($Method -eq 'PUT') {
            $global:HorizonClusterTest.SubmittedBody = $Body | ConvertFrom-Json
            return @{ properties = @{ provisioningState = 'Running' } }
        }
        if ($global:HorizonClusterTest.DeploymentFails) {
            return @{ properties = @{ provisioningState = 'Failed' } }
        }
        return @{ properties = @{ provisioningState = 'Succeeded' } }
    }
    Assert ($Uri -like '*api-version=2026-10-01-preview') 'Resource API version was not restored.'
    Assert ($Method -eq 'GET') 'Existing cluster resources must only be read.'
    if ($path -like '*/nodes') { return @{ value = $global:HorizonClusterTest.Nodes } }
    if ($path -like '*/pools/defaultpool') { return $global:HorizonClusterTest.Pool }
    if ($path -like '*/clusters/horizondb-tpcc') { return $global:HorizonClusterTest.Cluster }
    throw "Unexpected ARM path: $path"
}

try {
    $tokens = $null
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseFile($scriptPath, [ref]$tokens, [ref]$errors)
    Assert ($errors.Count -eq 0) 'Creation script has PowerShell syntax errors.'
    $template = Get-Content (Join-Path $root 'horizondb-cluster.template.json') -Raw | ConvertFrom-Json
    Assert ($template.resources.Count -eq 3) 'Expected cluster, pool, and password authentication resources only.'
    Assert ($template.parameters.administratorPassword.type -eq 'secureString') 'Password must be an ARM secureString.'
    Assert ($template.resources[1].properties.computeModel.vCores -eq 64) 'Template must use exactly 64 vCores.'
    Assert ($template.resources[1].properties.nodeCount -eq 2) 'Template must use exactly two nodes.'
    Assert ($template.parameters.highAvailabilityMode.defaultValue -eq 'ZoneRedundant') 'Template must retain zone-redundant HA as the default.'
    Assert ($template.resources[1].properties.highAvailability.mode -eq "[parameters('highAvailabilityMode')]") 'Template must use the selected HA mode.'
    Assert ($template.resources[0].properties.backup.retentionDays -eq 7) 'Template must retain seven-day backups.'
    Assert ($template.resources[1].properties.parameterGroup.parameterGroupResourceId -eq "[parameters('parameterGroupResourceId')]") 'Pool creation must explicitly reference the required default parameter group.'
    Assert ($template.parameters.location.defaultValue -eq 'centralus') 'The reference profile must default to Central US.'
    Assert ($template.parameters.ownerTagValue.type -eq 'string') 'Owner tag must be configurable.'
    Assert ($template.resources[0].tags.owner -eq "[parameters('ownerTagValue')]") 'Cluster must use the configured owner tag.'
    Assert ($template.parameters.parameterGroupResourceId.defaultValue -eq "[concat('/subscriptions/', subscription().subscriptionId, '/providers/Microsoft.HorizonDb/locations/', parameters('location'), '/parameterGroups/default_pg17')]") 'Default parameter group must use the selected regional endpoint.'
    Assert ($template.resources[1].properties.parameterGroup.applyMethod -eq 'PendingReboot') 'Parameter apply method must match the source pool.'
    Assert ($template.resources[1].properties.scheduledMaintenance.maintenanceManagementType -eq 'System') 'Maintenance must remain system-managed.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.Cluster.tags.owner = 'other'
    Assert-Throws { & $scriptPath -Action Verify -SubscriptionId $subscription -OwnerTagValue $owner } 'differs from the source configuration'
    $passed++

    Reset-Fixture
    $plan = & $scriptPath
    Assert ($plan.compute.vCores -eq 64 -and $plan.public_access -eq 'Disabled') 'Plan does not describe the private profile.'
    $westPlan = & $scriptPath -Action Plan -Location westus2
    Assert ($westPlan.location -eq 'westus2') 'Plan must preserve an explicitly selected location.'
    Assert ($global:HorizonClusterTest.Calls.Count -eq 0) 'Plan must not call Azure.'
    $null = & $scriptPath -Action Create -SubscriptionId $subscription -WhatIf
    Assert ($global:HorizonClusterTest.Calls.Count -eq 0) 'WhatIf must not call Azure or require credentials.'
    $passed++

    Assert-Throws { & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -Confirm:$false } 'requires -ApproveAzureChanges'
    Assert ($global:HorizonClusterTest.Calls.Count -eq 0) 'Unapproved creation must fail before Azure calls.'
    $passed++

    Reset-Fixture
    $verified = & $scriptPath -Action Verify -SubscriptionId $subscription -OwnerTagValue $owner
    Assert ($verified.primary_zone -eq '1' -and $verified.standby_zone -eq '2') 'Verification did not identify actual roles and zones.'
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -match '^(PUT|POST|CLI group create)' }).Count -eq 0) 'Verify must be read-only.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.Nodes[0].properties.availabilityZone = '2'
    $global:HorizonClusterTest.Nodes[1].properties.availabilityZone = '1'
    $verified = & $scriptPath -Action Verify -SubscriptionId $subscription -OwnerTagValue $owner
    Assert ($verified.primary_zone -eq '2') 'Verification must observe primary placement, not pin it to the saved example.'
    $global:HorizonClusterTest.Nodes[1].properties.availabilityZone = '2'
    Assert-Throws { & $scriptPath -Action Verify -SubscriptionId $subscription -OwnerTagValue $owner } 'placement matching the selected HA mode'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.Pool.properties.computeModel.vCores = 32
    Assert-Throws { & $scriptPath -Action Verify -SubscriptionId $subscription -OwnerTagValue $owner } 'differs from the source'
    $passed++

    Reset-Fixture
    Assert-Throws {
        & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -ApproveAzureChanges -Confirm:$false
    } 'target cluster already exists'
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -match '^(PUT|POST|CLI group create)' }).Count -eq 0) 'Existing-target refusal must not mutate anything.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.ClusterExists = $false
    $password = ConvertTo-SecureString 'Offline-fixture-only_123!' -AsPlainText -Force
    $created = & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -AdministratorPassword $password -ApproveAzureChanges -Confirm:$false
    Assert ($created.state -eq 'Ready') 'Approved simulated deployment must verify readiness.'
    Assert ($global:HorizonClusterTest.SubmittedBody.properties.mode -eq 'Incremental') 'Deployment must be incremental.'
    Assert ($global:HorizonClusterTest.SubmittedBody.properties.parameters.administratorPassword.value -eq 'Offline-fixture-only_123!') 'Secure password was not passed to ARM in memory.'
    Assert (($created | ConvertTo-Json) -notmatch 'Offline-fixture-only|offline-fixture-token') 'Creation output must not contain credentials.'
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -like 'PUT *' }).Count -eq 1) 'Only one deployment submission is allowed.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.GroupExists = $false
    $global:HorizonClusterTest.ClusterExists = $false
    $null = & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -AdministratorPassword $password -ApproveAzureChanges -Confirm:$false
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -eq 'CLI group create' }).Count -eq 1) 'Approved creation must create an absent group exactly once.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.ClusterExists = $false
    $global:HorizonClusterTest.ValidationFails = $true
    Assert-Throws {
        & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -AdministratorPassword $password -ApproveAzureChanges -Confirm:$false
    } 'Simulated ARM validation failure'
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -like 'PUT *' }).Count -eq 0) 'Validation failure must prevent deployment.'
    $passed++

    Reset-Fixture
    $global:HorizonClusterTest.ClusterExists = $false
    $global:HorizonClusterTest.DeploymentFails = $true
    Assert-Throws {
        & $scriptPath -Action Create -SubscriptionId $subscription -OwnerTagValue $owner -AdministratorLogin tpccadmin -AdministratorPassword $password -ApproveAzureChanges -Confirm:$false
    } 'ended in Failed'
    Assert (@($global:HorizonClusterTest.Calls | Where-Object { $_ -like 'PUT *' }).Count -eq 1) 'Failed deployment must not be resubmitted or repaired.'
    $passed++

    $passed++
    Write-Host "PASS: $passed offline test groups. Azure CLI and ARM were mocked; no resources deployed."
}
finally {
    Remove-Item Function:\az
    Remove-Item Function:\Invoke-RestMethod
    if ($oldAz) { Set-Item Function:\global:az $oldAz.ScriptBlock }
    if ($oldRest) { Set-Item Function:\global:Invoke-RestMethod $oldRest.ScriptBlock }
    Remove-Variable HorizonClusterTest -Scope Global
}
