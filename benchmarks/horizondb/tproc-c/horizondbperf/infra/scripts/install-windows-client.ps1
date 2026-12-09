[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$WindowsPreflightBase64,
    [Parameter(Mandatory)][string]$PgtclBase64
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$root = 'C:\hdbperf'
$download = Join-Path $root 'download'
$hammerDbRoot = 'C:\HammerDB-6.1.1'
$postgresRoot = 'C:\Program Files\PostgreSQL\17'
New-Item -ItemType Directory -Force -Path $download, $root | Out-Null

function Install-VerifiedPackage {
    param(
        [string]$Uri,
        [string]$Destination,
        [string]$Sha256,
        [string[]]$Arguments,
        [switch]$VerifySignature
    )
    Invoke-WebRequest -UseBasicParsing -Uri $Uri -OutFile $Destination
    $actual = (Get-FileHash -LiteralPath $Destination -Algorithm SHA256).Hash
    if ($actual -ne $Sha256) {
        throw "SHA256 mismatch for $Destination."
    }
    if ($VerifySignature -and (Get-AuthenticodeSignature -LiteralPath $Destination).Status -ne 'Valid') {
        throw "Authenticode signature is not valid for $Destination."
    }
    $process = Start-Process -FilePath $Destination -ArgumentList $Arguments -Wait -PassThru
    if ($process.ExitCode -ne 0) {
        throw "Installer failed with exit code $($process.ExitCode): $Destination"
    }
}

$hammerArchive = Join-Path $download 'HammerDB-6.1.1-Prod-Win-x64.tar.gz'
if (-not (Test-Path -LiteralPath (Join-Path $hammerDbRoot 'hammerdbcli.exe'))) {
    Invoke-WebRequest -UseBasicParsing `
        -Uri 'https://github.com/TPC-Council/HammerDB/releases/download/v6.1.1/HammerDB-6.1.1-Prod-Win-x64.tar.gz' `
        -OutFile $hammerArchive
    $actual = (Get-FileHash -LiteralPath $hammerArchive -Algorithm SHA256).Hash
    if ($actual -ne '1E1E5206CD6ECFCDDE899A49C020E2CB0BF8C04B4DFC30FA07295936E535C85B') {
        throw 'SHA256 mismatch for the HammerDB 6.1.1 Windows archive.'
    }
    $extractRoot = Join-Path $download 'hammerdb-extract'
    Remove-Item -LiteralPath $extractRoot -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force -Path $extractRoot | Out-Null
    & tar.exe -xzf $hammerArchive -C $extractRoot
    if ($LASTEXITCODE -ne 0) { throw 'HammerDB archive extraction failed.' }
    $hammerDbExe = Get-ChildItem -LiteralPath $extractRoot -Filter hammerdb.exe -Recurse |
        Select-Object -First 1
    if ($null -eq $hammerDbExe) { throw 'HammerDB archive did not contain hammerdb.exe.' }
    Remove-Item -LiteralPath $hammerDbRoot -Recurse -Force -ErrorAction SilentlyContinue
    Copy-Item -LiteralPath $hammerDbExe.Directory.FullName -Destination $hammerDbRoot -Recurse
}

$postgresInstaller = Join-Path $download 'postgresql-17.12-1-windows-x64.exe'
if (-not (Test-Path -LiteralPath (Join-Path $postgresRoot 'bin\psql.exe'))) {
    Install-VerifiedPackage `
        -Uri 'https://get.enterprisedb.com/postgresql/postgresql-17.12-1-windows-x64.exe' `
        -Destination $postgresInstaller `
        -Sha256 '23BC416A9FEE380F0D9BA1969647E374B43C4F37CE8AE5762F2EA59350F49FBC' `
        -Arguments @(
            '--mode', 'unattended',
            '--unattendedmodeui', 'none',
            '--prefix', "`"$postgresRoot`"",
            '--disable-components', 'server,pgAdmin,stackbuilder'
        ) -VerifySignature
}

$vcRuntimeInstaller = Join-Path $download 'vc_redist.x64.exe'
$vcRuntime = Get-ItemProperty `
    'HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64' -ErrorAction SilentlyContinue
if ($null -eq $vcRuntime -or $vcRuntime.Installed -ne 1) {
    Install-VerifiedPackage `
        -Uri 'https://aka.ms/vs/17/release/vc_redist.x64.exe' `
        -Destination $vcRuntimeInstaller `
        -Sha256 'CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B' `
        -Arguments @('/install', '/quiet', '/norestart') `
        -VerifySignature
}

$preflightPath = Join-Path $root 'windows-postgres-preflight.ps1'
$pgtclPath = Join-Path $root 'preflight-pgtcl.tcl'
[IO.File]::WriteAllText($preflightPath,
    [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($WindowsPreflightBase64)))
[IO.File]::WriteAllText($pgtclPath,
    [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($PgtclBase64)))

$psqlVersion = & (Join-Path $postgresRoot 'bin\psql.exe') --version
if ($LASTEXITCODE -ne 0 -or $psqlVersion -notmatch '17\.') {
    throw 'PostgreSQL 17 client installation check failed.'
}
$python = @(Get-ChildItem 'C:\Program Files', 'C:\Program Files (x86)' -Directory -Filter 'Python*' -ErrorAction SilentlyContinue)
if ($python.Count -ne 0) {
    # Benchmark clients run PowerShell-only workflows; Python must not be installed.
    throw "Python must not be installed on a benchmark client: $($python.FullName -join ', ')"
}
$env:PATH = "$postgresRoot\bin;$hammerDbRoot;$env:PATH"
$pgtcl = & (Join-Path $hammerDbRoot 'hammerdbcli.exe') auto $pgtclPath
if ($LASTEXITCODE -ne 0 -or ($pgtcl -join "`n") -notmatch 'PGTCL_PACKAGE_READY') {
    throw 'HammerDB Pgtcl local package check failed.'
}

@{
    hammerdb = '6.1.1'
    hammerdb_root = $hammerDbRoot
    postgresql_client = ($psqlVersion -join ' ')
    powershell = "$($PSVersionTable.PSVersion)"
    python = 'absent'
    preflight_script = $preflightPath
    pgtcl_script = $pgtclPath
    schema_loaded = $false
    benchmark_run = $false
} | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $root 'client-ready.json') -Encoding utf8
Write-Output 'HAMMERDB_WINDOWS_CLIENT_READY'
