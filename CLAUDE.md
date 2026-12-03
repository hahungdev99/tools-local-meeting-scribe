# CLAUDE.md

Windows-only tool that auto-records Microsoft Teams (desktop app) meetings, transcribes them locally with faster-whisper, and asks Claude Code (`claude -p`) to write an HTML recap. User-facing docs are Vietnamese (README.md).

## Layout
- `meeting_recorder.py`: single-file app. Sections: meeting detection (pycaw Core Audio sessions of Teams processes, fallback = mic ConsentStore registry), recording (PyAudioWPatch WASAPI loopback + mic → 2 WAVs, `SilenceKeeper` plays silence so loopback keeps a timeline), transcription (faster-whisper, CUDA float16 → CPU int8 fallback, hallucination filter), recap (`claude -p` via subprocess, Markdown → HTML), `watch()` main loop.
- `scripts/*.ps1`: install, register Scheduled Task "Teams Meeting Recorder" (logon + every 5 min, IgnoreNew), test, recap, restart, uninstall. Scripts resolve the repo root from `$PSScriptRoot`, so the repo can live anywhere.

## Conventions / constraints
- Always launch Python via `python -c "runpy.run_path(...)"`, not `python script.py`: Kaspersky blocks audio devices for script-path launches.
- `av` must stay pinned at 18.1.1 (PyAV 19 breaks faster-whisper 1.2.1). Versions in `requirements*.txt` are the tested set.
- Config via env vars: `MR_HOME` (audio/ + recorder.log, default repo dir), `MR_OUT_DIR` (default `~/Documents/MeetingNotes`), `MR_LANG` (vi), `MR_MODEL` (large-v3), `MR_KEEP_AUDIO`. `HF_HUB_OFFLINE=1` except with `--download`.
- Output: `<OUT_DIR>/YYYY/MM/DD/Meeting_<stamp>.md` + `Recap_<stamp>.html`. Audio is deleted after transcription; kept only on failure.
- Single instance enforced by mutex `Global\TeamsMeetingRecorder`.
- Keep PowerShell scripts ASCII-only (Windows PowerShell 5.1 misreads UTF-8 without BOM).
- Never commit `audio/`, `*.wav`, `recorder.log`, `.venv/`.

## Commands
- Install: `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 [-RegisterTask] [-Gpu|-Cpu] [-SkipModel]`
- Test: `.\scripts\test_record.ps1 -Seconds 20`; syntax check: `python -m py_compile meeting_recorder.py`
- No automated test suite yet (hardware/audio-dependent).
