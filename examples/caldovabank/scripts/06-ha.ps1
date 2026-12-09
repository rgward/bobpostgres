[CmdletBinding()]
param(
    [ValidateSet('Inspect','Validate','Provision')][string]$Phase = 'Inspect',
    [ValidateSet('Foundation','Horizon')][string]$Target = 'Foundation',
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [switch]$Approve
)
. "$PSScriptRoot\Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
if ($Phase -eq 'Provision' -and -not $Approve) { throw 'HA provisioning requires explicit -Approve.' }
Assert-Operator $SubscriptionId
$id = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.HorizonDB/clusters/caldova-bank-database"
$cluster = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${id}?api-version=2026-01-20-preview",'-o','json') -Json
$pool = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${id}/pools/DefaultPool?api-version=2026-10-01-preview",'-o','json') -Json
$replicas = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${id}/pools/DefaultPool/replicas?api-version=2026-05-01-preview",'-o','json') -Json
$vmId = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.Compute/virtualMachines/caldova-database"
$primary = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${vmId}?api-version=2024-11-01",'-o','json') -Json
if ($cluster.location -ne 'centralus' -or $cluster.properties.provisioningState -ne 'Succeeded' -or
    $pool.properties.computeModel.type -ne 'Provisioned' -or
    $pool.properties.computeModel.computeProcessor -ne 'Intel' -or
    $pool.properties.computeModel.vCores -ne 8 -or
    $primary.location -ne 'centralus' -or $primary.zones[0] -ne '1' -or
    $primary.properties.hardwareProfile.vmSize -ne 'Standard_E8ds_v5') {
    throw 'Existing primary hardware/region does not match the approved HA migration.'
}
$writers = @($replicas.value | Where-Object { $_.properties.role -eq 'ReadWrite' })
$readers = @($replicas.value | Where-Object { $_.properties.role -eq 'Read' })
if ($writers.Count -ne 1 -or $writers[0].properties.availabilityZone -ne '1' -or
    @($replicas.value | Where-Object { $_.properties.status -ne 'Succeeded' }).Count -or
    @($replicas.value).Count -notin @(1,2) -or
    (@($replicas.value).Count -eq 2 -and (
        $readers.Count -ne 1 -or $readers[0].name -ne 'caldova-bank-database-standby' -or
        $readers[0].properties.availabilityZone -ne '2'))) {
    throw 'Unexpected HorizonDB topology; refusing to replace or relocate replicas.'
}
$control = Get-Control $SubscriptionId $ResourceGroup
$state = Invoke-Control $control '/api/status'
if ($state.phase -notin @('idle','completed','failed','cancelled') -or
    ($state.maintenance -and -not $state.maintenance.done)) {
    throw 'Run or maintenance in progress. HA migration may not overlap benchmark work.'
}
$report = [ordered]@{
    phase = $Phase
    target = $Target
    subscription = $SubscriptionId
    resourceGroup = $ResourceGroup
    primaryZone = '1'
    standbyZone = '2'
    quorumZone = '3'
    horizonReplicas = @($replicas.value).Count
    migrationComplete = $false
    notice = 'Infrastructure preparation only. Patroni, TLS/quorum bootstrap, physical clone, DNS cutover and runtime HA readiness are separate required steps. No benchmark or dataset reset.'
}
if ($Phase -eq 'Inspect') { $report | ConvertTo-Json -Depth 8; return }

