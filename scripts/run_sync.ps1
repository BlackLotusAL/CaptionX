# Unattended sync wrapper invoked by Windows Task Scheduler
param(
    [int]$MaxVideos = 2,
    [string]$Mode = "soft"
)

$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$LogDir = Join-Path $ProjectRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$LogFile = Join-Path $LogDir "scheduler.log"

$Timestamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$Timestamp] === CaptionX scheduled sync start (MaxVideos=$MaxVideos, Mode=$Mode) ===" | Out-File -FilePath $LogFile -Append -Encoding utf8

$CaptionX = Join-Path $ProjectRoot ".venv\Scripts\captionx.exe"
& $CaptionX sync --max-videos $MaxVideos --mode $Mode 2>&1 | Out-File -FilePath $LogFile -Append -Encoding utf8
$ExitCode = $LASTEXITCODE

$EndTime = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[$EndTime] === CaptionX scheduled sync finished (exit=$ExitCode) ===`n" | Out-File -FilePath $LogFile -Append -Encoding utf8
exit $ExitCode
