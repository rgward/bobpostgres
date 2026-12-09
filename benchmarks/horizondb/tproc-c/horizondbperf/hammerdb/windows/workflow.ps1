[CmdletBinding()]
param(
    [string] $ConfigPath,
    [ValidateSet('', 'plan', 'status', 'worker')]
    [string] $Action = '',
    [ValidateSet('', 'preflight', 'load', 'benchmark')]
    [string] $Operation = '',
    [string] $Package,
    [string] $CredentialFile
)

# HammerDB TPC-C workflow for the HorizonDB Windows client. Runs on Windows
# PowerShell 5.1 (Run Command on the client) and PowerShell 7 (local plan and
# tests). Dot-source without -Action to load the functions only.

$ErrorActionPreference = 'Stop'

$script:WindowsRoot = 'C:\ProgramData\HorizonDBHammerDB'
$script:DefaultHammerDb = 'C:\HammerDB-6.1.1'
$script:DefaultPsql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
$script:Fields = @(
    'owner', 'subscription_id', 'resource_group', 'cluster_name', 'client_vm_name', 'network_prefix',
    'hostname', 'private_ip', 'administrator_login', 'client_zone', 'location', 'run_id',
    'ca_bundle', 'hammerdb_home', 'psql_exe', 'database_name', 'warehouse_count', 'load_vu_count',
    'benchmark_vu_count', 'rampup_minutes', 'duration_minutes'
)
$script:Optional = @('completed_load_run_id', 'cluster_resource_id', 'pool_resource_id', 'vm_resource_id', 'target_slug', 'monitoring_limitations_accepted')
$script:Profiles = [ordered]@{
    smoke = [ordered]@{ database_name = 'tpcc_smoke'; warehouse_count = 1000; benchmark_vu_count = 64; rampup_minutes = 2; duration_minutes = 10 }
    full = [ordered]@{ database_name = 'tpcc'; warehouse_count = 95000; benchmark_vu_count = 512; rampup_minutes = 15; duration_minutes = 45 }
}
$script:RunIdPattern = '^[a-z][a-z0-9-]{0,31}$'

function Test-Field([object] $Config, [string] $Name) { $null -ne $Config.PSObject.Properties[$Name] }

function Test-Integer([object] $Value) { $Value -is [int] -or $Value -is [long] }

function Get-HdbWorkload([object] $Config) {
    foreach ($name in $script:Profiles.Keys) {
        $profile = $script:Profiles[$name]
        if ($Config.database_name -cne $profile.database_name) { continue }
        $isMatch = (Test-Integer $Config.load_vu_count) -and $Config.load_vu_count -eq 64
        foreach ($key in $profile.Keys) {
            if ($key -eq 'database_name') { continue }
            if (-not (Test-Integer $Config.$key) -or $Config.$key -ne $profile[$key]) { $isMatch = $false }
        }
        if ($isMatch) { return $name }
    }
    throw 'database and workload fields must match the fixed smoke or full profile.'
}

function Test-PrivateIPv4([string] $Text) {
    $address = $null
    if (-not [Net.IPAddress]::TryParse($Text, [ref] $address) -or
        $address.AddressFamily -ne [Net.Sockets.AddressFamily]::InterNetwork) { return $false }
    $b = $address.GetAddressBytes()
    ($b[0] -eq 10) -or ($b[0] -eq 172 -and $b[1] -ge 16 -and $b[1] -le 31) -or ($b[0] -eq 192 -and $b[1] -eq 168)
}

