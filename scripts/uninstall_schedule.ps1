param(
    [string]$TaskName = "CaptionX-AutoSync"
)

if (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed Windows Scheduled Task '$TaskName'."
} else {
    Write-Host "Scheduled Task '$TaskName' does not exist."
}
