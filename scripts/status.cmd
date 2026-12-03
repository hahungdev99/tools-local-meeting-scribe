@echo off
rem Health check, autostart state, latest meetings and today's log.
setlocal
call "%~dp0_python.cmd"
%VPY% "%ROOT%\setup_tool.py" status
endlocal