function Test-SamePath([string] $Left, [string] $Right) {
    [IO.Path]::GetFullPath($Left).TrimEnd('\') -ieq [IO.Path]::GetFullPath($Right).TrimEnd('\')
}

function Assert-HdbConfig([object] $Config) {
    $names = @($Config.PSObject.Properties.Name)
    $unknown = @($names | Where-Object { $_ -notin $script:Fields -and $_ -notin $script:Optional })
    $missing = @($script:Fields | Where-Object { $_ -notin $names })
    if ($unknown.Count -ne 0 -or $missing.Count -ne 0) {
        throw 'Configuration has missing or unrecognized fields.'
    }
    $subscription = [guid]::Empty
    if (-not [guid]::TryParse("$($Config.subscription_id)", [ref]$subscription) -or
        $subscription -eq [guid]::Empty) {
        throw 'subscription_id must be the exact subscription GUID.'
    }
    if ("$($Config.resource_group)" -cnotmatch '^[a-zA-Z0-9_.()-]{1,90}$' -or
        "$($Config.cluster_name)" -cnotmatch '^[a-z][a-z0-9-]{2,62}$' -or
        "$($Config.client_vm_name)" -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9_.-]{1,62}$' -or
        "$($Config.network_prefix)" -cnotmatch '^[a-zA-Z0-9][a-zA-Z0-9-]{2,30}$' -or
        [string]::IsNullOrWhiteSpace("$($Config.owner)")) {
        throw 'Resource names and owner tag must be valid and explicitly configured.'
    }
    if (-not ("$($Config.administrator_login)" -cmatch '^[A-Za-z][A-Za-z0-9_]{0,62}$')) {
        throw 'administrator_login must be a PostgreSQL role name.'
    }
    $expectedCluster = "/subscriptions/$subscription/resourceGroups/$($Config.resource_group)/providers/Microsoft.HorizonDB/clusters/$($Config.cluster_name)"
    $expectedPool = "$expectedCluster/pools/defaultpool"
    $expectedVm = "/subscriptions/$subscription/resourceGroups/$($Config.resource_group)/providers/Microsoft.Compute/virtualMachines/$($Config.client_vm_name)"
    foreach ($pair in @(
        @{ Name = 'cluster_resource_id'; Expected = $expectedCluster },
        @{ Name = 'pool_resource_id'; Expected = $expectedPool },
        @{ Name = 'vm_resource_id'; Expected = $expectedVm }
    )) {
        if ((Test-Field $Config $pair.Name) -and "$($Config.PSObject.Properties[$pair.Name].Value)" -cne $pair.Expected) {
            throw "$($pair.Name) is inconsistent with the configured target names."
        }
    }
    $Config | Add-Member -NotePropertyName cluster_resource_id -NotePropertyValue $expectedCluster -Force
    $Config | Add-Member -NotePropertyName pool_resource_id -NotePropertyValue $expectedPool -Force
    $Config | Add-Member -NotePropertyName vm_resource_id -NotePropertyValue $expectedVm -Force
    $null = Get-HdbWorkload $Config
    $guid = [guid]::Empty
    if (-not [guid]::TryParse("$($Config.subscription_id)", [ref] $guid)) { throw 'Invalid subscription identifier.' }
    if (-not ($Config.run_id -is [string]) -or $Config.run_id -cnotmatch $script:RunIdPattern) {
        throw 'run_id must be a safe, fresh attempt identifier.'
    }
    $targetSlug = Get-HdbTargetSlug $Config
    if ((Test-Field $Config 'target_slug') -and "$($Config.target_slug)" -cne $targetSlug) {
        throw 'target_slug does not match the configured cluster and run ID.'
    }
    $Config | Add-Member -NotePropertyName target_slug -NotePropertyValue $targetSlug -Force
    if ((Test-Field $Config 'completed_load_run_id') -and $Config.completed_load_run_id) {
        $completed = $Config.completed_load_run_id
        if (-not ($completed -is [string]) -or $completed -cnotmatch $script:RunIdPattern -or $completed -ceq $Config.run_id) {
            throw 'completed_load_run_id must identify a distinct successful load.'
        }
        if ((Test-Field $Config 'monitoring_limitations_accepted') -and
            $Config.monitoring_limitations_accepted -ne $true) {
            throw 'monitoring_limitations_accepted must be explicitly true when present.'
        }
    }
    if ("$($Config.client_zone)" -notin '1', '2', '3') { throw 'client_zone must be 1, 2, or 3.' }
    if ("$($Config.hostname)" -cnotmatch '^[a-z0-9.-]+\.horizondb\.azure\.com$') {
        throw 'hostname must be the service-returned HorizonDB endpoint FQDN.'
    }
    if (-not "$($Config.hostname)".StartsWith("$($Config.cluster_name).", [StringComparison]::OrdinalIgnoreCase)) {
        throw 'hostname does not identify the configured cluster.'
    }
    if (-not (Test-PrivateIPv4 "$($Config.private_ip)")) { throw 'private_ip must be the private endpoint address.' }
    if (-not (Test-SamePath $Config.hammerdb_home $script:DefaultHammerDb)) { throw 'hammerdb_home differs from the prepared client package.' }
    if (-not (Test-SamePath $Config.psql_exe $script:DefaultPsql)) { throw 'psql_exe differs from the prepared client package.' }
    $ca = "$($Config.ca_bundle)"
    if (-not [IO.Path]::IsPathRooted($ca) -or $ca -notmatch '^[A-Za-z]:\\' -or [IO.Path]::GetExtension($ca).ToLowerInvariant() -notin '.pem', '.crt', '.cer') {
        throw 'ca_bundle must be an absolute Windows PEM/CRT trust bundle.'
    }
    $Config
}

function Get-HdbTargetSlug([object] $Config) {
    $identity = "/subscriptions/$($Config.subscription_id)/resourceGroups/$($Config.resource_group)/providers/Microsoft.HorizonDB/clusters/$($Config.cluster_name)"
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        $digest = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($identity))).Replace('-', '').Substring(0, 12).ToLowerInvariant()
    } finally { $sha.Dispose() }
    "hdb-$digest-$($Config.run_id)"
}