$dist = Join-Path $script:Root 'dist'
New-Item -ItemType Directory -Force $dist | Out-Null
$parameters = Join-Path $dist 'ha-foundation.local.json'
$validation = Join-Path $dist 'ha-validation.local.json'
$leaseFile = Join-Path $dist 'ha-leases.local.json'
$leases = @()
$deploymentStarted = $false
$deploymentCompleted = $false
$storage = $null
$templates = @('ha-foundation','horizon-ha')
try {
    $keys = @($primary.properties.osProfile.linuxConfiguration.ssh.publicKeys)
    if ($keys.Count -ne 1 -or $keys[0].keyData -notmatch '^ssh-(rsa|ed25519) ') {
        throw 'Existing primary must supply one recognized public SSH key.'
    }
    [ordered]@{ '$schema'='https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'; contentVersion='1.0.0.0'; parameters=@{ sshPublicKey=@{ value=$keys[0].keyData } } } |
        ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 $parameters
    foreach ($template in $templates) {
        Invoke-Az -Arguments @('bicep','build','--file',"$script:Root\infra\$template.bicep",'--outfile',"$dist\$template.json") | Out-Null
    }
    if ($Phase -eq 'Validate') {
        foreach ($template in $templates) {
            $args = @('deployment','group','validate','--subscription',$SubscriptionId,'-g',$ResourceGroup,
                '--template-file',"$dist\$template.json",'--validation-level','Provider','-o','json')
            if ($template -eq 'ha-foundation') { $args += @('--parameters',"@$parameters") }
            $result = Invoke-Az -Arguments $args -Json
            if ($result.properties.provisioningState -ne 'Succeeded') { throw "HA validation failed: $template" }
            $preview = @('deployment','group','what-if','--subscription',$SubscriptionId,'-g',$ResourceGroup,
                '--template-file',"$dist\$template.json",'--no-pretty-print','-o','json')
            if ($template -eq 'ha-foundation') { $preview += @('--parameters',"@$parameters") }
            $changes = Invoke-Az -Arguments $preview -Json
            $changes | ConvertTo-Json -Depth 60 | Set-Content -Encoding utf8 "$dist\$template.whatif.local.json"
            foreach ($change in $changes.changes) {
                if ($change.changeType -notin @('Create','NoChange','Ignore')) {
                    throw "HA preview includes $($change.changeType) at $($change.resourceId). Inspect before any provisioning."
                }
            }
        }
        @{
            subscription=$SubscriptionId; resourceGroup=$ResourceGroup
            validatedAt=[DateTimeOffset]::UtcNow.ToString('o')
            hashes=@{ foundation=(Get-FileHash "$dist\ha-foundation.json").Hash; horizon=(Get-FileHash "$dist\horizon-ha.json").Hash }
            parametersHash=(Get-FileHash $parameters).Hash
        } | ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 $validation
        $report['validated'] = $true
    } else {
        if (-not (Test-Path $validation)) { throw 'Validate the exact HA templates before provisioning.' }
        $receipt = Get-Content $validation -Raw | ConvertFrom-Json
        if ($receipt.subscription -ne $SubscriptionId -or $receipt.resourceGroup -ne $ResourceGroup -or
            [DateTimeOffset]::UtcNow - [DateTimeOffset]::Parse($receipt.validatedAt) -gt [TimeSpan]::FromHours(1) -or
            $receipt.hashes.foundation -ne (Get-FileHash "$dist\ha-foundation.json").Hash -or
            $receipt.hashes.horizon -ne (Get-FileHash "$dist\horizon-ha.json").Hash -or
            $receipt.parametersHash -ne (Get-FileHash $parameters).Hash) {
            throw 'HA validation is stale or differs from the current templates/parameters. Validate again.'
        }
        if (Test-Path $leaseFile) { throw 'Prior HA exclusion leases require inspection before retrying. Do not automatically break them.' }
        $outputs = Get-Outputs $SubscriptionId $ResourceGroup
        $storage = $outputs.storageName.value
        foreach ($blob in @('maintenance.json','active.json')) {
            $leaseId = [guid]::NewGuid().ToString()
            $leases += @{ blob=$blob; id=$leaseId }
            @{ storage=$storage; leases=$leases } | ConvertTo-Json -Depth 8 | Set-Content -Encoding utf8 $leaseFile
            Invoke-Az -Arguments @('storage','blob','lease','acquire','--subscription',$SubscriptionId,
                '--auth-mode','login','--account-name',$storage,'--container-name','control',
                '--blob-name',$blob,'--lease-duration','-1','--proposed-lease-id',$leaseId,'-o','none') | Out-Null
        }
        foreach ($blob in @('maintenance.json','active.json')) {
            $stateFile = Join-Path $dist "ha-$blob.local.json"
            try {
                Invoke-Az -Arguments @('storage','blob','download','--subscription',$SubscriptionId,
                    '--auth-mode','login','--account-name',$storage,'--container-name','control',
                    '--name',$blob,'--file',$stateFile,'--overwrite','true','--no-progress') | Out-Null
                $latest = Get-Content $stateFile -Raw | ConvertFrom-Json
                if (($blob -eq 'active.json' -and $latest.phase -notin @('idle','completed','failed','cancelled')) -or
                    ($blob -eq 'maintenance.json' -and $latest -and -not $latest.done)) {
                    throw 'Run or maintenance began during HA preparation. No deployment started.'
                }
            } finally { if (Test-Path $stateFile) { [IO.File]::Delete($stateFile) } }
        }
        $deploymentStarted = $true
        $provisionTemplates = if ($Target -eq 'Foundation') { @('ha-foundation') } else { @('horizon-ha') }
        foreach ($template in $provisionTemplates) {
            $args = @('deployment','group','create','--subscription',$SubscriptionId,'-g',$ResourceGroup,
                '--name',"caldova-$template",'--template-file',"$dist\$template.json",'-o','json')
            if ($template -eq 'ha-foundation') { $args += @('--parameters',"@$parameters") }
            $result = Invoke-Az -Arguments $args -Json
            if ($result.properties.provisioningState -ne 'Succeeded') { throw "HA provisioning failed: $template" }
        }
        $deploymentCompleted = $true
        $report['infrastructureProvisioned'] = $true
    }
    $report | ConvertTo-Json -Depth 8
} finally {
    if (Test-Path $parameters) { [IO.File]::Delete($parameters) }
    if (-not $deploymentStarted -or $deploymentCompleted) {
        foreach ($lease in $leases) {
            Invoke-Az -Arguments @('storage','blob','lease','release','--subscription',$SubscriptionId,
                '--auth-mode','login','--account-name',$storage,'--container-name','control',
                '--blob-name',$lease.blob,'--lease-id',$lease.id) | Out-Null
        }
        if ($leases.Count -and (Test-Path $leaseFile)) { [IO.File]::Delete($leaseFile) }
    } elseif ($leases.Count) {
        Write-Warning "HA deployment outcome needs inspection. Exclusion leases retained in $leaseFile; do not resume benchmarks or break leases until Azure operations are terminal."
    }
}
