@echo off
rem Re-process one meeting: retry failed chunks, re-run the Claude recap, rewrite the html.
rem   reprocess.cmd "data\2026\12\03\2026-12-03_150312"
setlocal
if "%~1"=="" (
    echo usage: reprocess.cmd ^<meeting data folder^>
    exit /b 1
)
call "%~dp0_python.cmd"
for %%I in ("%~1") do set "TARGET=%%~fI"
%VPY% -c "import sys,runpy; sys.argv=['meeting_recorder.py','--process',r'%TARGET%']; runpy.run_path(r'%ROOT%\meeting_recorder.py', run_name='__main__')"
endlocal
