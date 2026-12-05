"""Autostart management and health check for Teams Meeting Recorder.

Standard library only (psutil is used when available), so it runs from cmd.exe
even on machines where IT blocks PowerShell.

  python setup_tool.py register [--chunk-min N]   # autostart (Task Scheduler, fallback Run key) + start
  python setup_tool.py unregister                 # remove autostart
  python setup_tool.py start | stop | restart
  python setup_tool.py status                     # health check + latest meetings + log tail
  python setup_tool.py selftest [SECONDS] [CHUNK] # record like the background mode, report result
  python setup_tool.py set KEY VALUE              # edit settings.ini (e.g. set chunk_min 10)
  python setup_tool.py uninstall [--remove-data] [--remove-model]
"""
import os, sys, glob, json, shutil, datetime, subprocess, tempfile, winreg
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(ROOT, "meeting_recorder.py")
SETTINGS = os.path.join(ROOT, "settings.ini")
SETTINGS_EXAMPLE = os.path.join(ROOT, "settings.example.ini")
VENV_PY = os.path.join(ROOT, ".venv", "Scripts", "python.exe")
VENV_PYW = os.path.join(ROOT, ".venv", "Scripts", "pythonw.exe")
TASK = "Teams Meeting Recorder"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "TeamsMeetingRecorder"
CREATE_NO_WINDOW = 0x08000000
# same isolated flags as meeting_recorder.CLAUDE_FLAGS (no user hooks/plugins/MCP/tools)
CLAUDE_FLAGS = ["--output-format", "text", "--setting-sources", "project",
                "--strict-mcp-config", "--tools", "", "--no-session-persistence"]
DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


# ---------------- settings ----------------

def ensure_settings():
    if not os.path.exists(SETTINGS) and os.path.exists(SETTINGS_EXAMPLE):
        shutil.copyfile(SETTINGS_EXAMPLE, SETTINGS)
        print(f"created {SETTINGS}")


def _read_text_any(path):
    """Same tolerant decoding as meeting_recorder.read_text_any (UTF-8 with/without BOM, ANSI)."""
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "mbcs", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def read_settings():
    """Lenient reader, same rules as meeting_recorder.parse_settings (never raises)."""
    out, section = {}, None
    try:
        text = _read_text_any(SETTINGS)
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1].strip().lower(); continue
        if section not in (None, "recorder"):
            continue
        for sep in ("=", ":"):
            if sep in line:
                k, v = line.split(sep, 1)
                out[k.strip().lower()] = v.strip(); break
    return out


def set_setting(key, value):
    """Change one `key = value` line in settings.ini, keeping the comments."""
    ensure_settings()
    lines = _read_text_any(SETTINGS).splitlines()
    done = False
    for i, line in enumerate(lines):
        if line.split("=", 1)[0].strip().lower() == key.lower() and not line.lstrip().startswith(";"):
            lines[i] = f"{key} = {value}"; done = True; break
    if not done:
        lines.append(f"{key} = {value}")
    with open(SETTINGS, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"settings.ini: {key} = {value}")


def base_dir():
    s = read_settings()
    return os.path.expandvars(os.environ.get("MR_HOME") or s.get("home") or "") or ROOT


# ---------------- launch command ----------------

def launch_args(argv=("meeting_recorder.py", "--supervise")):
    """pythonw arguments for the background process (same launch as the original guide:
    `python -c runpy...`, started directly by Task Scheduler, not from a batch file)."""
    if "'" in SCRIPT or '"' in SCRIPT:
        sys.exit(f"ERROR: install path must not contain quotes: {ROOT}")
    code = (f"import sys,runpy; sys.argv={list(argv)!r}; "
            f"runpy.run_path(r'{SCRIPT}', run_name='__main__')")
    return f'-c "{code}"'


def current_user():
    dom, user = os.environ.get("USERDOMAIN", ""), os.environ.get("USERNAME", "")
    return f"{dom}\\{user}" if dom else user


