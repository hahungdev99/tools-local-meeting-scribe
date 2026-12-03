<#
.SYNOPSIS
  Shows recorder status: scheduled task, running process, latest sessions, today's log tail.
#>
param([int]$Lines = 15)
$root = Split-Path -Parent $PSScriptRoot
$base = if ($env:MR_HOME) { $env:MR_HOME } else { $root }

$task = Get-ScheduledTask "Teams Meeting Recorder" -ErrorAction SilentlyContinue
if ($task) { Write-Host "Scheduled task : $($task.State)" } else { Write-Host "Scheduled task : not registered" }
$procs = @(Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" | Where-Object { $_.CommandLine -match 'meeting_recorder' })
Write-Host "Process        : $($procs.Count) pythonw running"

Write-Host "`nLatest sessions ($base\data):"
Get-ChildItem "$base\data" -Recurse -Filter session.json -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending | Select-Object -First 5 | ForEach-Object {
        $m = Get-Content $_.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
        Write-Host ("  {0}  status={1}  segs={2}" -f $m.stamp, $m.status, $m.segments)
        Write-Host ("      folder: {0}" -f $_.DirectoryName)
        if ($m.html) { Write-Host ("      html  : {0}" -f $m.html) }
    }

$today = Get-Date
$log = Join-Path $base ("logs\{0:yyyy}\{0:MM}\recorder_{0:yyyy-MM-dd}.log" -f $today)
Write-Host "`nToday's log: $log"
if (Test-Path $log) { Get-Content $log -Tail $Lines -Encoding UTF8 } else { Write-Host "  (no log yet today)" }
