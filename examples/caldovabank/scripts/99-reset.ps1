[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [switch]$Approve,
    [string]$Confirmation,
    [string]$AppUrl,
    [int]$TimeoutSeconds = 600
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
if (-not $Approve -or $Confirmation -cne 'caldovabank-rg/caldova_bank') {
    throw 'Reset requires -Approve -Confirmation caldovabank-rg/caldova_bank. It truncates only isolated benchmark tables on both targets.'
}
$control = Get-Control $SubscriptionId $ResourceGroup $AppUrl
Invoke-Control $control '/api/maintenance' 'POST' @{
    operation='reset'; rows=10000000; confirmation=$Confirmation
} | Out-Null
Wait-Maintenance $control $TimeoutSeconds | ConvertTo-Json -Depth 12
Write-Host 'Isolated data cleared. Run archives remain. Explicit Seed phase is required before running again.'
