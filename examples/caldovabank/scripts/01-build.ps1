[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [switch]$SkipPackage
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
$previousTemp = $env:TEMP
$previousTmp = $env:TMP
Push-Location $script:Root
try {
    $env:TMP = Join-Path $script:Root 'dist\build-work'
    $env:TEMP = $env:TMP
    New-Item -ItemType Directory -Force $env:TMP | Out-Null
    $python = if ($IsWindows) { "$script:Root/.venv/Scripts/python.exe" } else { "$script:Root/.venv/bin/python" }
    if (-not (Test-Path $python)) {
        & python -m venv .venv
        if ($LASTEXITCODE) { throw 'venv creation failed' }
    }
    & $python -c 'import pytest,ruff,httpx,fastapi,psycopg,azure.storage.blob,cryptography'
    if ($LASTEXITCODE) {
        & $python -m pip install -r requirements-dev.txt
        if ($LASTEXITCODE) { throw 'Dependency restore failed' }
    }
    New-Item -ItemType Directory -Force dist | Out-Null
    & $python -m pytest -q --basetemp=dist\pytest-work
    if ($LASTEXITCODE) { throw 'Focused tests failed' }
    & $python -m ruff check app tests infra/loader.py tools
    if ($LASTEXITCODE) { throw 'Static checks failed' }
    & $python -m compileall -q app tests infra/loader.py
    if ($LASTEXITCODE) { throw 'Python compilation failed' }
    & node --check app/static/dashboard.js
    if ($LASTEXITCODE) { throw 'JavaScript parse failed' }
    & node --check app/static/theme.js
    if ($LASTEXITCODE) { throw 'Theme JavaScript parse failed' }
    foreach ($file in Get-ChildItem "$PSScriptRoot/*.ps1") {
        $tokens=$null; $parseErrors=$null
        [System.Management.Automation.Language.Parser]::ParseFile($file.FullName,[ref]$tokens,[ref]$parseErrors) | Out-Null
        if ($parseErrors.Count) { throw "PowerShell parse failed $($file.Name): $parseErrors" }
    }
    New-Item -ItemType Directory -Force dist | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/main.bicep','--outfile','dist/main.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/repair.bicep','--outfile','dist/repair.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/horizon.bicep','--outfile','dist/horizon.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/horizon-ha.bicep','--outfile','dist/horizon-ha.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/ha-foundation.bicep','--outfile','dist/ha-foundation.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/ha-access.bicep','--outfile','dist/ha-access.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/ha-routing.bicep','--outfile','dist/ha-routing.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/credentials.bicep','--outfile','dist/credentials.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/private-endpoint.bicep','--outfile','dist/private-endpoint.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-private-routing.bicep','--outfile','dist/korea-private-routing.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-private-proof.bicep','--outfile','dist/korea-private-proof.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-private-proof-group.bicep','--outfile','dist/korea-private-proof-group.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-private-network.bicep','--outfile','dist/korea-orcas-private-network.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-private-probe.bicep','--outfile','dist/korea-orcas-private-probe.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-private-auth.bicep','--outfile','dist/korea-orcas-private-auth.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-private-sql.bicep','--outfile','dist/korea-orcas-private-sql.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-route-control.bicep','--outfile','dist/korea-orcas-route-control.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-route-client.bicep','--outfile','dist/korea-orcas-route-client.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-bare-client.bicep','--outfile','dist/korea-orcas-bare-client.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-orcas-bare-postgres.bicep','--outfile','dist/korea-orcas-bare-postgres.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/japan-bootstrap.bicep','--outfile','dist/japan-bootstrap.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/japan-vault.bicep','--outfile','dist/japan-vault.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/japan-horizon.bicep','--outfile','dist/japan-horizon.json') | Out-Null
    Invoke-Az -Arguments @('bicep','build','--file','infra/korea-bootstrap.bicep','--outfile','dist/korea-bootstrap.json') | Out-Null
    if (-not $SkipPackage) {
        & $python tools/package.py
        if ($LASTEXITCODE) { throw 'App Service Linux package build failed' }
    }
    Write-Host 'Local validation passed. No Azure resources or database data changed.'
} finally {
    $env:TEMP = $previousTemp
    $env:TMP = $previousTmp
    Remove-Item dist\pytest-work,dist\build-work -Recurse -Force -ErrorAction SilentlyContinue
    Pop-Location
}
