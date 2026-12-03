<#
.SYNOPSIS
  Stops the running background recorder and starts it again (after editing config).
#>
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -match 'meeting_recorder' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-ScheduledTask "Teams Meeting Recorder"
Write-Host "Restarted."
