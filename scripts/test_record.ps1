<#
.SYNOPSIS
  Records N seconds right now (speakers + mic), then transcribes and writes the recap.
#>
param([int]$Seconds = 20)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
& $py -c "import sys,runpy; sys.argv=['meeting_recorder.py','--test','$Seconds']; runpy.run_path(r'$root\meeting_recorder.py', run_name='__main__')"
