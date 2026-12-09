[CmdletBinding()]
param(
    [ValidateSet('Precheck', 'Patch', 'Inspect')]
    [string] $Mode = 'Inspect',
    [string] $RecordPath = 'C:\ProgramData\BenchmarkClient\patch-record.json'
)

# Runs on a Windows benchmark client as SYSTEM, through Run Command. Benchmark
# clients run PowerShell-only workflows, so no Python may be installed.
#   Precheck: report whether HammerDB, bcp, psql or a workflow is running.
#   Patch:    uninstall every Python (including the launcher), then inspect.
#   Inspect:  record Windows Update, Python and OpenSSL state without changes.
# Output is one line: BENCHMARK_CLIENT_<MODE>_RESULT <gzip+base64 JSON>.

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
trap {
    Write-Output ("BENCHMARK_CLIENT_ERROR line $($_.InvocationInfo.ScriptLineNumber): $($_.InvocationInfo.Line.Trim()) :: $($_.Exception.Message)")
    break
}
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$managedRoots = @('C:\Windows\', 'C:\Packages\Plugins\', 'C:\WindowsAzure\')
$uninstallRoots = @(
    'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
    'Registry::HKEY_USERS\S-1-5-18\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*'
)

function Write-Result([string] $Name, [object] $Value) {
    $json = $Value | ConvertTo-Json -Depth 8 -Compress
    $buffer = New-Object IO.MemoryStream
    $gzip = New-Object IO.Compression.GZipStream($buffer, [IO.Compression.CompressionMode]::Compress)
    $bytes = [Text.Encoding]::UTF8.GetBytes($json)
    $gzip.Write($bytes, 0, $bytes.Length)
    $gzip.Close()
    Write-Output ("BENCHMARK_CLIENT_${Name}_RESULT " + [Convert]::ToBase64String($buffer.ToArray()))
}

function Test-ManagedPath([string] $Path) {
    [bool] ($managedRoots | Where-Object { $Path.StartsWith($_, [StringComparison]::OrdinalIgnoreCase) })
}

function Get-RunningWorkload {
    $names = @('hammerdbcli.exe', 'hammerdb.exe', 'tclsh90.exe', 'tclsh86t.exe', 'bcp.exe', 'psql.exe', 'pgbench.exe', 'python.exe')
    @(Get-CimInstance Win32_Process | Where-Object {
        $_.Name -in $names -or
        ($_.Name -eq 'powershell.exe' -and $_.CommandLine -match 'workflow\.ps1')
    } | ForEach-Object { "$($_.ProcessId):$($_.Name)" })
}

function Get-PythonFolders {
    @(foreach ($root in 'C:\Program Files', 'C:\Program Files (x86)') {
        Get-ChildItem -LiteralPath $root -Directory -Filter 'Python*' -ErrorAction SilentlyContinue
    })
}

function Get-PythonUninstallEntries {
    @(Get-ItemProperty $uninstallRoots -ErrorAction SilentlyContinue | Where-Object {
        $_.DisplayName -match '^Python (\d+\.\d+\.\d+|Launcher)' -and $_.Publisher -match 'Python Software Foundation'
    })
}

function Get-PythonInstaller([string] $Version, [string] $WorkRoot) {
    $installer = Join-Path $WorkRoot "python-$Version-amd64.exe"
    Invoke-WebRequest "https://www.python.org/ftp/python/$Version/python-$Version-amd64.exe" `
        -OutFile $installer -UseBasicParsing
    $signature = Get-AuthenticodeSignature -LiteralPath $installer
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'Python Software Foundation') {
        Remove-Item -LiteralPath $installer -Force
        throw "The Python $Version installer is not validly signed by the Python Software Foundation."
    }
    $installer
}

function ConvertTo-PackedGuid([string] $Guid) {
    # Windows Installer stores product codes in "packed" form: each GUID group
    # reversed, and the last 16 hex digits swapped pairwise.
    $hex = $Guid.Trim('{}').Replace('-', '')
    $reverse = { param($s) -join ($s.ToCharArray()[($s.Length - 1)..0]) }
    $packed = (& $reverse $hex.Substring(0, 8)) + (& $reverse $hex.Substring(8, 4)) + (& $reverse $hex.Substring(12, 4))
    for ($i = 16; $i -lt 32; $i += 2) { $packed += $hex.Substring($i + 1, 1) + $hex.Substring($i, 1) }
    $packed.ToUpperInvariant()
}

function Remove-OrphanedMsiRegistration([object] $Entry) {
    # Used only when msiexec itself crashes on a Python product whose files are
    # already gone; this is the registration cleanup msizap used to perform.
    $packed = ConvertTo-PackedGuid $Entry.PSChildName
    $userData = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Installer\UserData\S-1-5-18\Products\$packed"
    $localPackage = (Get-ItemProperty "$userData\InstallProperties" -ErrorAction SilentlyContinue).LocalPackage
    foreach ($key in "HKLM:\SOFTWARE\Classes\Installer\Products\$packed", "HKLM:\SOFTWARE\Classes\Installer\Features\$packed", $userData) {
        if (Test-Path -LiteralPath $key) { Remove-Item -LiteralPath $key -Recurse -Force }
    }
    foreach ($key in Get-ChildItem 'HKLM:\SOFTWARE\Classes\Installer\UpgradeCodes' -ErrorAction SilentlyContinue) {
        if ($null -ne $key.GetValue($packed)) {
            Remove-ItemProperty -LiteralPath $key.PSPath -Name $packed
            if ((Get-Item -LiteralPath $key.PSPath).ValueCount -eq 0) { Remove-Item -LiteralPath $key.PSPath -Recurse -Force }
        }
    }
    foreach ($key in Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Installer\UserData\S-1-5-18\Components' -ErrorAction SilentlyContinue) {
        if ($null -ne $key.GetValue($packed)) {
            Remove-ItemProperty -LiteralPath $key.PSPath -Name $packed
            if ((Get-Item -LiteralPath $key.PSPath).ValueCount -eq 0) { Remove-Item -LiteralPath $key.PSPath -Recurse -Force }
        }
    }
    if ($localPackage -and (Test-Path -LiteralPath $localPackage)) { Remove-Item -LiteralPath $localPackage -Force }
    Get-ChildItem 'C:\ProgramData\Package Cache' -Directory -Filter "$($Entry.PSChildName)*" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Remove-Item -LiteralPath $Entry.PSPath -Recurse -Force
}

function Remove-AllPython([string] $WorkRoot, [System.Collections.Generic.List[string]] $Actions) {
    # Python's documented silent removal is the same version's installer with
    # /uninstall. Use it for every version that has a python.exe or is still
    # registered: an orphaned component MSI cannot resolve its folders alone.
    $versions = New-Object 'System.Collections.Generic.SortedSet[string]'
    foreach ($folder in Get-PythonFolders) {
        $exe = Join-Path $folder.FullName 'python.exe'
        if (Test-Path -LiteralPath $exe) {
            $version = (& $exe -c 'import platform; print(platform.python_version())' | Out-String).Trim()
            if ($version -notmatch '^\d+\.\d+\.\d+$') { throw "Unrecognized Python version '$version' at $exe." }
            $null = $versions.Add($version)
        }
    }
    foreach ($entry in Get-PythonUninstallEntries) {
        if ($entry.DisplayName -match '^Python (\d+\.\d+\.\d+) ') { $null = $versions.Add($Matches[1]) }
    }
    foreach ($version in $versions) {
        $installer = Get-PythonInstaller $version $WorkRoot
        $log = Join-Path $WorkRoot "python-$version-uninstall.log"
        $process = Start-Process -FilePath $installer -ArgumentList '/uninstall', '/quiet', '/log', $log -Wait -PassThru
        Remove-Item -LiteralPath $installer -Force
        if ($process.ExitCode -in 0, 3010) {
            $Actions.Add("uninstalled Python $version")
        } elseif ($process.ExitCode -eq 1601) {
            # Windows Installer crashes on orphaned components; handled per component below.
            $Actions.Add("Python $version bundle uninstall returned 1601; removing its components individually")
        } else {
            throw "Python $version uninstall failed: $($process.ExitCode). Log: $log"
        }
    }
    # Remaining MSI components, including the Python Launcher (py.exe).
    foreach ($entry in Get-PythonUninstallEntries) {
        if ($entry.PSChildName -notmatch '^\{[0-9A-Fa-f-]{36}\}$') { continue }
        $msiLog = Join-Path $WorkRoot "msi-$($entry.PSChildName.Trim('{}')).log"
        # 1618: Windows Installer is busy with the previous removal.
        for ($attempt = 1; ; $attempt++) {
            $process = Start-Process msiexec.exe -ArgumentList '/x', $entry.PSChildName, '/qn', '/norestart', '/l*v', $msiLog -Wait -PassThru
            $retry = ($process.ExitCode -eq 1618 -and $attempt -lt 10) -or ($process.ExitCode -eq 1601 -and $attempt -lt 2)
            if (-not $retry) { break }
            Start-Sleep -Seconds 30
        }
        if ($process.ExitCode -eq 1601) {
            # msiexec crashes (0xc0000005) opening an orphaned Python component.
            Remove-OrphanedMsiRegistration $entry
            $Actions.Add("unregistered orphaned $($entry.DisplayName) (msiexec 1601)")
            continue
        }
        if ($process.ExitCode -notin 0, 1605, 3010) {
            $detail = Select-String -LiteralPath $msiLog -Pattern 'Return value 3' -Context 8, 0 -ErrorAction SilentlyContinue |
                Select-Object -First 1 | ForEach-Object { $_.Context.PreContext -join ' | ' }
            throw "Removing '$($entry.DisplayName)' failed: $($process.ExitCode). $detail"
        }
        $Actions.Add("removed $($entry.DisplayName)")
    }
    # An interrupted uninstall can leave a folder with DLLs such as a vulnerable OpenSSL.
    foreach ($folder in Get-PythonFolders) {
        Remove-Item -LiteralPath $folder.FullName -Recurse -Force
        $Actions.Add("removed leftover folder $($folder.FullName)")
    }
}

function Get-PostgresClient {
    # HorizonDB clients need the PostgreSQL client (psql and libpq for HammerDB's
    # Pgtcl). It ships its own OpenSSL, so it must stay on the latest minor release.
    foreach ($bin in @(Get-ChildItem 'C:\Program Files\PostgreSQL' -Directory -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName 'bin\psql.exe' } | Where-Object { Test-Path -LiteralPath $_ })) {
        $text = (& $bin --version | Out-String).Trim()
        if ($text -notmatch 'PostgreSQL\)\s+(\d+)\.(\d+)') { throw "Unrecognized psql version '$text' at $bin." }
        [pscustomobject]@{ Psql = $bin; Root = Split-Path (Split-Path $bin); Major = [int] $Matches[1]; Minor = [int] $Matches[2] }
    }
}

function Get-LatestPostgresMinor([int] $Major) {
    $release = (Invoke-RestMethod 'https://www.postgresql.org/versions.json') | Where-Object { "$($_.major)" -eq "$Major" }
    if (-not $release -or -not $release.supported) { throw "PostgreSQL $Major is not a supported release on postgresql.org." }
    [int] $release.latestMinor
}

function Update-PostgresClient([object] $Client, [int] $LatestMinor, [string] $WorkRoot) {
    $version = "$($Client.Major).$LatestMinor"
    $installer = Join-Path $WorkRoot "postgresql-$version-1-windows-x64.exe"
    Invoke-WebRequest "https://get.enterprisedb.com/postgresql/postgresql-$version-1-windows-x64.exe" -OutFile $installer -UseBasicParsing
    $signature = Get-AuthenticodeSignature -LiteralPath $installer
    if ($signature.Status -ne 'Valid' -or $signature.SignerCertificate.Subject -notmatch 'CN=EnterpriseDB Corporation') {
        Remove-Item -LiteralPath $installer -Force
        throw "The PostgreSQL $version installer is not validly signed by EnterpriseDB Corporation."
    }
    $process = Start-Process -FilePath $installer -ArgumentList @(
        '--mode', 'unattended', '--unattendedmodeui', 'none', '--prefix', "`"$($Client.Root)`"",
        '--disable-components', 'server,pgAdmin,stackbuilder'
    ) -Wait -PassThru
    Remove-Item -LiteralPath $installer -Force
    if ($process.ExitCode -ne 0) { throw "PostgreSQL client $version installation failed: $($process.ExitCode)" }
}

