<#
.SYNOPSIS
  Re-processes one meeting: retries failed chunks, re-runs the Claude recap, rewrites the html.
  Chunks already transcribed are reused (fast).
.EXAMPLE
  .\scripts\reprocess.ps1 ".\data\2026\12\03\2026-12-03_150312"
#>
param([Parameter(Mandatory = $true)][string]$SessionDir)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$full = (Resolve-Path $SessionDir).Path
& $py -c "import sys,runpy; sys.argv=['meeting_recorder.py','--process',r'$full']; runpy.run_path(r'$root\meeting_recorder.py', run_name='__main__')"
