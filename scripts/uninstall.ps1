<#
.SYNOPSIS
  Removes the Scheduled Task, stops the recorder, deletes .venv/audio and (optionally) the Whisper model.
  Documents\MeetingNotes (your transcripts and recaps) is NOT touched.
#>
param([switch]$RemoveModel)
$root = Split-Path -Parent $PSScriptRoot
Unregister-ScheduledTask "Teams Meeting Recorder" -Confirm:$false -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'meeting_recorder' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
foreach ($p in @("$root\.venv", "$root\audio")) {
    if (Test-Path $p) { Remove-Item -Recurse -Force $p }
}
if ($RemoveModel) {
    Get-ChildItem "$env:USERPROFILE\.cache\huggingface\hub" -Directory -Filter "models--Systran--faster-whisper-*" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
    Get-ChildItem "$env:USERPROFILE\.cache\huggingface\hub" -Directory -Filter "models--mobiuslabsgmbh--faster-whisper-*" -ErrorAction SilentlyContinue |
        Remove-Item -Recurse -Force
}
Write-Host "Uninstalled. Transcripts in Documents\MeetingNotes were kept."