def task_xml(arguments=None, triggers=True):
    start = (datetime.datetime.now() + datetime.timedelta(minutes=1)).replace(microsecond=0).isoformat()
    user = escape(current_user())
    xml = _TASK_XML.format(start=start, user=user, cmd=escape(VENV_PYW),
                           args=escape(arguments or launch_args()), wd=escape(ROOT))
    if not triggers:  # on-demand only (selftest)
        xml = xml[:xml.index("  <Triggers>")] + "  <Triggers />\n" + xml[xml.index("  <Principals>"):]
    return xml


_TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Tu ghi am + chep loi cuoc hop Teams (local Whisper) + Claude recap</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
    </LogonTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>PT5M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>{start}</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>5</Priority>
    <RestartOnFailure>
      <Interval>PT1M</Interval>
      <Count>3</Count>
    </RestartOnFailure>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{cmd}</Command>
      <Arguments>{args}</Arguments>
      <WorkingDirectory>{wd}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _run(cmd):
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


# ---------------- autostart ----------------

def task_exists():
    return _run(["schtasks", "/Query", "/TN", TASK])[0] == 0


def run_key_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, RUN_NAME)[0]
    except OSError:
        return None


def set_run_key(on):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, f'"{VENV_PYW}" {launch_args()}')
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def register():
    if not os.path.exists(VENV_PYW):
        sys.exit(f"ERROR: {VENV_PYW} not found - run scripts\\install.cmd first")
    ensure_settings()
    xml_path = os.path.join(tempfile.gettempdir(), "teams_meeting_recorder_task.xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(task_xml())
    rc, out = _run(["schtasks", "/Create", "/TN", TASK, "/XML", xml_path, "/F"])
    os.remove(xml_path)
    if rc == 0:
        set_run_key(False)  # one autostart mechanism is enough
        print(f'OK: Task Scheduler "{TASK}" (at logon + every 5 min, restarts if it dies)')
    else:
        print(f"Task Scheduler not available ({out.strip()})")
        set_run_key(True)
        print(r"OK: fallback autostart in HKCU\...\Run (starts at logon; the supervisor restarts the watcher)")
    start()


def selftest(seconds=30, chunk_min=None):
    """Record `seconds` exactly like the background mode (pythonw started by Task
    Scheduler, not from a batch file), then report device access and the result."""
    import time
    if not os.path.exists(VENV_PYW):
        sys.exit(f"ERROR: {VENV_PYW} not found - run scripts\\install.cmd first")
    name = TASK + " SelfTest"
    argv = ["meeting_recorder.py", "--test", str(seconds)]
    if chunk_min:
        argv += ["--chunk-min", str(chunk_min)]
    xml_path = os.path.join(tempfile.gettempdir(), "teams_meeting_recorder_selftest.xml")
    with open(xml_path, "w", encoding="utf-16") as f:
        f.write(task_xml(launch_args(argv), triggers=False))
    rc, out = _run(["schtasks", "/Create", "/TN", name, "/XML", xml_path, "/F"])
    os.remove(xml_path)
    if rc != 0:
        sys.exit(f"ERROR: could not create the self-test task: {out.strip()}")
    data = os.path.join(base_dir(), "data")
    before = set(glob.glob(os.path.join(data, "*", "*", "*", "*")))
    print(f"Self-test: recording {seconds}s in background mode - speak or play audio now ...")
    _run(["schtasks", "/Run", "/TN", name])
    t_start = time.time()
    deadline = t_start + seconds + 900
    sess, m = None, {}
    try:
        while time.time() < deadline:
            time.sleep(5)
            new = sorted(set(glob.glob(os.path.join(data, "*", "*", "*", "*"))) - before)
            if new:
                sess = new[-1]
                try:
                    with open(os.path.join(sess, "session.json"), encoding="utf-8") as f:
                        m = json.load(f)
                except (OSError, ValueError):
                    m = {}
                if m.get("status") in ("done", "partial", "recap_failed", "no_speech", "no_audio", "discarded"):
                    break
            elif time.time() > t_start + 90:  # no session folder: devices could not be opened
                break
    finally:
        _run(["schtasks", "/Delete", "/TN", name, "/F"])
    if not sess:
        print("FAIL: no recording was created - the recorder could not open the microphone/speakers.")
        print("      See today's log (scripts\\status.cmd). Ask IT to allow .venv\\Scripts\\pythonw.exe.")
        return 1
    log_txt = open(os.path.join(sess, "session.log"), encoding="utf-8", errors="replace").read()
    tracks = [k for k in ("speaker", "mic") if glob.glob(os.path.join(sess, f"chunk_*_{k}.*"))]
    print(f"Tracks recorded : {', '.join(tracks) or 'none'}")
    if "open failed" in log_txt:
        print("WARNING: some device could not be opened:")
        for line in log_txt.splitlines():
            if "open failed" in line:
                print("   " + line)
    print(f"Status          : {m.get('status')}  ({m.get('segments', 0)} segments)")
    print(f"HTML            : {m.get('html')}")
    print(f"Data            : {sess}")
    ok = bool(tracks) and m.get("status") in ("done", "partial", "recap_failed")
    print("SELF-TEST " + ("PASSED" if ok else "FAILED"))
    print("=" * 70)
    if ok:
        print("  GHI THU THANH CONG." + ("" if m.get("status") == "done" else
              " (Nhung Claude chua tao duoc bien ban: bam dup \"Gia han dang nhap Claude\" tren Desktop.)"))
        if m.get("html") and os.path.exists(m["html"]):
            print("  Dang mo bien ban thu...")
            try:
                os.startfile(m["html"])
            except OSError:
                pass
    elif m.get("status") in ("no_speech", "no_audio"):
        print("  GHI THU XONG nhung KHONG nghe thay tieng noi. Hay vua noi (hoac mo mot video co tieng)")
        print("  trong luc ghi thu, roi chay lai. Neu da noi ma van vay: kiem tra mic/loa trong Windows.")
    else:
        print("  GHI THU THAT BAI. Chup man hinh cua so nay gui nguoi ho tro.")
    print("=" * 70)
    return 0 if ok else 1


def unregister():
    if task_exists():
        rc, out = _run(["schtasks", "/Delete", "/TN", TASK, "/F"])
        print("task removed" if rc == 0 else f"could not remove task: {out.strip()}")
    if run_key_value():
        set_run_key(False); print("Run key removed")


# ---------------- processes ----------------

def recorder_processes():
    try:
        import psutil
    except ImportError:
        return None
    me, out = os.getpid(), []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            cmd = " ".join(p.info["cmdline"] or [])
            if p.info["pid"] != me and "meeting_recorder" in cmd and "setup_tool" not in cmd \
                    and (p.info["name"] or "").lower().startswith("python"):
                out.append(p)
        except Exception:
            pass
    return out


def start():
    if task_exists():
        rc, out = _run(["schtasks", "/Run", "/TN", TASK])
        if rc == 0:
            print("started (via Task Scheduler)"); return
        print(f"schtasks /Run failed: {out.strip()}")
    args = ["-c", launch_args()[4:-1]]  # strip -c "..."
    subprocess.Popen([VENV_PYW] + args, cwd=ROOT, creationflags=DETACHED, close_fds=True)
    print("started (direct)")


def stop():
    if task_exists():
        _run(["schtasks", "/End", "/TN", TASK])
    procs = recorder_processes()
    if procs is None:
        print("psutil not available: cannot find recorder processes"); return
    for p in procs:
        try:
            p.kill()
        except Exception:
            pass
    print(f"stopped {len(procs)} process(es)")


# ---------------- status ----------------

def user_env(name):
    """Value saved with setx (HKCU\\Environment). A console opened before setx does not
    see it in os.environ, but background processes started afterwards do."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def _hf_model_cached(model):
    hub = os.path.join(os.environ.get("HF_HOME", os.path.join(os.path.expanduser("~"), ".cache", "huggingface")), "hub")
    return any(glob.glob(os.path.join(hub, f"models--*--faster-whisper-{model}", "snapshots", "*", "model.bin")))


_problems = []   # (english check text, hint) of the failed checks, for the Vietnamese verdict

# Vietnamese (no diacritics: shown in a cmd window) fix for each failed check
_HINT_VI = {
    "python venv": "Bam dup CAI_DAT.cmd de cai lai.",
    "settings": "Bam dup CAI_DAT.cmd de cai lai.",
    "Whisper model": "Bam dup CAI_DAT.cmd de tai lai model nhan dang giong noi.",
    "Claude Code CLI": "Bam dup CAI_DAT.cmd de cai Claude Code.",
    "long-lived Claude token": "Bam dup \"Gia han dang nhap Claude\" tren Desktop.",
    "token created": "Token sap het han: bam dup \"Gia han dang nhap Claude\" tren Desktop.",
    "autostart": "Bam dup CAI_DAT.cmd (buoc tu khoi dong).",
    "recorder process": "Khoi dong lai may, hoac chay scripts\\restart.cmd.",
}

STATUS_VI_ASCII = {
    "done": "co bien ban", "partial": "co bien ban (mot vai doan loi)", "recap_failed": "CHUA tao duoc bien ban (se tu thu lai)",
    "no_speech": "khong co loi noi - khong tao bien ban", "no_audio": "KHONG thu duoc am thanh - kiem tra mic/loa",
    "processing": "dang tao bien ban", "recording": "dang ghi am", "paused": "dang cho (vua roi Teams)",
}


def _ok(flag, text, hint=""):
    print(f"  [{'OK ' if flag else '!! '}] {text}" + (f"  -> {hint}" if hint and not flag else ""))
    if not flag:
        _problems.append(text)
    return flag


def _verdict(base):
    """Plain Vietnamese conclusion printed ABOVE the technical details."""
    print("=" * 70)
    if not _problems:
        print("  KET LUAN: Moi thu binh thuong.")
    else:
        print(f"  KET LUAN: CO {len(_problems)} VAN DE CAN SUA:")
        for text in _problems:
            hint = next((v for k, v in _HINT_VI.items() if text.startswith(k)), "Chup man hinh gui nguoi ho tro.")
            print(f"   - {hint}")
    mans = sorted(glob.glob(os.path.join(base, "data", "*", "*", "*", "*", "session.json")),
                  key=os.path.getmtime, reverse=True)[:1]
    for mp in mans:
        try:
            with open(mp, encoding="utf-8") as f:
                m = json.load(f)
            st = datetime.datetime.fromisoformat(m["started"])
            print(f"  Cuoc hop gan nhat: {st:%d/%m %H:%M} - {STATUS_VI_ASCII.get(m.get('status'), m.get('status'))}")
        except (OSError, ValueError, KeyError):
            pass
    print("  Danh sach day du: loi tat \"Bien ban cuoc hop\" tren Desktop.")
    print("=" * 70)


def status(lines=15):
    import contextlib, io
    _problems.clear()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        _status_details(lines)
    _verdict(base_dir())
    print(buf.getvalue(), end="")


def _status_details(lines=15):
    s = read_settings()
    model = os.environ.get("MR_MODEL") or s.get("model") or "large-v3"
    base = base_dir()
    print("Health check")
    _ok(os.path.exists(VENV_PY), f"python venv {VENV_PY}", "run scripts\\install.cmd")
    _ok(os.path.exists(SETTINGS), f"settings {SETTINGS}", "run scripts\\install.cmd")
    print(f"        chunk_min={os.environ.get('MR_CHUNK_MIN') or s.get('chunk_min') or 5}, "
          f"end_grace_min={s.get('end_grace_min') or 3}, model={model}, language={s.get('language') or 'auto'}, "
          f"audio_keep_days={s.get('audio_keep_days') or 7}")
    _ok(_hf_model_cached(model), f"Whisper model {model} downloaded", "run scripts\\install.cmd")
    claude = shutil.which("claude") or os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
    _ok(os.path.exists(claude), f"Claude Code CLI ({claude})", "install Claude Code, see README")
    has_token = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or user_env("CLAUDE_CODE_OAUTH_TOKEN"))
    _ok(has_token, "long-lived Claude token (CLAUDE_CODE_OAUTH_TOKEN) - without it the normal login expires in a few days",
        "run CAI_DAT.cmd again and answer Y to the token question")
    created = user_env("CLAUDE_CODE_OAUTH_TOKEN_CREATED")
    if has_token and created:
        try:
            expires = datetime.date.fromisoformat(created) + datetime.timedelta(days=365)
            left = (expires - datetime.date.today()).days
            _ok(left > 30, f"token created {created}, expires about {expires} ({left} days left)",
                "run CAI_DAT.cmd again and answer Y to the token question")
        except ValueError:
            pass
    has_task, run_val = task_exists(), run_key_value()
    task_lines = []
    if has_task:
        _rc, out = _run(["schtasks", "/Query", "/TN", TASK, "/FO", "LIST"])
        for line in out.splitlines():
            line = line.strip()
            if line and not line.startswith(("Folder", "HostName")) and line not in task_lines:
                task_lines.append(line)
    disabled = any("disabled" in l.lower() for l in task_lines)
    _ok((has_task and not disabled) or bool(run_val),
        "autostart: " + ("Task Scheduler" + (" (DISABLED)" if disabled else "") if has_task
                         else "Run key" if run_val else "none"),
        "run scripts\\register_task.cmd")
    for line in task_lines:
        print("        " + line)
    procs = recorder_processes()
    if procs is not None:
        _ok(len(procs) > 0, f"{len(procs)} recorder process(es) running", "run scripts\\restart.cmd")

    wavs = glob.glob(os.path.join(base, "data", "*", "*", "*", "*", "chunk_*.wav"))
    size = sum(os.path.getsize(w) for w in wavs if os.path.exists(w))
    print(f"        audio on disk: {size / 1e9:.1f} GB in {len(wavs)} file(s) "
          f"(limit {s.get('audio_max_gb') or 20} GB, oldest deleted first; also deleted after audio_keep_days)")
    try:
        with open(os.path.join(base, "data", "health.json"), encoding="utf-8") as f:
            h = json.load(f)
        print(f"        daily self-check: last {h.get('last_check', '?')[:16].replace('T', ' ')}, "
              f"problems: {', '.join(h.get('last_problems') or []) or 'none'}")
    except (OSError, ValueError, AttributeError):
        print("        daily self-check: not run yet (first run ~10 min after the recorder starts)")

    print(f"\nLatest meetings ({os.path.join(base, 'data')}):")
    mans = sorted(glob.glob(os.path.join(base, "data", "*", "*", "*", "*", "session.json")),
                  key=os.path.getmtime, reverse=True)[:5]
    if not mans:
        print("  (none yet)")
    for mp in mans:
        try:
            with open(mp, encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            continue
        print(f"  {m.get('stamp')}  status={m.get('status')}  segs={m.get('segments', '-')}")
        print(f"      data: {os.path.dirname(mp)}")
        if m.get("html"):
            print(f"      html: {m['html']}")

    today = datetime.date.today()
    log_path = os.path.join(base, "logs", f"{today:%Y}", f"{today:%m}", f"recorder_{today:%Y-%m-%d}.log")
    print(f"\nToday's log: {log_path}")
    if os.path.exists(log_path):
        with open(log_path, encoding="utf-8", errors="replace") as f:
            for line in f.readlines()[-lines:]:
                print("  " + line.rstrip())
    else:
        print("  (no log yet today)")


# ---------------- desktop shortcuts / token ----------------

SHORTCUT_FOLDER = "Bien ban cuoc hop.url"
SHORTCUT_STATUS = "Kiem tra ghi am cuoc hop.cmd"
SHORTCUT_SKIP = "Bo qua cuoc hop nay (khong ghi am).cmd"
SHORTCUT_TOKEN = "Gia han dang nhap Claude.cmd"
SHORTCUT_RETRY = "Tao lai bien ban loi.cmd"


def request_recap_retry():
    """Ask the running recorder to re-create every failed recap of the last 30 days now."""
    flag = os.path.join(base_dir(), "retry_recaps.flag")
    os.makedirs(os.path.dirname(flag), exist_ok=True)
    with open(flag, "w", encoding="utf-8") as f:
        f.write(datetime.datetime.now().isoformat(timespec="seconds"))
    return flag


def desktop_dir():
    """Real Desktop folder (may be redirected to OneDrive)."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            d = os.path.expandvars(winreg.QueryValueEx(k, "Desktop")[0])
            if os.path.isdir(d):
                return d
    except OSError:
        pass
    return os.path.join(os.path.expanduser("~"), "Desktop")


def out_dir():
    s = read_settings()
    return os.path.expandvars(os.environ.get("MR_OUT_DIR") or s.get("out_dir") or "") or \
        os.path.join(os.path.expanduser("~"), "Documents", "MeetingNotes")


def shortcuts(create=True):
    import pathlib
    desk = desktop_dir()
    folder_lnk, status_lnk = os.path.join(desk, SHORTCUT_FOLDER), os.path.join(desk, SHORTCUT_STATUS)
    skip_lnk = os.path.join(desk, SHORTCUT_SKIP)
    token_lnk, retry_lnk = os.path.join(desk, SHORTCUT_TOKEN), os.path.join(desk, SHORTCUT_RETRY)
    if not create:
        for p in (folder_lnk, status_lnk, skip_lnk, token_lnk, retry_lnk):
            if os.path.exists(p):
                os.remove(p); print(f"removed {p}")
        return
    os.makedirs(out_dir(), exist_ok=True)
    # the shortcut opens the meeting list (status of every meeting, links to the recaps),
    # kept up to date by the recorder; a placeholder until the first meeting
    page = os.path.join(out_dir(), "Danh sach cuoc hop.html")
    if not os.path.exists(page):
        with open(page, "w", encoding="utf-8") as f:
            f.write('<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>Danh sách cuộc họp'
                    '</title></head><body style="font-family:Segoe UI,Arial;margin:32px"><h2>Danh sách cuộc họp'
                    '</h2><p>Chưa có cuộc họp nào. Trang này tự cập nhật sau mỗi cuộc họp.</p></body></html>')
    with open(folder_lnk, "w", encoding="utf-8") as f:
        f.write("[InternetShortcut]\nURL=" + pathlib.Path(page).as_uri() + "\n"
                "IconFile=%SystemRoot%\\System32\\imageres.dll\nIconIndex=3\n")
    with open(status_lnk, "w", encoding="ascii", errors="replace", newline="\r\n") as f:
        f.write("@echo off\ntitle Kiem tra ghi am cuoc hop\n"
                f'call "{os.path.join(ROOT, "scripts", "status.cmd")}"\n'
                "echo.\necho Neu co dong [!!] hay chup man hinh gui nguoi ho tro.\n"
                f'echo Khoi dong lai trinh ghi am: "{os.path.join(ROOT, "scripts", "restart.cmd")}"\npause\n')
    flag = os.path.join(base_dir(), "skip_meeting.flag")
    with open(skip_lnk, "w", encoding="ascii", errors="replace", newline="\r\n") as f:
        f.write("@echo off\ntitle Bo qua cuoc hop nay\n"
                f'echo skip> "{flag}"\n'
                "echo.\necho Da gui yeu cau BO QUA cuoc hop hien tai:\n"
                "echo  - phan da ghi se bi XOA, khong ghi tiep, khong tao bien ban\n"
                "echo  - neu chua vao hop: cuoc hop bat dau trong 5 phut toi se duoc bo qua\n"
                "echo Trinh ghi am se hien thong bao xac nhan trong vai giay.\n"
                "echo.\n\"%SystemRoot%\\System32\\timeout.exe\" /t 10\n")
    for lnk, script in ((token_lnk, "gia_han_token.cmd"), (retry_lnk, "tao_lai_bien_ban.cmd")):
        with open(lnk, "w", encoding="ascii", errors="replace", newline="\r\n") as f:
            f.write(f'@echo off\ncall "{os.path.join(ROOT, "scripts", script)}"\n')
    print(f"Desktop shortcuts: {folder_lnk}\n                   {status_lnk}\n                   {skip_lnk}"
          f"\n                   {token_lnk}\n                   {retry_lnk}")


def check_token(token, claude=None):
    """(ok, message): ask Claude a one-word question with ONLY this token (nothing saved yet)."""
    claude = claude or shutil.which("claude") or os.path.join(os.path.expanduser("~"), ".local", "bin", "claude.exe")
    if not os.path.exists(claude):
        return False, "khong tim thay Claude Code (claude.exe)"
    env = dict(os.environ, CLAUDE_CODE_OAUTH_TOKEN=token)
    try:
        r = subprocess.run([claude, "-p", "Reply with the single word OK"] + CLAUDE_FLAGS,
                           capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, env=env,
                           cwd=tempfile.gettempdir(), creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        return False, str(e)
    if r.returncode == 0 and (r.stdout or "").strip():
        return True, "OK"
    return False, ((r.stderr or "") + (r.stdout or "")).strip()[:200] or f"rc={r.returncode}"


def set_token(token):
    """Verify the token with Claude FIRST, then store it for the user (setx) and restart the
    recorder. A truncated / wrapped paste must never replace a working login."""
    import re
    token = re.sub(r"\s+", "", token.strip().strip('"'))  # pasted over several lines
    if not token.startswith("sk-ant-"):
        print("Token khong hop le (phai bat dau bang sk-ant-). Khong luu gi ca."); return 1
    print("Dang kiem tra token voi Claude (toi da 2 phut)...")
    ok, msg = check_token(token)
    if not ok:
        print("Token KHONG dung duoc, KHONG luu (dang nhap hien tai van giu nguyen).")
        print(f"  Ly do: {msg}")
        print("  Hay chay lai buoc tao token va copy DAY DU (bat dau bang sk-ant-, mot dong lien).")
        return 1
    rc, out = _run(["setx", "CLAUDE_CODE_OAUTH_TOKEN", token])
    if rc != 0:
        print(f"Khong luu duoc token: {out.strip()}"); return 1
    os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = token
    # setup-token tokens are valid for one year (Claude Code docs); remember when it was made
    _run(["setx", "CLAUDE_CODE_OAUTH_TOKEN_CREATED", datetime.date.today().isoformat()])
    print("Token OK: Claude tra loi duoc. Da luu token dai han (CLAUDE_CODE_OAUTH_TOKEN).")
    request_recap_retry()  # Claude works again: re-create the recaps that failed
    if task_exists() or run_key_value():
        stop(); start()
    print("Cac bien ban bi loi trong 30 ngay qua se duoc tao lai trong vai phut.")
    return 0


# ---------------- update ----------------

REPO_ZIP = "https://codeload.github.com/hahungdev99/tools-local-meeting-scribe/zip/refs/heads/main"
KEEP_ON_UPDATE = {"settings.ini", "data", "logs", ".venv", ".git", "__pycache__"}


def meeting_in_progress():
    """True if the latest meeting is still being recorded / waiting for a rejoin."""
    mans = sorted(glob.glob(os.path.join(base_dir(), "data", "*", "*", "*", "*", "session.json")),
                  key=os.path.getmtime, reverse=True)[:2]
    for mp in mans:
        try:
            with open(mp, encoding="utf-8") as f:
                if json.load(f).get("status") in ("recording", "paused") and \
                        time_since(os.path.getmtime(mp)) < 6 * 3600:
                    return True
        except (OSError, ValueError):
            pass
    return False


def time_since(ts):
    return datetime.datetime.now().timestamp() - ts


def update():
    """Double-click CAP_NHAT.cmd: get the latest version (git pull for a clone, else the
    GitHub ZIP copied over the install folder keeping settings.ini, data, logs and .venv),
    install new requirements, restart the recorder."""
    print("CAP NHAT TRINH GHI BIEN BAN CUOC HOP")
    if meeting_in_progress():
        print("Dang co cuoc hop dang ghi. Hay cap nhat SAU khi cuoc hop ket thuc.")
        return 1
    if os.path.isdir(os.path.join(ROOT, ".git")) and shutil.which("git"):
        print("Tai ban moi (git pull)...")
        rc, out = _run(["git", "-C", ROOT, "pull", "--ff-only"])
        print(out.strip()[-500:])
        if rc != 0:
            print("KHONG cap nhat duoc (git pull loi). Chup man hinh gui nguoi ho tro."); return 1
    else:
        import io, urllib.request, zipfile
        print("Tai ban moi tu GitHub...")
        try:
            data = urllib.request.urlopen(REPO_ZIP, timeout=120).read()
        except Exception as e:
            print(f"KHONG tai duoc ban moi (mang / proxy?): {e}"); return 1
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
            top = names[0].split("/")[0] + "/"
            n = 0
            for name in names:
                rel = name[len(top):]
                if not rel or rel.split("/")[0] in KEEP_ON_UPDATE:
                    continue
                dst = os.path.join(ROOT, *rel.split("/"))
                if name.endswith("/"):
                    os.makedirs(dst, exist_ok=True); continue
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                with z.open(name) as src, open(dst, "wb") as out:
                    shutil.copyfileobj(src, out)
                n += 1
        print(f"Da cap nhat {n} file.")
    reqs = ["requirements.txt"] + (["requirements-gpu.txt"] if _cuda_installed() else [])
    print("Cai thu vien moi (neu co)...")
    for req in reqs:
        rc, out = _run([VENV_PY, "-m", "pip", "install", "-q", "--disable-pip-version-check", "-r",
                        os.path.join(ROOT, req)])
        if rc != 0:
            print(out.strip()[-800:]); print("Cai thu vien LOI. Chup man hinh gui nguoi ho tro."); return 1
    if task_exists() or run_key_value():
        stop(); start()
    print("CAP NHAT XONG. Trinh ghi da chay lai voi ban moi.")
    return 0


def _cuda_installed():
    rc, out = _run([VENV_PY, "-m", "pip", "show", "nvidia-cublas-cu12"])
    return rc == 0


# ---------------- uninstall ----------------

def uninstall(remove_data, remove_model):
    stop()
    unregister()
    shortcuts(create=False)
    if remove_data:
        base = base_dir()
        for d in ("data", "logs"):
            p = os.path.join(base, d)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True); print(f"removed {p}")
    if remove_model:
        hub = os.path.join(os.path.expanduser("~"), ".cache", "huggingface", "hub")
        for p in glob.glob(os.path.join(hub, "models--*--faster-whisper-*")):
            shutil.rmtree(p, ignore_errors=True); print(f"removed {p}")
    print("Uninstalled. Html recaps in Documents\\MeetingNotes are kept.")


def main(argv):
    for stream in (sys.stdout, sys.stderr):  # cmd consoles cannot print every character
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "register":
        if "--chunk-min" in argv:
            set_setting("chunk_min", argv[argv.index("--chunk-min") + 1])
        register()
    elif cmd == "unregister":
        unregister()
    elif cmd == "start":
        start()
    elif cmd == "stop":
        stop()
    elif cmd == "restart":
        stop(); start()
    elif cmd == "status":
        status()
    elif cmd == "selftest":
        secs = int(argv[2]) if len(argv) > 2 else 30
        sys.exit(selftest(secs, argv[3] if len(argv) > 3 else None))
    elif cmd == "set" and len(argv) >= 4:
        set_setting(argv[2], argv[3])
    elif cmd == "shortcuts":
        shortcuts()
    elif cmd == "update":
        sys.exit(update())
    elif cmd == "retry-recaps":
        request_recap_retry()
        print("Da yeu cau tao lai cac bien ban bi loi trong 30 ngay qua.")
        print("Trinh ghi am se xu ly trong vai phut (khi khong co cuoc hop); xem ket qua trong")
        print('"Danh sach cuoc hop" (loi tat "Bien ban cuoc hop" tren Desktop).')
    elif cmd == "set-token" and len(argv) >= 3:
        sys.exit(set_token(argv[2]))
    elif cmd == "ensure-settings":
        ensure_settings()
    elif cmd == "uninstall":
        uninstall("--remove-data" in argv, "--remove-model" in argv)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
