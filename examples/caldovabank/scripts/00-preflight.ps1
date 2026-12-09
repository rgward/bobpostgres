[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [string]$AppUrl,
    [switch]$RequireReady,
    [switch]$ResumeFailedFoundation,
    [ValidateRange(1,300)][int]$CommandTimeoutSeconds = 180,
    [ValidateRange(1,900)][int]$TimeoutSeconds = 600
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
# Override only in this script's scope: do not change deployment/build CLI behavior.
# A separate noninteractive pwsh process lets .NET kill this exact process tree
# even when Azure CLI is blocked in SDK retries, paging, login or extension loading.
$script:PreflightDeadline = [DateTimeOffset]::UtcNow.AddSeconds($TimeoutSeconds)
function Invoke-Az {
    param([string[]]$Arguments, [switch]$Json)
    $remaining = [Math]::Floor(($script:PreflightDeadline - [DateTimeOffset]::UtcNow).TotalSeconds)
    if ($remaining -lt 1) { throw "Preflight overall timeout ($TimeoutSeconds s); no readiness inferred." }
    $limit = [int][Math]::Min($CommandTimeoutSeconds, $remaining)
    # Never log full arguments or captured stdout (get-access-token can return credentials).
    $label = ($Arguments | Select-Object -First 2) -join ' '
    Write-Host "[preflight] $label (timeout ${limit}s) ..."
    $payload = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes(
        (ConvertTo-Json -InputObject @($Arguments) -Compress)
    ))
    $child = "`$a = ConvertFrom-Json ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('$payload'))); & az @a --only-show-errors; exit `$LASTEXITCODE"
    $info = [Diagnostics.ProcessStartInfo]::new()
    $info.FileName = (Get-Command pwsh -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $info.UseShellExecute = $false
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    foreach ($argument in @('-NoLogo','-NoProfile','-NonInteractive','-EncodedCommand',
        [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($child)))) {
        $info.ArgumentList.Add($argument)
    }
    $process = [Diagnostics.Process]::new()
    $process.StartInfo = $info
    $watch = [Diagnostics.Stopwatch]::StartNew()
    $started = $false
    try {
        $started = $process.Start()
        if (-not $started) { throw 'Could not start bounded Azure CLI subprocess.' }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit($limit * 1000)) {
            $process.Kill($true)
            if (-not $process.WaitForExit(5000)) { throw "Timed-out $label process tree did not exit within cleanup deadline." }
            Write-Host "[preflight] TIMED OUT: $label after ${limit}s; owned subprocess tree terminated."
            throw "Azure CLI timeout after ${limit}s: $label. Owned subprocess tree terminated; preflight blocked."
        }
        if ($process.ExitCode -ne 0) {
            Write-Host "[preflight] FAILED: $label, exit $($process.ExitCode)."
            # Do not echo stdout/stderr: CLI/auth diagnostics may contain sensitive data.
            throw "Azure CLI failed ($label), exit $($process.ExitCode); preflight blocked. No subsequent query executed."
        }
        # A CLI descendant could retain a redirected pipe after its parent exits.
        # Never turn a bounded process wait into an unbounded output-drain wait.
        $drain = [Threading.Tasks.Task]::WhenAll([Threading.Tasks.Task[]]@($stdout, $stderr))
        if (-not $drain.Wait(5000)) {
            throw "Azure CLI output-drain timeout after 5s: $label; preflight blocked."
        }
        $output = $stdout.GetAwaiter().GetResult()
        # Drain redirected diagnostics without printing possible credential-bearing content.
        $null = $stderr.GetAwaiter().GetResult()
        Write-Host ("[preflight] {0} completed in {1:n1}s" -f $label, $watch.Elapsed.TotalSeconds)
        if ($Json) { return ($output | ConvertFrom-Json -Depth 60) }
        return $output.Trim()
    } finally {
        # Also stop the exact owned tree if parsing/cancellation interrupted this helper.
        if ($started -and -not $process.HasExited) {
            $process.Kill($true)
            $null = $process.WaitForExit(5000)
        }
        $process.Dispose()
    }
}
Write-Host "[preflight] Read-only checks starting; overall CLI budget ${TimeoutSeconds}s. No provisioning or repair."
$account = Invoke-Az -Arguments @('account','show','--subscription',$SubscriptionId,'-o','json') -Json
$exists = (Invoke-Az -Arguments @('group','exists','--subscription',$SubscriptionId,'-n',$ResourceGroup,'-o','tsv')) -eq 'true'
$foundationStates = @()
if ($exists) {
    $foundationStates = @(Invoke-Az -Arguments @('deployment','group','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'--query',"[?name=='caldova-foundation'].properties.provisioningState",'-o','json') -Json)
}
$foundationDeployed = $foundationStates.Count -eq 1 -and $foundationStates[0] -eq 'Succeeded'
$foundationResumeVerified = $false
if ($ResumeFailedFoundation) {
    $null = Assert-FoundationResume $SubscriptionId $ResourceGroup
    $foundationResumeVerified = $true
}
Write-Host "[preflight] Resource group exists: $exists. Benchmark readiness remains blocked until observed runtime checks pass."
$report = [ordered]@{
    subscription = $account.id; resourceGroup = $ResourceGroup; region = 'centralus'
    resourceGroupExists = $exists; deployed = $foundationDeployed; foundationDeployed = $foundationDeployed
    readOnly = $true; readyForBenchmark = $false
    foundationResumeVerified = $foundationResumeVerified
    blockers = @(); skuChecks = @(); quota = $null; horizonCapabilities = $null
}
if ($exists -and -not $foundationDeployed) {
    $report.blockers += @(Get-FoundationPermissionBlockers $SubscriptionId $ResourceGroup)
}
if ($foundationStates.Count -and -not $foundationDeployed -and -not $foundationResumeVerified) {
    $report.blockers += "Foundation deployment is not Succeeded ($($foundationStates -join ', ')); inspect its operations before retrying."
}
# list-skus may page the subscription SKU catalog even when a size filter is used.
# Enumerate once for both candidates, not once per size; resource-type narrows scope.
$skuQuery = "[?name=='Standard_E8ds_v5' || name=='Standard_D8ds_v5']"
$skus = @(Invoke-Az -Arguments @('vm','list-skus','--subscription',$SubscriptionId,'-l','centralus','--resource-type','virtualMachines','--all','--query',$skuQuery,'-o','json') -Json)
foreach ($size in @('Standard_E8ds_v5','Standard_D8ds_v5')) {
    $match = @($skus | Where-Object name -eq $size)
    if ($match.Count -ne 1) { $report.blockers += "Unknown SKU $size"; continue }
    $cap = @{}
    $match[0].capabilities | ForEach-Object { $cap[$_.name] = $_.value }
    $report.skuChecks += @{ name=$size; vCPUs=$cap.vCPUs; memoryGB=$cap.MemoryGB; restrictions=$match[0].restrictions }
    if ($cap.vCPUs -ne '8' -or @($match[0].restrictions).Count -gt 0) { $report.blockers += "Unsupported/restricted 8-core SKU $size" }
    if ($size -eq 'Standard_E8ds_v5' -and [int]$cap.MemoryGB -lt 64) { $report.blockers += 'Database VM has less than 64GiB nominal RAM' }
    if ('1' -notin @($match[0].locationInfo | ForEach-Object zones)) { $report.blockers += "Zone 1 support unknown for $size" }
}
$usage = @(Invoke-Az -Arguments @('vm','list-usage','--subscription',$SubscriptionId,'-l','centralus','-o','json') -Json)
$needed = @{ cores=24; standardEDSv5Family=8; standardDDSv5Family=16 }
$report.quota = @($usage | Where-Object { $needed.ContainsKey($_.name.value) })
foreach ($family in $needed.Keys) {
    $item = @($usage | Where-Object { $_.name.value -eq $family })
    if (-not $foundationDeployed -and ($item.Count -ne 1 -or ([int]$item[0].limit - [int]$item[0].currentValue) -lt $needed[$family])) {
        $report.blockers += "Insufficient/unknown VM quota $family"
    }
}
$capUrl = "https://management.azure.com/subscriptions/$SubscriptionId/providers/Microsoft.HorizonDB/locations/centralus/capabilities?api-version=2026-10-01-preview"
$report.horizonCapabilities = Invoke-Az -Arguments @('rest','--method','get','--url',$capUrl,'-o','json') -Json
$sizes = @(
    $report.horizonCapabilities.value | Where-Object location -eq 'centralus' |
    ForEach-Object { $_.poolCapabilities.supportedProcessors } | Where-Object name -eq 'Intel' |
    ForEach-Object supportedGenerations | Where-Object computeGeneration -eq 1 |
    ForEach-Object supportedComputeModels | Where-Object type -eq 'Provisioned' |
    ForEach-Object supportedComputeSizes | Where-Object vCores -eq 8
)
if ($sizes.Count -ne 1 -or $sizes[0].memoryPerVCoreInMb -lt 8192) {
    $report.blockers += 'HorizonDB Intel Gen1 8-vCore / 64GiB support is unknown or unavailable in centralus.'
}
if (-not $exists) {
    $report.blockers += 'HorizonDB subscription quota and real allocation must be confirmed separately; regional capability is not quota.'
}
if (-not $foundationDeployed) {
    $report.blockers += 'Undeployed: foundation has not succeeded; an existing resource group or allocated HorizonDB does not mean the app and workers are deployed.'
    $report.blockers += 'Undeployed: no observed server_version_num, client hashes, CPU hardware, private connectivity, seeded data, or app health.'
} else {
    try {
    Assert-Operator $SubscriptionId
    $outputs = Get-Outputs $SubscriptionId $ResourceGroup
    Assert-IpRestriction $SubscriptionId $ResourceGroup $outputs
    if (-not $AppUrl) { $AppUrl = $outputs.appUrl.value }
    if ($AppUrl -cne $outputs.appUrl.value) { throw 'AppUrl must match the deployed application.' }
    $health = Invoke-RestMethod "$AppUrl/healthz" -TimeoutSec 20
    if ($health.status -ne 'ok' -or -not $health.configured) { throw 'Application health failed.' }
    # Read Blob inventory directly using the existing CLI Storage credential.
    # A read-only check must not mint tickets/sessions or reconcile control state.
    $python = if ($IsWindows) { "$script:Root\.venv\Scripts\python.exe" } else { "$script:Root/.venv/bin/python" }
    $topology = Invoke-Az -Arguments @('webapp','config','appsettings','list','--subscription',$SubscriptionId,'-g',$ResourceGroup,'-n',$outputs.appName.value,'--query',"[?name=='COMPARISON_TOPOLOGY'].value | [0]",'-o','json') -Json
    if ($null -eq $topology) { $topology = 'single-primary' }
    if ($topology -notin @('single-primary','multi-zone-ha')) { throw 'Unknown deployed comparison topology.' }
    $previousTopology = $env:COMPARISON_TOPOLOGY
    try {
        $env:COMPARISON_TOPOLOGY = $topology
        $raw = & $python "$script:Root\tools\readiness.py" --blob-url "https://$($outputs.storageName.value).blob.core.windows.net" --subscription $SubscriptionId
        if ($LASTEXITCODE -ne 0) { throw 'Read-only inventory check failed.' }
    } finally {
        $env:COMPARISON_TOPOLOGY = $previousTopology
    }
    $live = $raw | ConvertFrom-Json -Depth 50
    $report.live = $live
    # Same server-side gate used by POST /api/runs, including exact server_version_num.
    $report.blockers += @($live.preflight.errors)
    $report.readyForBenchmark = [bool]$live.preflight.ready
    } catch {
        if ($_.Exception.Message -match '^(Azure CLI timeout|Azure CLI output-drain timeout|Preflight overall timeout|Azure CLI failed)') {
            $report.blockers += $_.Exception.Message
        }
        $report.blockers += "Control plane unavailable or not fully deployed/authenticated ($($_.Exception.GetType().Name)); no runtime readiness inferred."
    }
}
$report | ConvertTo-Json -Depth 40
if ($RequireReady -and -not $report.readyForBenchmark) { throw 'Preflight blocked: exact observed versions, binaries and 8-core topology must match before a measured run.' }
