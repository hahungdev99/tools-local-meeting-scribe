@echo off
rem Double-click: update to the latest version (keeps settings.ini, data, logs).
title Cap nhat trinh ghi bien ban cuoc hop
call "%~dp0scripts\_python.cmd"
%VPY% "%ROOT%\setup_tool.py" update
echo.
pause
