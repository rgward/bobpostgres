$script:GuestScript = Join-Path $PSScriptRoot 'Update-WindowsBenchmarkClient.ps1'
$script:RecordRoot = Join-Path $PSScriptRoot '.private-records'
$script:MaxRecordAge = [TimeSpan]::FromDays(7)

function Split-VmResourceId([string] $VmResourceId) {
    if ($VmResourceId -notmatch '^/subscriptions/([^/]+)/resourceGroups/([^/]+)/providers/Microsoft\.Compute/virtualMachines/([^/]+)$') {
        throw "Not a virtual machine resource ID: $VmResourceId"
    }
    [pscustomobject]@{ Subscription = $Matches[1]; ResourceGroup = $Matches[2]; Name = $Matches[3] }
}

function Get-RecordPath([string] $VmResourceId) {
    $vm = Split-VmResourceId $VmResourceId
    Join-Path $script:RecordRoot ("{0}-{1}.json" -f $vm.Subscription, $vm.Name.ToLowerInvariant())
}

function ConvertFrom-GuestResult([string] $Output, [string] $Marker) {
    $line = @($Output -split "`r?`n" | Where-Object { $_.StartsWith("$Marker ") }) | Select-Object -Last 1
    if (-not $line) { throw "The guest did not report $Marker. Output:`n$Output" }
    $bytes = [Convert]::FromBase64String($line.Substring($Marker.Length + 1).Trim())
    $stream = New-Object IO.MemoryStream(, $bytes)
    $gzip = New-Object IO.Compression.GZipStream($stream, [IO.Compression.CompressionMode]::Decompress)
    $reader = New-Object IO.StreamReader($gzip, [Text.Encoding]::UTF8)
    try { $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
}

function Invoke-GuestMode([string] $VmResourceId, [string] $Mode) {
    $vm = Split-VmResourceId $VmResourceId
    $name = "benchmark-client-$($Mode.ToLowerInvariant())-$([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())"
    $common = @('--subscription', $vm.Subscription, '--resource-group', $vm.ResourceGroup, '--vm-name', $vm.Name, '--name', $name)
    try {
        # Run Command's own execution limit for the guest script, not a benchmark limit.
        # --no-wait: Azure can leave a finished command's resource in "Creating"
        # indefinitely, so follow the script's execution state instead.
        & az vm run-command create @common --script "@$script:GuestScript" --parameters "Mode=$Mode" `
            --async-execution false --timeout-in-seconds 7200 --no-wait --output none --only-show-errors
        if ($LASTEXITCODE -ne 0) { throw "Run Command $name could not be created on $($vm.Name)." }
        do {
            Start-Sleep -Seconds 15
            $view = (& az vm run-command show @common --instance-view --output json --only-show-errors 2>$null |
                ConvertFrom-Json).instanceView
        } while ($null -eq $view -or $view.executionState -notin 'Succeeded', 'Failed', 'TimedOut', 'Canceled')
        if ($view.executionState -ne 'Succeeded' -or $view.exitCode -ne 0) {
            throw "Guest $Mode failed on $($vm.Name) ($($view.executionState), exit $($view.exitCode)): $($view.error)$($view.output)"
        }
        ConvertFrom-GuestResult "$($view.output)" "BENCHMARK_CLIENT_$($Mode.ToUpperInvariant())_RESULT"
    }
    finally {
        # Deleting a record stuck in "Creating" can itself hang; run it independently.
        $arguments = @('vm', 'run-command', 'delete') + $common + @('--yes', '--output', 'none', '--only-show-errors')
        $null = Start-Process -FilePath 'az' -ArgumentList $arguments -WindowStyle Hidden
    }
}

function ConvertTo-PatchLevel([string] $Version) {
    if ("$Version" -match '^\d+\.\d+\.\d+') { return $Matches[0] }
    "$Version"
}

function Get-DefenderSoftwareFinding {
    <#
    .SYNOPSIS
    Classifies the VM's unhealthy Defender software-vulnerability findings against a
    guest patch record. Hardening-baseline checks are not software findings and are
    ignored; they are a separate image-hardening concern.
    #>
    param(
        [Parameter(Mandatory)] [string] $VmResourceId,
        [Parameter(Mandatory)] [object] $GuestRecord,
        [bool] $HotpatchingEnabled = $false
    )
    $vm = Split-VmResourceId $VmResourceId
    $assessments = @(& az security assessment list --subscription $vm.Subscription --output json --only-show-errors |
        ConvertFrom-Json -AsHashtable)
    if ($LASTEXITCODE -ne 0) { throw 'Defender assessments could not be read.' }
    $prefix = "$VmResourceId/".ToLowerInvariant()
    $ownedPython = @($GuestRecord.python.executables | Where-Object { $_.sample_path -and -not $_.microsoft_managed })
    foreach ($assessment in $assessments) {
        $data = $assessment.additionalData
        if (-not "$($assessment.id)".ToLowerInvariant().StartsWith($prefix) -or
            $assessment.status.code -ne 'Unhealthy' -or $null -eq $data -or -not $data.ContainsKey('SoftwareName')) {
            continue
        }
        $software = "$($data.SoftwareName)"
        $detected = @("$($data.DetectedSoftwareVersions)" | ConvertFrom-Json | ForEach-Object { ConvertTo-PatchLevel $_ })
        $classification, $reason = switch -Regex ($software) {
            '^python$' {
                if ($ownedPython.Count -eq 0) {
                    'FixedAwaitingRescan', "Python $($detected -join ', ') was removed; no Python is installed (clients are PowerShell-only)."
                } else {
                    'Blocking', "Python is still present: $(($ownedPython | ForEach-Object sample_path) -join '; ')."
                }
                break
            }
            '^pip$' {
                # pip ships inside a Python installation; the patch removes both.
                if ($ownedPython.Count -eq 0) {
                    'FixedAwaitingRescan', "pip $($detected -join ', ') was removed with Python; no Python is installed (clients are PowerShell-only)."
                } else {
                    'Blocking', "Python, and so pip, is still present: $(($ownedPython | ForEach-Object sample_path) -join '; ')."
                }
                break
            }
            '^openssl$' {
                $copies = @($GuestRecord.openssl | Where-Object { (ConvertTo-PatchLevel $_.version) -in $detected })
                $owned = @($copies | Where-Object { -not $_.microsoft_managed })
                if ($copies.Count -eq 0) {
                    'FixedAwaitingRescan', "No OpenSSL $($detected -join ', ') copy remains on disk."
                } elseif ($owned.Count -ne 0) {
                    'Blocking', "OpenSSL in software we installed: $(($owned | ForEach-Object sample_path) -join '; ')."
                } else {
                    'MicrosoftManaged', "Only in Windows or Azure-managed components: $(($copies | ForEach-Object sample_path) -join '; ')."
                }
                break
            }
            '^windows_' {
                if ($HotpatchingEnabled) {
                    'Blocking', 'Hotpatching is on, which holds back the cumulative update with these fixes; Invoke-BenchmarkClientPatch turns it off and installs that update.'
                } elseif ($GuestRecord.windows.pending_update_count -eq 0 -and -not $GuestRecord.windows.reboot_pending) {
                    'MicrosoftManaged', "Windows Update offers no update for build $($GuestRecord.windows.build)."
                } else {
                    'Blocking', 'Windows Update still has updates to install or a pending reboot.'
                }
                break
            }
            '^edge' {
                # Defender truncates Edge versions (for example 158.0.4370), so
                # the evidence is that the patch ran Edge's updater successfully.
                $raw = @("$($data.DetectedSoftwareVersions)" | ConvertFrom-Json)
                $edge = $GuestRecord.edge
                if ($null -eq $edge -or -not $edge.installed) {
                    'FixedAwaitingRescan', 'Microsoft Edge is not installed.'
                } elseif ("$($edge.updater_exit)" -ne '0') {
                    'Blocking', "Microsoft Edge $($edge.installed) was not updated by the patch; Invoke-BenchmarkClientPatch runs Edge's updater."
                } elseif ($edge.installed -in $raw) {
                    'MicrosoftManaged', "Microsoft Edge $($edge.installed) is the latest build its updater offers, and Defender still flags it."
                } else {
                    'FixedAwaitingRescan', "Microsoft Edge was updated to $($edge.installed), the latest build its updater offers."
                }
                break
            }
            default { 'Blocking', "Update $software ($($detected -join ', ')) or record an explicit waiver."; break }
        }
        [pscustomobject]@{
            Software = $software
            Detected = $detected -join ', '
            MaxCvss = "$($data.MaxCvssScore)"
            FirstEvaluatedUtc = "$($assessment.status.firstEvaluationDate)"
            Classification = $classification
            Reason = $reason
        }
    }
}

function Get-Hotpatching([string] $VmResourceId) {
    $value = & az vm show --ids $VmResourceId --query 'osProfile.windowsConfiguration.patchSettings.enableHotpatching' -o tsv --only-show-errors
    if ($LASTEXITCODE -ne 0) { throw 'The VM patch settings could not be read.' }
    "$value".Trim() -eq 'true'
}

function Clear-FinishedRunCommand([string] $VmResourceId) {
    # VM model changes can re-apply Run Command records and delay guest work.
    # Remove finished records first; refuse if one is still executing.
    $commands = @((& az rest --method get --url "https://management.azure.com$VmResourceId/runCommands?api-version=2024-11-01" `
        -o json --only-show-errors | ConvertFrom-Json).value)
    if ($LASTEXITCODE -ne 0) { throw 'Run Command records could not be listed.' }
    # The list operation omits instanceView even with $expand; read each record.
    $states = @{}
    foreach ($command in $commands) {
        $detail = & az rest --method get --url "https://management.azure.com$($command.id)?api-version=2024-11-01" `
            --uri-parameters '$expand=instanceView' -o json --only-show-errors | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0) { throw "Run Command $($command.name) could not be read." }
        $states[$command.name] = "$($detail.properties.instanceView.executionState)"
    }
    $active = @($commands | Where-Object { $states[$_.name] -notin 'Succeeded', 'Failed', 'TimedOut', 'Canceled' })
    if ($active.Count -ne 0) {
        throw "Run Command $(($active | ForEach-Object name) -join ', ') is still executing; nothing was changed."
    }
    foreach ($command in $commands) {
        & az rest --method delete --url "https://management.azure.com$($command.id)?api-version=2024-11-01" -o none --only-show-errors
        if ($LASTEXITCODE -ne 0) { throw "Could not delete finished Run Command $($command.name)." }
        Write-Host "Deleted finished Run Command record $($command.name)."
    }
}

function Invoke-BenchmarkClientPatch {
    <#
    .SYNOPSIS
    Patches a Windows benchmark client and saves the evidence: refuses while a
    workload runs, installs every Windows update (rebooting only when required),
    uninstalls all Python (clients are PowerShell-only), then inventories OpenSSL
    copies and classifies Defender software findings.
    #>
    [CmdletBinding()]
    param([Parameter(Mandatory)] [string] $VmResourceId)
    $vm = Split-VmResourceId $VmResourceId
    $precheck = Invoke-GuestMode $VmResourceId 'Precheck'
    if (-not $precheck.idle) {
        throw "A workload is running on $($vm.Name) ($($precheck.running -join ', ')). Patching reboots the VM; nothing was changed."
    }
    if (Get-Hotpatching $VmResourceId) {
        # Hotpatching only applies fixes between quarterly baselines; Defender
        # flags the build while the cumulative update with the fixes is held back.
        Clear-FinishedRunCommand $VmResourceId
        Write-Host "Turning off hotpatching on $($vm.Name) so Windows Update offers the latest cumulative update."
        & az vm update --ids $VmResourceId --set osProfile.windowsConfiguration.patchSettings.enableHotpatching=false `
            --output none --only-show-errors
        if ($LASTEXITCODE -ne 0 -or (Get-Hotpatching $VmResourceId)) { throw "Hotpatching could not be turned off on $($vm.Name)." }
    }
    Write-Host "Installing Windows updates on $($vm.Name); the VM reboots only if an update requires it."
    # A new cumulative update can unlock further updates, so repeat until a pass installs nothing.
    $installedTotal = 0
    for ($pass = 1; ; $pass++) {
        $updates = & az vm install-patches --ids $VmResourceId --maximum-duration PT4H --reboot-setting IfRequired `
            --classifications-to-include-win Critical Security UpdateRollUp FeaturePack ServicePack Definition Tools Updates `
            --output json --only-show-errors | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0 -or $updates.status -ne 'Succeeded' -or $updates.failedPatchCount -ne 0) {
            throw "Windows Update did not complete cleanly on $($vm.Name): status=$($updates.status), failed=$($updates.failedPatchCount), reboot=$($updates.rebootStatus)."
        }
        Write-Host "Windows Update pass ${pass}: $($updates.installedPatchCount) installed, reboot $($updates.rebootStatus)."
        $installedTotal += [int] $updates.installedPatchCount
        if ([int] $updates.installedPatchCount -eq 0 -or $pass -ge 3) { break }
    }
    Write-Host 'Removing all Python; benchmark clients run PowerShell-only workflows.'
    $guest = Invoke-GuestMode $VmResourceId 'Patch'
    $hotpatching = Get-Hotpatching $VmResourceId
    $findings = @(Get-DefenderSoftwareFinding -VmResourceId $VmResourceId -GuestRecord $guest -HotpatchingEnabled $hotpatching)
    $record = [ordered]@{
        vm_resource_id = $VmResourceId
        patched_utc = [DateTime]::UtcNow.ToString('o')
        hotpatching_enabled = $hotpatching
        windows_update = [ordered]@{
            status = $updates.status
            installed = $installedTotal
            failed = $updates.failedPatchCount
            reboot = $updates.rebootStatus
            patches = @($updates.patches | ForEach-Object { "$($_.kbId) $($_.name)" })
        }
        guest = $guest
        defender = $findings
    }
    New-Item -ItemType Directory -Force -Path $script:RecordRoot | Out-Null
    $record | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath (Get-RecordPath $VmResourceId) -Encoding utf8
    Write-BenchmarkClientSummary $vm.Name $guest $findings
    if (-not $guest.clean) {
        throw "Client $($vm.Name) is not clean after patching: $($guest.problems -join ' ')"
    }
    [pscustomobject]$record
}

