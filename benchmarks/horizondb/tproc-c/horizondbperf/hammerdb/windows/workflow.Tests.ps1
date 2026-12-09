BeforeAll {
    $script:Root = $PSScriptRoot
    . (Join-Path $Root 'workflow.ps1')

    function New-Fixture([hashtable] $Changes = @{}) {
        $values = [ordered]@{
            owner = 'benchmark-owner'
            subscription_id = '11111111-2222-4333-8444-555555555555'
            resource_group = 'horizondb-tpcc-rg'
            cluster_name = 'horizondb-tpcc'
            client_vm_name = 'hdb-tpcc-client'
            network_prefix = 'hdb-tpcc'
            cluster_resource_id = '/subscriptions/11111111-2222-4333-8444-555555555555/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.HorizonDB/clusters/horizondb-tpcc'
            pool_resource_id = '/subscriptions/11111111-2222-4333-8444-555555555555/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.HorizonDB/clusters/horizondb-tpcc/pools/defaultpool'
            hostname = 'horizondb-tpcc.rw.offline.centralus.horizondb.azure.com'
            private_ip = '10.92.2.7'
            administrator_login = 'benchmarkadmin'
            vm_resource_id = '/subscriptions/11111111-2222-4333-8444-555555555555/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.Compute/virtualMachines/hdb-tpcc-client'
            client_zone = '1'
            location = 'centralus'
            run_id = 'smoke-preflight-01'
            ca_bundle = 'C:\hdbperf\certs\horizondb-trusted-ca.pem'
            hammerdb_home = 'C:\HammerDB-6.1.1'
            psql_exe = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
            database_name = 'tpcc_smoke'
            warehouse_count = 1000
            load_vu_count = 64
            benchmark_vu_count = 64
            rampup_minutes = 2
            duration_minutes = 10
        }
        foreach ($key in $Changes.Keys) { $values[$key] = $Changes[$key] }
        [pscustomobject] $values
    }

    function New-Result([int] $ExitCode, [string] $StdOut, [string] $StdErr = '') {
        [pscustomobject]@{ ExitCode = $ExitCode; StdOut = $StdOut; StdErr = $StdErr }
    }

    $script:Observed = [ordered]@{ username = 'benchmarkadmin'; version = 170011; backend_ssl = $false; tpcc_exists = $false }
    function Get-ObservedJson([hashtable] $Changes = @{}) {
        $values = [ordered]@{}
        foreach ($key in $script:Observed.Keys) { $values[$key] = $script:Observed[$key] }
        foreach ($key in $Changes.Keys) { $values[$key] = $Changes[$key] }
        $values | ConvertTo-Json -Compress
    }
}

