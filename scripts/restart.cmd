@echo off
rem Stop the background recorder and start it again (after editing settings.ini).
setlocal
call "%~dp0_python.cmd"
%VPY% "%ROOT%\setup_tool.py" restart
endlocal