function Get-HdbPaths([object] $Config) {
    $null = Assert-HdbConfig $Config
    $slug = Get-HdbTargetSlug $Config
    $root = Join-Path $script:WindowsRoot $slug
    [ordered]@{
        slug = $slug; root = $root
        package = Join-Path $root 'package'
        state = Join-Path $root 'state'
        logs = Join-Path $root 'logs'
        credentials = Join-Path $root 'credentials.json'
        process = Join-Path (Join-Path $root 'state') 'process.json'
        result = Join-Path (Join-Path $root 'state') 'process-result.json'
        lock = Join-Path $script:WindowsRoot ".horizondb-$($Config.target_slug.Split('-')[1]).lock"
    }
}

function Get-HdbPlan([object] $Config) {
    $null = Assert-HdbConfig $Config
    $p = Get-HdbPaths $Config
    [ordered]@{
        target = $Config
        target_slug = $p.slug
        workers = $Config.load_vu_count + 1
        monitor = 1
        tls = 'verify-full'
        process_record = $p.process
        state_directory = $p.state
        log_directory = $p.logs
        azure_changes = $false
        database_changes = $false
        no_retry_or_reset = $true
    }
}

function Get-HdbProcessIdentity([int] $ProcessId) {
    $process = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($null -eq $process -or $process.HasExited) { return $null }
    try { $start = $process.StartTime.ToUniversalTime() } catch { return $null }
    $epoch = New-Object DateTime(1970, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)
    $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime()
    [ordered]@{
        pid = $ProcessId
        start_unix = [long] [Math]::Floor(($start - $epoch).TotalSeconds)
        boot_unix_ms_estimate = [long] ($boot - $epoch).TotalMilliseconds
        observed_tick_ms = [long] ([DateTime]::UtcNow - $boot).TotalMilliseconds
    }
}

function Write-AtomicJson([string] $Path, [object] $Value) {
    $temporary = "$Path.tmp"
    if (Test-Path -LiteralPath $temporary) { throw "Temporary record already exists: $temporary" }
    [IO.File]::WriteAllText($temporary, ($Value | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding($false)))
    Move-Item -LiteralPath $temporary -Destination $Path -Force
}

function Read-JsonFile([string] $Path) { Get-Content -LiteralPath $Path -Raw -Encoding UTF8 | ConvertFrom-Json }

function New-HdbEnvironment([object] $Config, [string] $Password) {
    if (-not $Password) { throw 'Missing protected password.' }
    $values = @{}
    foreach ($item in Get-ChildItem Env:) {
        if ($item.Name -notmatch '^PG') { $values[$item.Name] = $item.Value }
    }
    $values.PATH = (Split-Path -Parent $Config.psql_exe) + ';' + $Config.hammerdb_home + ';' + $values.PATH
    $values.PGHOST = $Config.hostname
    $values.PGHOSTADDR = $Config.private_ip
    $values.PGPORT = '5432'
    $values.PGDATABASE = 'postgres'
    $values.PGUSER = $Config.administrator_login
    $values.PGPASSWORD = $Password
    $values.PGSSLMODE = 'verify-full'
    $values.PGSSLROOTCERT = $Config.ca_bundle
    $values.PGCONNECT_TIMEOUT = '15'
    $values.TPCC_DATABASE = $Config.database_name
    $values.TPCC_COUNT_WARE = "$($Config.warehouse_count)"
    $values.TPCC_LOAD_VUS = "$($Config.load_vu_count)"
    $values.TPCC_BENCHMARK_VUS = "$($Config.benchmark_vu_count)"
    $values.TPCC_RAMPUP_MINUTES = "$($Config.rampup_minutes)"
    $values.TPCC_DURATION_MINUTES = "$($Config.duration_minutes)"
    $values
}

function Copy-Environment([hashtable] $Environment, [hashtable] $Changes) {
    $copy = @{}
    foreach ($key in $Environment.Keys) { $copy[$key] = $Environment[$key] }
    foreach ($key in $Changes.Keys) { $copy[$key] = $Changes[$key] }
    $copy
}

function Hide-Secret([string] $Text, [string] $Secret) {
    if ($Secret) { return $Text.Replace($Secret, '[REDACTED]') }
    $Text
}

function ConvertTo-NativeArgument([string] $Value) {
    # Windows command-line quoting: escape quotes and the backslashes before them.
    '"' + ([regex]::Replace($Value, '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1') + '"'
}

function New-NativeStartInfo([string] $FilePath, [string] $Arguments, [hashtable] $Environment, [string] $WorkingDirectory) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $FilePath
    $info.Arguments = $Arguments
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    if ($WorkingDirectory) { $info.WorkingDirectory = $WorkingDirectory }
    $info.EnvironmentVariables.Clear()
    foreach ($key in $Environment.Keys) { $info.EnvironmentVariables[$key] = "$($Environment[$key])" }
    $info
}

