@echo off
rem Register autostart (Task Scheduler; fallback: HKCU Run key) and start the recorder.
rem   register_task.cmd              keep chunk length from settings.ini
rem   register_task.cmd 10           set chunk length to 10 minutes, then register
setlocal
call "%~dp0_python.cmd"
if "%~1"=="" (
    %VPY% "%ROOT%\setup_tool.py" register
) else (
    %VPY% "%ROOT%\setup_tool.py" register --chunk-min %~1
)
endlocal
