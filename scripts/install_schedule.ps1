# Register a Windows Scheduled Task to poll AI Engineer RSS & auto-subtitle new videos
param(
    [int]$IntervalHours = 6,
    [int]$MaxVideos = 2,
    [string]$Mode = "soft",
    [string]$TaskName = "CaptionX-AutoSync"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Runner = Join-Path $ProjectRoot "scripts\run_sync.ps1"

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Runner`" -MaxVideos $MaxVideos -Mode $Mode" `
    -WorkingDirectory $ProjectRoot

$Trigger = New-ScheduledTaskTrigger `
    -Once `
    -At (Get-Date).AddHours($IntervalHours) `
    -RepetitionInterval (New-TimeSpan -Hours $IntervalHours) `
    -RepetitionDuration (New-TimeSpan -Days 3650)

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "CaptionX automated YouTube RSS watcher and bilingual subtitle pipeline" `
    -Force | Out-Null

Write-Host "Registered Windows Scheduled Task '$TaskName' (every ${IntervalHours}h, MaxVideos=$MaxVideos, Mode=$Mode)."
Write-Host "Inspect via: Get-ScheduledTask -TaskName '$TaskName'"
Write-Host "Run manually: Start-ScheduledTask -TaskName '$TaskName'"