function Invoke-NativeCapture([string] $FilePath, [string[]] $Arguments, [hashtable] $Environment, [int] $TimeoutSeconds) {
    # Bounded probe (psql queries), not a workload: a hung probe is killed.
    $commandLine = ($Arguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' '
    $process = [Diagnostics.Process]::Start((New-NativeStartInfo $FilePath $commandLine $Environment $null))
    $stdout = $process.StandardOutput.ReadToEndAsync()
    $stderr = $process.StandardError.ReadToEndAsync()
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        try { $process.Kill() } catch { }
        throw "$([IO.Path]::GetFileName($FilePath)) did not finish within $TimeoutSeconds seconds."
    }
    $process.WaitForExit()
    [pscustomobject]@{ ExitCode = $process.ExitCode; StdOut = $stdout.Result; StdErr = $stderr.Result }
}

function Invoke-HdbPsqlPreflight([object] $Config, [hashtable] $Environment, [string] $Run, [switch] $Benchmark) {
    $expected = [ordered]@{
        PGHOST = $Config.hostname; PGHOSTADDR = $Config.private_ip; PGPORT = '5432'
        PGUSER = $Config.administrator_login; PGSSLMODE = 'verify-full'; PGSSLROOTCERT = $Config.ca_bundle
    }
    foreach ($key in $expected.Keys) {
        if ("$($Environment[$key])" -cne "$($expected[$key])") { throw 'psql requires the exact target and verify-full TLS.' }
    }
    if (-not (Test-Path -LiteralPath $Config.ca_bundle -PathType Leaf)) {
        throw 'The explicit trusted CA bundle is missing; nothing connected.'
    }
    $readonly = Copy-Environment $Environment @{ PGOPTIONS = '-c default_transaction_read_only=on -c statement_timeout=15000' }
    $sql = "SELECT json_build_object('username',current_user," +
        "'version',current_setting('server_version_num')::integer," +
        "'backend_ssl',(SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid())," +
        "'tpcc_exists',EXISTS(SELECT 1 FROM pg_database WHERE datname='$($Config.database_name)'));"
    $result = Invoke-NativeCapture $Config.psql_exe @('-X', '-w', '-At', '-v', 'ON_ERROR_STOP=1', '-c', $sql) $readonly 30
    if ($result.ExitCode -ne 0) {
        [IO.File]::WriteAllText((Join-Path $Run 'preflight-error.log'), (Hide-Secret "$($result.StdErr)" $Environment.PGPASSWORD))
        throw 'Read-only psql preflight failed; inspect the private log.'
    }
    $observed = "$($result.StdOut)".Trim() | ConvertFrom-Json
    Write-AtomicJson (Join-Path $Run 'preflight-observed.json') $observed
    if ($observed.username -cne $Config.administrator_login) { throw 'Authenticated username differs from the prepared target.' }
    if (-not ($observed.version -ge 170000 -and $observed.version -lt 180000)) { throw 'Expected PostgreSQL 17 from the prepared target.' }
    if ($Benchmark -and $observed.tpcc_exists -ne $true) { throw "$($Config.database_name) must already exist for a benchmark." }
    if (-not $Benchmark -and $observed.tpcc_exists -eq $true) {
        $target = Copy-Environment $readonly @{ PGDATABASE = $Config.database_name }
        $tables = Invoke-NativeCapture $Config.psql_exe @('-X', '-w', '-At', '-v', 'ON_ERROR_STOP=1', '-c',
            "SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema');") $target 30
        if ($tables.ExitCode -ne 0) { throw 'Could not verify the prepared tpcc_smoke database is empty.' }
        $observed | Add-Member -NotePropertyName user_table_count -NotePropertyValue ([int] "$($tables.StdOut)".Trim()) -Force
        Remove-Item -LiteralPath (Join-Path $Run 'preflight-observed.json') -Force
        Write-AtomicJson (Join-Path $Run 'preflight-observed.json') $observed
        if ($observed.user_table_count -ne 0) { throw 'The selected database is not empty; no repair, reset, or resume.' }
    }
    $observed
}

