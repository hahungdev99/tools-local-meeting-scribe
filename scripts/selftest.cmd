@echo off
rem Record exactly like the background recorder (started by Task Scheduler) and report:
rem which tracks were recorded, transcription status and the html path.
rem   selftest.cmd [seconds] [chunk_minutes]
rem   selftest.cmd 300 2        record 5 min, cut every 2 min
setlocal
call "%~dp0_python.cmd"
set "SECS=%~1"
if not defined SECS set "SECS=30"
%VPY% "%ROOT%\setup_tool.py" selftest %SECS% %~2
endlocal
