<#
.SYNOPSIS
  Removes the Scheduled Task, stops the recorder and deletes .venv.
  -RemoveData  also deletes data\ (audio, transcripts) and logs\
  -RemoveModel also deletes the cached Whisper model.
  The html recaps in Documents\MeetingNotes are NEVER touched.
#>
param([switch]$RemoveData, [switch]$RemoveModel)
$root = Split-Path -Parent $PSScriptRoot
$base = if ($env:MR_HOME) { $env:MR_HOME } else { $root }
Unregister-ScheduledTask "Teams Meeting Recorder" -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'meeting_recorder' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
if (Test-Path "$root\.venv") { Remove-Item -Recurse -Force "$root\.venv" }
if ($RemoveData) {
    foreach ($p in @("$base\data", "$base\logs")) {
        if (Test-Path $p) { Remove-Item -Recurse -Force $p }
    }
}
if ($RemoveModel) {
    Get-ChildItem "$env:USERPROFILE\.cache\huggingface\hub" -Directory -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -like "models--Systran--faster-whisper-*" -or $_.Name -like "models--mobiuslabsgmbh--faster-whisper-*" } |
        Remove-Item -Recurse -Force
}
Write-Host "Uninstalled. Recaps in Documents\MeetingNotes were kept."
if (-not $RemoveData) { Write-Host "Data and logs kept in $base\data and $base\logs" }
