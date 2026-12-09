[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Hostname,
    [Parameter(Mandatory)][string]$AdministratorLogin,
    [Parameter(Mandatory)][Security.SecureString]$AdministratorPassword,
    [string]$Database = 'postgres'
)

$ErrorActionPreference = 'Stop'
$pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($AdministratorPassword)
$originalPath = $env:PATH
try {
    # Pgtcl loads libpq.dll from PATH, so the client folders must be on it.
    $env:PATH = 'C:\Program Files\PostgreSQL\17\bin;C:\HammerDB-6.1.1;' + $originalPath
    $env:PGPASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer)
    $env:PGSSLMODE = 'require'
    $psql = 'C:\Program Files\PostgreSQL\17\bin\psql.exe'
    # HorizonDB terminates client TLS at its gateway, so pg_stat_ssl on the
    # backend reports the internal hop. Verify TLS from the client side instead.
    $query = "SELECT current_user, current_setting('server_version_num')::integer AS version, current_setting('ssl') AS ssl;"
    $result = & $psql -X -h $Hostname -U $AdministratorLogin -d $Database -v ON_ERROR_STOP=1 -At -F '|' -c '\conninfo' -c $query
    if ($LASTEXITCODE -ne 0) { throw 'psql authenticated preflight failed.' }
    $text = $result -join "`n"
    if ($text -notmatch 'SSL connection \(protocol: TLSv1\.[23]' -or $text -notmatch '\|17[0-9]{4}\|on') {
        throw 'PostgreSQL 17 with TLS was not verified.'
    }

    $env:PGHOST = $Hostname
    $env:PGPORT = '5432'
    $env:PGUSER = $AdministratorLogin
    $env:PGDATABASE = $Database
    $tcl = & 'C:\HammerDB-6.1.1\hammerdbcli.exe' auto 'C:\hdbperf\preflight-pgtcl.tcl'
    if ($LASTEXITCODE -ne 0 -or ($tcl -join "`n") -notmatch 'PGTCL_TLS_PREFLIGHT_SUCCEEDED') {
        throw 'HammerDB Pgtcl authenticated preflight failed.'
    }
    Write-Output 'POSTGRES_AND_PGTCL_PREFLIGHT_SUCCEEDED'
}
finally {
    Remove-Item Env:PGPASSWORD, Env:PGHOST, Env:PGPORT, Env:PGUSER, Env:PGDATABASE, Env:PGSSLMODE -ErrorAction SilentlyContinue
    $env:PATH = $originalPath
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer)
}
