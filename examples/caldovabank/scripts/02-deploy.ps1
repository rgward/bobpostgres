[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [ValidateSet('Allocate','Create','Bootstrap','Seed','Reinitialize','Verify')][string]$Phase = 'Create',
    [switch]$Approve,
    [string]$ParametersFile,
    [string]$OperatorIpCidr,
    [switch]$ResumeFailedFoundation,
    [string]$HorizonHost,
    [long]$Rows = 10000000,
    [string]$Confirmation,
    [int]$TimeoutSeconds = 3600
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
if (-not $Approve) { throw 'Deployment/bootstrap/seed requires separate explicit -Approve. Scaffolding approval is not deployment approval.' }
if ($Phase -eq 'Reinitialize' -and (
    $Confirmation -cne 'caldovabank-rg/caldova_bank' -or $Rows -ne 1600000000
)) { throw 'Stock replacement requires -Confirmation caldovabank-rg/caldova_bank and -Rows 1600000000 after explicit destructive approval.' }
Push-Location $script:Root
try {
    if ($Phase -eq 'Allocate') {
        Assert-Operator $SubscriptionId
        $exists = (Invoke-Az -Arguments @('group','exists','--subscription',$SubscriptionId,'-n',$ResourceGroup,'-o','tsv')) -eq 'true'
        if (-not $exists) {
            Invoke-Az -Arguments @('group','create','--subscription',$SubscriptionId,'-n',$ResourceGroup,'-l','centralus','--tags','demo=caldovabank') | Out-Null
        }
        $resources = @(Invoke-Az -Arguments @('resource','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-o','json') -Json)
        Assert-OwnedResources -Resources $resources
        $cluster = @($resources | Where-Object { $_.type -ieq 'Microsoft.HorizonDB/clusters' })
        if ($cluster.Count) { throw 'Cluster already exists. Inspect its allocation state rather than replaying Allocate; use Create for the verified caldova-bank-database cluster.' }
        $credentials = Get-CredentialsVault
        $python = if ($IsWindows) { "$script:Root\.venv\Scripts\python.exe" } else { "$script:Root/.venv/bin/python" }
        & $python tools/credentials.py --vault-url $credentials.properties.vaultUri --approve
        if ($LASTEXITCODE) { throw 'Credential bootstrap failed; no cluster deployment attempted.' }
        $reference = @{
            '$schema'='https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#'
            contentVersion='1.0.0.0'
            parameters=@{
                administratorPassword=@{
                    reference=@{ keyVault=@{ id=$credentials.id }; secretName='horizon-db-password' }
                }
            }
        }
        $tmp = Join-Path $script:Root ("dist\horizon-reference-" + [guid]::NewGuid() + '.json')
        try {
            [IO.File]::WriteAllText($tmp,($reference | ConvertTo-Json -Depth 10))
            Invoke-Az -Arguments @('deployment','group','validate','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-bank-database-allocation','--template-file','dist/horizon.json','--parameters',"@$tmp") | Out-Null
            Invoke-Az -Arguments @('deployment','group','create','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-bank-database-allocation','--template-file','dist/horizon.json','--parameters',"@$tmp") | Out-Null
        } finally { if (Test-Path $tmp) { [IO.File]::Delete($tmp) } }
        Write-Host 'HorizonDB allocation finished. Create must still verify a single healthy 8-core primary; no live benchmark readiness is inferred.'
        return
    }
    if ($Phase -eq 'Create') {
        $permissionBlockers = @(Get-FoundationPermissionBlockers $SubscriptionId $ResourceGroup)
        if ($permissionBlockers.Count) { throw ($permissionBlockers -join '; ') }
        $horizonId = "/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup/providers/Microsoft.HorizonDB/clusters/caldova-bank-database"
        $cluster = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${horizonId}?api-version=2026-01-20-preview",'-o','json') -Json
        $replicas = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com$horizonId/pools/DefaultPool/replicas?api-version=2026-10-01-preview",'-o','json') -Json
        $firewall = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com$horizonId/pools/DefaultPool/firewallRules?api-version=2026-01-20-preview",'-o','json') -Json
        $rules = @($firewall.value)
        $azureServicesAllowed = $rules.Count -eq 1 -and
            $rules[0].properties.startIpAddress -eq '0.0.0.0' -and
            $rules[0].properties.endIpAddress -eq '0.0.0.0'
        if ($cluster.location -ne 'centralus' -or $cluster.properties.vCores -ne 8 -or
            $cluster.properties.replicaCount -ne 1 -or $cluster.properties.provisioningState -ne 'Succeeded' -or
            $cluster.properties.network.publicNetworkAccess -ne 'Enabled' -or -not $azureServicesAllowed -or
            @($replicas.value).Count -ne 1 -or $replicas.value[0].properties.role -ne 'ReadWrite' -or
            $replicas.value[0].properties.status -ne 'Succeeded') {
            throw 'An allocated single-primary 8-core HorizonDB with only approved Azure-services access is required. Run approved Allocate or inspect the failed allocation; regional capabilities are not allocation proof.'
        }
        if (-not $ParametersFile -or -not (Test-Path $ParametersFile)) { throw '-ParametersFile is required; see infra/parameters.example.json. No secrets belong in that file.' }
        if (-not (Test-Path dist/app.zip) -or -not (Test-Path dist/workers.zip)) { throw 'Run scripts/01-build.ps1 first (without -SkipPackage).' }
        $meta = Get-Content dist/build.json -Raw | ConvertFrom-Json
        $hash = (Get-FileHash dist/workers.zip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($meta.'workers.zip' -ne $hash) { throw 'Worker package differs from build manifest.' }
        if ($meta.'app.zip' -ne (Get-FileHash dist/app.zip -Algorithm SHA256).Hash.ToLowerInvariant()) { throw 'App package differs from build manifest.' }
        foreach ($source in $meta.sourceFiles.PSObject.Properties) {
            $file = Join-Path $script:Root $source.Name
            if (-not (Test-Path $file) -or (Get-FileHash $file -Algorithm SHA256).Hash.ToLowerInvariant() -ne $source.Value) {
                throw "Source changed since package build: $($source.Name). Run full 01-build.ps1."
            }
        }
        $param = Get-Content $ParametersFile -Raw | ConvertFrom-Json -Depth 30
        $allowed = @('deployerObjectId','sshPublicKey','dataDiskGiB','dataDiskIops','dataDiskMBps')
        foreach ($property in $param.parameters.PSObject.Properties.Name) {
            if ($property -notin $allowed) { throw "Unexpected parameter $property. No credentials or topology substitutions allowed." }
        }
        if ($param.parameters.deployerObjectId.value -ne '6da7c2dd-8e2e-469f-a216-c384312e2a2d') { throw 'deployerObjectId must be the approved operator.' }
        Assert-Operator $SubscriptionId
        Assert-OperatorIp $OperatorIpCidr
        if ($param.parameters.sshPublicKey.value -notmatch '^(ssh-rsa|ssh-ed25519|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+') { throw 'Supply your existing valid SSH public key, never a private key.' }
        $repairExisting = [bool]$ResumeFailedFoundation
        if ($ResumeFailedFoundation) {
            $null = Assert-FoundationResume $SubscriptionId $ResourceGroup
        } else {
            $existing = @(Invoke-Az -Arguments @('deployment','group','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'--query',"[?name=='caldova-foundation'].properties.provisioningState",'-o','json') -Json)
            if ($existing.Count -eq 1 -and $existing[0] -eq 'Succeeded') {
                $repairExisting = $true
                $control = Get-Control $SubscriptionId $ResourceGroup
                $state = Invoke-Control $control '/api/status'
                if ($state.phase -notin @('idle','completed','failed','cancelled') -or
                    ($state.maintenance -and -not $state.maintenance.done)) {
                    throw 'Cannot update agents during a run or unfinished maintenance.'
                }
            }
        }
        # Read-only preflight first. It deliberately does not create/register/repair anything.
        $check = (& "$PSScriptRoot/00-preflight.ps1" -SubscriptionId $SubscriptionId -ResourceGroup $ResourceGroup -ResumeFailedFoundation:$ResumeFailedFoundation | Out-String | ConvertFrom-Json -Depth 50)
        $hardBlockers = @($check.blockers | Where-Object { $_ -notmatch '^(Undeployed:|HorizonDB subscription quota)' })
        if ($hardBlockers.Count) { throw "Read-only preflight blocked creation: $($hardBlockers -join '; ')" }
        $exists = (Invoke-Az -Arguments @('group','exists','--subscription',$SubscriptionId,'-n',$ResourceGroup,'-o','tsv')) -eq 'true'
        if ($exists) {
            $resources = @(Invoke-Az -Arguments @('resource','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-o','json') -Json)
            Assert-OwnedResources -Resources $resources
        } else {
            Invoke-Az -Arguments @('group','create','--subscription',$SubscriptionId,'-n',$ResourceGroup,'-l','centralus','--tags','demo=caldovabank') | Out-Null
        }
        if ($repairExisting) {
            Invoke-Az -Arguments @('deployment','group','create','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-foundation','--template-file','dist/repair.json','--parameters',"operatorIpCidr=$OperatorIpCidr") | Out-Null
        } else {
            Invoke-Az -Arguments @('deployment','group','create','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-foundation','--template-file','dist/main.json','--parameters',"@$ParametersFile","packageSha256=$hash","operatorIpCidr=$OperatorIpCidr") | Out-Null
        }
        $outputs = Get-Outputs $SubscriptionId $ResourceGroup
        Publish-BankAgents $SubscriptionId $ResourceGroup $outputs -Approve -RefreshExisting:$repairExisting
        Invoke-Az -Arguments @('webapp','deploy','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n',$outputs.appName.value,'--src-path','dist/app.zip','--type','zip','--async','false') | Out-Null
        $health = Invoke-RestMethod "$($outputs.appUrl.value)/healthz" -TimeoutSec 60
        if ($health.status -ne 'ok' -or -not $health.configured) { throw 'App health verification failed.' }
        Assert-IpRestriction $SubscriptionId $ResourceGroup $outputs
        Write-Host 'Create finished. Databases are NOT bootstrapped/seeded. Dashboard/SCM allow only the approved operator IP; no separate login or custom role.'
        $outputs | ConvertTo-Json -Depth 12
        return
    }
    $outputs = Get-Outputs $SubscriptionId $ResourceGroup
    $control = Get-Control $SubscriptionId $ResourceGroup
    if ($Phase -eq 'Bootstrap') {
        if ($HorizonHost -notmatch '^[a-z0-9][a-z0-9.-]+[a-z0-9]$' -or $HorizonHost -notmatch '\.') {
            throw '-HorizonHost must be the FQDN observed on the newly created HorizonDB primary. Do not guess its DNS suffix.'
        }
        # Discover the actual PE group and DNS requirements; never guess "postgresqlServer".
        $base = "https://management.azure.com$($outputs.horizonId.value)"
        $links = Invoke-Az -Arguments @('rest','--method','get','--url',"$base/privateLinkResources?api-version=2026-10-01-preview",'-o','json') -Json
        $entries = @($links.value)
        if ($entries.Count -ne 1 -or @($entries[0].properties.requiredZoneNames).Count -ne 1) { throw 'Private Link group/DNS metadata ambiguous or unavailable; deployment blocked, no public fallback.' }
        $group = $entries[0].properties.groupId
        $zone = $entries[0].properties.requiredZoneNames[0]
        if (-not $group -or -not $zone) { throw 'Missing Private Link metadata; no guessed defaults.' }
        Invoke-Az -Arguments @('deployment','group','create','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-private-link','--template-file','dist/private-endpoint.json','--parameters',"horizonId=$($outputs.horizonId.value)","subnetId=$($outputs.endpointSubnetId.value)","vnetId=$($outputs.vnetId.value)","groupId=$group","zoneName=$zone") | Out-Null
        $endpoint = Invoke-Az -Arguments @('network','private-endpoint','show','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-horizon','-o','json') -Json
        $primaryHosts = @(Get-HorizonPrimaryHosts $SubscriptionId $endpoint $outputs.horizonId.value $outputs.endpointSubnetId.value $group)
        if ($HorizonHost -cnotin $primaryHosts) {
            throw 'HorizonHost is not the verified cluster primary through its approved private endpoint. Refusing database credentials to an unverified endpoint.'
        }
        $network = @{ host=$HorizonHost; groupId=$group; zoneName=$zone } | ConvertTo-Json
        $tmp = Join-Path $script:Root ("dist\caldova-network-" + [guid]::NewGuid() + '.json')
        try {
            [IO.File]::WriteAllText($tmp,$network)
            Invoke-Az -Arguments @('storage','blob','upload','--subscription',$SubscriptionId,'--auth-mode','login','--account-name',$outputs.storageName.value,'--container-name','control','--name','bootstrap/network.json','--file',$tmp,'--overwrite','true') | Out-Null
        } finally { if (Test-Path $tmp) { [IO.File]::Delete($tmp) } }
        $capUrl = "https://management.azure.com/subscriptions/$SubscriptionId/providers/Microsoft.HorizonDB/locations/centralus/capabilities?api-version=2026-10-01-preview"
        $capability = Invoke-Az -Arguments @('rest','--method','get','--url',$capUrl,'-o','json') -Json
        $tmp = Join-Path ([IO.Path]::GetTempPath()) ("caldova-capability-" + [guid]::NewGuid() + '.json')
        try {
            [IO.File]::WriteAllText($tmp,($capability | ConvertTo-Json -Depth 40))
            Invoke-Az -Arguments @('storage','blob','upload','--subscription',$SubscriptionId,'--auth-mode','login','--account-name',$outputs.storageName.value,'--container-name','control','--name','bootstrap/capabilities.json','--file',$tmp,'--overwrite','true') | Out-Null
        } finally { if (Test-Path $tmp) { [IO.File]::Delete($tmp) } }
    }
    if ($Phase -in @('Bootstrap','Seed','Reinitialize')) {
        $operation = $Phase.ToLowerInvariant()
        Invoke-Control $control '/api/maintenance' 'POST' @{
            operation=$operation; rows=$Rows; confirmation='caldovabank-rg/caldova_bank'
        } | Out-Null
        Wait-Maintenance $control $TimeoutSeconds
        Write-Host "$Phase completed and verified by both private agents."
    } else {
        & "$PSScriptRoot/00-preflight.ps1" -SubscriptionId $SubscriptionId -ResourceGroup $ResourceGroup -RequireReady
        Write-Host 'Readiness passed. A real paired smoke run is still required; Verify does not fabricate or execute one.'
    }
} finally { Pop-Location }
