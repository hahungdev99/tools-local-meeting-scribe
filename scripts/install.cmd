@echo off
rem ======================================================================
rem  Teams Meeting Recorder - installer (cmd.exe, no PowerShell, no admin)
rem
rem  install.cmd [--cpu ^| --gpu] [--chunk-min N] [--no-task] [--skip-model]
rem    --cpu / --gpu   force CPU or NVIDIA GPU mode (default: auto-detect)
rem    --chunk-min N   minutes per audio file (written to settings.ini)
rem    --no-task       do not register autostart
rem    --skip-model    do not download the Whisper model now
rem ======================================================================
setlocal EnableExtensions
for %%I in ("%~dp0..") do set "ROOT=%%~fI"
cd /d "%ROOT%" || goto :fail
set "MODE=auto"
set "CHUNK="
set "TASK=1"
set "DLMODEL=1"

:args
if "%~1"=="" goto :argsdone
if /i "%~1"=="--cpu" set "MODE=cpu"
if /i "%~1"=="--gpu" set "MODE=gpu"
if /i "%~1"=="--no-task" set "TASK=0"
if /i "%~1"=="--skip-model" set "DLMODEL=0"
if /i "%~1"=="--chunk-min" (
    set "CHUNK=%~2"
    shift
)
shift
goto :args
:argsdone

echo == Teams Meeting Recorder installer ==
echo Folder: %ROOT%

rem ---- 1. find Python 3.10+ (py launcher first, then python on PATH)
set "PY="
py -3.12 -c "import sys" >nul 2>&1 && set "PY=py -3.12"
if not defined PY py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
    echo ERROR: Python 3.10+ not found. Install Python 3.12 from python.org
    echo        ^(tick "Add python.exe to PATH"^) or: winget install -e --id Python.Python.3.12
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

rem ---- 6. Claude Code CLI check (not fatal)
where claude >nul 2>&1 && (echo Claude Code CLI: found) || (
    if exist "%USERPROFILE%\.local\bin\claude.exe" (echo Claude Code CLI: found in .local\bin) else (
        echo WARNING: Claude Code CLI not found - recaps will be skipped until it is installed. See README.
    )
)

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
