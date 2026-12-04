# Register a daily Windows Task Scheduler job for Job-Searcher-Factory Autopilot
# Usage: powershell -ExecutionPolicy Bypass -File scripts\register_windows_schedule.ps1 -RunTime "18:30"
param(
    [string]$TaskName = "JobSearcherFactory-DailyAutopilot",
    [string]$RunTime = "18:30",
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot)
)

$Exe = Join-Path $RepoRoot ".venv\Scripts\jobfactory.exe"
if (-not (Test-Path $Exe)) {
    Write-Error "jobfactory.exe not found at $Exe. Run 'uv sync' first."
    exit 1
}

$Action = New-ScheduledTaskAction -Execute $Exe -Argument "autopilot --market all --limit 15" -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -Daily -At $RunTime
$Settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Write-Host "Registered Windows Scheduled Task '$TaskName' daily at $RunTime." -ForegroundColor Green
