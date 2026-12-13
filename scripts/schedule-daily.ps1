# Registers a Windows Task Scheduler job that runs `jobagent run` every morning.
#   powershell -ExecutionPolicy Bypass -File scripts\schedule-daily.ps1 [-Time 07:30]
param([string]$Time = "07:30")
$root = Split-Path $PSScriptRoot -Parent
$exe = Join-Path $root ".venv\Scripts\jobagent.exe"
$action = New-ScheduledTaskAction -Execute $exe -Argument "run" -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable
Register-ScheduledTask -TaskName "JobAgent morning run" -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "Scheduled 'JobAgent morning run' daily at $Time. Remove with: Unregister-ScheduledTask 'JobAgent morning run'"
