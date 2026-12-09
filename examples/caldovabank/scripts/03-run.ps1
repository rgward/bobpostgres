[CmdletBinding()]
param(
    [string]$SubscriptionId = '0efc44aa-c965-420f-aac4-fff305dbcc97',
    [string]$ResourceGroup = 'caldovabank-rg',
    [string]$AppUrl,
    [ValidateRange(1,128)][int]$Clients = 64,
    [ValidateRange(1,64)][int]$Threads = 64,
    [ValidateRange(0,600)][int]$WarmupSeconds = 30,
    [ValidateRange(1,600)][int]$DurationSeconds = 300,
    [switch]$Wait,
    [int]$TimeoutSeconds = 1800
)
. "$PSScriptRoot/Common.ps1"
Assert-Scope $SubscriptionId $ResourceGroup
$control = Get-Control $SubscriptionId $ResourceGroup $AppUrl
$run = Invoke-Control $control '/api/runs' 'POST' @{
    clients=$Clients; threads=$Threads; warmup=$WarmupSeconds; duration=$DurationSeconds
}
$run | ConvertTo-Json -Depth 20
if ($Wait) {
    $deadline = [DateTimeOffset]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        Start-Sleep -Seconds 3
        $status = Invoke-Control $control "/api/runs/$($run.id)"
        Write-Host "Run $($run.id): $($status.phase)"
        if ($status.phase -in @('completed','exhausted','failed','cancelled')) {
            $status | ConvertTo-Json -Depth 40
            if ($status.phase -ne 'completed') { throw "Paired run $($status.phase). Inspect preserved evidence." }
            foreach ($target in @('selfhost','horizon')) {
                if ($status.targets.$target.result.verified -ne $true) { throw 'Missing event-count verification.' }
            }
            break
        }
        if ([DateTimeOffset]::UtcNow -gt $deadline) {
            throw "Wait timeout. Run remains durably owned; inspect status or explicitly cancel with 04-stop.ps1 -RunId $($run.id)."
        }
    } while ($true)
}
