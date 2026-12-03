@echo off
rem Internal helper: sets ROOT and VPY. VPY already contains its own quotes,
rem so callers use it UNQUOTED:  %VPY% "%ROOT%\setup_tool.py" status
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
if exist "%ROOT%\.venv\Scripts\python.exe" (
    set VPY="%ROOT%\.venv\Scripts\python.exe"
    exit /b 0
)
set VPY=python
py -3 -c "import sys" >nul 2>&1 && set VPY=py -3
exit /b 0