function Write-BenchmarkClientSummary([string] $Name, [object] $Guest, [object[]] $Findings) {
    $python = if (@($Guest.python.executables | Where-Object { $_.sample_path }).Count -eq 0 -and @($Guest.python.registered).Count -eq 0) { 'none (required)' } else { 'PRESENT' }
    Write-Host "Client $Name : Windows $($Guest.windows.build), Python $python, pending updates $($Guest.windows.pending_update_count), reboot pending $($Guest.windows.reboot_pending)."
    foreach ($client in @($Guest.postgres_client | Where-Object { $_ })) {
        Write-Host "  PostgreSQL client $($client.installed) (latest $($client.latest))"
    }
    if ($Guest.edge -and $Guest.edge.installed) {
        Write-Host "  Microsoft Edge $($Guest.edge.installed) (updater exit $($Guest.edge.updater_exit))"
    }
    foreach ($finding in $Findings) {
        Write-Host ("  Defender {0} {1} (CVSS {2}): {3} - {4}" -f $finding.Software, $finding.Detected,
            $finding.MaxCvss, $finding.Classification, $finding.Reason)
    }
}

function Assert-BenchmarkClientPatched {
    <#
    .SYNOPSIS
    Launcher gate: requires a clean patch record from Invoke-BenchmarkClientPatch
    no older than seven days, then blocks on any Defender software finding we can
    fix ourselves. Findings only Microsoft can fix are reported, not blocking.
    -SkipDefender skips only the Defender classification; the patch record is
    always required.
    #>
    [CmdletBinding()]
    param(
        [Parameter(Mandatory)] [string] $VmResourceId,
        [switch] $SkipDefender
    )
    $vm = Split-VmResourceId $VmResourceId
    $path = Get-RecordPath $VmResourceId
    $patchCommand = "Import-Module '$PSCommandPath'; Invoke-BenchmarkClientPatch -VmResourceId '$VmResourceId'"
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Client $($vm.Name) has no patch record. Patch it first: $patchCommand"
    }
    $record = Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
    $age = [DateTime]::UtcNow - ([DateTime]::Parse($record.patched_utc).ToUniversalTime())
    if ($record.vm_resource_id -ne $VmResourceId -or -not $record.guest.clean -or $record.guest.schema -lt 2) {
        throw "Client $($vm.Name)'s patch record is not clean: $($record.guest.problems -join ' ') Patch it again: $patchCommand"
    }
    if ($age -gt $script:MaxRecordAge) {
        throw "Client $($vm.Name) was last patched $([int]$age.TotalDays) days ago (limit $($script:MaxRecordAge.TotalDays)). Patch it again: $patchCommand"
    }
    if (Get-Hotpatching $VmResourceId) {
        throw "Client $($vm.Name) has hotpatching on, which holds back Windows cumulative updates. Patch it again: $patchCommand"
    }
    if ($SkipDefender) {
        Write-Host "WAIVER: Defender software findings for $($vm.Name) were not checked."
        return
    }
    $findings = @(Get-DefenderSoftwareFinding -VmResourceId $VmResourceId -GuestRecord $record.guest)
    Write-BenchmarkClientSummary $vm.Name $record.guest $findings
    $blocking = @($findings | Where-Object Classification -eq 'Blocking')
    if ($blocking.Count -ne 0) {
        throw "Client $($vm.Name) has $($blocking.Count) Defender software finding(s) we must fix: $(($blocking | ForEach-Object { "$($_.Software): $($_.Reason)" }) -join ' | ')"
    }
}

Export-ModuleMember -Function Invoke-BenchmarkClientPatch, Assert-BenchmarkClientPatched, Get-DefenderSoftwareFinding
