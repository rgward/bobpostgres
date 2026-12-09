BeforeAll {
    Import-Module (Join-Path $PSScriptRoot 'BenchmarkClientPatch.psm1') -Force
    $script:VmId = '/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/client'

    function New-Guest([hashtable] $Changes = @{}) {
        $guest = [ordered]@{
            schema = 2
            clean = $true
            problems = @()
            windows = [ordered]@{ build = '26100.1'; pending_update_count = 0; reboot_pending = $false }
            python = [ordered]@{ policy = 'none-installed'; registered = @(); executables = @() }
            openssl = @(
                [ordered]@{ version = '1.1.1j'; microsoft_managed = $true; count = 2; sample_path = 'C:\Packages\Plugins\Geneva\libcrypto-1_1-x64.dll' }
            )
        }
        foreach ($key in $Changes.Keys) { $guest[$key] = $Changes[$key] }
        [pscustomobject] $guest | ConvertTo-Json -Depth 6 | ConvertFrom-Json
    }

    function New-Assessment([string] $Software, [string[]] $Versions, [string] $Status = 'Unhealthy', [string] $Vm = $script:VmId) {
        [ordered]@{
            id = "$Vm/providers/Microsoft.Security/assessments/$([guid]::NewGuid())"
            displayName = "Update $Software"
            status = [ordered]@{ code = $Status; firstEvaluationDate = '2026-11-25T00:00:00Z' }
            additionalData = [ordered]@{
                SoftwareName = $Software
                DetectedSoftwareVersions = ($Versions | ConvertTo-Json -Compress -AsArray)
                MaxCvssScore = '8.8'
            }
        }
    }

    function Set-Assessments([object[]] $Items, [string] $Hotpatching = 'false') {
        $script:AssessmentJson = ConvertTo-Json -InputObject @($Items) -Depth 6 -AsArray
        $script:HotpatchingValue = $Hotpatching
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains 'security' } { $global:LASTEXITCODE = 0; $script:AssessmentJson }
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains 'show' } { $global:LASTEXITCODE = 0; $script:HotpatchingValue }
    }
}