# Microsoft Edge ships with Windows Server 2025 but updates through its own
# updater, not Windows Update.
$script:EdgeRoot = 'C:\Program Files (x86)\Microsoft\Edge\Application'
$script:EdgeUpdater = 'C:\Program Files (x86)\Microsoft\EdgeUpdate\MicrosoftEdgeUpdate.exe'

function Get-EdgeVersion {
    $exe = Join-Path $script:EdgeRoot 'msedge.exe'
    if (Test-Path -LiteralPath $exe) { "$((Get-Item -LiteralPath $exe).VersionInfo.ProductVersion)".Trim() }
}

function Update-Edge {
    # The install command for the stable channel upgrades an existing Edge to
    # the latest build and returns 0 when Edge is current.
    $process = Start-Process -FilePath $script:EdgeUpdater -ArgumentList '/silent', '/install',
        'appguid={56EB18F8-B008-4CBD-B6D2-8C97FE7E9062}&appname=Microsoft%20Edge&needsadmin=True' -Wait -PassThru
    # The updater returns before the new build is in place; wait for its helpers.
    $deadline = (Get-Date).AddMinutes(15)
    while (@(Get-Process MicrosoftEdgeUpdate, setup -ErrorAction SilentlyContinue).Count -ne 0 -and (Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 10
    }
    $process.ExitCode
}

function Get-WindowsUpdateState {
    $session = New-Object -ComObject Microsoft.Update.Session
    $search = $session.CreateUpdateSearcher().Search("IsInstalled=0 and IsHidden=0 and Type='Software'")
    $pending = @(foreach ($update in $search.Updates) { $update.Title })
    $rebootPending = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired') -or
        (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending')
    $version = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
    [ordered]@{
        build = "$($version.CurrentBuild).$($version.UBR)"
        pending_updates = $pending
        reboot_pending = [bool] $rebootPending
        last_hotfix = (Get-HotFix | Sort-Object InstalledOn -Descending | Select-Object -First 1).HotFixID
    }
}

function Get-DiskInventory {
    # One pass over every local drive: OpenSSL copies and any python.exe.
    $openssl = New-Object System.Collections.Generic.List[object]
    $python = New-Object System.Collections.Generic.List[object]
    $drives = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Z]:\\$' -and $_.Used -gt 0 }
    foreach ($drive in $drives) {
        foreach ($file in (Get-ChildItem -Path $drive.Root -Recurse -File -Force -ErrorAction SilentlyContinue)) {
            if ($file.FullName -match '\\WinSxS\\') { continue }
            if ($file.Name -match '^(libcrypto.*|libssl.*|libeay32|ssleay32)\.dll$') {
                $openssl.Add([ordered]@{
                    path = $file.FullName
                    version = "$($file.VersionInfo.ProductVersion)".Trim()
                    microsoft_managed = Test-ManagedPath $file.FullName
                })
            } elseif ($file.Name -match '^python(w)?(\d+(\.\d+)?)?\.exe$') {
                $python.Add([ordered]@{
                    path = $file.FullName
                    version = "$($file.VersionInfo.ProductVersion)".Trim()
                    microsoft_managed = Test-ManagedPath $file.FullName
                })
            }
        }
    }
    @{ openssl = $openssl.ToArray(); python = $python.ToArray() }
}

$workRoot = Split-Path -Parent $RecordPath
New-Item -ItemType Directory -Force -Path $workRoot | Out-Null
$running = Get-RunningWorkload

if ($Mode -eq 'Precheck') {
    Write-Result 'PRECHECK' ([ordered]@{ idle = ($running.Count -eq 0); running = $running })
    return
}
if ($Mode -eq 'Patch' -and $running.Count -ne 0) {
    throw "A benchmark workload is running ($($running -join ', ')); refusing to patch."
}

$actions = New-Object System.Collections.Generic.List[string]
if ($Mode -eq 'Patch') { Remove-AllPython $workRoot $actions }
if ($Mode -eq 'Patch') {
    foreach ($client in @(Get-PostgresClient)) {
        $latestMinor = Get-LatestPostgresMinor $client.Major
        if ($client.Minor -lt $latestMinor) {
            Update-PostgresClient $client $latestMinor $workRoot
            $actions.Add("updated PostgreSQL client $($client.Major).$($client.Minor) to $($client.Major).$latestMinor")
        }
    }
}

$edge = $null
if (Get-EdgeVersion) {
    $edge = [ordered]@{ before = Get-EdgeVersion; installed = $null; updater_exit = $null; updated_utc = $null }
    if ($Mode -eq 'Patch' -and (Test-Path -LiteralPath $script:EdgeUpdater)) {
        $edge.updater_exit = Update-Edge
        $edge.updated_utc = [DateTime]::UtcNow.ToString('o')
    }
    $edge.installed = Get-EdgeVersion
    if ($edge.installed -ne $edge.before) { $actions.Add("updated Microsoft Edge $($edge.before) to $($edge.installed)") }
}

$postgres = @(foreach ($client in @(Get-PostgresClient)) {
    $latestMinor = Get-LatestPostgresMinor $client.Major
    [ordered]@{ psql = $client.Psql; installed = "$($client.Major).$($client.Minor)"; latest = "$($client.Major).$latestMinor" }
})
$windows = Get-WindowsUpdateState
$disk = Get-DiskInventory
$pythonEntries = @(Get-PythonUninstallEntries)
$pythonFolders = @(Get-PythonFolders)
$ownedPython = @($disk.python | Where-Object { -not $_.microsoft_managed })
$problems = New-Object System.Collections.Generic.List[string]
if ($pythonEntries.Count -ne 0) {
    $problems.Add("Python is still registered as installed: $(($pythonEntries | ForEach-Object DisplayName) -join ', ').")
}
if ($pythonFolders.Count -ne 0) {
    $problems.Add("Python folders remain: $(($pythonFolders | ForEach-Object FullName) -join ', ').")
}
if ($ownedPython.Count -ne 0) {
    $problems.Add("python.exe remains outside Windows-managed folders: $(($ownedPython | Select-Object -First 5 | ForEach-Object { $_.path }) -join ', ').")
}
if ($windows.pending_updates.Count -ne 0) {
    $problems.Add("Windows Update still offers $($windows.pending_updates.Count) update(s).")
}
if ($windows.reboot_pending) { $problems.Add('A reboot is pending to finish installing updates.') }
if ($running.Count -ne 0) { $problems.Add("A workload is running: $($running -join ', ').") }
foreach ($client in $postgres) {
    if ($client.installed -ne $client.latest) {
        $problems.Add("PostgreSQL client $($client.installed) is not the latest release $($client.latest).")
    }
}
if ($Mode -eq 'Patch' -and $edge -and $edge.updater_exit -ne 0) {
    $problems.Add("Microsoft Edge update did not succeed (updater exit $($edge.updater_exit)); Edge is $($edge.installed).")
}

$record = [ordered]@{
    schema = 2
    mode = $Mode
    computer = $env:COMPUTERNAME
    recorded_utc = [DateTime]::UtcNow.ToString('o')
    clean = ($problems.Count -eq 0)
    problems = @($problems)
    actions = @($actions)
    windows = $windows
    python = [ordered]@{
        policy = 'none-installed'
        registered = @($pythonEntries | ForEach-Object { $_.DisplayName })
        executables = $disk.python
    }
    postgres_client = $postgres
    edge = $edge
    openssl = $disk.openssl
}
$record | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $RecordPath -Encoding utf8

# Run Command keeps only the last 4,096 bytes of output, so emit a compact summary;
# the full record stays on the guest at $RecordPath.
function Group-Copies([object[]] $Copies) {
    @($Copies | Where-Object { $null -ne $_ -and $_.path } | Group-Object { "$($_.version)|$($_.microsoft_managed)" } | ForEach-Object {
        [ordered]@{
            version = $_.Group[0].version
            microsoft_managed = $_.Group[0].microsoft_managed
            count = $_.Count
            sample_path = $_.Group[0].path
        }
    })
}
$summary = [ordered]@{
    schema = 2
    mode = $Mode
    computer = $record.computer
    recorded_utc = $record.recorded_utc
    guest_record = $RecordPath
    clean = $record.clean
    problems = $record.problems
    actions = $record.actions
    windows = [ordered]@{
        build = $windows.build
        pending_updates = @($windows.pending_updates | Select-Object -First 5 | ForEach-Object { "$_".Substring(0, [Math]::Min(120, "$_".Length)) })
        pending_update_count = $windows.pending_updates.Count
        reboot_pending = $windows.reboot_pending
        last_hotfix = $windows.last_hotfix
    }
    python = [ordered]@{
        policy = 'none-installed'
        registered = $record.python.registered
        executables = Group-Copies $disk.python
    }
    postgres_client = $postgres
    edge = $edge
    openssl = Group-Copies $disk.openssl
}
Write-Result $Mode.ToUpperInvariant() $summary
