[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$ConfigPath,
    [ValidateSet('Plan','Preflight','Load','Benchmark','Status')]
    [string]$Action = 'Plan',
    [switch]$ApproveDataLoad,
    [switch]$ApproveBenchmark,
    [switch]$AcceptBoundedValidation,
    [switch]$ConfirmReplicaReadiness,
    [switch]$AcceptMonitoringLimitations,
    [switch]$AcceptMissingAgentlessAssessment,
    [Security.SecureString]$ProtectedPassword
)

$ErrorActionPreference = 'Stop'
$ConfigPath = (Resolve-Path -LiteralPath $ConfigPath).Path
$runner = Join-Path $PSScriptRoot 'workflow.ps1'
$assets = @(
    (Join-Path $PSScriptRoot 'workflow.ps1'),
    (Join-Path $PSScriptRoot 'preflight.tcl'),
    (Join-Path (Split-Path $PSScriptRoot -Parent | Split-Path -Parent) 'hammerdb-common.tcl'),
    (Join-Path (Split-Path $PSScriptRoot -Parent | Split-Path -Parent) 'load-tpcc.tcl'),
    (Join-Path (Split-Path $PSScriptRoot -Parent | Split-Path -Parent) 'benchmark-tpcc.tcl')
)
foreach ($asset in $assets) {
    if (-not (Test-Path -LiteralPath $asset -PathType Leaf)) { throw "Missing package asset: $asset" }
}

