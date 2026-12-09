[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [guid]$RunId = [guid]::Empty,
    [string]$AppUrl,
    [switch]$Wait,
    [int]$TimeoutSeconds = 180
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
if ($RunId -eq [guid]::Empty) { throw '-RunId is required; specify the active owned run GUID. No implicit latest-run cancellation.' }
$control = Get-Control $SubscriptionId $ResourceGroup $AppUrl
Invoke-Control $control "/api/runs/$RunId/cancel" 'POST' @{} | ConvertTo-Json -Depth 12
if ($Wait) {
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Seconds 3
        $status = Invoke-Control $control "/api/runs/$RunId"
        if ($status.phase -in @('cancelled','failed','completed')) { $status | ConvertTo-Json -Depth 30; break }
        if ([DateTimeOffset]::UtcNow -gt $deadline) { throw 'Cancel recorded but not acknowledged by both workers. Ownership remains locked; no success claimed.' }
    } while ($true)
}
Write-Host 'Cancel is not VM deallocation, resource deletion, or termination of all Azure charges.'
