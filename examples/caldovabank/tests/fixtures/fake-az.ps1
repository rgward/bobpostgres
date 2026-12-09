# Offline fixture only. Never invokes Azure CLI or a network API.
$ErrorActionPreference = 'Stop'
$operation = ($args | Select-Object -First 2) -join ' '
[IO.File]::AppendAllText($env:CALDOVA_FAKE_AZ_TRACE, "$operation`n")
switch ($operation) {
    'account show' { '{"id":"0efc44aa-c965-420f-aac4-fff305dbcc97","tenantId":"72f988bf-86f1-41af-91ab-2d7cd011db47","user":{"type":"user"}}'; exit 0 }
    'ad signed-in-user' { '6da7c2dd-8e2e-469f-a216-c384312e2a2d'; exit 0 }
    'resource list' { '[{"name":"caldova-bank-database","type":"Microsoft.HorizonDB/clusters"}]'; exit 0 }
    'group exists' {
        if ($env:CALDOVA_FAKE_AZ_MODE -in @('existing-group','rbac-denied','rbac-union','quota-short')) { 'true' } else { 'false' }
        exit 0
    }
    'deployment group' {
        if ($args[2] -ne 'list') { throw 'Only deployment listing is expected before first foundation Create' }
        '[]'
        exit 0
    }
    'vm list-skus' {
        if ($env:CALDOVA_FAKE_AZ_MODE -eq 'failure') { exit 7 }
        if ($env:CALDOVA_FAKE_AZ_MODE -eq 'timeout') {
            $child = Start-Process pwsh -ArgumentList @('-NoLogo','-NoProfile','-NonInteractive','-Command','Start-Sleep -Seconds 60') -PassThru
            [IO.File]::WriteAllText($env:CALDOVA_FAKE_AZ_PID, [string]$child.Id)
            Start-Sleep -Seconds 60
            exit 0
        }
        @(
            @{ name='Standard_E8ds_v5'; capabilities=@(@{name='vCPUs';value='8'},@{name='MemoryGB';value='64'}); restrictions=@(); locationInfo=@(@{zones=@('1')}) },
            @{ name='Standard_D8ds_v5'; capabilities=@(@{name='vCPUs';value='8'},@{name='MemoryGB';value='32'}); restrictions=@(); locationInfo=@(@{zones=@('1')}) }
        ) | ConvertTo-Json -Depth 10
        exit 0
    }
    'vm list-usage' {
        @('cores','standardEDSv5Family','standardDDSv5Family') | ForEach-Object {
            $used = if ($env:CALDOVA_FAKE_AZ_MODE -eq 'quota-short' -and $_ -eq 'cores') { 90 } else { 0 }
            @{name=@{value=$_};currentValue=$used;limit=100}
        } | ConvertTo-Json -Depth 10
        exit 0
    }
    'rest --method' {
        $urlIndex = [Array]::IndexOf($args, '--url')
        if ($args[$urlIndex + 1] -match '/permissions\?') {
            $permissions = @(@{actions=@('*');notActions=@()})
            if ($args[$urlIndex + 1] -match '0efc44aa-c965-420f-aac4-fff305dbcc97' -and
                $env:CALDOVA_FAKE_AZ_MODE -in @('rbac-denied','rbac-union')) {
                $permissions[0].notActions = @('Microsoft.Authorization/*/Write','Microsoft.Authorization/*/Delete')
                if ($env:CALDOVA_FAKE_AZ_MODE -eq 'rbac-union') { $permissions += @{actions=@('*');notActions=@()} }
            }
            @{value=$permissions} | ConvertTo-Json -Depth 10
            exit 0
        }
        @{
            value=@(@{
                location='centralus'
                poolCapabilities=@{
                    supportedProcessors=@(@{
                        name='Intel';supportedGenerations=@(@{
                            computeGeneration=1;supportedComputeModels=@(@{
                                type='Provisioned';supportedComputeSizes=@(@{vCores=8;memoryPerVCoreInMb=8192})
                            })
                        })
                    })
                }
            })
        } | ConvertTo-Json -Depth 20
        exit 0
    }
    default { throw "Unexpected offline CLI operation: $operation" }
}
