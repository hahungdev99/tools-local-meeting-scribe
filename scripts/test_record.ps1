<#
.SYNOPSIS
  Records N seconds right now (speakers + mic) through the real pipeline:
  chunks are transcribed while recording, the Claude recap runs after the end.
.EXAMPLE
  .\scripts\test_record.ps1 -Seconds 300 -ChunkMin 2     # 5 min test, cut every 2 min
#>
param([int]$Seconds = 20, [double]$ChunkMin = 0)
$root = Split-Path -Parent $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
$extra = ""
if ($ChunkMin -gt 0) { $extra = ",'--chunk-min','" + $ChunkMin.ToString([Globalization.CultureInfo]::InvariantCulture) + "'" }
& $py -c "import sys,runpy; sys.argv=['meeting_recorder.py','--test','$Seconds'$extra]; runpy.run_path(r'$root\meeting_recorder.py', run_name='__main__')"
