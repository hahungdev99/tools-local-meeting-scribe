<#
.SYNOPSIS
  (Re)builds Recap_*.html for an existing Meeting_*.md transcript.
.EXAMPLE
  .\scripts\recap.ps1 "$env:USERPROFILE\Documents\MeetingNotes\2026\12\03\Meeting_2026-12-03_1503.md"
#>
param([Parameter(Mandatory = $true)][string]$Transcript)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$full = (Resolve-Path $Transcript).Path
& $py -c "import sys,runpy; sys.argv=['meeting_recorder.py','--recap',r'$full']; runpy.run_path(r'$root\meeting_recorder.py', run_name='__main__')"
