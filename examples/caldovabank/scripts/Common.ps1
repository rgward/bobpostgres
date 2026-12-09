Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$script:Root = Split-Path $PSScriptRoot -Parent

function Assert-Scope {
    param([string]$SubscriptionId, [string]$ResourceGroup)
    if ($env:BANK_ENVIRONMENT -and $env:BANK_ENVIRONMENT -ne 'centralus') {
        throw 'These legacy scripts operate only the preserved Central US environment. Use tools.japan for Japan provisioning.'
    }
    if ($SubscriptionId -ne '0efc44aa-c965-420f-aac4-fff305dbcc97' -or $ResourceGroup -ne 'caldovabank-rg') {
        throw 'This demo workload is scoped exclusively to AzureSQL_bobward / caldovabank-rg. The preserved Orcas cluster is not the deployment target.'
    }
}
function Invoke-Az {
    param([string[]]$Arguments, [switch]$Json)
    $output = & az @Arguments --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw "Azure CLI failed ($($Arguments[0..([Math]::Min(2,$Arguments.Length-1))] -join ' ')); no subsequent step executed." }
    if ($Json) { return ($output -join "`n" | ConvertFrom-Json -Depth 60) }
    return $output
}
function Get-Outputs {
    param([string]$SubscriptionId, [string]$ResourceGroup)
    return Invoke-Az -Arguments @('deployment','group','show','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-foundation','--query','properties.outputs','-o','json') -Json
}
function Get-CredentialsVault {
    return Invoke-Az -Arguments @('keyvault','show','--subscription','0efc44aa-c965-420f-aac4-fff305dbcc97','-g','caldovabank-rg','-n','cdb-dcsdempcnmyig','-o','json') -Json
}
function Assert-OwnedResources {
    param([object[]]$Resources)
    foreach ($resource in $Resources) {
        $ownedDns = ($resource.type -ieq 'Microsoft.Network/privateDnsZones' -and
            $resource.name -in @('caldova.internal','privatelink.horizondb.azure.com')) -or
            ($resource.type -ieq 'Microsoft.Network/privateDnsZones/virtualNetworkLinks' -and
            $resource.name -in @('caldova.internal/caldova-vnet','privatelink.horizondb.azure.com/caldova-horizon'))
        if ($resource.name -notmatch '^(caldova-|cdb)' -and -not $ownedDns) {
            throw 'Resource group contains unrelated resources. Refusing reuse.'
        }
    }
}
function Get-FoundationPermissionBlockers {
    param([string]$SubscriptionId, [string]$ResourceGroup)
    $vaultGroup = '/subscriptions/0efc44aa-c965-420f-aac4-fff305dbcc97/resourceGroups/caldovabank-rg'
    $checks = @(
        @{ scope="/subscriptions/$SubscriptionId/resourceGroups/$ResourceGroup"; actions=@('Microsoft.Authorization/roleAssignments/write') },
        @{ scope=$vaultGroup; actions=@('Microsoft.Resources/deployments/write') },
        @{ scope="$vaultGroup/providers/Microsoft.KeyVault/vaults/cdb-dcsdempcnmyig"; actions=@('Microsoft.Authorization/roleAssignments/write') }
    )
    foreach ($check in $checks) {
        $url = "https://management.azure.com$($check.scope)/providers/Microsoft.Authorization/permissions?api-version=2015-07-01"
        $permissions = @()
        do {
            $page = Invoke-Az -Arguments @('rest','--method','get','--url',$url,'-o','json') -Json
            $permissions += @($page.value)
            $url = if ($page.PSObject.Properties.Name -contains 'nextLink') { $page.nextLink } else { $null }
        } while ($url)
        foreach ($action in $check.actions) {
            $granted = @($permissions | Where-Object {
                @($_.actions | Where-Object { $action -like $_ }).Count -gt 0 -and
                @($_.notActions | Where-Object { $action -like $_ }).Count -eq 0
            }).Count -gt 0
            if (-not $granted) { "Missing foundation permission: $action at $($check.scope). Administrator action is required before provisioning." }
        }
    }
}
function Assert-Operator {
    param([string]$SubscriptionId)
    $account = Invoke-Az -Arguments @('account','show','--subscription',$SubscriptionId,'-o','json') -Json
    if ($account.tenantId -ne '72f988bf-86f1-41af-91ab-2d7cd011db47' -or $account.user.type -ne 'user') { throw 'Sign in with the approved tenant operator using az login.' }
    $user = Invoke-Az -Arguments @('ad','signed-in-user','show','--query','id','-o','tsv')
    if ($user -ne '6da7c2dd-8e2e-469f-a216-c384312e2a2d') { throw 'Only the approved deploying operator can operate the CLI.' }
}
function Assert-OperatorIp {
    param([string]$Cidr)
    $address = $null
    if ($Cidr -notmatch '^(\d{1,3}\.){3}\d{1,3}/(24|32)$' -or
        -not [Net.IPAddress]::TryParse(($Cidr -split '/')[0], [ref]$address) -or
        "$address/$($Cidr.Split('/')[1])" -cne $Cidr -or
        ($Cidr.EndsWith('/24') -and $address.GetAddressBytes()[3] -ne 0) -or
        $Cidr -match '^(0\.|10\.|127\.|169\.254\.|172\.(1[6-9]|2\d|3[01])\.|192\.168\.)' -or
        $address.GetAddressBytes()[0] -ge 224) {
        throw 'OperatorIpCidr must be an explicitly approved public IPv4 /32 or canonical shared-egress /24. Never expand access without approval.'
    }
}
function Assert-IpRestriction {
    param([string]$SubscriptionId, [string]$ResourceGroup, $Outputs)
    $cidr = $Outputs.operatorIpCidr.value
    Assert-OperatorIp $cidr
    $config = Invoke-Az -Arguments @('webapp','config','access-restriction','show','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n',$Outputs.appName.value,'-o','json') -Json
    $allows = @($config.ipSecurityRestrictions | Where-Object action -eq 'Allow')
    $requirements = Get-Content "$script:Root\.azure\requirements.json" -Raw | ConvertFrom-Json
    $approved = @($cidr) + @($requirements.scope.additionalApprovedOperatorCidrs)
    foreach ($entry in $approved) { Assert-OperatorIp $entry }
    $unexpected = @($allows | Where-Object {
        $_.ipAddress -cnotin $approved -or
        ($_.PSObject.Properties.Name -contains 'headers' -and $_.headers)
    })
    if ($config.ipSecurityRestrictionsDefaultAction -ne 'Deny' -or
        -not $config.scmIpSecurityRestrictionsUseMain -or
        $config.scmIpSecurityRestrictionsDefaultAction -ne 'Deny' -or
        $unexpected.Count -or $allows.Count -lt 1 -or
        @($allows | Where-Object ipAddress -CEQ $cidr).Count -ne 1) {
        throw 'Dashboard/SCM must deny all except explicitly approved operator CIDRs. No login or unrestricted-access fallback is allowed.'
    }
}
function Assert-FoundationResume {
    param([string]$SubscriptionId, [string]$ResourceGroup)
    $deployment = Invoke-Az -Arguments @('deployment','group','show','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-foundation','-o','json') -Json
    $operations = @(Invoke-Az -Arguments @('deployment','operation','group','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n','caldova-foundation','-o','json') -Json)
    $failed = @($operations | Where-Object { $_.properties.provisioningState -eq 'Failed' })
    if ($deployment.properties.provisioningState -ne 'Failed' -or $failed.Count -ne 1 -or
        $failed[0].properties.targetResource.resourceType -ne 'Microsoft.Authorization/roleDefinitions' -or
        $failed[0].properties.targetResource.resourceName -ne 'e5a8b6ce-004a-50e9-9aeb-36d604b51eed' -or
        $failed[0].properties.statusMessage.error.code -ne 'RoleDefinitionLimitExceeded') {
        throw 'Resume is permitted only for the inspected, removed custom-login role failure. Inspect any other failure before retrying.'
    }
    return $deployment
}
function Get-HorizonPrimaryHosts {
    param([string]$SubscriptionId, $Endpoint, [string]$HorizonId, [string]$SubnetId, [string]$GroupId)
    $connections = @($Endpoint.privateLinkServiceConnections)
    if ($Endpoint.subnet.id -ine $SubnetId -or $connections.Count -ne 1 -or
        $connections[0].privateLinkServiceId -ine $HorizonId -or
        @($connections[0].groupIds).Count -ne 1 -or $connections[0].groupIds[0] -cne $GroupId -or
        $connections[0].privateLinkServiceConnectionState.status -ne 'Approved') {
        throw 'Private endpoint must be approved for the exact deployed HorizonDB pool and subnet.'
    }
    $hosts = @()
    foreach ($reference in $Endpoint.networkInterfaces) {
        $nic = Invoke-Az -Arguments @('network','nic','show','--subscription',$SubscriptionId,'--ids',$reference.id,'-o','json') -Json
        foreach ($ip in $nic.ipConfigurations) {
            $link = $ip.privateLinkConnectionProperties
            if ($link.groupId -ceq $GroupId -and $link.requiredMemberName -ceq 'rw') {
                $hosts += @($link.fqdns)
            }
        }
    }
    if (-not $hosts.Count) { throw 'No service-provided read/write private endpoint hostname. No guessed/public-host fallback.' }
    $cluster = Invoke-Az -Arguments @('rest','--method','get','--url',"https://management.azure.com${HorizonId}?api-version=2026-01-20-preview",'-o','json') -Json
    $primary = $cluster.properties.fullyQualifiedDomainName
    if ($primary -notmatch '^[a-z0-9][a-z0-9.-]+\.[a-z0-9]+$') {
        throw 'Missing service-provided cluster primary FQDN; no guessed/public-host fallback.'
    }
    # NIC FQDNs can be nonresolving routing names. The cluster primary CNAME
    # resolves through the endpoint's private DNS; workers enforce private TLS.
    return $primary
}
function Get-Control {
    param([string]$SubscriptionId, [string]$ResourceGroup, [string]$AppUrl)
    Assert-Operator $SubscriptionId
    $o = Get-Outputs $SubscriptionId $ResourceGroup
    Assert-IpRestriction $SubscriptionId $ResourceGroup $o
    if (-not $AppUrl) { $AppUrl = $o.appUrl.value }
    if ($AppUrl.TrimEnd('/') -cne $o.appUrl.value.TrimEnd('/') -or
        $AppUrl -notmatch '^https://[a-z0-9-]+(?:\.[a-z0-9-]+)?\.azurewebsites\.net/?$') {
        throw 'AppUrl must match the deployed HTTPS Azure App Service endpoint.'
    }
    return @{ Url=$AppUrl.TrimEnd('/'); Headers=@{ Origin=$AppUrl.TrimEnd('/'); 'X-Caldova-Control'='1' } }
}
function Invoke-Control {
    param($Control, [string]$Path, [string]$Method = 'GET', $Body)
    $arguments = @{ Uri = "$($Control.Url)$Path"; Headers = $Control.Headers; Method = $Method; TimeoutSec = 60 }
    if ($null -ne $Body) { $arguments.ContentType = 'application/json'; $arguments.Body = ($Body | ConvertTo-Json -Depth 20 -Compress) }
    return Invoke-RestMethod @arguments
}
function Publish-BankAgents {
    param([string]$SubscriptionId, [string]$ResourceGroup, $Outputs, [switch]$Approve,
          [switch]$RefreshExisting, [switch]$ResumeBootstrap)
    Assert-Scope $SubscriptionId $ResourceGroup
    if (-not $Approve) { throw 'Agent publication requires explicit -Approve.' }
    $meta = Get-Content "$script:Root\dist\build.json" -Raw | ConvertFrom-Json
    $hash = (Get-FileHash "$script:Root\dist\workers.zip" -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($meta.'workers.zip' -ne $hash) { throw 'Worker package differs from build manifest.' }
    foreach ($source in $meta.sourceFiles.PSObject.Properties) {
        $file = Join-Path $script:Root $source.Name
        if (-not (Test-Path $file) -or (Get-FileHash $file).Hash.ToLowerInvariant() -ne $source.Value) {
            throw "Source changed since package build: $($source.Name). Rebuild before publishing agents."
        }
    }
    if ($RefreshExisting) {
        $control = Get-Control $SubscriptionId $ResourceGroup
        $state = Invoke-Control $control '/api/status'
        if ($state.phase -notin @('idle','completed','failed','cancelled')) { throw 'Cannot refresh agents during a run.' }
        if ($state.maintenance -and -not $state.maintenance.done) {
            if (-not $ResumeBootstrap -or $state.maintenance.operation -ne 'bootstrap' -or
                $state.bootstrap.horizon.phase -ne 'failed' -or
                $state.bootstrap.horizon.stage -ne 'observe_private_horizon_version_and_exact_package') {
                throw 'Cannot refresh agents during unfinished maintenance.'
            }
            $pin = Invoke-Az -Arguments @('storage','blob','exists','--subscription',$SubscriptionId,'--auth-mode','login','--account-name',$Outputs.storageName.value,'--container-name','control','--name','bootstrap/pin.json','-o','json') -Json
            if ($pin.exists) { throw 'Bootstrap already has a version pin; inspect database work before refreshing agents.' }
        }
    }
    $exists = Invoke-Az -Arguments @('storage','blob','exists','--subscription',$SubscriptionId,'--auth-mode','login','--account-name',$Outputs.storageName.value,'--container-name','packages','--name',"$hash.zip",'-o','json') -Json
    if (-not $exists.exists) {
        Invoke-Az -Arguments @('storage','blob','upload','--subscription',$SubscriptionId,'--auth-mode','login','--account-name',$Outputs.storageName.value,'--container-name','packages','--name',"$hash.zip",'--file',"$script:Root\dist\workers.zip",'--overwrite','false') | Out-Null
    }
    if (-not $RefreshExisting) { return }
    foreach ($node in @('database','selfhost','horizon')) {
        $module = Invoke-Az -Arguments @('deployment','group','show','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n',"caldova-vm-$node",'-o','json') -Json
        $config = $module.properties.parameters.config.value
        if ($config.NODE_NAME -ne $node) { throw 'Existing VM configuration has the wrong node identity.' }
        $config.PACKAGE_SHA256 = $hash
        $config.PACKAGE_BLOB = "$hash.zip"
        $config64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(($config | ConvertTo-Json -Depth 20 -Compress)))
        $loader = (Get-Content "$script:Root\infra\loader.py" -Raw).Replace('__CONFIG64__', $config64)
        $loader64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($loader))
        $remote = @'
set -eu
if systemctl cat caldova.service >/dev/null 2>&1; then systemctl stop caldova.service; fi
if pids=$(pgrep -f '^python3 /opt/caldova-loader.py$'); then
  for pid in $pids; do kill -TERM "$pid"; done
else
  code=$?
  [ "$code" -eq 1 ]
fi
printf '%s' '__LOADER64__' | base64 --decode > /opt/caldova-loader.py
chmod 700 /opt/caldova-loader.py
timeout 1500 python3 /opt/caldova-loader.py
systemctl is-active --quiet caldova.service
echo CALDOVA_LOADER_READY
'@
        $tmp = Join-Path $script:Root ("dist\refresh-$node-" + [guid]::NewGuid() + '.sh')
        try {
            [IO.File]::WriteAllText($tmp, $remote.Replace('__LOADER64__', $loader64).Replace("`r`n", "`n"))
            $result = Invoke-Az -Arguments @('vm','run-command','invoke','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n',"caldova-$node",'--command-id','RunShellScript','--scripts',"@$tmp",'-o','json') -Json
            if (($result.value.message -join "`n") -notmatch 'CALDOVA_LOADER_READY') { throw "Updated $node agent did not become active. Inspect its named service and bootstrap status before retrying." }
        } finally { if (Test-Path $tmp) { [IO.File]::Delete($tmp) } }
    }
}
function Wait-Maintenance {
    param($Control, [int]$TimeoutSeconds = 3600)
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        $status = Invoke-Control $Control '/api/status'
        if ($status.maintenance.done) {
            if (-not $status.maintenance.success) { throw "Maintenance failed: $($status.maintenance.results | ConvertTo-Json -Depth 8 -Compress)" }
            return $status.maintenance
        }
        if ([DateTimeOffset]::UtcNow -ge $deadline) { throw 'Maintenance timed out. Command remains durable; inspect status before attempting another operation.' }
        Start-Sleep -Seconds 10
    } while ($true)
}
