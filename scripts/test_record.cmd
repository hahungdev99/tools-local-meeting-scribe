@echo off
rem Record now through the real pipeline (chunks transcribed while recording,
rem Claude recap after the end).
rem   test_record.cmd [seconds] [chunk_minutes]
rem   test_record.cmd 300 2        record 5 min, cut every 2 min
setlocal
call "%~dp0_python.cmd"
set "SECS=%~1"
if not defined SECS set "SECS=20"
set "EXTRA="
if not "%~2"=="" set "EXTRA=,'--chunk-min','%~2'"
%VPY% -c "import sys,runpy; sys.argv=['meeting_recorder.py','--test','%SECS%'%EXTRA%]; runpy.run_path(r'%ROOT%\meeting_recorder.py', run_name='__main__')"
endlocal
