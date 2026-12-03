<#
.SYNOPSIS
  One-shot installer for Teams Meeting Recorder (run from any folder, no admin needed).

.DESCRIPTION
  1. Creates .venv in the repo folder and installs pinned dependencies.
  2. Installs CUDA libraries if an NVIDIA GPU is detected (or -Gpu is given).
  3. Downloads the Whisper model once (~3 GB) unless -SkipModel.
  4. Registers the background Scheduled Task if -RegisterTask.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -RegisterTask
#>
param(
    [switch]$Gpu,
    [switch]$Cpu,
    [switch]$SkipModel,
    [switch]$RegisterTask,
    [double]$ChunkMin = 0,
    [string]$Python = "python"
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
Write-Host "== Teams Meeting Recorder installer ==" -ForegroundColor Cyan
Write-Host "Folder: $root"

# 1. Python + venv
$ver = & $Python --version 2>&1
Write-Host "Python: $ver"
if ($ver -notmatch "Python 3\.(1[0-9])") { throw "Python 3.10+ (3.12 recommended) is required. Install: winget install -e --id Python.Python.3.12" }
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating .venv ..."
    & $Python -m venv .venv
}
$py = Join-Path $root ".venv\Scripts\python.exe"
& $py -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
& $py -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw "pip install requirements.txt failed" }

# 2. GPU libraries
$hasNvidia = $false
if (-not $Cpu) {
    if ($Gpu) { $hasNvidia = $true }
    elseif (Get-Command nvidia-smi -ErrorAction SilentlyContinue) { $hasNvidia = $true }
}
if ($hasNvidia) {
    Write-Host "NVIDIA GPU detected -> installing CUDA libraries (~2 GB) ..."
    & $py -m pip install -r requirements-gpu.txt
    if ($LASTEXITCODE -ne 0) { throw "pip install requirements-gpu.txt failed" }
} else {
    Write-Host "No NVIDIA GPU -> CPU mode. Recommended: setx MR_MODEL large-v3-turbo" -ForegroundColor Yellow
}

# 3. Output folders
New-Item -ItemType Directory -Force "$env:USERPROFILE\Documents\MeetingNotes" | Out-Null

# 4. Whisper model
if (-not $SkipModel) {
    Write-Host "Downloading Whisper model (once, ~3 GB) ..."
    & $py -c "import sys,runpy; sys.argv=['meeting_recorder.py','--download']; runpy.run_path(r'$root\meeting_recorder.py', run_name='__main__')"
    if ($LASTEXITCODE -ne 0) { throw "model download failed, see logs\YYYY\MM\recorder_*.log" }
}

# 5. Claude Code check (not fatal)
if (Get-Command claude -ErrorAction SilentlyContinue) {
    Write-Host "Claude Code CLI: found" -ForegroundColor Green
} elseif (Test-Path "$env:USERPROFILE\.local\bin\claude.exe") {
    Write-Host "Claude Code CLI: found in ~/.local/bin" -ForegroundColor Green
} else {
    Write-Host "Claude Code CLI not found: recaps will be skipped. Install: irm https://claude.ai/install.ps1 | iex" -ForegroundColor Yellow
}

# 6. Scheduled task
if ($RegisterTask) {
    & (Join-Path $PSScriptRoot "register_task.ps1") -ChunkMin $ChunkMin
}

Write-Host "Done. Quick test: .\scripts\test_record.ps1 -Seconds 20   Status: .\scripts\status.ps1" -ForegroundColor Green
