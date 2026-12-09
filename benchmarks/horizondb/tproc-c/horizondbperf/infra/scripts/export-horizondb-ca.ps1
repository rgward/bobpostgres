[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Hostname,
    [string]$OutFile = 'C:\hdbperf\certs\horizondb-trusted-ca.pem'
)

# Builds the CA bundle that psql and Pgtcl use with sslmode=verify-full. The
# EDB libpq cannot read the Windows certificate store (sslrootcert=system
# fails), so the server's issuing chain is validated against the Windows
# trusted roots and exported as PEM. Only CA certificates are written.
$ErrorActionPreference = 'Stop'
$client = [Net.Sockets.TcpClient]::new($Hostname, 5432)
try {
    $network = $client.GetStream()
    # PostgreSQL SSLRequest: length 8, code 80877103.
    $request = [byte[]](0, 0, 0, 8, 4, 210, 22, 47)
    $network.Write($request, 0, $request.Length)
    if ($network.ReadByte() -ne [byte][char]'S') { throw 'The server refused TLS.' }
    $script:serverCertificate = $null
    $callback = [Net.Security.RemoteCertificateValidationCallback] {
        param($sender, $certificate, $chain, $errors)
        $script:serverCertificate = [Security.Cryptography.X509Certificates.X509Certificate2]::new($certificate)
        $errors -eq [Net.Security.SslPolicyErrors]::None
    }
    $tls = [Net.Security.SslStream]::new($network, $false, $callback)
    $tls.AuthenticateAsClient($Hostname)
    $tls.Dispose()
}
finally {
    $client.Dispose()
}
if (-not $script:serverCertificate) { throw 'No server certificate was received.' }

$chain = [Security.Cryptography.X509Certificates.X509Chain]::new()
if (-not $chain.Build($script:serverCertificate)) {
    throw "The server certificate does not chain to a trusted Windows root: $(($chain.ChainStatus | ForEach-Object Status) -join ', ')"
}
$authorities = @($chain.ChainElements | Select-Object -Skip 1 | ForEach-Object Certificate)
if ($authorities.Count -eq 0) { throw 'The certificate chain has no issuing authority.' }
$pem = foreach ($certificate in $authorities) {
    "# $($certificate.Subject)"
    '-----BEGIN CERTIFICATE-----'
    [Convert]::ToBase64String($certificate.RawData, [Base64FormattingOptions]::InsertLineBreaks)
    '-----END CERTIFICATE-----'
}
New-Item -ItemType Directory -Force -Path (Split-Path $OutFile) | Out-Null
[IO.File]::WriteAllText($OutFile, (($pem -join "`n") + "`n"), [Text.UTF8Encoding]::new($false))
Write-Output "HORIZONDB_CA_BUNDLE_WRITTEN path=$OutFile server=$($script:serverCertificate.Subject)"
$authorities | ForEach-Object { Write-Output "  CA: $($_.Subject) expires $($_.NotAfter.ToString('yyyy-MM-dd'))" }
