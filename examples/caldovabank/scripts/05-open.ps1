[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [string]$AppUrl
)
. "$PSScriptRoot\Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
$control = Get-Control $SubscriptionId $ResourceGroup $AppUrl
$health = Invoke-Control $control '/healthz'
if ($health.status -ne 'ok' -or -not $health.configured) { throw 'Application health verification failed.' }
Start-Process "$($control.Url)/dashboard"
Write-Host 'Opened the IP-restricted dashboard. No login code is needed.'
