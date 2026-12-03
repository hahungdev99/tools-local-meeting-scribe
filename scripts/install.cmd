@echo off
rem ======================================================================
rem  Teams Meeting Recorder - installer (cmd.exe, no PowerShell, no admin)
rem  Non-technical users: double-click CAI_DAT.cmd in the main folder instead.
rem
rem  install.cmd [--cpu ^| --gpu] [--chunk-min N] [--no-task] [--skip-model] [--no-claude]
rem    --cpu / --gpu   force CPU or NVIDIA GPU mode (default: auto-detect)
rem    --chunk-min N   minutes per audio file (written to settings.ini)
rem    --no-task       do not register autostart
rem    --skip-model    do not download the Whisper model now
rem    --no-claude     do not install / log in Claude Code
rem  Missing Python 3.12 and Claude Code are installed automatically (per user).
rem ======================================================================
setlocal EnableExtensions
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
cd /d "%ROOT%" || goto :fail
set "MODE=auto"
set "CHUNK="
set "TASK=1"
set "DLMODEL=1"
set "DOCLAUDE=1"

:args
if "%~1"=="" goto :argsdone
if /i "%~1"=="--cpu" set "MODE=cpu"
if /i "%~1"=="--gpu" set "MODE=gpu"
if /i "%~1"=="--no-task" set "TASK=0"
if /i "%~1"=="--skip-model" set "DLMODEL=0"
if /i "%~1"=="--no-claude" set "DOCLAUDE=0"
if /i "%~1"=="--chunk-min" (
    set "CHUNK=%~2"
    shift
)
shift
goto :args
:argsdone

echo == Teams Meeting Recorder installer ==
echo Folder: %ROOT%

rem ---- 1. Python 3.10+ (py launcher, python on PATH, per-user install), else install it
set PY=
py -3.12 -c "import sys" >nul 2>&1 && set PY=py -3.12
if not defined PY py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set PY=py -3
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set PY=python
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY call :install_python
if not defined PY (
    echo ERROR: Python could not be installed automatically.
    echo        Install Python 3.12 from python.org ^(tick "Add python.exe to PATH"^), then run this again.
    goto :fail
)
echo Python: %PY%

rem ---- 2. venv + pinned packages
if not exist ".venv\Scripts\python.exe" (
    echo Creating .venv ...
    %PY% -m venv .venv || goto :fail
)
set "VPY=%ROOT%\.venv\Scripts\python.exe"
"%VPY%" -m pip install --upgrade pip || goto :fail
"%VPY%" -m pip install -r requirements.txt || goto :fail

rem ---- 3. GPU libraries
if /i "%MODE%"=="auto" (
    where nvidia-smi >nul 2>&1 && (set "MODE=gpu") || (set "MODE=cpu")
)
if /i "%MODE%"=="gpu" (
    echo NVIDIA GPU mode: installing CUDA libraries ^(~2 GB^) ...
    "%VPY%" -m pip install -r requirements-gpu.txt || goto :fail
) else (
    echo CPU mode ^(no NVIDIA GPU^).
)

rem ---- 4. settings.ini (first install only: CPU machines get the faster model)
set "NEWSETTINGS=0"
if not exist "settings.ini" set "NEWSETTINGS=1"
"%VPY%" setup_tool.py ensure-settings || goto :fail
if "%NEWSETTINGS%"=="1" if /i "%MODE%"=="cpu" "%VPY%" setup_tool.py set model large-v3-turbo
if defined CHUNK "%VPY%" setup_tool.py set chunk_min %CHUNK%
if not exist "%USERPROFILE%\Documents\MeetingNotes" mkdir "%USERPROFILE%\Documents\MeetingNotes"

rem ---- 5. Whisper model (once, ~3 GB)
if "%DLMODEL%"=="1" (
    echo Downloading Whisper model ^(once, ~3 GB^) ...
    "%VPY%" -c "import sys,runpy; sys.argv=['meeting_recorder.py','--download']; runpy.run_path(r'%ROOT%\meeting_recorder.py', run_name='__main__')" || goto :fail
)

rem ---- 6. Claude Code: install if missing, make sure it is logged in
if "%DOCLAUDE%"=="1" call :claude_setup

rem ---- 7. autostart
if "%TASK%"=="1" (
    "%VPY%" setup_tool.py register || goto :fail
)

echo.
echo Done.
echo   Status : scripts\status.cmd
echo   Test   : scripts\selftest.cmd 300 2         ^(record 5 min like the background mode^)
endlocal
exit /b 0

:fail
echo.
echo INSTALL FAILED - see the messages above.
endlocal
exit /b 1

rem ======================================================================
:install_python
echo Python not found - installing Python 3.12 for this user ^(no admin needed, ~25 MB^) ...
set "PYSETUP=%TEMP%\python-3.12.10-amd64.exe"
curl -fsSL -o "%PYSETUP%" https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
if errorlevel 1 curl -fsSL --ssl-revoke-best-effort -o "%PYSETUP%" https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe
if not exist "%PYSETUP%" exit /b 0
"%PYSETUP%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=0 Include_test=0 Include_doc=0
del "%PYSETUP%" >nul 2>&1
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
exit /b 0

rem ======================================================================
:claude_setup
set "CLAUDE="
for /f "delims=" %%C in ('where claude 2^>nul') do if not defined CLAUDE set "CLAUDE=%%C"
if not defined CLAUDE if exist "%USERPROFILE%\.local\bin\claude.exe" set "CLAUDE=%USERPROFILE%\.local\bin\claude.exe"
if not defined CLAUDE (
    echo Claude Code not found - installing it with the official installer from claude.ai ...
    curl -fsSL https://claude.ai/install.cmd -o "%TEMP%\claude-install.cmd"
    if errorlevel 1 curl -fsSL --ssl-revoke-best-effort https://claude.ai/install.cmd -o "%TEMP%\claude-install.cmd"
    if exist "%TEMP%\claude-install.cmd" call "%TEMP%\claude-install.cmd"
    del "%TEMP%\claude-install.cmd" >nul 2>&1
    if exist "%USERPROFILE%\.local\bin\claude.exe" set "CLAUDE=%USERPROFILE%\.local\bin\claude.exe"
)
if not defined CLAUDE (
    echo WARNING: Claude Code could not be installed. Recordings and transcripts still work,
    echo          but the recap will be missing until Claude Code is installed. See README.
    exit /b 0
)
echo Claude Code: %CLAUDE%
echo Checking the Claude login ...
call :claude_check
if "%CLRC%"=="0" (
    echo Claude Code: logged in.
    exit /b 0
)
echo.
echo ======================================================================
echo  Claude needs a one-time login:
echo   1. A Claude window opens after you press a key. Follow the steps,
echo      log in with your Claude account in the browser.
echo   2. When you see the Claude prompt, type  /exit  and press Enter
echo      to come back to this installer.
echo ======================================================================
pause
pushd "%USERPROFILE%"
"%CLAUDE%"
popd
call :claude_check
if not "%CLRC%"=="0" (
    echo WARNING: Claude login could not be verified. The recorder works, but recaps will fail
    echo          until you log in: open cmd, run  claude  and log in.
) else (
    echo Claude Code: logged in.
)
exit /b 0

rem ======================================================================
:claude_check
rem Isolated headless check (no user hooks/plugins/MCP/tools), stdin closed. Sets CLRC.
pushd "%TEMP%"
"%CLAUDE%" -p "Reply with the single word OK" --output-format text --setting-sources project --strict-mcp-config --tools "" --no-session-persistence <nul >nul 2>&1
set "CLRC=%ERRORLEVEL%"
popd
exit /b 0
