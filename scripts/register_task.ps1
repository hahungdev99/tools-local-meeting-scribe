<#
.SYNOPSIS
  Registers (or re-registers) the "Teams Meeting Recorder" Scheduled Task and starts it.
  Runs at logon + every 5 minutes (IgnoreNew + mutex => never two instances). No admin needed.
  -ChunkMin N bakes "--chunk-min N" into the task (otherwise the default in meeting_recorder.py).
.EXAMPLE
  .\scripts\register_task.ps1 -ChunkMin 10
#>
param([double]$ChunkMin = 0)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\pythonw.exe"
$script = Join-Path $root "meeting_recorder.py"
if (-not (Test-Path $py)) { throw "Missing $py - run scripts\install.ps1 first" }

# Launch through runpy (-c) instead of a script path: some endpoint security
# products (e.g. Kaspersky) block audio devices for python.exe <script>.
$extra = ""
if ($ChunkMin -gt 0) { $extra = ",'--chunk-min','" + $ChunkMin.ToString([Globalization.CultureInfo]::InvariantCulture) + "'" }
$arg = "-c `"import sys,runpy; sys.argv=['meeting_recorder.py'$extra]; runpy.run_path(r'$script', run_name='__main__')`""
$act = New-ScheduledTaskAction -Execute $py -Argument $arg -WorkingDirectory $root
$logon = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
$every5 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5)
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -StartWhenAvailable `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "Teams Meeting Recorder" -Action $act -Trigger $logon, $every5 -Settings $set `
        -Description "Tu ghi am + chep loi cuoc hop Teams (local Whisper) + Claude recap" -Force | Out-Null
Start-ScheduledTask "Teams Meeting Recorder"
Start-Sleep 5
Write-Host "Scheduled task registered." -ForegroundColor Green
& (Join-Path $PSScriptRoot "status.ps1") -Lines 3