function Invoke-HdbNative([string] $Runtime, [string] $Tcl, [hashtable] $Environment, [string] $Log, [string[]] $RequiredMarkers) {
    $secret = $Environment.PGPASSWORD
    $markers = New-Object 'System.Collections.Generic.HashSet[string]'
    foreach ($marker in $RequiredMarkers) { $null = $markers.Add($marker) }
    # cmd merges stderr into stdout so every line is redacted before it is logged.
    $arguments = "/d /c `"`"$Runtime\hammerdbcli.exe`" auto `"$Tcl`" 2>&1`""
    $info = New-NativeStartInfo "$env:SystemRoot\System32\cmd.exe" $arguments $Environment $Runtime
    $info.RedirectStandardError = $false
    $stream = [IO.File]::Open($Log, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    $writer = New-Object IO.StreamWriter($stream, (New-Object Text.UTF8Encoding($false)))
    try {
        $process = [Diagnostics.Process]::Start($info)
        # No time limit: a 95,000-warehouse load can run for days.
        while ($null -ne ($line = $process.StandardOutput.ReadLine())) {
            $writer.WriteLine((Hide-Secret $line $secret))
            $writer.Flush()
            $null = $markers.Remove($line.Trim())
            if ($line.StartsWith('HAMMERDB_TIMED_RUN_START utc=')) {
                Write-AtomicJson (Join-Path (Split-Path -Parent $Log) 'benchmark-window.json') ([ordered]@{
                    driver_launch_utc = $line.Trim().Split(@('utc='), 2, [StringSplitOptions]::None)[1]
                    rampup_minutes = [int] $Environment.TPCC_RAMPUP_MINUTES
                    measured_minutes = [int] $Environment.TPCC_DURATION_MINUTES
                })
            }
        }
        $process.WaitForExit()
        $exitCode = $process.ExitCode
    }
    finally { $writer.Dispose() }
    if ($exitCode -ne 0 -or $markers.Count -ne 0) {
        throw "HammerDB exited $exitCode or omitted required completion markers."
    }
}

function Assert-HdbBenchmarkReadiness([object] $Config, [hashtable] $Environment, [string] $Run) {
    $completed = if (Test-Field $Config 'completed_load_run_id') { $Config.completed_load_run_id }
    if (-not $completed) { throw 'Benchmark requires completed_load_run_id.' }
    $sourceConfig = $Config | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $sourceConfig.run_id = $completed
    foreach ($field in @('target_slug', 'completed_load_run_id', 'monitoring_limitations_accepted')) {
        $null = $sourceConfig.PSObject.Properties.Remove($field)
    }
    $source = (Get-HdbPaths $sourceConfig).state
    $terminal = Read-JsonFile (Join-Path $source 'process-result.json')
    $completion = Read-JsonFile (Join-Path $source 'load-complete.json')
    $required = $Config.load_vu_count + 1
    if ($terminal.exit_code -ne 0 -or $completion.finish_success -ne $required) {
        throw "The matching load has no successful $required-user terminal evidence."
    }
    $expected = [ordered]@{
        cluster_resource_id = $Config.cluster_resource_id; hostname = $Config.hostname; database = $Config.database_name
        warehouses = $Config.warehouse_count; loaders = $Config.load_vu_count
    }
    foreach ($key in $expected.Keys) {
        if ("$($completion.$key)" -cne "$($expected[$key])") { throw 'Completed load evidence differs from the exact target.' }
    }
    $queryEnvironment = Copy-Environment $Environment @{
        PGDATABASE = $Config.database_name
        PGOPTIONS = '-c default_transaction_read_only=on -c statement_timeout=60000'
    }
    $query = @'
SELECT json_build_object(
      'warehouses',(SELECT count(*) FROM warehouse),
      'items',(SELECT count(*) FROM item),
      'invalid_indexes',(SELECT count(*) FROM pg_index
         WHERE indrelid IN (SELECT relid FROM pg_stat_user_tables)
         AND (NOT indisvalid OR NOT indisready)),
      'estimates',(SELECT json_object_agg(relname,reltuples) FROM pg_class
         WHERE oid IN (SELECT relid FROM pg_stat_user_tables)),
      'other_clients',(SELECT count(*) FROM pg_stat_activity
         WHERE datname=current_database() AND pid<>pg_backend_pid()
         AND backend_type='client backend'));
'@
    $result = Invoke-NativeCapture $Config.psql_exe @('-X', '-w', '-At', '-v', 'ON_ERROR_STOP=1', '-c', $query) $queryEnvironment 75
    if ($result.ExitCode -ne 0) {
        [IO.File]::WriteAllText((Join-Path $Run 'benchmark-readiness-error.log'), (Hide-Secret "$($result.StdErr)" $Environment.PGPASSWORD))
        throw 'Bounded benchmark readiness query failed.'
    }
    $observed = "$($result.StdOut)".Trim() | ConvertFrom-Json
    Write-AtomicJson (Join-Path $Run 'benchmark-readiness.json') $observed
    $warehouses = [long] $Config.warehouse_count
    $expectedEstimates = [ordered]@{
        warehouse = $warehouses; district = $warehouses * 10; item = 100000
        stock = $warehouses * 100000; customer = $warehouses * 30000; history = $warehouses * 30000
        orders = $warehouses * 30000; new_order = $warehouses * 9000; order_line = $warehouses * 300000
    }
    if ($observed.warehouses -ne $warehouses -or $observed.items -ne 100000) {
        throw 'Exact warehouse/item counts differ from the loaded profile.'
    }
    if ($observed.invalid_indexes -ne 0 -or $observed.other_clients -ne 0) {
        throw 'Invalid indexes or competing database clients block benchmark.'
    }
    $tables = @($observed.estimates.PSObject.Properties.Name)
    $sameTables = $tables.Count -eq $expectedEstimates.Count -and @($tables | Where-Object { -not $expectedEstimates.Contains($_) }).Count -eq 0
    $outOfBound = $sameTables -and @($expectedEstimates.Keys | Where-Object {
        [Math]::Abs([double] $observed.estimates.$_ / $expectedEstimates[$_] - 1) -gt 0.02
    }).Count -ne 0
    if (-not $sameTables -or $outOfBound) {
        throw 'Analyzed table estimates are outside the accepted 2% readiness bound.'
    }
    $observed
}

function Get-HdbProgress([string] $Log, [string] $ProgressOperation, [object] $Config) {
    $result = [ordered]@{ completed_virtual_users = 0; failed_virtual_users = 0; benchmark_started = $false }
    if (-not (Test-Path -LiteralPath $Log)) { return $result }
    $successes = New-Object 'System.Collections.Generic.HashSet[int]'
    $failures = New-Object 'System.Collections.Generic.HashSet[int]'
    $stockStarted = New-Object 'System.Collections.Generic.HashSet[int]'
    $stockCurrent = @{}
    $finished = [regex] 'Vuser\s+(\d+):FINISHED (SUCCESS|FAILED)'
    $stockPattern = [regex] '^Vuser (\d+):Loading Stock Wid=(\d+)\s*$'
    # HammerDB 6.1.1 prints either form, depending on its first_result setting.
    $testResult = [regex] 'TEST RESULT : System achieved (?:(?<nopm>\d+) NOPM from (?<tpm>\d+) PostgreSQL TPM|(?<tpm>\d+) PostgreSQL TPM at (?<nopm>\d+) NOPM)'
    $phases = @(
        @('Loading Item', 'item-loading'), @('Loading Stock Wid=', 'warehouse-stock-loading'),
        @('Loading Customer for DID=', 'customer-loading'), @('Loading Orders for D=', 'order-loading'),
        @('SCHEMA COMPLETE', 'schema-complete')
    )
    $stream = New-Object IO.FileStream($Log, [IO.FileMode]::Open, [IO.FileAccess]::Read, ([IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete))
    $reader = New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8, $true)
    try {
        while ($null -ne ($line = $reader.ReadLine())) {
            $match = $finished.Match($line)
            if ($match.Success) {
                if ($match.Groups[2].Value -eq 'SUCCESS') { $null = $successes.Add([int] $match.Groups[1].Value) }
                else { $null = $failures.Add([int] $match.Groups[1].Value) }
            }
            $stock = $stockPattern.Match($line)
            if ($stock.Success) {
                $worker = [int] $stock.Groups[1].Value
                $warehouse = [int] $stock.Groups[2].Value
                if ($worker -lt 1 -or $worker -gt $Config.load_vu_count + 1 -or $warehouse -lt 1 -or $warehouse -gt $Config.warehouse_count) {
                    throw 'Stock progress marker is outside the approved workload.'
                }
                $null = $stockStarted.Add($warehouse)
                $stockCurrent[$worker] = $warehouse
            }
            if ($ProgressOperation -eq 'benchmark') {
                $native = $testResult.Match($line)
                if ($native.Success) {
                    $result.native_result = $native.Value
                    $result.nopm = [long] $native.Groups['nopm'].Value
                    $result.postgresql_tpm = [long] $native.Groups['tpm'].Value
                }
            }
            foreach ($phase in $phases) { if ($line.Contains($phase[0])) { $result.phase = $phase[1] } }
            if ($line.StartsWith('HAMMERDB_TIMED_RUN_START utc=')) {
                $result.benchmark_started = $true
                $result.phase = 'benchmark-running'
            }
        }
    }
    finally { $reader.Dispose() }
    $result.completed_virtual_users = $successes.Count
    $result.failed_virtual_users = $failures.Count
    if ($stockStarted.Count -ne 0) {
        $current = @($stockCurrent.Values)
        $finishedCount = @($stockStarted | Where-Object { $_ -notin $current }).Count
        $result.stock_progress = [ordered]@{
            warehouses_finished_lower_bound = $finishedCount
            target_warehouses = $Config.warehouse_count
            percent_lower_bound = [Math]::Round($finishedCount / $Config.warehouse_count * 100, 2)
            overall_load_percent = $null
            limitation = 'Stock phase only; not committed rows or overall completion.'
        }
    }
    $item = Get-Item -LiteralPath $Log
    $result.log_bytes = $item.Length
    $result.log_updated_unix = ([DateTimeOffset] $item.LastWriteTimeUtc).ToUnixTimeMilliseconds() / 1000.0
    $result
}

function Get-HdbStatus([object] $Config) {
    $null = Assert-HdbConfig $Config
    $p = Get-HdbPaths $Config
    $hasCompleted = (Test-Field $Config 'completed_load_run_id') -and $Config.completed_load_run_id
    $result = [ordered]@{
        run_id = $Config.run_id; cluster = $Config.cluster_name; database = $Config.database_name
        target_warehouses = $Config.warehouse_count; loaders = $Config.load_vu_count
        target_virtual_users = $(if ($hasCompleted) { $Config.benchmark_vu_count + 1 } else { $Config.load_vu_count + 1 })
        phase = 'not-started'; completed_virtual_users = 0; failed_virtual_users = 0; benchmark_started = $false
    }
    if (Test-Path -LiteralPath $p.process) {
        $recorded = Read-JsonFile $p.process
        $current = Get-HdbProcessIdentity ([int] $recorded.pid)
        $running = $null -ne $current -and "$($current.start_unix)" -eq "$($recorded.start_unix)"
        $result.process = [ordered]@{
            pid = $recorded.pid; start_unix = $recorded.start_unix
            boot_unix_ms_estimate = $recorded.boot_unix_ms_estimate; running = $running; exit_code = $null
        }
        if (Test-Path -LiteralPath $p.result) {
            foreach ($property in (Read-JsonFile $p.result).PSObject.Properties) { $result.process[$property.Name] = $property.Value }
        }
    }
    if (-not (Test-Path -LiteralPath $p.state)) { return $result }
    $actionFile = Join-Path $p.state 'action.json'
    $recordedAction = if (Test-Path -LiteralPath $actionFile) { (Read-JsonFile $actionFile).action } else { 'unknown' }
    $log = Join-Path $p.logs $(if ($recordedAction -eq 'benchmark') { 'benchmark.log' } else { 'load.log' })
    $progress = Get-HdbProgress $log $recordedAction $Config
    $phaseSet = $progress.Contains('phase')
    foreach ($key in $progress.Keys) { $result[$key] = $progress[$key] }
    $window = Join-Path $p.logs 'benchmark-window.json'
    if (Test-Path -LiteralPath $window) { $result.benchmark_window = Read-JsonFile $window }
    $completions = @(
        @('preflight-complete.json', 'preflight-succeeded-no-data-writes'),
        @('load-complete.json', 'load-workers-succeeded-validation-pending'),
        @('benchmark-complete.json', 'benchmark-workers-succeeded')
    )
    $anyComplete = $false
    foreach ($completion in $completions) {
        if (Test-Path -LiteralPath (Join-Path $p.state $completion[0])) { $result.phase = $completion[1]; $anyComplete = $true }
    }
    if (-not $anyComplete -and -not $phaseSet) { $result.phase = 'starting' }
    if ($result.Contains('process')) {
        $exitCode = $result.process.exit_code
        if ($null -ne $exitCode -and $exitCode -ne 0) { $result.phase = 'failed' }
        elseif (-not $result.process.running -and $result.phase -eq 'starting') { $result.phase = 'stopped-without-success' }
    }
    $result
}

function Invoke-HdbExecute([object] $Config, [string] $WorkerAction, [string] $PackagePath, [string] $CredentialPath) {
    if ($WorkerAction -notin 'preflight', 'load', 'benchmark') { throw 'Invalid worker action.' }
    $null = Assert-HdbConfig $Config
    if ($WorkerAction -eq 'benchmark' -and $Config.monitoring_limitations_accepted -ne $true) {
        throw 'Benchmark execution requires explicit acceptance of the missing server/client CPU and I/O monitoring.'
    }
    $p = Get-HdbPaths $Config
    $rootItem = Get-Item -LiteralPath $p.root -Force -ErrorAction SilentlyContinue
    if (($rootItem -and ($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) -or
        -not (Test-Path -LiteralPath $p.state -PathType Container)) {
        throw 'Run directories must already exist and must not be symlinks.'
    }
    if (Test-Path -LiteralPath $p.result) { throw 'This run is terminal; retry is forbidden.' }
    if (-not (Test-Path -LiteralPath $p.credentials -PathType Leaf) -or
        -not (Test-SamePath $CredentialPath $p.credentials)) {
        throw 'Only the run-specific transient credential file is accepted.'
    }
    try { $credentials = Read-JsonFile $p.credentials }
    finally { Remove-Item -LiteralPath $p.credentials -Force -ErrorAction SilentlyContinue }
    if ($credentials.username -cne $Config.administrator_login -or -not $credentials.password) {
        throw 'Transient credentials differ from the prepared target.'
    }
    $null = New-Item -ItemType Directory -Force -Path $script:WindowsRoot
    try {
        $lock = [IO.File]::Open($p.lock, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    } catch {     throw 'Another workflow owns the configured target lock.' }
    try {
        $run = $p.state
        if (Test-Path -LiteralPath (Join-Path $run 'action.json')) { throw 'This run was already initialized; no retry.' }
        Write-AtomicJson (Join-Path $run 'action.json') ([ordered]@{ action = $WorkerAction })
        $environment = New-HdbEnvironment $Config $credentials.password
        $credentials = $null
        $observed = Invoke-HdbPsqlPreflight $Config $environment $run -Benchmark:($WorkerAction -eq 'benchmark')
        $runtime = Join-Path $run 'runtime'
        Copy-Item -LiteralPath $Config.hammerdb_home -Destination $runtime -Recurse
        $temporary = Join-Path $run 'tmp'
        $null = New-Item -ItemType Directory -Path $temporary
        $environment.TPCC_LOAD_RUN_DIR = $run
        $environment.TEMP = $temporary
        $environment.TMP = $temporary
        if ($WorkerAction -eq 'benchmark') { $environment.TPCC_BENCHMARK_PREFLIGHT = '1' }
        Invoke-HdbNative $runtime (Join-Path $PackagePath 'preflight.tcl') $environment (Join-Path $p.logs 'driver-preflight.log') @('HAMMERDB_TLS_PREFLIGHT_SUCCEEDED')
        if ($WorkerAction -eq 'preflight') {
            Write-AtomicJson (Join-Path $run 'preflight-complete.json') ([ordered]@{ observed = $observed; database_writes = $false; tls = 'verify-full' })
            return
        }
        if ($WorkerAction -eq 'benchmark') {
            $null = Assert-HdbBenchmarkReadiness $Config $environment $run
            $log = Join-Path $p.logs 'benchmark.log'
            Invoke-HdbNative $runtime (Join-Path $PackagePath 'benchmark-tpcc.tcl') $environment $log @('TPCC_BENCHMARK_WORKERS_SUCCEEDED')
            $progress = Get-HdbProgress $log 'benchmark' $Config
            $required = $Config.benchmark_vu_count + 1
            if ($progress.completed_virtual_users -ne $required -or $progress.failed_virtual_users -ne 0) {
                throw "Benchmark did not produce exactly $required FINISH SUCCESS markers."
            }
            if (-not $progress.Contains('native_result')) {
                throw 'Benchmark workers finished without the native HammerDB TEST RESULT line.'
            }
            Write-AtomicJson (Join-Path $run 'benchmark-complete.json') ([ordered]@{
                native_result = $progress.native_result; nopm = $progress.nopm; postgresql_tpm = $progress.postgresql_tpm
                virtual_users = $required; workload_users = $Config.benchmark_vu_count; monitor_users = 1
                rampup_minutes = $Config.rampup_minutes; measured_minutes = $Config.duration_minutes; tpm_counter = $false
                monitoring = 'Not collected; explicitly accepted before benchmark launch.'
            })
            return
        }
        $log = Join-Path $p.logs 'load.log'
        Invoke-HdbNative $runtime (Join-Path $PackagePath 'load-tpcc.tcl') $environment $log @('TPCC_SCHEMA_BUILD_SUCCEEDED')
        $progress = Get-HdbProgress $log 'load' $Config
        $required = $Config.load_vu_count + 1
        if ($progress.completed_virtual_users -ne $required -or $progress.failed_virtual_users -ne 0) {
            throw "Load did not produce exactly $required FINISH SUCCESS markers."
        }
        Write-AtomicJson (Join-Path $run 'load-complete.json') ([ordered]@{
            cluster_resource_id = $Config.cluster_resource_id; hostname = $Config.hostname; database = $Config.database_name
            warehouses = $Config.warehouse_count; loaders = $Config.load_vu_count; finish_success = $required
            validation = 'Pending; benchmark not started.'
        })
    }
    finally { $lock.Dispose() }
}

function Invoke-HdbWorker([string] $WorkerConfigPath, [string] $WorkerAction, [string] $PackagePath, [string] $CredentialPath) {
    $config = Assert-HdbConfig (Read-JsonFile $WorkerConfigPath)
    $p = Get-HdbPaths $config
    try {
        Invoke-HdbExecute $config $WorkerAction $PackagePath $CredentialPath
    } catch {
        Write-AtomicJson $p.result ([ordered]@{
            exit_code = 1; error_type = $_.Exception.GetType().Name; finished_unix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds()
        })
        [Console]::Error.WriteLine("Windows HammerDB workflow stopped: $($_.Exception.Message)")
        return 1
    }
    Write-AtomicJson $p.result ([ordered]@{ exit_code = 0; finished_unix = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() })
    0
}

if ($Action) {
    $config = Assert-HdbConfig (Read-JsonFile $ConfigPath)
    switch ($Action) {
        'plan' { Get-HdbPlan $config | ConvertTo-Json -Depth 10 }
        'status' { Get-HdbStatus $config | ConvertTo-Json -Depth 10 }
        'worker' {
            if (-not $Operation -or -not $Package -or -not $CredentialFile) {
                throw 'worker requires -Operation, -Package and -CredentialFile.'
            }
            exit (Invoke-HdbWorker $ConfigPath $Operation $Package $CredentialFile)
        }
    }
}
