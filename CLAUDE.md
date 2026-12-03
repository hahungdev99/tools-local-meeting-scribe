# CLAUDE.md

Windows-only tool that auto-records Microsoft Teams (desktop app) meetings, transcribes them locally with faster-whisper, and asks Claude Code (`claude -p`) to write the recap. Output for the user is ONE html per meeting. User-facing docs are Vietnamese (README.md).

## Layout
- `meeting_recorder.py`: single-file app.
  - Detection: pycaw Core Audio sessions of Teams processes, fallback = mic ConsentStore registry.
  - Recording: `Session` → `TrackWriter` per track (speaker loopback, mic) writes `chunk_NNN_<kind>.wav` of `CHUNK_SEC`, rotating between buffer reads (no gap). `SilenceKeeper` keeps loopback timeline continuous. On rotation `on_chunk` enqueues a job.
  - Worker: single thread `worker_loop` consumes `_jobs` (`chunk` → `transcribe_chunk`, `finalize` → `finalize_session`). Model loaded lazily, freed when queue empty and not recording.
  - `transcribe_chunk` writes `chunk_*.json` (absolute timestamps = sum of earlier chunk durations of same track) or `chunk_*.err` (attempt count, traceback); max `MAX_ATTEMPTS`.
  - `finalize_session` is idempotent: reuses chunk JSON, transcribes missing ones, writes `transcript.md`, runs recap, writes html (path stored in `session.json` and reused), sets status `done | partial | recap_failed`.
  - On watcher start: `pending_sessions()` (non-terminal status, < MAX_ATTEMPTS finalizes) are re-queued; `cleanup_audio()` every 6h deletes WAVs of `done` sessions older than `AUDIO_KEEP_DAYS`.
- `scripts/*.ps1`: install, register_task (task "Teams Meeting Recorder", logon + every 5 min, IgnoreNew), status, test_record, reprocess, restart, uninstall. Resolve repo root from `$PSScriptRoot`; honor `MR_HOME`.

## Storage layout
- `MR_OUT_DIR` (default `~/Documents/MeetingNotes`)`/YYYY/MM/DD/Recap_<YYYY-MM-DD_HHMM>.html`: only html here.
- `MR_HOME` (default repo dir)`/data/YYYY/MM/DD/<YYYY-MM-DD_HHMMSS>/`: `session.json`, `session.log`, chunk wav/json/err, `transcript.md`.
- `MR_HOME/logs/YYYY/MM/recorder_YYYY-MM-DD.log` (`DailyFileHandler`). Use `slog()` for session events (writes both logs).

## Conventions / constraints
- Always launch Python via `python -c "runpy.run_path(...)"`, not `python script.py`: Kaspersky blocks audio devices for script-path launches.
- `av` must stay pinned at 18.1.1 (PyAV 19 breaks faster-whisper 1.2.1). Versions in `requirements*.txt` are the tested set.
- Chunk length: `--chunk-min N` CLI (any mode; stripped in `main`) > `MR_CHUNK_MIN` > `DEFAULT_CHUNK_MIN` (currently 2 for the user's test; planned 10–20 after). Scripts expose `-ChunkMin` (test_record, register_task, install).
- Recap only after real meeting end: chunk rotation enqueues transcription only; `finalize` is enqueued only on stop (Teams audio released ≥ STOP_AFTER_POLLS) and runs after all chunk jobs (single FIFO worker). `finalize_session` refuses a session without `ended` whose audio was written < 60s ago.
- Env config: `MR_HOME`, `MR_OUT_DIR`, `MR_LANG` (vi), `MR_MODEL` (large-v3), `MR_AUDIO_KEEP_DAYS` (7; 0 delete on success; -1 keep). `HF_HUB_OFFLINE=1` except with `--download`.
- Audio of failed/partial sessions is never auto-deleted.
- Single instance enforced by mutex `Global\TeamsMeetingRecorder`.
- Keep PowerShell scripts ASCII-only (Windows PowerShell 5.1 misreads UTF-8 without BOM).
- Never commit `data/`, `logs/`, `*.wav`, `.venv/`.
- The user's older guide-based install lives at `%USERPROFILE%\MeetingRecorder` (task currently disabled); README clones this repo to `%USERPROFILE%\MeetingScribe` to avoid clashing. Do not start the recorder/installer on this machine without the user's explicit OK.

## Commands
- Install: `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 [-RegisterTask] [-Gpu|-Cpu] [-SkipModel]`
- Status: `.\scripts\status.ps1`; test: `.\scripts\test_record.ps1 -Seconds 20`; retry a meeting: `.\scripts\reprocess.ps1 <data dir>`
- Syntax check: `python -m py_compile meeting_recorder.py`. No automated test suite (hardware/audio-dependent); pipeline logic can be exercised offline with synthetic WAV chunks and a stubbed `transcribe_file`/`make_recap`.
