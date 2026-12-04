# CLAUDE.md

Windows-only tool that auto-records Microsoft Teams (desktop app) meetings, transcribes them locally with faster-whisper, and asks Claude Code (`claude -p`) to write the recap. Output for the user is ONE html per meeting. User-facing docs are Vietnamese (README.md). Must work on machines where IT blocks PowerShell and the user is not admin.

## Layout
- `meeting_recorder.py`: runtime (single file).
  - Config: `_cfg()` priority = CLI (`--chunk-min`) > env `MR_*` > `settings.ini` [recorder] > code default. ConfigParser uses `interpolation=None` (values contain `%USERPROFILE%`, expanded with `os.path.expandvars`).
  - Detection: pycaw Core Audio sessions of Teams processes, fallback = mic ConsentStore registry.
  - Recording: `Session` → `TrackWriter` per track writes `chunk_NNN_<kind>.wav` of `CHUNK_SEC`, rotating between buffer reads (no gap). `on_chunk` enqueues transcription only.
  - Meeting lifecycle in `watch()`: idle → recording → (Teams audio off `STOP_AFTER_POLLS`) `Session.pause()` → resume within `END_GRACE_SEC` (new "part": `session.json["parts"]` = `[{start_idx, offset}]`, chunk numbering continues) or `end_session()` → `finalize` job. A restarted watcher adopts a recent `recording`/`paused` session (`Session(existing_dir=...)`).
  - Worker: single FIFO thread (`chunk` → `transcribe_chunk`, `finalize` → `finalize_session`), so the recap always runs after every chunk. Model freed when queue empty and no meeting open (`_recording`).
  - `chunk_offset` = part offset + durations of earlier chunks of the same track in that part.
  - `finalize_session` idempotent: reuses chunk JSON, retries missing ones (`.err`, `MAX_ATTEMPTS`), writes `transcript.md`, recap, html (path stored in `session.json`), status `done | partial | recap_failed`. `force=True` (manual `--process`) refuses a session still being written.
  - `supervise()` (`--supervise`): runs the watcher as a child via `python -c runpy`, restarts it ~10 s after it dies. Mutexes `Global\TeamsMeetingRecorder` / `...Supervisor`.
- `setup_tool.py` (stdlib only, psutil optional): `register` (schtasks `/Create /XML` UTF-16 task: LogonTrigger + 5-min TimeTrigger, IgnoreNew, no battery limits, priority 5; falls back to `HKCU\...\Run` value `TeamsMeetingRecorder`), `unregister`, `start/stop/restart`, `status` (health check), `set KEY VALUE` (edits settings.ini keeping comments), `uninstall`.
- `CAI_DAT.cmd` / `GO_CAI_DAT.cmd` (repo root, double-click entry points for non-technical colleagues; ASCII Vietnamese without diacritics, CRLF): CAI_DAT runs `scripts\install.cmd`, `setup_tool.py shortcuts` (Desktop: `Bien ban cuoc hop.url` → out_dir, `Kiem tra ghi am cuoc hop.cmd` → status), optional `claude setup-token` + `setup_tool.py set-token` (setx `CLAUDE_CODE_OAUTH_TOKEN`, then restart), optional 60 s selftest. GO_CAI_DAT runs uninstall (optionally `--remove-data`), shortcuts removed, recaps kept.
- `scripts/install.cmd` auto-installs per-user Python 3.12.10 (python.org, `/quiet InstallAllUsers=0 PrependPath=1`) and Claude Code (official `claude.ai/install.cmd`) when missing, then checks the Claude login (`:claude_check`) and opens interactive login if needed (`--no-claude` skips).
- Automation priority: the target users cannot code, so everything must work by double-click + background task. Claude's normal login expires after a few days (Claude prints "use claude setup-token for unattended jobs"), so the long-lived token is required; `status` flags it `[!!]` and the watcher logs a warning at start when it is missing. setup-token tokens are valid one year (docs: code.claude.com/docs/en/authentication, no flag to change it, `claude auth status` shows no expiry); `set_token` also setx's `CLAUDE_CODE_OAUTH_TOKEN_CREATED` (date), `status` shows the estimated expiry, and the watcher's daily `check_token_expiry()` logs + pops up when <= 30 days are left. Token/date are read from HKCU\Environment (`user_env`/`_user_env`) because consoles opened before setx have a stale environment.
- The LIVE install is `%USERPROFILE%\MeetingScribe` (a git clone; update it with `git pull` + `setup_tool.py restart` once changes are tested). This dev repo may still contain an old `.venv`, `settings.ini`, `data/`, `logs/` (gitignored) from when CAI_DAT.cmd was run here; never run CAI_DAT.cmd/register_task here, it would repoint the single task "Teams Meeting Recorder" to the dev folder.
- Headless Claude calls use `CLAUDE_FLAGS` (`--setting-sources project --strict-mcp-config --tools "" --no-session-persistence`, cwd temp, stdin closed): otherwise the user's own hooks/plugins run inside the call (observed: a Stop hook made a check take 83 s and replaced the answer; with the flags 5 s). `--bare` is not usable (API-key auth only). `claude -p` with an open stdin waits for input, so always pass input or `<nul`.
- `notify` setting (`MR_NOTIFY`, default 1): `notify()` shows a MessageBox from a daemon thread after a background finalize (done / partial / recap_failed); Yes opens the html. Not shown for manual `--process`.
- `scripts/*.cmd` (cmd.exe only, CRLF + ASCII enforced by `.gitattributes`): install, register_task, status, selftest, test_record, reprocess, restart, uninstall; `_python.cmd` sets `ROOT` and `VPY` (VPY includes its own quotes, use it unquoted).
- `settings.example.ini` → copied to `settings.ini` (gitignored) by the installer. `chunk_min = 2` currently for the user's test; planned 10–20 after.