Describe 'Configuration' {
    It 'plans the exact smoke profile with isolated run paths' {
        $plan = Get-HdbPlan (New-Fixture)
        $plan.workers | Should -Be 65
        $plan.tls | Should -Be 'verify-full'
        $plan.target.cluster_resource_id | Should -BeLike '/subscriptions/*/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.HorizonDB/clusters/horizondb-tpcc'
        $plan.target.vm_resource_id | Should -BeLike '/subscriptions/*/resourceGroups/horizondb-tpcc-rg/providers/Microsoft.Compute/virtualMachines/hdb-tpcc-client'
        $plan.target_slug | Should -Match '^hdb-[a-f0-9]{12}-smoke-preflight-01$'
        $plan.azure_changes | Should -BeFalse
        $plan.database_changes | Should -BeFalse
        $plan.no_retry_or_reset | Should -BeTrue
        $plan.state_directory | Should -BeLike '*smoke-preflight-01*'
        $other = Get-HdbPaths (New-Fixture @{ run_id = 'load-01' })
        $other.state | Should -Not -Be (Get-HdbPaths (New-Fixture)).state
        $other.lock | Should -Be (Get-HdbPaths (New-Fixture)).lock
    }

    It 'bounds every material target and workload value' {
        $mutations = [ordered]@{
            owner = ''; cluster_resource_id = (New-Fixture).cluster_resource_id.Replace('horizondb-tpcc', 'other-cluster')
            vm_resource_id = (New-Fixture).vm_resource_id + '-old'
            database_name = 'other'; warehouse_count = 50000; load_vu_count = 32; benchmark_vu_count = 256
            rampup_minutes = 5; duration_minutes = 30; hammerdb_home = 'C:\other'; private_ip = '8.8.8.8'
        }
        foreach ($field in $mutations.Keys) {
            { Assert-HdbConfig (New-Fixture @{ $field = $mutations[$field] }) } | Should -Throw -Because $field
        }
        $full = New-Fixture @{ database_name = 'tpcc'; warehouse_count = 95000; benchmark_vu_count = 512; rampup_minutes = 15; duration_minutes = 45; run_id = 'full-preflight-01' }
        { Assert-HdbConfig $full } | Should -Not -Throw
        (Get-HdbPlan $full).workers | Should -Be 65
    }

    It 'rejects missing and extra fields and unsafe run IDs' {
        foreach ($field in $script:Fields) {
            $config = New-Fixture
            $config.PSObject.Properties.Remove($field)
            { Assert-HdbConfig $config } | Should -Throw -Because $field
        }
        { Assert-HdbConfig (New-Fixture @{ password = 'secret' }) } | Should -Throw
        foreach ($runId in '', '../run', 'RUN-1', 'has space', 1) {
            { Assert-HdbConfig (New-Fixture @{ run_id = $runId }) } | Should -Throw
        }
        { Assert-HdbConfig (New-Fixture @{ completed_load_run_id = 'smoke-preflight-01' }) } | Should -Throw
    }

    It 'drops inherited PG values and enforces verify-full TLS' {
        $saved = @{ PGHOST = $env:PGHOST; PGSERVICE = $env:PGSERVICE; PGOPTIONS = $env:PGOPTIONS }
        try {
            $env:PGHOST = 'wrong'; $env:PGSERVICE = 'wrong'; $env:PGOPTIONS = 'bad'
            $values = New-HdbEnvironment (New-Fixture) 'offline-secret'
        } finally {
            foreach ($key in $saved.Keys) { Set-Item -LiteralPath "Env:$key" -Value $saved[$key] -ErrorAction SilentlyContinue; if ($null -eq $saved[$key]) { Remove-Item -LiteralPath "Env:$key" -ErrorAction SilentlyContinue } }
        }
        $values.PGHOST | Should -Be (New-Fixture).hostname
        $values.PGHOSTADDR | Should -Be '10.92.2.7'
        $values.PGSSLMODE | Should -Be 'verify-full'
        $values.PGSSLROOTCERT | Should -Be (New-Fixture).ca_bundle
        $values.ContainsKey('PGSERVICE') | Should -BeFalse
        $values.ContainsKey('PGOPTIONS') | Should -BeFalse
        $values.TPCC_LOAD_VUS | Should -Be '64'
        $values.TPCC_BENCHMARK_VUS | Should -Be '64'
    }
}

