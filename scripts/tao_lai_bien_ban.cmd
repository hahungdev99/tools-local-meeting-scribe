@echo off
rem Re-create every failed recap of the last 30 days now (double-click).
call "%~dp0_python.cmd"
title Tao lai bien ban loi
%VPY% "%ROOT%\setup_tool.py" retry-recaps
echo.
pause