try {
    $planJson = & $runner -ConfigPath $ConfigPath -Action plan
    $plan = $planJson | ConvertFrom-Json
}
catch { throw "HorizonDB TPC-C configuration validation failed: $($_.Exception.Message)" }
if ($Action -eq 'Plan') { $planJson; return }
$config = $plan.target
if ($Action -eq 'Benchmark') {
    $config | Add-Member -NotePropertyName monitoring_limitations_accepted `
        -NotePropertyValue $true -Force
    Write-Host 'WAIVER: this runner does not collect server/client CPU or I/O metrics; results will lack that coverage.'
}
if ($Action -eq 'Load' -and -not $ApproveDataLoad) {
    throw 'Load requires the exact smoke approval switch -ApproveDataLoad.'
}
if ($Action -eq 'Benchmark' -and
    (-not $ApproveBenchmark -or -not $AcceptBoundedValidation -or
     -not $ConfirmReplicaReadiness -or -not $AcceptMonitoringLimitations)) {
    throw 'Benchmark requires -ApproveBenchmark, -AcceptBoundedValidation, -ConfirmReplicaReadiness and -AcceptMonitoringLimitations.'
}

$script:token = $null
function Request-Arm {
    param([string]$Path, [string]$Method = 'GET', [object]$Body,
        [string]$ApiVersion = '2024-11-01', [switch]$InstanceView)
    $uri = "https://management.azure.com${Path}?api-version=$ApiVersion"
    if ($InstanceView) { $uri += '&$expand=instanceView' }
    $request = @{
        Uri = $uri; Method = $Method; Headers = @{ Authorization = "Bearer $script:token" }
        TimeoutSec = 120
    }
    if ($null -ne $Body) {
        $request.Body = $Body | ConvertTo-Json -Depth 30 -Compress
        $request.ContentType = 'application/json'
    }
    try { Invoke-RestMethod @request }
    finally { $request.Body = $null }
}

function Assert-PreparedTarget {
    $contract = Invoke-RestMethod -Uri 'https://raw.githubusercontent.com/Azure/azure-rest-api-specs/main/specification/horizondb/resource-manager/Microsoft.HorizonDb/HorizonDb/preview/2026-10-01-preview/openapi.json' -TimeoutSec 60
    foreach ($operationId in @('Clusters_Get','Pools_Get','Nodes_List','Endpoints_List')) {
        $operations = @($contract.paths.PSObject.Properties | Where-Object {
            $_.Value.get.operationId -eq $operationId
        })
        if ($operations.Count -ne 1) {
            throw "Official 2026-10-01-preview contract omits $operationId."
        }
    }
    $version = '2026-10-01-preview'
    $cluster = Request-Arm $config.cluster_resource_id -ApiVersion $version
    $resourceGroup = Request-Arm "/subscriptions/$($config.subscription_id)/resourceGroups/$($config.resource_group)" -ApiVersion '2021-04-01'
    $pool = Request-Arm $config.pool_resource_id -ApiVersion $version
    $nodes = @((Request-Arm "$($config.pool_resource_id)/nodes" -ApiVersion $version).value)
    $endpoints = @((Request-Arm "$($config.cluster_resource_id)/endpoints" -ApiVersion $version).value)
    $primary = @($nodes | Where-Object { $_.properties.role -eq 'ReadWrite' })
    $standby = @($nodes | Where-Object { $_.properties.role -eq 'ReadOnly' })
    $endpoint = @($endpoints | Where-Object {
        $_.properties.scope -eq 'Cluster' -and $_.properties.role -eq 'ReadWrite'
    })
    if ($resourceGroup.tags.owner -ne $config.owner -or
        $cluster.tags.owner -ne $config.owner -or $cluster.name -ne $config.cluster_name -or
        $cluster.location -ne $config.location -or
        $cluster.properties.network.publicAccess -ne 'Disabled' -or
        $cluster.properties.postgreSqlVersion -ne '17' -or
        $cluster.properties.state -ne 'Ready' -or
        $cluster.properties.provisioningState -ne 'Succeeded' -or
        $pool.properties.state -ne 'Ready' -or
        $pool.properties.provisioningState -ne 'Succeeded' -or
        $pool.properties.nodeCount -ne 2 -or
        $pool.properties.highAvailability.mode -ne 'ZoneRedundant' -or
        $pool.properties.computeModel.type -ne 'Provisioned' -or
        $pool.properties.computeModel.computeProcessor -ne 'Intel' -or
        $pool.properties.computeModel.computeGeneration -ne 1 -or
        $pool.properties.computeModel.vCores -ne 64 -or
        $nodes.Count -ne 2 -or $primary.Count -ne 1 -or $standby.Count -ne 1 -or
        $endpoint.Count -ne 1 -or
        $endpoint[0].properties.fullyQualifiedDomainName -ne $config.hostname -or
        $primary[0].properties.availabilityZone -ne $config.client_zone -or
        $standby[0].properties.availabilityZone -eq $config.client_zone) {
        throw 'The service does not match the configured HorizonDB target and workload profile.'
    }
    $vm = Request-Arm $config.vm_resource_id
    $image = $vm.properties.storageProfile.imageReference
    $uefi = $vm.properties.securityProfile.uefiSettings
    $patch = $vm.properties.osProfile.windowsConfiguration.patchSettings
    if ($vm.name -ne $config.client_vm_name -or $vm.location -ne $config.location -or @($vm.zones).Count -ne 1 -or
        $vm.zones[0] -ne $config.client_zone -or
        $vm.properties.hardwareProfile.vmSize -ne 'Standard_D64ds_v5' -or
        $image.publisher -ne 'MicrosoftWindowsServer' -or
        $image.offer -ne 'WindowsServer' -or
        $image.sku -ne '2025-datacenter-azure-edition' -or
        $vm.tags.owner -ne $config.owner -or
        $vm.properties.securityProfile.securityType -ne 'TrustedLaunch' -or
        -not $uefi.secureBootEnabled -or -not $uefi.vTpmEnabled -or
        $patch.patchMode -ne 'AutomaticByPlatform' -or
        $patch.assessmentMode -ne 'AutomaticByPlatform') {
        throw 'The Windows Server 2025 client differs from the hardened prepared client.'
    }
    foreach ($nicReference in $vm.properties.networkProfile.networkInterfaces) {
        $nic = Request-Arm $nicReference.id -ApiVersion '2024-07-01'
        if ($nic.tags.owner -ne $config.owner -or @($nic.properties.ipConfigurations |
            Where-Object { $null -ne $_.properties.publicIPAddress }).Count -ne 0) {
            throw 'The Windows client NIC is not private, tagged and public-IP-free.'
        }
    }
    $privateEndpointId = "/subscriptions/$($config.subscription_id)/resourceGroups/$($config.resource_group)/providers/Microsoft.Network/privateEndpoints/$($config.network_prefix)-pe"
    $privateEndpoint = Request-Arm $privateEndpointId -ApiVersion '2024-07-01'
    $endpointNic = Request-Arm $privateEndpoint.properties.networkInterfaces[0].id `
        -ApiVersion '2024-07-01'
    $endpointIps = @($endpointNic.properties.ipConfigurations |
        ForEach-Object { $_.properties.privateIPAddress })
    if ($privateEndpoint.tags.owner -ne $config.owner -or $config.private_ip -notin $endpointIps) {
        throw 'The configured private endpoint address does not match the configured target.'
    }
    $pricing = & az security pricing show --subscription $config.subscription_id `
        --name VirtualMachines --output json --only-show-errors | ConvertFrom-Json
    $agentless = @($pricing.extensions | Where-Object {
        $_.name -eq 'AgentlessVmScanning' -and $_.isEnabled -eq 'True'
    })
    if ($LASTEXITCODE -ne 0 -or $pricing.pricingTier -ne 'Standard' -or
        $pricing.subPlan -ne 'P2' -or $agentless.Count -ne 1) {
        throw 'Defender for Servers Plan 2 agentless scanning is not confirmed.'
    }
    if ($Action -in @('Load','Benchmark')) {
        # The client must have a clean, recent patch record (PowerShell-only, Windows
        # current); Defender software findings we can fix also block.
        Import-Module (Join-Path $PSScriptRoot '..\..\..\tools\benchmark-client\BenchmarkClientPatch.psm1') -Force
        Assert-BenchmarkClientPatched -VmResourceId $config.vm_resource_id -SkipDefender:$AcceptMissingAgentlessAssessment
    }
}

function Invoke-GuestStatus {
    $targetRoot = Split-Path -Parent $plan.state_directory
    $script = @"
& "`$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -ExecutionPolicy Bypass -File '$targetRoot\package\workflow.ps1' -ConfigPath '$targetRoot\package\target.json' -Action status
if (`$LASTEXITCODE -ne 0) { throw 'Guest status failed.' }
"@
    $raw = & az vm run-command invoke --ids $config.vm_resource_id `
        --command-id RunPowerShellScript --scripts $script --output json --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'Windows guest status command failed.' }
    $response = $raw | ConvertFrom-Json
    $response.value.message -join "`n"
}