## Storage layout
- `out_dir` (default `~/Documents/MeetingNotes`)`/YYYY/MM/DD/Recap_<YYYY-MM-DD_HHMM>.html`: only html.
- `home` (default repo dir)`/data/YYYY/MM/DD/<YYYY-MM-DD_HHMMSS>/`: `session.json`, `session.log`, chunk wav/json/err, `transcript.md`.
- `home/logs/YYYY/MM/recorder_YYYY-MM-DD.log` (`DailyFileHandler`). Use `slog()` for session events.

## Conventions / constraints
- Anything that opens audio devices is launched via `python -c "runpy.run_path(...)"`, never `python script.py` (Kaspersky blocks audio for script launches). setup_tool.py does not touch audio, so it runs as a normal script.
- Verified on the user's machine (Kaspersky): python opening mic/loopback is ALSO blocked (`-9996 Invalid device`) when its ancestor is a `.cmd`/`.bat` file (even via `start`), but allowed when started by Task Scheduler or typed directly in a shell. So `test_record.cmd` fails there (it prints guidance, exit 2); `scripts\selftest.cmd [seconds] [chunk_min]` → `setup_tool.py selftest` creates a temporary on-demand task ("Teams Meeting Recorder SelfTest", no triggers), runs `--test` exactly like the background mode, reports tracks/status/html, then deletes the task. Do not add parent-process spoofing or other evasion; the proper fix is an IT exception.
- `schtasks /Create /XML` works without admin on this machine (verified).
- `av` pinned at 18.1.1 (PyAV 19 breaks faster-whisper 1.2.1). Versions in `requirements*.txt` are the tested set.
- Audio of failed/partial sessions is never auto-deleted; `done` audio deleted after `audio_keep_days`.
- Never commit `data/`, `logs/`, `settings.ini`, `*.wav`, `.venv/`. Keep `.cmd` files ASCII with CRLF.
- The user's older guide-based install lives at `%USERPROFILE%\MeetingRecorder` (its task "Teams Meeting Recorder" is currently Disabled; `register` overwrites that task name). README clones this repo to `%USERPROFILE%\MeetingScribe`. Do not start the recorder/installer or register tasks on this machine without the user's explicit OK.

## Commands
- Install: double-click `CAI_DAT.cmd`, or `scripts\install.cmd [--cpu|--gpu] [--chunk-min N] [--no-task] [--skip-model] [--no-claude]`; uninstall: `GO_CAI_DAT.cmd`
- Real-device scenario tests (not in repo) drive the real `watch()` with `in_teams_call` replaced by a flag file, launched via `python -c runpy` from a non-batch parent (bash/python), MR_HOME/MR_OUT_DIR pointed to a temp folder, `MR_CHUNK_MIN=1 MR_END_GRACE_MIN=1`.
- Status: `scripts\status.cmd`; test like background mode: `scripts\selftest.cmd 300 2` (works under Kaspersky); direct test: `scripts\test_record.cmd 300 2` (blocked under Kaspersky); retry a meeting: `scripts\reprocess.cmd <data dir>`; change background chunk: `scripts\register_task.cmd 10`
- Syntax check: `python -m py_compile meeting_recorder.py setup_tool.py`. No automated test suite in the repo (hardware/audio-dependent); logic was verified offline with fake streams (TrackWriter built via `__new__`, needs `start_idx`/`last_path`), stubbed `transcribe_file`/`make_recap`/`Session._open_part`/`in_teams_call`, and `.cmd` files run against a fake repo whose python files only print argv.