Describe 'Execution' {
    BeforeEach {
        $script:Run = Join-Path $TestDrive ([guid]::NewGuid().ToString('n'))
        $null = New-Item -ItemType Directory -Path $Run
        $script:Ca = Join-Path $Run 'ca.pem'
        $null = New-Item -ItemType File -Path $Ca
        $script:Config = New-Fixture @{ ca_bundle = $Ca }
        $script:Env = New-HdbEnvironment $Config 'offline-secret'
    }

    It 'checks every psql preflight gate and redacts the password' {
        foreach ($bad in @(@{ username = 'other' }, @{ version = 160000 })) {
            $json = Get-ObservedJson $bad
            Mock Invoke-NativeCapture { New-Result 0 $json }.GetNewClosure()
            { Invoke-HdbPsqlPreflight $Config $Env $Run } | Should -Throw
            Remove-Item (Join-Path $Run 'preflight-observed.json') -ErrorAction SilentlyContinue
        }
        $script:Calls = 0
        Mock Invoke-NativeCapture { $script:Calls++; if ($script:Calls -eq 1) { New-Result 0 (Get-ObservedJson @{ tpcc_exists = $true }) } else { New-Result 0 "1`n" } }
        { Invoke-HdbPsqlPreflight $Config $Env $Run } | Should -Throw '*not empty*'
        Remove-Item (Join-Path $Run 'preflight-observed.json') -ErrorAction SilentlyContinue
        Mock Invoke-NativeCapture { New-Result 2 '' 'offline-secret and error' }
        { Invoke-HdbPsqlPreflight $Config $Env $Run } | Should -Throw
        (Get-Content (Join-Path $Run 'preflight-error.log') -Raw) | Should -Not -Match 'offline-secret'
        Mock Invoke-NativeCapture { New-Result 0 (Get-ObservedJson) }
        (Invoke-HdbPsqlPreflight $Config $Env $Run).username | Should -Be 'benchmarkadmin'
        Remove-Item (Join-Path $Run 'preflight-observed.json')
        $script:Calls = 0
        Mock Invoke-NativeCapture { $script:Calls++; if ($script:Calls -eq 1) { New-Result 0 (Get-ObservedJson @{ tpcc_exists = $true }) } else { New-Result 0 "0`n" } }
        (Invoke-HdbPsqlPreflight $Config $Env $Run).user_table_count | Should -Be 0
    }

    It 'treats backend_ssl false as diagnostic but rejects weaker TLS before connecting' {
        Mock Invoke-NativeCapture { New-Result 0 (Get-ObservedJson) }
        $null = Invoke-HdbPsqlPreflight $Config $Env $Run
        foreach ($change in @(@{ PGSSLMODE = 'require' }, @{ PGSSLROOTCERT = '' }, @{ PGHOST = 'wrong.example' }, @{ PGHOSTADDR = '10.1.1.4' })) {
            { Invoke-HdbPsqlPreflight $Config (Copy-Environment $Env $change) $Run } | Should -Throw '*verify-full*'
        }
        Should -Invoke Invoke-NativeCapture -Times 1 -Exactly
    }

    It 'counts distinct finish markers and reports only a stock lower bound' {
        $log = Join-Path $Run 'load.log'
        $lines = @('Vuser 1:Loading Stock Wid=1', 'Vuser 1:Loading Stock Wid=2') + (1..65 | ForEach-Object { "Vuser ${_}:FINISHED SUCCESS" })
        [IO.File]::WriteAllText($log, ($lines -join "`r`n") + "`r`n")
        $progress = Get-HdbProgress $log 'load' $Config
        $progress.completed_virtual_users | Should -Be 65
        $progress.failed_virtual_users | Should -Be 0
        $progress.stock_progress.warehouses_finished_lower_bound | Should -Be 1
        $progress.stock_progress.overall_load_percent | Should -BeNullOrEmpty
        $progress.Contains('native_result') | Should -BeFalse
    }

    It 'reports the native HammerDB result line in either print form' {
        $log = Join-Path $Run 'benchmark.log'
        $lines = @('HAMMERDB_TIMED_RUN_START utc=2026-01-01T00:00:00Z',
            'Vuser 1:TEST RESULT : System achieved 462650 NOPM from 1064274 PostgreSQL TPM') +
            (1..65 | ForEach-Object { "Vuser ${_}:FINISHED SUCCESS" })
        [IO.File]::WriteAllText($log, ($lines -join "`r`n") + "`r`n")
        $progress = Get-HdbProgress $log 'benchmark' $Config
        $progress.native_result | Should -Be 'TEST RESULT : System achieved 462650 NOPM from 1064274 PostgreSQL TPM'
        $progress.nopm | Should -Be 462650
        $progress.postgresql_tpm | Should -Be 1064274
        $progress.completed_virtual_users | Should -Be 65

        $tpmFirst = Join-Path $Run 'benchmark-tpm-first.log'
        [IO.File]::WriteAllText($tpmFirst, "Vuser 1:TEST RESULT : System achieved 1064274 PostgreSQL TPM at 462650 NOPM`r`n")
        $alternate = Get-HdbProgress $tpmFirst 'benchmark' $Config
        $alternate.nopm | Should -Be 462650
        $alternate.postgresql_tpm | Should -Be 1064274
    }

    It 'uses the completed load run path for benchmark readiness' {
        $Config.run_id = 'benchmark-01'
        $Config | Add-Member -NotePropertyName completed_load_run_id -NotePropertyValue 'load-01'
        $Config | Add-Member -NotePropertyName monitoring_limitations_accepted -NotePropertyValue $true
        $null = Assert-HdbConfig $Config

        $loadIdentity = [pscustomobject]@{
            subscription_id = $Config.subscription_id
            resource_group = $Config.resource_group
            cluster_name = $Config.cluster_name
            run_id = 'load-01'
        }
        $loadSlug = Get-HdbTargetSlug $loadIdentity
        $script:ExpectedLoadState = Join-Path (Join-Path $script:WindowsRoot $loadSlug) 'state'
        $script:ReadEvidencePaths = @()
        $script:ReadinessJson = [pscustomobject]@{
            warehouses = 1000
            items = 100000
            invalid_indexes = 0
            other_clients = 0
            estimates = [pscustomobject][ordered]@{
                warehouse = 1000
                district = 10000
                item = 100000
                stock = 100000000
                customer = 30000000
                history = 30000000
                orders = 30000000
                new_order = 9000000
                order_line = 300000000
            }
        } | ConvertTo-Json -Depth 5 -Compress

        Mock Read-JsonFile {
            $script:ReadEvidencePaths += $Path
            if ($Path -eq (Join-Path $script:ExpectedLoadState 'process-result.json')) {
                return [pscustomobject]@{ exit_code = 0 }
            }
            if ($Path -eq (Join-Path $script:ExpectedLoadState 'load-complete.json')) {
                return [pscustomobject]@{
                    cluster_resource_id = $Config.cluster_resource_id
                    hostname = $Config.hostname
                    database = $Config.database_name
                    warehouses = $Config.warehouse_count
                    loaders = $Config.load_vu_count
                    finish_success = $Config.load_vu_count + 1
                }
            }
            throw "Unexpected load evidence path: $Path"
        }
        Mock Invoke-NativeCapture { New-Result 0 $script:ReadinessJson }
        Mock Write-AtomicJson {}

        $observed = Assert-HdbBenchmarkReadiness $Config $Env $Run

        $script:ReadEvidencePaths | Should -Contain (Join-Path $script:ExpectedLoadState 'process-result.json')
        $script:ReadEvidencePaths | Should -Contain (Join-Path $script:ExpectedLoadState 'load-complete.json')
        $observed.warehouses | Should -Be 1000
        Should -Invoke Invoke-NativeCapture -Times 1 -Exactly
    }

    It 'quotes native arguments the way Windows parses them' {
        ConvertTo-NativeArgument "SELECT 'a' WHERE x=`"y`"" | Should -Be '"SELECT ''a'' WHERE x=\"y\""'
        ConvertTo-NativeArgument 'C:\dir\' | Should -Be '"C:\dir\\"'
    }
}

Describe 'Package' {
    It 'launches a hidden detached PowerShell worker behind the security gates' {
        $launcher = Get-Content (Join-Path $Root 'start-workflow.ps1') -Raw
        foreach ($text in '2025-datacenter-azure-edition', 'TrustedLaunch', 'AgentlessVmScanning', 'Defender for Servers Plan 2',
            'publicIPAddress', 'Start-Process', '-WindowStyle Hidden', 'process.json', 'protectedParameters', 'no retry',
            'Get-MpComputerStatus', 'workflow.ps1', 'Assert-BenchmarkClientPatched') {
            $launcher.ToLowerInvariant().Contains($text.ToLowerInvariant()) | Should -BeTrue -Because $text
        }
        $launcher | Should -Not -Match 'systemctl|schtasks|New-Service'
        $launcher | Should -Not -Match '(?i)python|workflow\.py'
        (Get-Content (Join-Path $Root 'workflow.ps1') -Raw) | Should -Not -Match '(?i)python'
    }

    It 'reuses the exact Tcl scale with no retry or reset' {
        $parent = Split-Path -Parent (Split-Path -Parent $Root)
        $common = Get-Content (Join-Path $parent 'hammerdb-common.tcl') -Raw
        $load = Get-Content (Join-Path $parent 'load-tpcc.tcl') -Raw
        $benchmark = Get-Content (Join-Path $parent 'benchmark-tpcc.tcl') -Raw
        $preflight = Get-Content (Join-Path $Root 'preflight.tcl') -Raw
        ($load + $common).Contains('TPCC_LOAD_VUS') | Should -BeTrue
        foreach ($token in 'TPCC_BENCHMARK_VUS', 'TPCC_RAMPUP_MINUTES', 'TPCC_DURATION_MINUTES') { $benchmark.Contains($token) | Should -BeTrue }
        $preflight.Contains('PGSSLMODE) ne "verify-full"') | Should -BeTrue
        $preflight.Contains('package require Pgtcl') | Should -BeTrue
        ($load + $benchmark + $preflight).Contains('DROP DATABASE') | Should -BeFalse
        $benchmark.ToLowerInvariant().Contains('no retry') | Should -BeTrue
    }
}