try {
    $script:token = & az account get-access-token --subscription $config.subscription_id `
        --resource https://management.azure.com/ --query accessToken -o tsv --only-show-errors
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($script:token)) {
        throw 'Azure authentication failed.'
    }
    Assert-PreparedTarget
    if ($Action -eq 'Status') {
        Invoke-GuestStatus
        return
    }

    $operation = $Action.ToLowerInvariant()
    $commandId = "$($config.vm_resource_id)/runCommands/tpc-$($plan.target_slug)-$operation"
    $existing = @((Request-Arm "$($config.vm_resource_id)/runCommands").value |
        Where-Object { $_.id -ieq $commandId })
    if ($existing.Count -ne 0) {
        throw 'This exact run already has a startup command; inspect Status and never resubmit.'
    }
    Write-Host "Exact target verified: $($config.location), PostgreSQL 17/64 vCores, owner=$($config.owner), Windows Server 2025, private NIC, Defender P2."
    if ($AcceptMissingAgentlessAssessment) {
        Write-Host 'WAIVER: Defender software findings were not checked; the client patch record is still required.'
    }
    Write-Host "Action=$Action, database=$($config.database_name), $($config.warehouse_count) warehouses, $($config.load_vu_count) loaders, benchmark $($config.benchmark_vu_count) VUs + monitor, $($config.rampup_minutes)m ramp + $($config.duration_minutes)m measure."
    if ($Action -eq 'Load') {
        Write-Host 'This action builds a new schema and writes the selected database. No automatic retry or reset will occur.'
    } elseif ($Action -eq 'Benchmark') {
        Write-Host 'This action writes timed benchmark transactions only after matching 65-user load evidence and bounded validation.'
    } else {
        Write-Host 'Preflight is read-only and never calls buildschema, vucreate or vurun.'
    }
    $password = if ($null -ne $ProtectedPassword) {
        $ProtectedPassword.Copy()
    } else {
        Read-Host "Password for $($config.administrator_login) on the configured HorizonDB cluster (masked)" -AsSecureString
    }
    if ($password.Length -eq 0) { throw 'Password must not be empty.' }

    $files = @{}
    $files['workflow.ps1'] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($assets[0]))
    $files['preflight.tcl'] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($assets[1]))
    $files['hammerdb-common.tcl'] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($assets[2]))
    $files['load-tpcc.tcl'] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($assets[3]))
    $files['benchmark-tpcc.tcl'] = [Convert]::ToBase64String([IO.File]::ReadAllBytes($assets[4]))
    $package = @{
        config = $config; files = $files; action = $operation; target_slug = $plan.target_slug
    } | ConvertTo-Json -Depth 20 -Compress
    $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($package))
    $bootstrap = @'
    param([string]$pgpassword)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
    $env:PGPASSWORD = $pgpassword
$package = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('__PACKAGE__')) | ConvertFrom-Json
$root = Join-Path 'C:\ProgramData\HorizonDBHammerDB' $package.target_slug
if (Test-Path -LiteralPath $root) { throw 'This run path already exists; no overwrite or retry.' }
$powershellExe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$dirs = @($root, (Join-Path $root 'package'), (Join-Path $root 'state'), (Join-Path $root 'logs'))
foreach ($dir in $dirs) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
$acl = Get-Acl -LiteralPath $root
$acl.SetAccessRuleProtection($true, $false)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$rule = New-Object Security.AccessControl.FileSystemAccessRule(
    $identity.User, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
$acl.AddAccessRule($rule)
Set-Acl -LiteralPath $root -AclObject $acl
$ready = 'C:\hdbperf\client-ready.json'
if (-not (Test-Path -LiteralPath $ready)) { throw 'Prepared Windows client marker is missing.' }
$client = Get-Content -LiteralPath $ready -Raw | ConvertFrom-Json
if ($client.hammerdb -ne '6.1.1' -or $client.schema_loaded -ne $false -or $client.benchmark_run -ne $false) {
    throw 'The prepared HammerDB package does not match a pristine client.'
}
$defender = Get-MpComputerStatus
if (-not $defender.AntivirusEnabled -or -not $defender.RealTimeProtectionEnabled -or
    [Math]::Abs($defender.AntivirusSignatureAge) -gt 7) {
    throw 'Windows Defender readiness is unhealthy, disabled, or has stale signatures.'
}
foreach ($name in $package.files.PSObject.Properties.Name) {
    [IO.File]::WriteAllBytes((Join-Path (Join-Path $root 'package') $name),
        [Convert]::FromBase64String($package.files.$name))
}
$configPath = Join-Path (Join-Path $root 'package') 'target.json'
[IO.File]::WriteAllText(
    $configPath,
    ($package.config | ConvertTo-Json -Depth 10),
    [Text.UTF8Encoding]::new($false)
)
$credentialPath = Join-Path $root 'credentials.json'
@{ username = $package.config.administrator_login; password = $env:PGPASSWORD } |
    ConvertTo-Json -Compress | ForEach-Object {
        [IO.File]::WriteAllText($credentialPath, $_, [Text.UTF8Encoding]::new($false))
    }
$log = Join-Path (Join-Path $root 'logs') 'process.stdout.log'
$errorLog = Join-Path (Join-Path $root 'logs') 'process.stderr.log'
$arguments = @(
    '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
    '-File', ('"' + (Join-Path (Join-Path $root 'package') 'workflow.ps1') + '"'),
    '-ConfigPath', ('"' + $configPath + '"'), '-Action', 'worker',
    '-Operation', $package.action,
    '-Package', ('"' + (Join-Path $root 'package') + '"'),
    '-CredentialFile', ('"' + $credentialPath + '"')
)
$process = Start-Process -FilePath $powershellExe -ArgumentList $arguments `
    -WindowStyle Hidden -RedirectStandardOutput $log -RedirectStandardError $errorLog `
    -PassThru
Start-Sleep -Milliseconds 500
if ($process.HasExited) { throw "Detached worker exited immediately with $($process.ExitCode); inspect $log." }
$boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
$record = @{
    pid = $process.Id
    start_unix = [long][Math]::Floor(($process.StartTime.ToUniversalTime() - [datetime]'1970-01-01').TotalSeconds)
    boot_unix_ms_estimate = [long](($boot - [datetime]'1970-01-01').TotalMilliseconds)
    observed_at_utc = [datetime]::UtcNow.ToString('o')
}
$record | ConvertTo-Json | Set-Content -LiteralPath (Join-Path (Join-Path $root 'state') 'process.json')
Remove-Item Env:PGPASSWORD -ErrorAction SilentlyContinue
Write-Output ("TARGET_" + $package.action.ToUpperInvariant() + "_PROCESS_STARTED pid=" + $process.Id)
'@
    $bootstrap = $bootstrap.Replace('__PACKAGE__', $encoded)
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
    $payload = $null
    try {
        $payload = @{
            location = $config.location
            properties = @{
                source = @{ script = $bootstrap }
                protectedParameters = @(@{
                    name = 'PGPASSWORD'
                    value = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
                })
                timeoutInSeconds = 600
                asyncExecution = $true
                treatFailureAsDeploymentFailure = $true
            }
        }
        $null = Request-Arm $commandId -Method PUT -Body $payload
    }
    finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
        $payload = $null
        if ($null -ne $password) { $password.Dispose() }
    }
    $deadline = [datetime]::UtcNow.AddMinutes(12)
    do {
        Start-Sleep -Seconds 5
        $command = Request-Arm $commandId -InstanceView
        $view = $command.properties.instanceView
        if ($view.executionState -in @('Failed','TimedOut','Canceled') -or
            ($view.executionState -eq 'Succeeded' -and $view.exitCode -ne 0)) {
            throw 'Windows guest startup failed; inspect protected startup output. No retry was attempted.'
        }
        if ([datetime]::UtcNow -gt $deadline) { throw 'Startup wait timed out; do not resubmit.' }
    } while ($view.executionState -ne 'Succeeded')
    $marker = "TARGET_$($operation.ToUpperInvariant())_PROCESS_STARTED"
    if ($view.output -notmatch $marker) {
        throw 'Startup succeeded without the required detached PID marker.'
    }
    Write-Host $view.output
    Write-Host "Use -Action Status with the same config/run_id for PID identity, progress and terminal result."
}
finally {
    $script:token = $null
}
