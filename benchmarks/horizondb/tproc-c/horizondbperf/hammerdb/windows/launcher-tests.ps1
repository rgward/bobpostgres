$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$launcher = Join-Path $root 'start-workflow.ps1'
$runner = Join-Path $root 'workflow.ps1'
$tokens = $null
$errors = $null
$null = [Management.Automation.Language.Parser]::ParseFile($launcher, [ref]$tokens, [ref]$errors)
if ($errors.Count -ne 0) { throw "PowerShell syntax errors: $($errors.Message -join '; ')" }
$source = Get-Content -LiteralPath $launcher -Raw
foreach ($required in @(
    "ValidateSet('Plan','Preflight','Load','Benchmark','Status')",
    'ApproveDataLoad',
    'ApproveBenchmark',
    'AcceptBoundedValidation',
    'AcceptMissingAgentlessAssessment',
    'ConfirmReplicaReadiness',
    'AcceptMonitoringLimitations',
    'protectedParameters',
    'Start-Process',
    'Get-MpComputerStatus',
    'AgentlessVmScanning',
    'publicIPAddress',
    'no overwrite or retry'
)) {
    if (-not $source.Contains($required)) { throw "Launcher is missing required guard: $required" }
}
if ($source -match 'systemctl|New-Service|schtasks') {
    throw 'Windows workflow unexpectedly uses a Linux service, Windows service, or scheduler.'
}
$configPath = Join-Path $root '.offline-config.json'
try {
    @{
        owner = 'benchmark-owner'
        subscription_id = '11111111-2222-4333-8444-555555555555'
        resource_group = 'horizondb-tpcc-rg'
        cluster_name = 'horizondb-tpcc'
        client_vm_name = 'hdb-tpcc-client'
        network_prefix = 'hdb-tpcc'
        hostname = 'horizondb-tpcc.rw.offline.centralus.horizondb.azure.com'
        private_ip = '10.92.2.7'
        administrator_login = 'benchmarkadmin'
        client_zone = '1'
        location = 'centralus'
        run_id = 'offline-plan-01'
        ca_bundle = 'C:\hdbperf\certs\horizondb-trusted-ca.pem'
        hammerdb_home = 'C:\HammerDB-6.1.1'
        psql_exe = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
        database_name = 'tpcc_smoke'
        warehouse_count = 1000
        load_vu_count = 64
        benchmark_vu_count = 64
        rampup_minutes = 2
        duration_minutes = 10
    } | ConvertTo-Json | Set-Content -LiteralPath $configPath -Encoding utf8
    $plan = & $launcher -ConfigPath $configPath -Action Plan | ConvertFrom-Json
    if ($plan.target.database_name -ne 'tpcc_smoke' -or $plan.workers -ne 65 -or
        $plan.target.rampup_minutes -ne 2 -or $plan.target.duration_minutes -ne 10 -or
        $plan.azure_changes -ne $false -or $plan.database_changes -ne $false) {
        throw 'Offline Plan did not preserve the exact smoke profile.'
    }
    $blocked = $false
    try {
        $null = & $launcher -ConfigPath $configPath -Action Benchmark -ApproveBenchmark `
            -AcceptBoundedValidation -ConfirmReplicaReadiness
    } catch {
        $blocked = $_.Exception.Message -match 'AcceptMonitoringLimitations'
    }
    if (-not $blocked) { throw 'Benchmark launch must require explicit monitoring-limitations acceptance before Azure access.' }
    Write-Host 'PASS: Windows launcher syntax, guards and offline exact smoke plan.'
}
finally {
    Remove-Item -LiteralPath $configPath -Force -ErrorAction SilentlyContinue
}