Describe 'Defender software classification' {
    It 'clears Python only when no Python executable remains' {
        Set-Assessments @(New-Assessment 'python' @('3.14.10.0'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'FixedAwaitingRescan'
        $present = New-Guest @{ python = [ordered]@{ registered = @(); executables = @([ordered]@{ version = '3.15.2'; microsoft_managed = $false; count = 1; sample_path = 'C:\Program Files\Python315\python.exe' }) } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $present).Classification | Should -Be 'Blocking'
    }

    It 'clears an Edge finding only after the patch ran Edge''s updater successfully' {
        Set-Assessments @(New-Assessment 'edge_chromium-based' @('158.0.4370'))
        $notUpdated = New-Guest @{ edge = [ordered]@{ before = '158.0.4370.45'; installed = '158.0.4370.45'; updater_exit = $null } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $notUpdated).Classification | Should -Be 'Blocking'
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'FixedAwaitingRescan' -Because 'no Edge is installed'
        $updated = New-Guest @{ edge = [ordered]@{ before = '158.0.4370.45'; installed = '158.0.4370.61'; updater_exit = 0 } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $updated).Classification | Should -Be 'FixedAwaitingRescan'
        Set-Assessments @(New-Assessment 'edge_chromium-based' @('158.0.4370.61'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $updated).Classification | Should -Be 'MicrosoftManaged'
        $failed = New-Guest @{ edge = [ordered]@{ before = '158.0.4370.45'; installed = '158.0.4370.45'; updater_exit = 1 } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $failed).Classification | Should -Be 'Blocking'
    }

    It 'clears pip only when no Python executable remains' {
        Set-Assessments @(New-Assessment 'pip' @('25.2'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'FixedAwaitingRescan'
        $present = New-Guest @{ python = [ordered]@{ registered = @(); executables = @([ordered]@{ version = '3.14.0'; microsoft_managed = $false; count = 1; sample_path = 'C:\Program Files\Python314\python.exe' }) } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $present).Classification | Should -Be 'Blocking'
    }

    It 'separates OpenSSL we installed from Microsoft-managed copies' {
        Set-Assessments @(New-Assessment 'openssl' @('1.1.1.0'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'MicrosoftManaged'
        $owned = New-Guest @{ openssl = @([ordered]@{ version = '1.1.1j'; microsoft_managed = $false; count = 1; sample_path = 'C:\Tools\libssl-1_1-x64.dll' }) }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $owned).Classification | Should -Be 'Blocking'
        Set-Assessments @(New-Assessment 'openssl' @('3.5.9.0'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'FixedAwaitingRescan'
    }

    It 'blocks Windows findings while Windows Update still has work and unknown software always' {
        Set-Assessments @(New-Assessment 'windows_server_2025' @('10.0.26100'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'MicrosoftManaged'
        $pending = New-Guest @{ windows = [ordered]@{ build = '26100.1'; pending_update_count = 2; reboot_pending = $false } }
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord $pending).Classification | Should -Be 'Blocking'
        Set-Assessments @(New-Assessment 'notepad_plus_plus' @('8.0.0'))
        (Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Classification | Should -Be 'Blocking'
    }

    It 'blocks the Windows finding while hotpatching holds back the cumulative update' {
        Set-Assessments @(New-Assessment 'windows_server_2025' @('10.0.26100'))
        $finding = Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest) -HotpatchingEnabled $true
        $finding.Classification | Should -Be 'Blocking'
        $finding.Reason | Should -BeLike '*Hotpatching*'
    }

    It 'ignores healthy findings, other VMs and hardening-baseline checks' {
        $baseline = [ordered]@{ id = "$VmId/providers/Microsoft.Security/assessments/x"; displayName = 'Audit IPsec Driver'; status = [ordered]@{ code = 'Unhealthy' } }
        Set-Assessments @(
            (New-Assessment 'python' @('3.14.10.0') 'Healthy'),
            (New-Assessment 'python' @('3.14.10.0') 'Unhealthy' ($VmId + '-other')),
            $baseline
        )
        @(Get-DefenderSoftwareFinding -VmResourceId $VmId -GuestRecord (New-Guest)).Count | Should -Be 0
    }
}

Describe 'Launch gate' {
    BeforeEach {
        InModuleScope BenchmarkClientPatch -Parameters @{ Root = (Join-Path $TestDrive ([guid]::NewGuid().ToString('n'))) } {
            param($Root)
            $script:RecordRoot = $Root
        }
        $script:RecordPath = InModuleScope BenchmarkClientPatch -Parameters @{ Id = $VmId } { param($Id) Get-RecordPath $Id }
        $null = New-Item -ItemType Directory -Force -Path (Split-Path $RecordPath)
        function Save-Record([object] $Guest, [datetime] $When = [datetime]::UtcNow) {
            [ordered]@{ vm_resource_id = $VmId; patched_utc = $When.ToString('o'); guest = $Guest } |
                ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $script:RecordPath
        }
        Set-Assessments @()
    }

    It 'refuses a client that was never patched and names the patch command' {
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*no patch record*Invoke-BenchmarkClientPatch*'
    }

    It 'refuses stale, unclean and pre-PowerShell-only records' {
        Save-Record (New-Guest) ([datetime]::UtcNow.AddDays(-8))
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*last patched 8 days ago*'
        Save-Record (New-Guest @{ clean = $false; problems = @('Python folders remain') })
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*not clean*'
        Save-Record (New-Guest @{ schema = 1 })
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*not clean*'
    }

    It 'passes a clean client and blocks on a fixable Defender finding' {
        Save-Record (New-Guest)
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Not -Throw
        Set-Assessments @(New-Assessment 'notepad_plus_plus' @('8.0.0'))
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*we must fix*'
    }

    It 'refuses a client with hotpatching on even with a clean record' {
        Save-Record (New-Guest)
        Set-Assessments @() 'true'
        { Assert-BenchmarkClientPatched -VmResourceId $VmId } | Should -Throw '*hotpatching on*'
        { Assert-BenchmarkClientPatched -VmResourceId $VmId -SkipDefender } | Should -Throw '*hotpatching on*'
    }

    It 'skips only Defender with the waiver, never the patch record' {
        Save-Record (New-Guest)
        Set-Assessments @(New-Assessment 'notepad_plus_plus' @('8.0.0'))
        { Assert-BenchmarkClientPatched -VmResourceId $VmId -SkipDefender } | Should -Not -Throw
        Should -Invoke az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains 'security' } -Times 0 -Exactly
        Remove-Item -LiteralPath $RecordPath
        { Assert-BenchmarkClientPatched -VmResourceId $VmId -SkipDefender } | Should -Throw '*no patch record*'
    }
}

Describe 'Run Command record cleanup' {
    BeforeEach {
        $script:Deleted = @()
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains 'get' -and -not ($args -contains '--uri-parameters') } {
            $global:LASTEXITCODE = 0
            '{"value":[{"name":"install-client","id":"' + $script:VmId + '/runCommands/install-client","properties":{"provisioningState":"Succeeded"}}]}'
        }
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains 'delete' } { $global:LASTEXITCODE = 0; $script:Deleted += 'install-client' }
    }

    It 'reads each record because the list omits instanceView' {
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains '--uri-parameters' } { $global:LASTEXITCODE = 0; '{"properties":{"instanceView":{"executionState":"Succeeded"}}}' }
        InModuleScope BenchmarkClientPatch -Parameters @{ Id = $VmId } { param($Id) Clear-FinishedRunCommand $Id }
        $script:Deleted | Should -Be @('install-client')
    }

    It 'refuses and deletes nothing while a record is executing' {
        Mock az -ModuleName BenchmarkClientPatch -ParameterFilter { $args -contains '--uri-parameters' } { $global:LASTEXITCODE = 0; '{"properties":{"instanceView":{"executionState":"Running"}}}' }
        { InModuleScope BenchmarkClientPatch -Parameters @{ Id = $VmId } { param($Id) Clear-FinishedRunCommand $Id } } | Should -Throw '*still executing*'
        $script:Deleted | Should -BeNullOrEmpty
    }
}
