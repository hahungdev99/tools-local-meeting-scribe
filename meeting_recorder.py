"""Auto meeting recorder for Microsoft Teams.

- Detects a Teams call via Windows Core Audio sessions (works even when muted),
  with the microphone consent registry as a fallback.
- Records 2 tracks locally: speakers (loopback = other people) and mic (= you),
  split into chunk files (default from settings.ini) with no gap between files.
- A background worker transcribes each finished chunk with faster-whisper while
  the meeting is still going. A failed chunk is retried; it never loses the rest.
- Meeting end: Teams releases audio for 30s -> recording PAUSES. If Teams comes
  back within END_GRACE (default 5 min, e.g. network drop) recording resumes in
  the SAME meeting. Only after the grace period the meeting is final: remaining
  chunks are transcribed, then Claude Code (claude -p) writes the recap and ONE
  html file goes to OUT_DIR\\YYYY\\MM\\DD\\.
- Everything else (audio, per-chunk JSON, transcript.md, session.json,
  session.log) lives in <home>\\data\\YYYY\\MM\\DD\\<stamp>\\; daily logs in
  <home>\\logs\\YYYY\\MM\\. Unfinished meetings are resumed/finished on start.
- --supervise keeps the watcher alive (restarts it if the process dies).

Usage:
  pythonw meeting_recorder.py --supervise     # background: watcher + auto-restart
  pythonw meeting_recorder.py                 # background: watcher only
  python  meeting_recorder.py --test 20       # record 20s now, then process
  python  meeting_recorder.py --download      # download the Whisper model once
  python  meeting_recorder.py --process DIR   # (re)process a session folder:
                                              #   retry failed chunks + recap + html
  python  meeting_recorder.py --recap X.md    # recap for a standalone transcript
  Any mode accepts  --chunk-min N  (chunk length in minutes, e.g. 2, 10, 20).

Configuration priority: command line > environment (MR_*) > settings.ini > defaults.
"""
import os, sys, re, time, glob, json, wave, queue, shutil, logging, threading
import datetime, traceback, winreg

# ---------------- config ----------------
HOME = os.path.expanduser("~")
try:
    _SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:  # e.g. exec() without __file__
    _SCRIPT_DIR = os.getcwd()
SCRIPT_PATH = os.path.join(_SCRIPT_DIR, "meeting_recorder.py")
SETTINGS_FILE = os.path.join(_SCRIPT_DIR, "settings.ini")


_CFG_WARNINGS = []  # logged once logging is set up (settings are read before that)


def read_text_any(path):
    """settings.ini edited with Notepad may be UTF-8 (with/without BOM) or the ANSI code page."""
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "mbcs", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def parse_settings(text):
    """Lenient `key = value` reader for the [recorder] section (or a file without sections).
    Never raises: a typo in one line must not stop the recorder (configparser rejects a
    whole file for a duplicate key, a missing header, a BOM...)."""
    out, section = {}, None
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


def _load_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {}
    try:
        return parse_settings(read_text_any(SETTINGS_FILE))
    except OSError as e:
        _CFG_WARNINGS.append(f"cannot read {SETTINGS_FILE}: {e}")
        return {}


_SETTINGS = _load_settings()


def _cli_option(name):
    """Value of `--name VALUE` in sys.argv, or None."""
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


def _cfg(key, env, default, cli=None):
    """command line > environment > settings.ini > default (empty values are skipped)."""
    for v in ((_cli_option(cli) if cli else None), os.environ.get(env), _SETTINGS.get(key)):
        if v not in (None, ""):
            return os.path.expandvars(v.strip())
    return default


def _num(key, env, default, cli=None, lo=None, cast=float):
    """Numeric setting. Accepts "2,5" and "5 phut"; an unreadable or out-of-range value falls
    back to the default with a warning instead of crashing the recorder at import."""
    raw = _cfg(key, env, None, cli=cli)
    if raw is None:
        return cast(default)
    mt = re.search(r"-?\d+(?:[.,]\d+)?", raw)
    try:
        v = cast(float(mt.group(0).replace(",", "."))) if mt else None
    except ValueError:
        v = None
    if v is None or (lo is not None and v < lo):
        _CFG_WARNINGS.append(f"setting {key} = {raw!r} is not valid, using {default}")
        return cast(default)
    return v


BASE_DIR = _cfg("home", "MR_HOME", _SCRIPT_DIR)
OUT_DIR = _cfg("out_dir", "MR_OUT_DIR", os.path.join(HOME, "Documents", "MeetingNotes"))  # only .html
SKIP_FLAG = os.path.join(BASE_DIR, "skip_meeting.flag")
RETRY_FLAG = os.path.join(BASE_DIR, "retry_recaps.flag")  # Desktop "Tao lai bien ban loi" / token renewed  # written by the Desktop "skip" shortcut
DATA_DIR = os.path.join(BASE_DIR, "data")   # audio chunks, transcripts, session logs
LOG_DIR = os.path.join(BASE_DIR, "logs")    # daily app logs
LANGUAGE = _cfg("language", "MR_LANG", "auto").strip().lower() or "auto"
# "auto": Whisper detects the language of every ~30 s window (meetings in Vietnamese, English or
# both); the recap itself is always written in Vietnamese.
AUTO_LANG = LANGUAGE in ("auto", "multi", "multilingual")
MODEL = _cfg("model", "MR_MODEL", "large-v3")              # "large-v3-turbo" for CPU-only machines
CHUNK_MIN = _num("chunk_min", "MR_CHUNK_MIN", 5, cli="--chunk-min", lo=0.5)
CHUNK_SEC = max(30, int(CHUNK_MIN * 60))
END_GRACE_SEC = int(_num("end_grace_min", "MR_END_GRACE_MIN", 3, lo=0) * 60)
AUDIO_KEEP_DAYS = _num("audio_keep_days", "MR_AUDIO_KEEP_DAYS", 7, lo=-1, cast=int)  # -1 forever, 0 delete when done
# Audio of a chunk that could NOT be transcribed is the only copy of that speech, so it is kept
# longer (for a manual reprocess), but not forever: WAVs are ~0.7 GB per hour per track.
FAILED_AUDIO_KEEP_DAYS = 30
AUDIO_MAX_GB = _num("audio_max_gb", "MR_AUDIO_MAX_GB", 20, lo=0)  # total WAV cap, oldest deleted first; 0 = no cap
STALE_SESSION_DAYS = 2     # a recording/paused/processing session untouched this long is abandoned
NOTIFY = _cfg("notify", "MR_NOTIFY", "1").lower() not in ("0", "false", "no", "off")
# drop "Tôi" speech said while muted in Teams (detected from Teams' mic button)
DROP_MUTED = _cfg("drop_muted_speech", "MR_DROP_MUTED", "1").lower() not in ("0", "false", "no", "off")
# ask "record and summarize this meeting?" when a meeting starts (no answer = record)
ASK_CONSENT = _cfg("ask_consent", "MR_ASK_CONSENT", "1").lower() not in ("0", "false", "no", "off")
CONSENT_TIMEOUT_SEC = int(_num("consent_timeout_sec", "MR_CONSENT_TIMEOUT_SEC", 60, lo=5))
CONSENT_DELAY_SEC = int(_num("consent_delay_sec", "MR_CONSENT_DELAY_SEC", 45, lo=0))  # ask after this long in the call  # popup when a recap is ready
MAX_ATTEMPTS = 3           # per chunk transcription and per session finalize
POLL_SEC = 3
START_AFTER_POLLS = 2      # ~6s of Teams audio before recording starts / resumes
STOP_AFTER_POLLS = 10      # ~30s without Teams audio before recording pauses
RECAP_RETRY_SEC = 3600     # retry failed recaps every hour while idle ...
RECAP_RETRY_DAYS = 30      # ... for this many days after the meeting (daily after RECAP_HOURLY_DAYS)
RECAP_HOURLY_DAYS = 3
MAX_MEETING_SEC = 4 * 3600  # a meeting is cut (and a new one started) after 4 h
SILENCE_END_SEC = 15 * 60    # both tracks completely silent this long -> the meeting is ended
STORE_RATE = 16000          # WAV chunks are saved as 16 kHz mono
DISK_WARN_GB = 2.0         # free space below this while recording -> clean old audio + warn
DISK_STOP_GB = 0.5         # below this a meeting is stopped (kept) / not started
SOUND_PEAK = 1000            # int16 sample peak counted as real sound (noise floor is far below)
ECHO_WINDOW_SEC = 1.0      # echo = the mic repeats the speaker words at practically the same time
ECHO_MIN_RUN = 4           # ... with at least 4 consecutive identical words (or the whole short line)
ECHO_MIN_WORDS = 0.7       # ... and >= 70% of the mic words found in order in the speaker words
MUTE_POLL_SEC = 0.5        # how often Teams' mic button is read while a meeting is open
MUTE_SEARCH_SEC = 10       # how often the button is searched for when not found
SLEEP_DETECT_SEC = 60      # a poll arriving this late means the computer slept / hibernated
START_FAIL_POPUP = 5       # failed starts (~15 s in a call) before telling the user
DEFERRED_POPUP_SEC = 600  # "recap ready" / failure cards close themselves after 10 min
BLOCK_MAX_SEC = 4 * 3600   # "don't start a meeting until Teams hangs up" never lasts longer than this
BROKEN_POPUP_SEC = 60      # devices lost mid-meeting this long -> tell the user
WRONG_DEVICE_POLLS = 10    # ~30 s of Teams sound while our track hears nothing -> warn
NO_AUDIO_MIN_SEC = 600     # a meeting this long with no sound at all is a capture problem
SKIP_FLAG_MAX_AGE = 300    # a skip request made before a meeting applies to one starting within 5 min
MAX_LOOP_ERRORS = 10       # consecutive watch-loop errors (~30 s) before an open meeting is ended
MIN_MEETING_SEC = 60       # ignore very short calls/tests (except --test)
# ----------------------------------------

SPEAKER_LABEL = {"speaker": "Người khác", "mic": "Tôi"}
WEEKDAY_VI = ("Thứ Hai", "Thứ Ba", "Thứ Tư", "Thứ Năm", "Thứ Sáu", "Thứ Bảy", "Chủ Nhật")
TERMINAL_STATUS = ("done", "partial", "discarded", "no_speech", "no_audio")
CREATE_NO_WINDOW = 0x08000000
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
if "--download" not in sys.argv:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # model already cached; no network calls


# ---------------- logging ----------------

class DailyFileHandler(logging.Handler):
    """Writes LOG_DIR\\YYYY\\MM\\recorder_YYYY-MM-DD.log, switching file at midnight."""

    def __init__(self, root):
        super().__init__()
        self.root, self.day, self.fh = root, None, None

    def emit(self, record):
        try:
            day = datetime.date.today()
            if day != self.day:
                if self.fh:
                    self.fh.close()
                d = os.path.join(self.root, f"{day:%Y}", f"{day:%m}")
                os.makedirs(d, exist_ok=True)
                self.fh = logging.FileHandler(os.path.join(d, f"recorder_{day:%Y-%m-%d}.log"),
                                              encoding="utf-8")
                self.fh.setFormatter(self.formatter)
                self.day = day
            self.fh.emit(record)
        except Exception:
            self.handleError(record)

    def close(self):
        if self.fh:
            self.fh.close()
        super().close()


def _setup_logging():
    h = DailyFileHandler(LOG_DIR)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(h)
    for n in ("httpx", "huggingface_hub", "faster_whisper"):
        logging.getLogger(n).setLevel(logging.WARNING)


_setup_logging()
log = logging.getLogger("rec")
for _w in _CFG_WARNINGS:
    log.warning("settings.ini: %s", _w)


def slog(sess_dir, level, msg, *args):
    """Log to the daily log AND to <session>\\session.log (easy per-meeting trace)."""
    text = msg % args if args else msg
    log.log(level, "[%s] %s", os.path.basename(sess_dir), text)
    try:
        with open(os.path.join(sess_dir, "session.log"), "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} "
                    f"{logging.getLevelName(level)} {text}\n")
    except OSError:
        pass


# ---------------- small helpers ----------------

def day_dir(root, dt):
    return os.path.join(root, f"{dt:%Y}", f"{dt:%m}", f"{dt:%d}")


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    """Atomic write. Windows refuses os.replace while another process has the target
    open (antivirus scan, status.cmd reading it): retry for up to ~2 s."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.1)


def manifest_path(sess_dir):
    return os.path.join(sess_dir, "session.json")


def iso(dt):
    return dt.isoformat(timespec="seconds")


def now():
    return datetime.datetime.now()


def fmt_ts(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def add_cuda_dlls():
    """Make pip-installed CUDA libs (cublas, cudnn) visible to ctranslate2."""
    sp = os.path.join(sys.prefix, "Lib", "site-packages", "nvidia")
    for d in glob.glob(os.path.join(sp, "*", "bin")):
        try:
            os.add_dll_directory(d)
            os.environ["PATH"] = d + os.pathsep + os.environ["PATH"]
        except OSError:
            pass


def runpy_code(argv):
    """Python -c code that runs this script via runpy (Kaspersky blocks audio for
    `python script.py` launches but not for `python -c`)."""
    return (f"import sys,runpy; sys.argv={argv!r}; "
            f"runpy.run_path(r'{SCRIPT_PATH}', run_name='__main__')")


# ---------------- meeting detection ----------------

MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def _filetime_to_epoch(ft):
    return ft / 1e7 - 11644473600  # FILETIME (100 ns since 1601) -> Unix seconds


def _teams_started_after():
    """Earliest moment a mic entry may have been written by a RUNNING Teams: the start time of
    the oldest running Teams process (None if Teams is not running)."""
    import psutil
    times = [p.info["create_time"] for p in psutil.process_iter(["name", "create_time"])
             if (p.info["name"] or "").lower() in TEAMS_EXE and p.info["create_time"]]
    return min(times) if times else None


def _in_use(key, not_before=None):
    """The entry says "mic in use now" (stop == 0). Windows leaves it like that when the app was
    killed / the PC lost power during a call, so it only counts if it was written after the
    running Teams started (not_before) - a stale entry would mean a phantom meeting forever."""
    try:
        stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
        start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
        if not (stop == 0 and start > 0):
            return False
        return not_before is None or _filetime_to_epoch(start) >= not_before - 5
    except OSError:
        return False


def _subkeys(key):
    i = 0
    while True:
        try:
            yield winreg.EnumKey(key, i)
        except OSError:
            return
        i += 1


def teams_mic_in_use():
    """True if new Teams (packaged) or classic Teams currently holds the mic (fallback when the
    audio-session check finds nothing). Ignored unless Teams is running and the entry is newer
    than that Teams process."""
    try:
        since = _teams_started_after()
    except Exception:
        since = None
    if since is None:
        return False  # Teams not running: any "in use" entry is stale
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY)
    except OSError:
        return False
    with root:
        for n in list(_subkeys(root)):
            if "teams" in n.lower():
                with winreg.OpenKey(root, n) as k:
                    if _in_use(k, since):
                        return True
        try:  # classic Teams = NonPackaged\<path#to#Teams.exe>
            with winreg.OpenKey(root, "NonPackaged") as np_key:
                for n in list(_subkeys(np_key)):
                    if "teams" in n.lower():
                        with winreg.OpenKey(np_key, n) as k:
                            if _in_use(k, since):
                                return True
        except OSError:
            pass
    return False


TEAMS_EXE = {"ms-teams.exe", "msteams.exe", "teams.exe"}
_com_ready = False


def _is_teams_proc(pid):
    import psutil
    try:
        p = psutil.Process(pid)
        for _ in range(3):  # self, parent, grandparent (WebView2 children)
            if p is None:
                return False
            if p.name().lower() in TEAMS_EXE:
                return True
            p = p.parent()
    except Exception:
        pass
    return False


def _teams_sessions(flows=(0, 1), with_device=False):
    """Yield (flow, IAudioSessionControl2) of every ACTIVE Teams audio session
    ((flow, ctl, IMMDevice) with with_device). flow 0 = render (speaker), 1 = capture (mic)."""
    global _com_ready
    import comtypes
    from pycaw.pycaw import IAudioSessionManager2, IAudioSessionControl2
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator
    if not _com_ready:
        comtypes.CoInitialize(); _com_ready = True
    enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                     comtypes.CLSCTX_INPROC_SERVER)
    me = os.getpid()
    for flow in flows:
        coll = enum.EnumAudioEndpoints(flow, 1)  # DEVICE_STATE_ACTIVE
        for i in range(coll.GetCount()):
            dev = coll.Item(i)
            unk = dev.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
            mgr = unk.QueryInterface(IAudioSessionManager2)  # proper AddRef (cast() double-frees)
            se = mgr.GetSessionEnumerator()
            for j in range(se.GetCount()):
                ctl = se.GetSession(j).QueryInterface(IAudioSessionControl2)
                if ctl.GetState() != 1:  # AudioSessionStateActive
                    continue
                pid = ctl.GetProcessId()
                if pid and pid != me and _is_teams_proc(pid):
                    yield (flow, ctl, dev) if with_device else (flow, ctl)


def teams_audio_active():
    """True if Teams has an ACTIVE audio session on any speaker or mic endpoint.
    Works even when you join muted (speaker stream is open during a call)."""
    for _ in _teams_sessions():
        return True
    return False


def teams_output_peak():
    """Loudest current output level (0..1) of Teams' speaker sessions: > 0 while someone talks."""
    from pycaw.pycaw import IAudioMeterInformation
    peak = 0.0
    for _flow, ctl in _teams_sessions(flows=(0,)):  # noqa: B007
        try:
            peak = max(peak, ctl.QueryInterface(IAudioMeterInformation).GetPeakValue())
        except Exception:
            pass
    return peak


def teams_endpoints():
    """{flow: {endpoint_id: (friendly_name, peak)}} of the speaker (0) / mic (1) endpoints on
    which Teams has an ACTIVE session: the devices the call really uses (a Bluetooth headset
    in hands-free mode or a device chosen in Teams' settings, not necessarily Windows' default)."""
    from pycaw.pycaw import AudioUtilities, IAudioMeterInformation
    out = {0: {}, 1: {}}
    for flow, ctl, dev in _teams_sessions(with_device=True):
        try:
            did = dev.GetId()
            try:
                peak = ctl.QueryInterface(IAudioMeterInformation).GetPeakValue()
            except Exception:
                peak = 0.0
            name, old = out[flow].get(did, (None, 0.0))
            out[flow][did] = (name or AudioUtilities.CreateDevice(dev).FriendlyName, max(old, peak))
        except Exception:
            continue
    return out


def default_endpoints():
    """{flow: (endpoint_id, friendly_name)} of Windows' default (console) speaker / mic."""
    import comtypes
    from pycaw.pycaw import AudioUtilities
    from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
    from pycaw.constants import CLSID_MMDeviceEnumerator
    if not getattr(_com_local, "ready", False):
        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        _com_local.ready = True
    e = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    out = {}
    for flow in (0, 1):
        try:
            d = e.GetDefaultAudioEndpoint(flow, 0)
            out[flow] = (d.GetId(), AudioUtilities.CreateDevice(d).FriendlyName)
        except Exception:
            out[flow] = None
    return out


def choose_endpoints(current=None):
    """{flow: (endpoint_id, name, source)} to record: the endpoint Teams uses (source "Teams"),
    else Windows' default ("default"). When Teams has no active session on a flow (e.g. the mic
    while muted) the CURRENT device is kept, so muting does not flip the recorded mic."""
    current = current or {}
    try:
        teams = teams_endpoints()
    except Exception:
        teams = {0: {}, 1: {}}
    try:
        defaults = default_endpoints()
    except Exception:
        defaults = {0: None, 1: None}
    out = {}
    for flow in (0, 1):
        cands = teams.get(flow) or {}
        cur = current.get(flow)
        if cands:
            if cur and cur[0] in cands:            # still used by Teams: keep it (no flapping)
                out[flow] = cur
                continue
            d = defaults.get(flow)
            if d and d[0] in cands and len(cands) > 1 and \
                    cands[d[0]][1] >= max(pk for _n, pk in cands.values()):
                did = d[0]
            else:                                   # loudest Teams endpoint (the call, not a ring)
                did = max(cands, key=lambda k: cands[k][1])
            out[flow] = (did, cands[did][0], "Teams")
        elif cur and cur[2] == "Teams":              # Teams idle on this flow (muted mic): keep
            out[flow] = cur
        elif defaults.get(flow):                       # follow Windows' default (headset plugged)
            out[flow] = (defaults[flow][0], defaults[flow][1], "default")
        else:
            out[flow] = None
    return out


def mute_state_from_name(name):
    """Teams' mic button is labelled with the ACTION it offers: "Unmute" while muted, "Mute"
    while the mic is on (English / Vietnamese UI). True = muted, False = mic on, None = not a
    mic-mute button."""
    n = (name or "").lower()
    if any(k in n for k in ("camera", "video", "speaker", "loa", "máy ảnh")):
        return None
    if not any(k in n for k in ("mic", "ctrl+shift+m", "micrô")):  # not "Unmute" of a muted chat
        return None
    if any(k in n for k in ("unmute", "un-mute", "bật tiếng", "bật mic", "bật micrô", "turn mic on",
                            "turn on mic")):
        return True
    if any(k in n for k in ("mute", "tắt tiếng", "tắt mic", "tắt micrô", "turn mic off", "turn off mic")):
        return False
    return None


class MuteWatcher(threading.Thread):
    """Reads Teams' mic button through UI Automation every MUTE_POLL_SEC while a meeting is
    open, and keeps the intervals during which the user was muted in Teams (the recorder's own
    mic keeps recording: Teams' mute is app-level). Own thread and own COM apartment; the
    found button is cached, the tree is searched again only when it disappears.
    State is None (unknown) when no mic button is visible: then nothing is dropped."""

    def __init__(self):
        super().__init__(daemon=True, name="mute")
        self.lock = threading.Lock()
        self.muted_since = None        # datetime while muted
        self.closed = []               # [(from, to)] finished muted intervals, taken by the loop
        self.state = None
        self.label = None              # last button name seen (logged once per meeting)
        self.candidates = set()        # button names mentioning mute/mic (diagnostics)
        self._uia = self._el = None
        self._next_search = 0.0

    def _init_uia(self):
        import comtypes, comtypes.client
        try:
            comtypes.CoInitialize()
        except OSError:
            pass
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation
        self._uia = comtypes.CoCreateInstance(CUIAutomation._reg_clsid_, interface=IUIAutomation,
                                              clsctx=comtypes.CLSCTX_INPROC_SERVER)

    def _find_button(self):
        import ctypes, ctypes.wintypes as wt, psutil
        pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() in TEAMS_EXE}
        hwnds = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
        def cb(h, _l):
            pid = wt.DWORD()
            ctypes.windll.user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if pid.value in pids and ctypes.windll.user32.IsWindowVisible(h):
                hwnds.append(h)
            return True
        ctypes.windll.user32.EnumWindows(cb, 0)
        cond = self._uia.CreatePropertyCondition(30003, 50000)  # ControlType = Button
        found = None
        for h in hwnds:
            try:
                btns = self._uia.ElementFromHandle(h).FindAll(4, cond)  # descendants
            except Exception:
                continue
            for i in range(btns.Length):
                el = btns.GetElement(i)
                name = el.CurrentName or ""
                if any(k in name.lower() for k in ("mute", "mic", "tiếng")):
                    self.candidates.add(name[:80])   # logged per meeting to learn the labels
                if found is None and mute_state_from_name(name) is not None:
                    found = el
        return found

    def _read(self):
        if self._el is not None:
            try:
                st = mute_state_from_name(self._el.CurrentName)
                if st is not None:
                    self.label = self._el.CurrentName
                    return st
            except Exception:
                pass
            self._el = None
        if time.time() >= self._next_search:
            self._next_search = time.time() + MUTE_SEARCH_SEC
            self._el = self._find_button()
            if self._el is not None:
                return self._read()
        return None

    def _set(self, st):
        t = now()
        with self.lock:
            if st and self.muted_since is None:
                self.muted_since = t
            elif not st and self.muted_since is not None:
                self.closed.append((self.muted_since, t))
                self.muted_since = None
            self.state = st

    def take(self):
        """(closed intervals since last call, currently muted?) for the watch loop."""
        with self.lock:
            out, self.closed = self.closed, []
            return out, self.muted_since

    def run(self):
        try:
            self._init_uia()
        except Exception as e:
            log.warning("Teams mute detection unavailable: %s", e)
            return
        while not _shutdown.is_set():
            if _recording.is_set():
                try:
                    self._set(self._read())
                except Exception as e:
                    log.debug("mute read failed: %s", e)
                    self._set(None)
            else:
                self._set(None)
                self._el = None
            _shutdown.wait(MUTE_POLL_SEC)


_mute_watcher = None


def teams_window_titles():
    """Titles of the visible top-level Teams windows (a meeting window usually carries the
    meeting name). Collected per meeting to learn how to tell back-to-back meetings apart."""
    import ctypes, ctypes.wintypes as wt, psutil
    user32 = ctypes.windll.user32
    pids = {p.pid for p in psutil.process_iter(["name"]) if (p.info["name"] or "").lower() in TEAMS_EXE}
    titles = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(h, _l):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(h):
            n = user32.GetWindowTextLengthW(h)
            if n:
                b = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(h, b, n + 1)
                titles.append(b.value)
        return True
    if pids:
        user32.EnumWindows(_cb, 0)
    return sorted(set(titles))


def track_teams_windows(sess):
    """Log + store (session.json["teams_windows"]) every change of the Teams window titles
    during a meeting. Diagnostic only: it does not change how meetings are split."""
    try:
        titles = teams_window_titles()
    except Exception:
        return
    if titles == getattr(sess, "_titles", None):
        return
    sess._titles = titles
    slog(sess.dir, logging.INFO, "Teams windows: %s", " || ".join(titles) or "(none)")
    m = read_json(manifest_path(sess.dir), {})
    hist = m.setdefault("teams_windows", [])
    if len(hist) < 100:
        hist.append({"t": iso(now()), "titles": titles})
        write_json(manifest_path(sess.dir), m)


def in_teams_call():
    try:
        if teams_audio_active():
            return True
    except Exception as e:
        log.warning("audio session check failed: %s", e)
    return teams_mic_in_use()


# ---------------- recording ----------------

def chunk_path(sess_dir, idx, kind):
    return os.path.join(sess_dir, f"chunk_{idx:03d}_{kind}.wav")


_CHUNK_RE = re.compile(r"chunk_(\d+)_(speaker|mic)\.wav$")


def parse_chunk(path):
    m = _CHUNK_RE.search(os.path.basename(path))
    return (int(m.group(1)), m.group(2)) if m else (None, None)


def chunk_wavs(sess_dir):
    return sorted(p for p in glob.glob(os.path.join(sess_dir, "chunk_*_*.wav"))
                  if parse_chunk(p)[0] is not None)


def chunk_items(sess_dir):
    """WAV paths (existing or not) of every chunk that has audio OR a transcript JSON.
    After audio retention deleted the WAVs, a re-run must still use the JSONs instead of
    producing an empty recap."""
    names = set(chunk_wavs(sess_dir))
    for j in glob.glob(os.path.join(sess_dir, "chunk_*_*.json")):
        w = os.path.splitext(j)[0] + ".wav"
        if parse_chunk(w)[0] is not None:
            names.add(w)
    return sorted(names)


class TrackWriter(threading.Thread):
    """Reads one input stream and writes 16-bit WAV chunks of CHUNK_SEC, starting at
    chunk number `start_idx`. Files are rotated between two buffer reads, so no audio
    is lost between chunks. Python's wave module re-patches the header on every
    write, so a chunk stays readable even if the process is killed mid-meeting."""

    def __init__(self, pa, device, kind, sess_dir, on_chunk=None, start_idx=1):
        super().__init__(daemon=True)
        import pyaudiowpatch as pyaudio
        self.kind, self.sess_dir, self.on_chunk = kind, sess_dir, on_chunk
        self.start_idx = start_idx
        self.last_path = None
        self.ch = max(1, min(2, int(device["maxInputChannels"])))
        self.rate = int(device["defaultSampleRate"])
        # Saved as 16 kHz mono, what Whisper uses anyway (48 kHz stereo took ~0.7 GB per hour
        # per track). PyAV (already a faster-whisper dependency) resamples with a proper filter.
        self.out_rate, self.out_ch, self._rs = self.rate, self.ch, None
        try:
            import av
            self._rs = av.AudioResampler(format="s16", layout="mono", rate=STORE_RATE)
            self.out_rate, self.out_ch = STORE_RATE, 1
        except Exception as e:
            log.warning("resampler unavailable (%s): saving %d Hz %d ch", e, self.rate, self.ch)
        self.frames = 1024
        self.chunk_frames = CHUNK_SEC * self.rate
        self.stop_evt = threading.Event()
        self.last_sound = time.time()
        self.heard_sound = False  # any real sound in this part (for the "wrong device" check)
        self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch,
                              rate=self.rate, input=True, frames_per_buffer=self.frames,
                              input_device_index=device["index"])
        self.name_ = f"{kind} {device['name']}"

    def _open(self, idx):
        self.last_path = chunk_path(self.sess_dir, idx, self.kind)
        wf = wave.open(self.last_path, "wb")
        wf.setnchannels(getattr(self, "out_ch", self.ch)); wf.setsampwidth(2)
        wf.setframerate(getattr(self, "out_rate", self.rate))
        return wf

    def _convert(self, data):
        rs = getattr(self, "_rs", None)
        if rs is None or not data:
            return data
        import av, numpy as np
        f = av.AudioFrame.from_ndarray(np.frombuffer(data, np.int16).reshape(1, -1), format="s16",
                                       layout="stereo" if self.ch == 2 else "mono")
        f.sample_rate = self.rate
        return b"".join(o.to_ndarray().tobytes() for o in rs.resample(f))

    def run(self):
        import numpy as np
        idx, written = self.start_idx, 0
        wf = self._open(idx)
        try:
            while not self.stop_evt.is_set():
                try:
                    data = self.stream.read(self.frames, exception_on_overflow=False)
                except Exception as e:  # device unplugged etc.
                    slog(self.sess_dir, logging.WARNING, "track %s read error: %s", self.name_, e)
                    break
                if data and int(np.abs(np.frombuffer(data, np.int16).astype(np.int32)).max()) >= SOUND_PEAK:
                    self.last_sound = time.time()
                    self.heard_sound = True
                wf.writeframes(self._convert(data))
                written += self.frames
                if written >= self.chunk_frames:
                    wf.close()
                    done = self.last_path
                    idx, written = idx + 1, 0
                    wf = self._open(idx)
                    if self.on_chunk:
                        self.on_chunk(self.sess_dir, done)
        finally:
            wf.close()  # the last (partial) chunk is queued by Session.pause / finalize
            try:
                self.stream.stop_stream(); self.stream.close()
            except Exception:
                pass

    def stop(self):
        self.stop_evt.set()


class SilenceKeeper(threading.Thread):
    """WASAPI loopback delivers no frames while nothing plays, which breaks the
    timeline. Playing digital silence keeps the loopback clock running."""

    def __init__(self, pa, out_dev):
        super().__init__(daemon=True)
        import pyaudiowpatch as pyaudio
        self.rate = int(out_dev["defaultSampleRate"])
        self.ch = max(1, min(2, int(out_dev["maxOutputChannels"])))
        self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch, rate=self.rate,
                              output=True, output_device_index=out_dev["index"])
        self.stop_evt = threading.Event()
        self.buf = b"\x00" * (1024 * self.ch * 2)

    def run(self):
        while not self.stop_evt.is_set():
            try:
                self.stream.write(self.buf)
            except Exception:
                break
        try:
            self.stream.stop_stream(); self.stream.close()
        except Exception:
            pass

    def stop(self):
        self.stop_evt.set()


_com_local = threading.local()


def default_device_ids():
    """IDs of Windows' default speaker and mic (console + multimedia roles), or None.
    Cheap (no audio opened), polled every few seconds to notice a headset being
    plugged/unplugged or a Bluetooth device taking over."""
    try:
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator
        if not getattr(_com_local, "ready", False):
            try:
                comtypes.CoInitialize()
            except OSError:
                pass
            _com_local.ready = True
        e = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                      comtypes.CLSCTX_INPROC_SERVER)
        return tuple(e.GetDefaultAudioEndpoint(flow, role).GetId() for flow in (0, 1) for role in (0, 1))
    except Exception:
        return None


MIC_HELP = ("Kiểm tra: Windows Settings > Privacy & security > Microphone > bật \"Microphone access\" "
            "và \"Let desktop apps access your microphone\"; mic không bị tắt / rút ra.")
WARN_TEXT = {
    "no_mic": "Đang họp nhưng KHÔNG mở được mic: lời của bạn (\"Tôi\") sẽ không có trong biên bản.\n\n" + MIC_HELP,
    "no_speaker": "Đang họp nhưng KHÔNG ghi được âm thanh từ loa/tai nghe: lời người khác sẽ không có trong "
                  "biên bản.\n\nThử rút/cắm lại tai nghe hoặc chọn lại loa trong Windows.",
    "broken": "Thiết bị âm thanh bị mất từ hơn 1 phút và chưa mở lại được: cuộc họp đang KHÔNG được ghi.\n\n"
              "Thử cắm lại tai nghe / chọn lại loa và mic trong Windows. " + MIC_HELP,
    "speaker_silent": "Teams đang có tiếng nói nhưng trình ghi âm KHÔNG thu được gì từ loa/tai nghe: lời "
                      "người khác có thể bị thiếu trong biên bản.\n\nThử: trong Teams > Cài đặt > Thiết bị, chọn "
                      "loa \"Default\"; hoặc rút/cắm lại tai nghe.",
    "mic_silent": "Teams đang nhận tiếng từ mic của bạn nhưng trình ghi âm KHÔNG thu được gì: lời của bạn có "
                  "thể bị thiếu trong biên bản.\n\nThử: trong Teams > Cài đặt > Thiết bị, chọn mic \"Default\". "
                  + MIC_HELP,
    "disk_no_start": "Ổ đĩa ĐẦY (còn dưới 0,5 GB): KHÔNG ghi được cuộc họp này.\n\nHãy dọn bớt file trên ổ đĩa.",
    "disk_low": "Ổ đĩa sắp đầy (còn dưới 2 GB). Chương trình đã xóa bớt audio cũ; nếu vẫn đầy, cuộc họp sẽ "
                "dừng ghi khi còn dưới 0,5 GB.\n\nHãy dọn bớt file trên ổ đĩa.",
    "disk_full": "Ổ đĩa ĐẦY (còn dưới 0,5 GB): đã DỪNG ghi âm, phần đã ghi vẫn được giữ và sẽ có biên bản.\n\n"
                 "Hãy dọn bớt file trên ổ đĩa để các cuộc họp sau được ghi.",
    "cannot_start": "Đang họp Teams nhưng KHÔNG ghi âm được (không mở được mic lẫn loa).\n\n" + MIC_HELP +
                    "\n\nNếu máy có Kaspersky: nhờ IT thêm ngoại lệ cho thư mục cài MeetingScribe.",
}


GAP_REASON = {"device_error": "thiết bị âm thanh bị lỗi hoặc bị rút ra",
              "device_changed": "đổi thiết bị âm thanh (cắm/rút tai nghe, Bluetooth...)",
              "teams_dropped": "Teams mất âm thanh (rớt mạng, rời phòng rồi vào lại)",
              "restart": "chương trình bị dừng rồi tự chạy lại",
              "sleep": "máy tính ngủ (gập máy / Sleep / Hibernate)",
              "skipped": "bạn đã chọn bỏ qua (không ghi) phần này"}


def _default_dev(pa, wasapi, key):
    """Windows' default WASAPI device info, or None (index -1 / lookup error = no such device)."""
    try:
        idx = int(wasapi.get(key, -1))
        return pa.get_device_info_by_index(idx) if idx >= 0 else None
    except Exception:
        return None


def _wasapi_by_name(pa, wasapi, chosen, fallback, output):
    """PyAudio WASAPI device whose name is the chosen endpoint's friendly name (they match:
    both come from the endpoint's PKEY_Device_FriendlyName); fallback = Windows default."""
    if not chosen:
        return fallback
    for i in range(pa.get_device_count()):
        d = pa.get_device_info_by_index(i)
        if d.get("hostApi") != wasapi["index"] or d.get("isLoopbackDevice") or "[Loopback]" in d["name"]:
            continue
        if d["name"] == chosen[1] and (d["maxOutputChannels"] if output else d["maxInputChannels"]) > 0:
            return d
    return fallback


def _remove_tree(path, tries=15):
    """rmtree that retries in the background while files are briefly locked."""
    shutil.rmtree(path, ignore_errors=True)
    if not os.path.exists(path):
        return

    def _retry():
        for _ in range(tries):
            time.sleep(2)
            shutil.rmtree(path, ignore_errors=True)
            if not os.path.exists(path):
                return
        log.warning("could not fully delete %s", path)
    threading.Thread(target=_retry, daemon=True, name="rmtree").start()


class Session:
    """One meeting = folder DATA_DIR\\YYYY\\MM\\DD\\<stamp> with chunks + session.json.

    A meeting can have several recording "parts": a new part starts when Teams comes
    back within END_GRACE_SEC, when an audio device dies mid-meeting, or when Windows'
    default speaker/mic changes. session.json["parts"] = [{"start_idx", "offset"}] keeps
    the timeline correct; session.json["gaps"] = [{"from", "to", "reason"}] records every
    interval without audio so the recap can say so.
    States: recording (pa set) | broken (pa None, paused_at None: devices lost, reopen is
    retried every poll) | paused (paused_at set, grace period) -> finish()."""

    def __init__(self, on_chunk=None, existing_dir=None):
        self._init_state(on_chunk)
        if existing_dir:
            self._adopt(existing_dir)
            return
        self.started = now()
        self.stamp = self.started.strftime("%Y-%m-%d_%H%M%S")
        self.dir = os.path.join(day_dir(DATA_DIR, self.started), self.stamp)
        os.makedirs(self.dir, exist_ok=True)
        self.recorded = 0.0
        self.paused_at = None
        write_json(manifest_path(self.dir), {
            "stamp": self.stamp, "started": iso(self.started), "status": "recording",
            "chunk_sec": CHUNK_SEC, "model": MODEL, "language": LANGUAGE,
            "parts": [{"start_idx": 1, "offset": 0}], "recorded_sec": 0})
        try:
            self._open_part(1)
        except Exception:
            shutil.rmtree(self.dir, ignore_errors=True)
            raise

    def _init_state(self, on_chunk):
        self.on_chunk = on_chunk
        self.pa, self.tracks, self.keeper, self.part_started = None, [], None, None
        self.device_ids = None
        self.endpoints, self._pending_change = {}, None
        self._gap_from, self._gap_reason = None, None
        self._warned, self.broken_since = set(), None
        self.wrong_device = {"speaker": 0, "mic": 0}

    def _adopt(self, sess_dir):
        """Take over a meeting left paused/recording by a previous process (crash,
        restart by the supervisor) so a rejoin continues the SAME meeting."""
        self.dir = sess_dir
        m = read_json(manifest_path(sess_dir), {})
        self.stamp = m.get("stamp", os.path.basename(sess_dir))
        self.started = datetime.datetime.fromisoformat(m["started"])
        self.recorded = float(m.get("recorded_sec", 0))
        m.setdefault("parts", [{"start_idx": 1, "offset": 0}])
        if "ended" not in m:  # process died while recording
            last = max((os.path.getmtime(p) for p in chunk_wavs(sess_dir)),
                       default=os.path.getmtime(manifest_path(sess_dir)))
            ended = datetime.datetime.fromtimestamp(last)
            part_off = float(m["parts"][-1].get("offset", 0))
            self.recorded += max(0.0, (ended - self.started).total_seconds() - part_off)
            m.update(ended=iso(ended), recorded_sec=round(self.recorded), interrupted=True)
        m["status"] = "paused"
        write_json(manifest_path(sess_dir), m)
        self.paused_at = datetime.datetime.fromisoformat(m["ended"])
        self._gap_from, self._gap_reason = self.paused_at, "restart"
        slog(sess_dir, logging.WARNING, "session adopted after restart -> paused, waiting for rejoin")

    def _next_idx(self):
        return max((parse_chunk(p)[0] for p in chunk_wavs(self.dir)), default=0) + 1

    def _open_part(self, start_idx):
        import pyaudiowpatch as pyaudio
        pa = pyaudio.PyAudio()
        tracks, keeper = [], None
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            # a machine may have no mic (desktop) or no default speaker: record what exists
            out_dev, in_dev = _default_dev(pa, wasapi, "defaultOutputDevice"), _default_dev(pa, wasapi, "defaultInputDevice")
            chosen = choose_endpoints()
            out_dev, in_dev = _wasapi_by_name(pa, wasapi, chosen.get(0), out_dev, output=True), \
                _wasapi_by_name(pa, wasapi, chosen.get(1), in_dev, output=False)
            loop_dev = None
            for d in (pa.get_loopback_device_info_generator() if out_dev else ()):
                if out_dev["name"] in d["name"]:
                    loop_dev = d; break
            if loop_dev:
                for attempt in range(3):
                    try:
                        tracks.append(TrackWriter(pa, loop_dev, "speaker", self.dir,
                                                  self.on_chunk, start_idx))
                        break
                    except OSError as e:
                        slog(self.dir, logging.WARNING, "loopback open failed (try %d): %s", attempt + 1, e)
                        time.sleep(1)
                try:
                    keeper = SilenceKeeper(pa, out_dev)
                except OSError as e:
                    slog(self.dir, logging.WARNING, "silence keeper failed: %s", e)
            else:
                slog(self.dir, logging.WARNING, "no loopback device found for %s",
                     out_dev["name"] if out_dev else "(no speaker device)")
            if in_dev:
                try:
                    tracks.append(TrackWriter(pa, in_dev, "mic", self.dir, self.on_chunk, start_idx))
                except OSError as e:
                    slog(self.dir, logging.WARNING, "mic open failed: %s", e)
            else:
                slog(self.dir, logging.WARNING, "no microphone device")
            if not tracks:
                raise RuntimeError("could not open any audio track (speaker loopback or mic)")
        except Exception:
            pa.terminate()
            raise
        self.pa, self.tracks, self.keeper = pa, tracks, keeper
        self.part_started = now()
        kinds = {t.kind for t in tracks}
        if "mic" not in kinds:
            self.warn_user("no_mic", in_dev["name"] if in_dev else "(none)")
        if "speaker" not in kinds:
            self.warn_user("no_speaker", out_dev["name"] if out_dev else "(none)")
        self.device_ids = default_device_ids()
        names = {d["name"] for d in (out_dev, in_dev) if d}
        self.endpoints = {f: c for f, c in chosen.items() if c and c[1] in names}
        self._pending_change = None
        src = {f: (c[2] if c else "default") for f, c in chosen.items()}
        slog(self.dir, logging.INFO, "recording part from chunk %03d: out=%s [%s] | mic=%s [%s] | chunk=%ss",
             start_idx, out_dev["name"] if out_dev else "-", src.get(0),
             in_dev["name"] if in_dev else "-", src.get(1), CHUNK_SEC)

    def start(self):
        if self.keeper:
            self.keeper.start()
        for t in self.tracks:
            t.start()

    def _close_part(self, at=None):
        """Stop the current recording part (if any) and queue its last chunks.
        at: when the audio really stopped (default now; earlier after a sleep).
        Returns True if a part was open."""
        if self.pa is None:
            return False
        for t in self.tracks:
            t.stop()
        for t in self.tracks:
            if t.ident is None:  # never started (part opened but start failed)
                continue
            t.join(timeout=15)
            if t.is_alive():
                slog(self.dir, logging.WARNING, "track %s did not stop within 15s", t.name_)
        if self.keeper:
            self.keeper.stop()
            if self.keeper.ident is not None:
                self.keeper.join(timeout=5)
        try:
            self.pa.terminate()
        except Exception:
            pass
        self.pa = None
        self.recorded += max(0.0, ((at or now()) - self.part_started).total_seconds())
        # transcribe the last (partial) chunks right away (grace period / new part)
        if self.on_chunk and self.recorded >= MIN_MEETING_SEC:
            for t in self.tracks:
                if t.last_path and os.path.exists(t.last_path):
                    self.on_chunk(self.dir, t.last_path)
        self.tracks, self.keeper = [], None
        return True

    def _reopen(self):
        """Open a new recording part with the CURRENT default devices. Raises if they
        cannot be opened (the caller retries on the next poll)."""
        idx = self._next_idx()
        self._open_part(idx)
        try:  # all-or-nothing: on any failure close the new part again (state stays broken/paused)
            m = read_json(manifest_path(self.dir), {})
            m.setdefault("parts", [{"start_idx": 1, "offset": 0}]).append(
                {"start_idx": idx, "offset": round((self.part_started - self.started).total_seconds(), 2)})
            if self._gap_from is not None:
                m.setdefault("gaps", []).append({"from": iso(self._gap_from), "to": iso(self.part_started),
                                                "reason": self._gap_reason or "device_error"})
            m["status"] = "recording"
            m.pop("ended", None)
            write_json(manifest_path(self.dir), m)
            self.start()
        except Exception:
            recorded = self.recorded
            self._close_part()
            self.recorded = recorded  # the aborted part recorded nothing
            raise
        self._gap_from, self._gap_reason = None, None
        self.broken_since = None

    def warn_user(self, key, detail=""):
        """Popup right away (even mid-meeting: the user can still fix it), once per meeting."""
        if key in self._warned:
            return
        self._warned.add(key)
        slog(self.dir, logging.WARNING, "user warned: %s %s", key, detail)
        popup(WARN_TEXT[key], 0x30, defer=False)

    def last_sound(self):
        """time.time() of the last real sound on any track of the current part (None if no part)."""
        if self.pa is None or not self.tracks:
            return None
        return max(getattr(t, "last_sound", time.time()) for t in self.tracks)

    def tracks_dead(self):
        """A track thread ended on its own (device unplugged/removed: read error)."""
        return self.pa is not None and any(not t.is_alive() for t in self.tracks)

    def devices_changed(self):
        """The device to record is no longer the one being recorded: Teams moved its call to
        another speaker/mic (headset plugged, Bluetooth, changed in Teams), or Windows' default
        changed while Teams' own endpoint is unknown. Must be seen on 2 polls in a row."""
        if self.pa is None:
            return False
        if self.endpoints:
            want = choose_endpoints(self.endpoints)
            changed = tuple(sorted((f, c[0]) for f, c in want.items() if c and f in self.endpoints
                                   and c[0] != self.endpoints[f][0]))
            if not changed:
                self._pending_change = None
                return False
            if self._pending_change == changed:
                return True
            self._pending_change = changed
            return False
        if not self.device_ids:
            return False
        cur = default_device_ids()
        return bool(cur) and all(cur) and cur != self.device_ids

    def switch(self, reason):
        """Device lost or changed mid-meeting: close the part and reopen with the
        current default devices (gap of a few seconds). If reopening fails the session
        stays 'broken' (pa None) and the watcher calls retry_open() every poll."""
        self._close_part()
        if self._gap_from is None:
            self._gap_from, self._gap_reason = now(), reason
        self._reopen()

    def retry_open(self):
        self._reopen()

    def pause(self, at=None, reason="teams_dropped"):
        """Teams released audio (or the computer slept): stop recording, keep the meeting
        open for a rejoin. at = when the audio stopped (default now)."""
        at = at or now()
        self._close_part(at)
        if self._gap_from is None:  # a gap that started earlier (device lost) keeps its start/reason
            self._gap_from, self._gap_reason = at, reason
        self.paused_at = at
        m = read_json(manifest_path(self.dir), {})
        m.update(status="paused", ended=iso(self._gap_from), recorded_sec=round(self.recorded))
        write_json(manifest_path(self.dir), m)

    def resume(self):
        """Teams is back within the grace period: continue the same meeting.
        Raises if the devices cannot be opened (stays paused; retried next poll)."""
        self._reopen()
        self.paused_at = None

    def finish(self):
        """Meeting is over for good. Returns the recorded seconds (gaps excluded)."""
        was_open = self._close_part()
        m = read_json(manifest_path(self.dir), {})
        if was_open:
            ended = now()
        elif self._gap_from is not None:   # audio stopped when the gap started
            ended = self._gap_from
        else:
            ended = datetime.datetime.fromisoformat(m["ended"]) if m.get("ended") else now()
        self._gap_from = self._gap_reason = None  # a gap at the very end is not inside the meeting
        dur = (ended - self.started).total_seconds()
        m.update(status="processing", ended=iso(ended), duration=round(dur),
                 recorded_sec=round(self.recorded))
        write_json(manifest_path(self.dir), m)
        return self.recorded

    def discard(self):
        """Delete the meeting folder. Mark it 'discarded' FIRST: if a file is still open (Whisper
        reading a chunk, antivirus) and survives the delete, nothing may ever process it."""
        try:
            m = read_json(manifest_path(self.dir), {})
            m["status"] = "discarded"
            write_json(manifest_path(self.dir), m)
        except OSError:
            pass
        _remove_tree(self.dir)


# ---------------- transcription ----------------

_model = None
_model_lock = threading.Lock()


_force_cpu = False   # set after a CUDA error during transcription (small GPU, driver reset)


def _is_gpu_error(e):
    t = str(e).lower()
    return any(k in t for k in ("cuda", "cublas", "cudnn", "out of memory", "device-side"))


def get_model():
    global _model
    with _model_lock:
        if _model is None:
            add_cuda_dlls()
            from faster_whisper import WhisperModel
            if _force_cpu:
                name = MODEL
                try:  # the turbo model keeps up on CPU; large-v3 does not
                    _model = WhisperModel("large-v3-turbo", device="cpu", compute_type="int8",
                                          cpu_threads=max(2, (os.cpu_count() or 4) // 2))
                    name = "large-v3-turbo"
                except Exception:
                    _model = WhisperModel(MODEL, device="cpu", compute_type="int8",
                                          cpu_threads=max(2, (os.cpu_count() or 4) // 2))
                log.info("whisper %s on CPU (after a GPU error)", name)
                return _model
            try:
                _model = WhisperModel(MODEL, device="cuda", compute_type="float16")
                log.info("whisper %s on CUDA", MODEL)
            except Exception as e:
                log.warning("CUDA failed (%s) -> CPU int8", e)
                # leave half the cores to Teams: chunks are transcribed during the meeting
                _model = WhisperModel(MODEL, device="cpu", compute_type="int8",
                                      cpu_threads=max(2, (os.cpu_count() or 4) // 2))
        return _model


def free_model():
    global _model
    with _model_lock:
        if _model is None:
            return
        _model = None
    import gc; gc.collect()
    log.info("whisper model released")


# Whisper hallucinates YouTube-style outros on silence/noise (esp. Vietnamese)
HALLUCINATIONS = ("đăng ký kênh", "ủng hộ kênh", "subscribe", "theo dõi kênh",
                  "like và share", "hẹn gặp lại các bạn trong", "video tiếp theo",
                  "cảm ơn các bạn đã theo dõi", "ghiền mì gõ", "vietsub", "phụ đề")


def _is_hallucination(seg):
    t = seg.text.lower()
    if any(h in t for h in HALLUCINATIONS):
        return True
    if seg.no_speech_prob > 0.6 and seg.avg_logprob < -0.8:
        return True
    return seg.compression_ratio > 2.6  # heavy repetition loop


def transcribe_file(path, speaker, info_out=None):
    """Returns [(start, end, speaker, text)] relative to the file, hallucinations dropped.
    info_out (dict, optional) receives the detected language."""
    if not os.path.exists(path) or os.path.getsize(path) < 50_000:
        return []
    lang_opts = {"language": None, "multilingual": True} if AUTO_LANG else {"language": LANGUAGE}
    segs, info = get_model().transcribe(path, beam_size=5, **lang_opts,
                                     vad_filter=True,
                                     vad_parameters={"min_silence_duration_ms": 700},
                                     condition_on_previous_text=False,
                                     no_speech_threshold=0.6)
    out, dropped = [], 0
    for s in segs:
        txt = s.text.strip()
        if not txt:
            continue
        if _is_hallucination(s):
            dropped += 1; continue
        if out and out[-1][3] == txt:  # exact repeat
            continue
        out.append((s.start, s.end, speaker, txt))
    if dropped:
        log.info("%s: dropped %d hallucinated segments", os.path.basename(path), dropped)
    if info_out is not None and AUTO_LANG and out:
        info_out["language"] = info.language
        info_out["language_probability"] = round(info.language_probability, 2)
    return out


def wav_duration(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


def chunk_offset(wav):
    """Start time of a chunk in the meeting: offset of its recording part + length of
    the earlier chunks of the same track inside that part."""
    idx, kind = parse_chunk(wav)
    folder = os.path.dirname(wav)
    parts = (read_json(manifest_path(folder), {}) or {}).get("parts") or [{"start_idx": 1, "offset": 0}]
    # parts are appended chronologically: the LAST one starting at or before idx is the
    # right one (an aborted reopen can leave two entries with the same start_idx)
    cands = [p for p in parts if p["start_idx"] <= idx]
    part = cands[-1] if cands else {"start_idx": 1, "offset": 0}
    return float(part["offset"]) + sum(
        wav_duration(chunk_path(folder, i, kind)) for i in range(part["start_idx"], idx)
        if os.path.exists(chunk_path(folder, i, kind)))


def audio_level(path):
    """(peak, rms) of a 16-bit WAV, read in blocks. Used to warn about a silent track."""
    import numpy as np
    peak, sq, n = 0, 0.0, 0
    try:
        with wave.open(path, "rb") as w:
            while True:
                b = w.readframes(48000)
                if not b:
                    break
                a = np.frombuffer(b, dtype=np.int16).astype(np.float64)
                if a.size:
                    peak = max(peak, int(np.abs(a).max())); sq += float((a * a).sum()); n += a.size
    except Exception:
        return None, None
    return peak, (round((sq / n) ** 0.5, 1) if n else 0.0)


# A track whose loudest sample stays below this for the whole meeting captured nothing
# useful (digital silence ~0-20; quiet room mic ~1000+; speech ~10000+).
SILENT_PEAK = 300


def transcribe_chunk(sess_dir, wav):
    """Transcribe one chunk into chunk_XXX_kind.json (absolute meeting timestamps).
    Returns the JSON dict, or None if it failed / already failed MAX_ATTEMPTS times."""
    base = os.path.splitext(wav)[0]
    jpath, epath = base + ".json", base + ".err"
    done = read_json(jpath)
    if done is not None:
        return done
    man = read_json(manifest_path(sess_dir))
    if man is None or man.get("status") == "discarded" or not os.path.exists(wav):
        return None  # skipped/deleted meeting (a left-over file must never be processed)
    attempts = read_json(epath, {}).get("attempts", 0)
    if attempts >= MAX_ATTEMPTS:
        return None
    _idx, kind = parse_chunk(wav)
    t0 = time.time()
    # Count the attempt BEFORE running Whisper: a native crash (GPU driver reset, ctranslate2
    # segfault) kills the whole process without reaching `except`; without this the restarted
    # watcher would retry the same chunk forever and cut the live recording every time.
    write_json(epath, {"attempts": attempts + 1, "at": iso(now()),
                       "error": "process died during transcription (native crash?)"})
    try:
        offset, dur = chunk_offset(wav), wav_duration(wav)
        info = {}
        segs = transcribe_file(wav, SPEAKER_LABEL[kind], info)
        peak, rms = audio_level(wav)
        data = {"offset": round(offset, 2), "duration": round(dur, 2), "peak": peak, "rms": rms,
                **info,
                "segments": [[round(st + offset, 2), round(en + offset, 2), spk, txt]
                             for st, en, spk, txt in segs]}
        write_json(jpath, data)
        if os.path.exists(epath):
            os.remove(epath)
        slog(sess_dir, logging.INFO, "%s: %d segs (%.0fs audio, %.0fs)%s",
             os.path.basename(wav), len(segs), dur, time.time() - t0,
             f" lang={info['language']}" if info.get("language") else "")
        return data
    except Exception as e:
        global _force_cpu
        if _is_gpu_error(e) and not _force_cpu:
            # CUDA out of memory / driver error: switch to the CPU and retry this chunk now
            # (the attempt counter already holds this attempt)
            slog(sess_dir, logging.WARNING, "%s: GPU error (%s) -> switching Whisper to CPU and retrying",
                 os.path.basename(wav), str(e)[:120])
            _force_cpu = True
            free_model()
            return transcribe_chunk(sess_dir, wav)
        write_json(epath, {"attempts": attempts + 1, "error": str(e), "at": iso(now()),
                           "trace": traceback.format_exc()[-3000:]})
        slog(sess_dir, logging.ERROR, "%s: transcription failed (attempt %d/%d): %s",
             os.path.basename(wav), attempts + 1, MAX_ATTEMPTS, e)
        return None


def _words(t):
    return re.sub(r"[^\w\s]", " ", t.lower()).split()


def _is_echo(mic_words, spk_words):
    """True if the mic words are a copy of the speaker words (what the laptop played back).
    Word level, so unrelated sentences sharing common Vietnamese syllables never match:
    - long line (>= ECHO_MIN_RUN words): a run of >= ECHO_MIN_RUN consecutive identical words
      AND >= ECHO_MIN_WORDS of the mic words found in order in the speaker words;
    - short line: the whole line appears word for word in the speaker words."""
    import difflib
    if not mic_words or not spk_words:
        return False
    sm = difflib.SequenceMatcher(None, mic_words, spk_words, autojunk=False)
    blocks = sm.get_matching_blocks()
    if len(mic_words) < ECHO_MIN_RUN:
        return any(blk.size == len(mic_words) for blk in blocks)
    longest = max((blk.size for blk in blocks), default=0)
    share = sum(blk.size for blk in blocks) / len(mic_words)
    return longest >= ECHO_MIN_RUN and share >= ECHO_MIN_WORDS


def drop_echo(sess_dir, segs, window=ECHO_WINDOW_SEC):
    """Laptop speakers without a headset: the raw mic also picks up the remote voices, so the
    same sentence shows up as "Người khác" AND "Tôi" (Claude then gives other people's tasks to
    the user). A mic segment is dropped only when it is a word-for-word copy of what the speaker
    track said at practically the same moment (echo arrives within milliseconds)."""
    other, me = SPEAKER_LABEL["speaker"], SPEAKER_LABEL["mic"]
    spk = sorted((sg for sg in segs if sg[2] == other), key=lambda sg: sg[0])
    if not spk:
        return segs
    kept, dropped = [], []
    for sg in segs:
        if sg[2] != me:
            kept.append(sg); continue
        near = [x for x in spk if x[0] <= sg[1] + window and x[1] >= sg[0] - window]
        aligned = any(abs(x[0] - sg[0]) <= window or (x[0] <= sg[0] <= x[1]) for x in near)
        spk_words = [w for x in near for w in _words(x[3])]
        if aligned and _is_echo(_words(sg[3]), spk_words):
            dropped.append(sg); continue
        kept.append(sg)
    if dropped:
        slog(sess_dir, logging.INFO, "%d mic segment(s) dropped as speaker echo (no headset?): %s",
             len(dropped), " | ".join(f"[{fmt_ts(x[0])}] {x[3][:60]}" for x in dropped[:20]))
    return kept


def silence_muted_audio(sess_dir, started, muted):
    """Overwrite the mic WAV samples recorded while muted in Teams with silence (after
    transcription), so what stays on disk matches the transcript: private talk is not kept."""
    import numpy as np
    spans = []
    for iv in muted or []:
        try:
            spans.append(((datetime.datetime.fromisoformat(iv["from"]) - started).total_seconds(),
                          (datetime.datetime.fromisoformat(iv["to"]) - started).total_seconds()))
        except (KeyError, ValueError):
            pass
    if not spans:
        return
    total = 0.0
    for wav in chunk_wavs(sess_dir):
        if parse_chunk(wav)[1] != "mic":
            continue
        try:
            off = chunk_offset(wav)
            with wave.open(wav, "rb") as r:
                params, frames = r.getparams(), r.readframes(r.getnframes())
            rate, ch = params.framerate, params.nchannels
            a = np.frombuffer(frames, np.int16).copy()
            n = len(a) // ch
            hit = False
            for s0, s1 in spans:
                i0, i1 = max(0, int((s0 - off) * rate)), min(n, int((s1 - off) * rate))
                if i1 > i0 and a[i0 * ch:i1 * ch].any():
                    a[i0 * ch:i1 * ch] = 0
                    total += (i1 - i0) / rate
                    hit = True
            if hit:
                tmp = wav + ".tmp"
                with wave.open(tmp, "wb") as w:
                    w.setparams(params)
                    w.writeframes(a.tobytes())
                os.replace(tmp, wav)
        except Exception as e:
            slog(sess_dir, logging.WARNING, "could not silence muted audio in %s: %s", os.path.basename(wav), e)
    if total:
        slog(sess_dir, logging.INFO, "mic audio recorded while muted in Teams erased (%.0f s)", total)


def drop_muted(sess_dir, segs, started, muted):
    """Drop "Tôi" (mic) segments whose middle falls in an interval muted in Teams: private
    talk while muted must not reach the recap / Claude."""
    spans = []
    for iv in muted or []:
        try:
            spans.append(((datetime.datetime.fromisoformat(iv["from"]) - started).total_seconds(),
                          (datetime.datetime.fromisoformat(iv["to"]) - started).total_seconds()))
        except (KeyError, ValueError):
            pass
    if not spans:
        return segs
    me = SPEAKER_LABEL["mic"]
    kept = [sg for sg in segs
            if sg[2] != me or not any(a <= (sg[0] + sg[1]) / 2 < b for a, b in spans)]
    if len(kept) != len(segs):
        slog(sess_dir, logging.INFO, "%d \"Tôi\" segment(s) said while muted in Teams dropped",
             len(segs) - len(kept))
    return kept


def drop_outside_meeting(sess_dir, segs, started, ended, gaps):
    """Drop speech recorded while Teams was NOT in the call: the ~30 s after leaving (audio
    keeps recording until the absence is confirmed), after the meeting end and inside gaps.
    Typically private talk right after hanging up; it must not reach the recap / Claude."""
    spans = []
    for g in gaps or []:
        try:
            spans.append(((datetime.datetime.fromisoformat(g["from"]) - started).total_seconds(),
                          (datetime.datetime.fromisoformat(g["to"]) - started).total_seconds()))
        except (KeyError, ValueError):
            pass
    end = (ended - started).total_seconds()
    kept = [sg for sg in segs
            if sg[0] < end and not any(a <= sg[0] < b for a, b in spans)]
    if len(kept) != len(segs):
        slog(sess_dir, logging.INFO, "%d segment(s) spoken after leaving Teams dropped", len(segs) - len(kept))
    return kept


def merge_segments(segs, gap=4.0, max_sec=60.0, max_chars=700):
    """Sort by time and merge consecutive lines of the same speaker (gap < `gap` s),
    but start a new paragraph (with its own timestamp) after ~max_sec / max_chars so
    the transcript stays readable when one person talks for a long time."""
    merged = []
    for st, en, spk, txt in sorted(segs, key=lambda x: x[0]):
        if (merged and merged[-1][2] == spk and st - merged[-1][1] < gap
                and en - merged[-1][0] <= max_sec and len(merged[-1][3]) + len(txt) <= max_chars):
            merged[-1] = (merged[-1][0], en, spk, merged[-1][3] + " " + txt)
        else:
            merged.append((st, en, spk, txt))
    return merged


# ---------------- recap (Claude Code) ----------------

# Chosen recap format (user decision 2026-12-04): "Action-Oriented Minutes", the common
# business format (Atlassian / Asana): one owner + one due date per action, open questions
# kept apart from decisions, neutral past-tense summary per topic.
RECAP_PROMPT = """Bạn là thư ký cuộc họp chuyên nghiệp. Dưới đây là transcript tự động (Whisper) của một
cuộc họp trên Microsoft Teams. Cuộc họp có thể nói tiếng Việt, tiếng Anh hoặc xen kẽ cả hai; transcript
giữ nguyên ngôn ngữ gốc. Transcript có thể sai chính tả, tên riêng, thuật ngữ.
"Tôi" là người ghi biên bản (mic), "Người khác" là những người còn lại (không tách được từng người).

Viết biên bản theo mẫu "Action-Oriented Minutes", bằng tiếng Việt, định dạng Markdown,
ĐÚNG các mục và đúng thứ tự sau (không thêm, không bớt mục):

# Biên bản họp: <tiêu đề ngắn gọn nêu chủ đề chính của cuộc họp>
**Thời gian:** {when} · **Hình thức:** Microsoft Teams · **Người ghi:** Tôi (ghi tự động)

## Mục tiêu cuộc họp
<1-2 câu: cuộc họp nhằm làm gì>

## Nội dung chính
<danh sách đánh số theo từng chủ đề; mỗi mục: **Tên chủ đề:** 2-3 câu tóm tắt những gì đã trình
bày/thảo luận, viết ở thì quá khứ, trung lập, không ghi ai nói gì>

## Quyết định đã chốt
<gạch đầu dòng, mỗi dòng một quyết định đã thực sự được thống nhất; nếu không có thì ghi đúng câu
"Không có quyết định nào được chốt.">

## Việc cần làm
| Việc | Người phụ trách | Hạn |
|---|---|---|
<mỗi việc bắt đầu bằng động từ; ĐÚNG một người/bộ phận phụ trách; hạn ghi đúng như
trong cuộc họp (vd "thứ Sáu", "tuần sau", "trước 15/12"), KHÔNG tự quy đổi thứ/tuần ra ngày tháng;
nếu transcript không nói thì ghi "Chưa rõ". Chỉ ghi việc được giao/thống nhất trong cuộc họp; việc bạn suy ra từ
nội dung (không ai giao) thì thêm "(gợi ý)" ở cuối cột Việc. Nếu không có việc nào: một dòng
"Không có việc được giao" | – | –>

## Câu hỏi còn mở
| Câu hỏi | Ai trả lời | Hạn |
|---|---|---|
<chỉ những câu hỏi CHƯA được trả lời hoặc cần làm rõ thêm; câu hỏi đã được trả lời trong buổi thì
không ghi ở đây. Nếu không có: một dòng "Không có câu hỏi còn treo" | – | –>

## Độ tin cậy
<1-3 gạch đầu dòng: tên riêng / thuật ngữ có thể nghe sai, đoạn bị thiếu (khoảng không ghi âm),
chỗ mơ hồ. Nếu transcript rõ ràng thì ghi "Transcript rõ ràng, không có điểm cần lưu ý.">

Quy tắc bắt buộc:
- Chỉ dùng thông tin có trong transcript, tuyệt đối không bịa tên người, số liệu, ngày tháng.
- Biên bản LUÔN viết bằng tiếng Việt, kể cả khi cuộc họp nói hoàn toàn bằng tiếng Anh: dịch nội dung
  sang tiếng Việt tự nhiên; giữ nguyên tên riêng, tên sản phẩm/hệ thống, thuật ngữ chuyên môn tiếng
  Anh thông dụng (có thể ghi nghĩa tiếng Việt trong ngoặc ở lần đầu nếu cần).
- Phân biệt rõ: "Nội dung chính" = đã trình bày/thảo luận; "Quyết định" = đã chốt; "Việc cần làm" = ai làm gì.
- Khoảng cách giữa các mốc thời gian trong transcript chỉ là lúc không ai nói (im lặng, đang thao tác
  màn hình), KHÔNG phải mất âm thanh. Chỉ ghi "thiếu âm thanh" khi phần đầu transcript có dòng
  "KHÔNG có ghi âm trong khoảng ..." và ghi đúng các khoảng đó.
- Viết ngắn gọn, toàn bộ biên bản khoảng 1-2 trang.
- Chỉ trả về nội dung biên bản (Markdown), không giải thích, không bọc trong ```.

=== TRANSCRIPT ===
"""


def find_claude():
    for cand in (shutil.which("claude"),
                 os.path.join(HOME, ".local", "bin", "claude.exe")):
        if cand and os.path.exists(cand):
            return cand
    return None


# Isolated headless run: no user/plugin hooks, no MCP servers, no tools, no saved session.
# Without this, a user's own Claude Code hooks/plugins run inside the recap call (seen in
# testing: a Stop hook made a check take 83 s and replaced the answer). --bare is not
# usable: it only accepts API-key auth, not the Claude subscription login.
CLAUDE_FLAGS = ["--output-format", "text", "--setting-sources", "project",
                "--strict-mcp-config", "--tools", "", "--no-session-persistence"]


def make_recap(transcript_text, when=""):
    """Ask the local Claude Code CLI for a Markdown recap. Returns None on failure."""
    import subprocess, tempfile
    exe = find_claude()
    if not exe:
        log.warning("claude CLI not found, skip recap"); return None
    prompt = RECAP_PROMPT.format(when=when) + transcript_text
    try:
        r = subprocess.run([exe, "-p"] + CLAUDE_FLAGS, input=prompt,
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=900, cwd=tempfile.gettempdir(),
                           creationflags=CREATE_NO_WINDOW)
    except Exception as e:
        log.warning("recap failed: %s", e); return None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        log.warning("recap failed rc=%s err=%s", r.returncode, (r.stderr or "")[-500:])
        return None
    recap = validate_recap(out)
    if recap is None:
        log.warning("recap rejected (not in the expected format): %r", out[:300])
    else:
        global _last_recap_ok
        _last_recap_ok = time.time()  # Claude proven to work: the daily health check skips its call
    return recap


_last_recap_ok = 0.0


RECAP_SECTIONS = ("## Mục tiêu cuộc họp", "## Nội dung chính", "## Quyết định đã chốt",
                  "## Việc cần làm", "## Câu hỏi còn mở", "## Độ tin cậy")


def validate_recap(text):
    """Return the recap Markdown if it really is a recap in the template, else None.
    Claude can exit 0 with a usage-limit notice, an error or a refusal on stdout; that must
    become `recap_failed` (retried later), not a "done" recap whose title is an error line."""
    text = re.sub(r"^```[a-zA-Z]*\s*\n|\n```\s*$", "", (text or "").strip())
    start = text.find("# Biên bản họp")
    if start < 0:
        return None
    text = text[start:]  # drop any preamble ("Đây là biên bản...")
    found = sum(1 for h in RECAP_SECTIONS if h in text)
    if found < 4 or "## Việc cần làm" not in text:
        return None
    return text


HTML_TMPL = """<!DOCTYPE html>
<html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
body{{font-family:"Segoe UI",Arial,sans-serif;max-width:860px;margin:32px auto;padding:0 20px;
color:#1f2328;line-height:1.6;background:#fff}}
h1{{font-size:24px;border-bottom:2px solid #0f6e56;padding-bottom:8px}}
h2{{font-size:18px;color:#0f6e56;margin-top:28px}}
table{{border-collapse:collapse;width:100%;margin:8px 0}}
th,td{{border:1px solid #d0d7de;padding:6px 10px;text-align:left;vertical-align:top}}
th{{background:#e1f5ee}}
details{{margin-top:32px;border-top:1px solid #d0d7de;padding-top:12px}}
summary{{cursor:pointer;color:#57606a}}
.meta{{color:#57606a;font-size:13px}}
.warn{{background:#fff8c5;border:1px solid #d4a72c;border-radius:6px;padding:10px 14px;margin:12px 0}}
pre{{white-space:pre-wrap;font-family:inherit;font-size:14px;background:#f6f8fa;padding:12px;border-radius:6px}}
@media print{{details,.trace{{display:none}}}}
</style></head><body>
{warnings}
{body}
<p class="meta">{meta}</p>
<p class="meta">Biên bản do Claude tạo tự động từ transcript Whisper - cần đối chiếu trước khi gửi.</p>
<details{open_attr}><summary>Xem transcript gốc</summary><pre>{transcript}</pre></details>
<p class="meta trace">Dữ liệu gốc (audio, log): <a href="{data_url}">{data_dir}</a></p>
</body></html>
"""


def to_html(recap_md, title, meta, transcript_text, data_dir, warnings=()):
    import html, markdown, pathlib
    if recap_md:
        body = markdown.markdown(recap_md, extensions=["tables", "sane_lists"])
        first = recap_md.strip().splitlines()[0].lstrip("# ").strip()
        title = first or title
    else:
        body = f"<h1>{html.escape(title)}</h1>"
    warn_html = "".join(f'<div class="warn">{html.escape(w)}</div>' for w in warnings)
    return HTML_TMPL.format(title=html.escape(title), body=body, warnings=warn_html,
                            meta=html.escape(meta), transcript=html.escape(transcript_text),
                            open_attr="" if recap_md else " open",
                            data_url=pathlib.Path(data_dir).as_uri(),
                            data_dir=html.escape(data_dir))


# ---------------- pipeline ----------------

def slugify(text, max_len=50):
    """ASCII file-name part from a (Vietnamese) title: 'Họp giao ban tuần' -> 'Hop-giao-ban-tuan'."""
    import unicodedata
    t = (text or "").replace("đ", "d").replace("Đ", "D")
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-")
    return t[:max_len].rstrip("-")


def recap_title(recap):
    """Topic from the recap's first line '# Biên bản họp: <topic>'."""
    mt = re.search(r"^#\s*Biên bản họp\s*[:：-]\s*(.+)$", recap or "", re.M)
    return mt.group(1).strip() if mt else None


def _html_path(m, started, title=None):
    """One html per meeting in OUT_DIR\\YYYY\\MM\\DD: Recap_<date>_<time>[_<topic>].html.
    Reused on retries; renamed (old file removed) once a topic becomes known."""
    slug = slugify(title) if title else ""
    old = m.get("html")
    if old and (not slug or slug in os.path.basename(old)):
        return old
    folder = day_dir(OUT_DIR, started)
    os.makedirs(folder, exist_ok=True)
    base = f"Recap_{started:%Y-%m-%d_%H%M}" + (f"_{slug}" if slug else "")
    path, n = os.path.join(folder, base + ".html"), 2
    while os.path.exists(path) and path != old:
        path = os.path.join(folder, f"{base}_{n}.html"); n += 1
    if old and old != path and os.path.exists(old):
        try:
            os.remove(old)  # the recap was written again under its topic name
        except OSError:
            pass
    return path


def notify(status, html_path, when):
    """Non-blocking Windows popup for the user (the worker must not wait on a click)."""
    if not NOTIFY:
        return
    if status == "gave_up":
        text = (f"Cuộc họp {when}: sau {RECAP_RETRY_DAYS} ngày thử lại vẫn KHÔNG tạo được biên bản "
                "(Claude lỗi đăng nhập / hết lượt / mất mạng). File hiện chỉ có transcript.\n\n"
                "Bấm đúp \"Gia han dang nhap Claude\" trên Desktop: xong là biên bản tự được tạo lại.\n\n"
                "Mở file transcript ngay?")
        flags = 0x04 | 0x30
    elif status == "recap_failed":
        text = (f"Cuộc họp {when}: đã có transcript nhưng CHƯA tạo được biên bản "
                "(Claude chưa đăng nhập, hết hạn đăng nhập hoặc mất mạng).\n\n"
                "Chương trình sẽ tự thử lại (mỗi giờ trong 3 ngày đầu, sau đó mỗi ngày, tới 30 ngày). "
                "Nếu vẫn lỗi: bấm đúp \"Gia han dang nhap Claude\" trên Desktop; xong là biên bản "
                "tự được tạo lại.\n\nMở file transcript ngay?")
        flags = 0x04 | 0x30  # MB_YESNO | MB_ICONWARNING
    else:
        # "recap ready" notices are collected and shown together once no call is going on
        with _ready_lock:
            _ready_notes.append((when, html_path, status))
        _ensure_ready_thread()
        return
    popup(text, flags, on_yes=lambda: os.startfile(html_path), labels=("Mở transcript", "Để sau"),
          timeout_ms=DEFERRED_POPUP_SEC * 1000)


_ready_notes, _ready_lock, _ready_thread = [], threading.Lock(), None
_teams_call = threading.Event()   # set by the watch loop while Teams is in ANY call (recorded or not)


def _busy():
    """A meeting is open or Teams is in a call (also one the user chose not to record)."""
    return _recording.is_set() or _teams_call.is_set()


def _ensure_ready_thread():
    global _ready_thread
    with _ready_lock:
        if _ready_thread is not None and _ready_thread.is_alive():
            return
        _ready_thread = threading.Thread(target=_ready_loop, daemon=True, name="ready-notes")
        _ready_thread.start()


def _ready_loop():
    """Show the collected "recap ready" notices as ONE card when no call is going on: a single
    recap -> open it; several -> open the meeting list. Auto-closes after DEFERRED_POPUP_SEC."""
    while not _shutdown.is_set():
        _shutdown.wait(3)
        if _busy():
            continue
        with _ready_lock:
            notes, _ready_notes[:] = list(_ready_notes), []
        if not notes:
            continue  # stays alive (daemon): no race with a notice added right now
        if len(notes) == 1:
            when, html, status = notes[0]
            extra = " (một vài đoạn bị lỗi chép lời)" if status == "partial" else ""
            text, target = f"Biên bản cuộc họp {when} đã sẵn sàng{extra}.", html
        else:
            lines = "\n".join(f"  • {w}" for w, _h, _s in notes[-6:])
            text = f"{len(notes)} biên bản cuộc họp đã sẵn sàng:\n{lines}"
            target = meeting_list_path() if os.path.exists(meeting_list_path()) else OUT_DIR
        r = _message_box(text, 0x04 | 0x40 | MB_TOPMOST, DEFERRED_POPUP_SEC * 1000,
                         labels=("Mở biên bản" if len(notes) == 1 else "Mở danh sách", "Để sau"))
        if r == ID_YES:
            try:
                os.startfile(target)
            except OSError:
                log.exception("could not open %s", target)


MB_TOPMOST, MB_DEFBUTTON2 = 0x40000, 0x100


APP_TITLE = "Biên bản cuộc họp tự động"
ID_OK, ID_CLOSE, ID_YES, ID_NO, ID_TIMEOUT = 1, 2, 6, 7, 32000


class Notifier(threading.Thread):
    """Small notification cards in the bottom-right corner (tkinter, one UI thread), instead of
    a MessageBox in the middle of the screen: never takes the keyboard focus
    (WS_EX_NOACTIVATE), stacks several cards, counts down, and can be closed from the code
    (e.g. the consent question when the call ends). ask() blocks the calling thread only."""

    def __init__(self):
        super().__init__(daemon=True, name="notifier")
        self.q = queue.Queue()
        self.ready = threading.Event()
        self.ok = False
        self.cards = []
        self._affinity_warned = False

    def run(self):
        import ctypes
        try:
            import tkinter as tk
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass
            self.tk = tk
            self.root = tk.Tk()
            self.root.withdraw()
            self.ok = True
        except Exception as e:
            log.warning("notification window unavailable (%s): using message boxes", e)
            self.ready.set()
            return
        self.ready.set()
        self.root.after(100, self._poll)
        self.root.mainloop()

    # -- called from other threads
    def ask(self, text, buttons, timeout_s=None, key=None):
        ev, box = threading.Event(), {}

        def done(code):
            box["r"] = code
            ev.set()
        self.q.put(lambda: self._create(text, buttons, timeout_s, key, done))
        while not ev.wait(1):
            if _shutdown.is_set() or not self.is_alive():
                return ID_TIMEOUT
        return box["r"]

    def close(self, key, code=ID_TIMEOUT):
        self.q.put(lambda: [self._close(c, code) for c in list(self.cards) if c["key"] == key])

    # -- UI thread
    def _poll(self):
        while True:
            try:
                cmd = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                cmd()
            except Exception:
                log.exception("notification error")
        t = time.time()
        for c in list(self.cards):
            if c["deadline"]:
                left = int(c["deadline"] - t + 0.99)
                if left <= 0:
                    self._close(c, ID_TIMEOUT)
                elif c["count"] is not None:
                    c["count"].config(text=c["count_fmt"].format(sec=left))
        self.root.after(250, self._poll)

    def _create(self, text, buttons, timeout_s, key, done):
        import ctypes
        tk = self.tk
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg="#0f6e56")
        body = tk.Frame(w, bg="white", padx=14, pady=10)
        body.pack(padx=2, pady=2, fill="both")
        head = tk.Frame(body, bg="white")
        head.pack(fill="x")
        tk.Label(head, text=APP_TITLE, bg="white", fg="#0f6e56", font=("Segoe UI", 10, "bold")).pack(side="left")
        card = {"win": w, "key": key, "done": done, "deadline": time.time() + timeout_s if timeout_s else None,
                "count": None, "count_fmt": ""}
        tk.Button(head, text="✕", bd=0, bg="white", fg="#57606a", activebackground="#eee",
                  command=lambda: self._close(card, ID_CLOSE)).pack(side="right")
        tk.Label(body, text=text, bg="white", fg="#1f2328", font=("Segoe UI", 10), justify="left",
                 wraplength="3.8i").pack(anchor="w", pady=(6, 4))
        if timeout_s:
            card["count"] = tk.Label(body, text="", bg="white", fg="#57606a", font=("Segoe UI", 9))
            card["count_fmt"] = buttons[-1][2] if len(buttons[-1]) > 2 else "(tự đóng sau {sec} giây)"
            card["count"].pack(anchor="w")
        row = tk.Frame(body, bg="white")
        row.pack(anchor="e", pady=(6, 0))
        for i, b in enumerate(buttons):
            label, code = b[0], b[1]
            primary = i == 0
            tk.Button(row, text=label, padx=12, pady=3, relief="flat", cursor="hand2",
                      bg="#0f6e56" if primary else "#e8eaed", fg="white" if primary else "#1f2328",
                      activebackground="#0b5a46" if primary else "#d0d4d9",
                      font=("Segoe UI", 10, "bold" if primary else "normal"),
                      command=lambda c=code: self._close(card, c)).pack(side="left", padx=(6, 0))
        w.update_idletasks()
        try:  # never steal the keyboard focus, no taskbar button
            u32 = ctypes.windll.user32
            hwnd = u32.GetParent(w.winfo_id()) or w.winfo_id()
            u32.SetWindowLongW(hwnd, -20, u32.GetWindowLongW(hwnd, -20) | 0x08000000 | 0x00000080)
            # hidden from screen sharing / screenshots (the user still sees it): WDA_EXCLUDEFROMCAPTURE
            # (Windows 10 2004+), else WDA_MONITOR (captured as a black box, text still hidden)
            if not u32.SetWindowDisplayAffinity(hwnd, 0x11) and not u32.SetWindowDisplayAffinity(hwnd, 0x01) \
                    and not self._affinity_warned:
                self._affinity_warned = True
                log.warning("notification card could not be hidden from screen sharing")
        except Exception:
            pass
        self.cards.append(card)
        self._layout()

    def _layout(self):
        import ctypes, ctypes.wintypes as wt
        r = wt.RECT()
        if not ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):  # work area
            r.right, r.bottom = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        y = r.bottom - 12
        for c in reversed(self.cards):
            w = c["win"]
            w.update_idletasks()
            y -= w.winfo_reqheight()
            w.geometry(f"+{r.right - w.winfo_reqwidth() - 12}+{y}")
            y -= 8

    def _close(self, card, code):
        if card not in self.cards:
            return
        self.cards.remove(card)
        try:
            card["win"].destroy()
        except Exception:
            pass
        self._layout()
        try:
            card["done"](code)
        except Exception:
            log.exception("notification callback failed")


_notifier = None
_notifier_lock = threading.Lock()


def _get_notifier():
    global _notifier
    with _notifier_lock:
        if _notifier is None:
            _notifier = Notifier()
            _notifier.start()
            _notifier.ready.wait(10)
    return _notifier if _notifier.ok else None


def _message_box(text, flags, timeout_ms=None, key=None, labels=None):
    """Show a card (or a MessageBox if tkinter is unavailable); blocks until answered.
    Returns ID_YES / ID_NO / ID_OK / ID_CLOSE / ID_TIMEOUT."""
    yesno = flags & 0x0F == 0x04
    n = _get_notifier()
    if n is not None:
        if yesno:
            yes, no = labels or ("Có", "Không")
            buttons = [(yes, ID_YES), (no, ID_NO)]
        else:
            buttons = [((labels or ("Đã hiểu",))[0], ID_OK)]
        return n.ask(text, buttons, timeout_ms / 1000 if timeout_ms else None, key)
    import ctypes
    u32 = ctypes.windll.user32
    if timeout_ms:
        return u32.MessageBoxTimeoutW(None, text, APP_TITLE, flags, 0, int(timeout_ms))
    return u32.MessageBoxW(None, text, APP_TITLE, flags)


def close_popup(key):
    """Close an open card from the code (no answer = ID_TIMEOUT)."""
    if _notifier is not None and _notifier.ok:
        _notifier.close(key)


def popup(text, flags, on_yes=None, defer=True, on_no=None, default_yes=False, timeout_ms=None,
          key=None, labels=None):
    """Non-blocking popup (own thread; the caller never waits for a click).
    defer=True: held back while a meeting is open (recording or grace period), so a recap of
    the previous meeting never pops up on a screen being shared in the next one.
    Never steals the keyboard focus (no MB_SETFOREGROUND) and Yes/No boxes default to No, so
    a key pressed while typing elsewhere cannot open a recap by accident."""
    def _run():
        while defer and _busy() and not _shutdown.is_set():
            _shutdown.wait(5)
        if _shutdown.is_set():
            return
        f = flags | MB_TOPMOST
        if flags & 0x0F == 0x04 and not default_yes:  # MB_YESNO
            f |= MB_DEFBUTTON2
        tmo = timeout_ms or (DEFERRED_POPUP_SEC * 1000 if defer else None)  # never left on screen for good
        try:
            r = _message_box(text, f, tmo, key=key, labels=labels)
            if r == 6 and on_yes:  # IDYES
                on_yes()
            elif r == 7 and on_no:  # IDNO (a timeout, 32000, is neither)
                on_no()
        except Exception:
            log.exception("popup failed")
    threading.Thread(target=_run, daemon=True, name="popup").start()


def _user_env(name):
    """Fresh value from HKCU\\Environment (setx), falling back to this process."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return os.environ.get(name)


def check_token_expiry():
    """setup-token tokens last one year. Warn (log + popup) when <= 30 days are left."""
    created = _user_env("CLAUDE_CODE_OAUTH_TOKEN_CREATED")
    if not created or not _user_env("CLAUDE_CODE_OAUTH_TOKEN"):
        return
    try:
        expires = datetime.date.fromisoformat(created) + datetime.timedelta(days=365)
    except ValueError:
        return
    left = (expires - datetime.date.today()).days
    if left > 30:
        return
    log.warning("Claude token expires about %s (%d days left): Desktop 'Gia han dang nhap Claude'", expires, left)
    if NOTIFY:
        text = (f"Token đăng nhập Claude sẽ hết hạn khoảng {expires:%d/%m/%Y} (còn {max(left, 0)} ngày).\n\n"
                "Sau ngày đó sẽ KHÔNG còn biên bản tự động. Hãy bấm đúp lối tắt \"Gia hạn đăng nhập Claude\" "
                "trên Desktop để gia hạn (mất khoảng 1 phút).")
        popup(text, 0x30)


# ---------------- daily health check ----------------
# Catches failures that would otherwise stay silent for weeks (the user only notices when a
# recap is missing): autostart disabled by IT, Claude login/token no longer accepted, disk
# filling up, microphone blocked in Windows privacy settings, a Teams call that was not recorded.

HEALTH_FILE = os.path.join(DATA_DIR, "health.json")
HEALTH_EVERY_SEC = 24 * 3600
HEALTH_RECHECK_SEC = 3600       # a failed check is confirmed once more before the user is told
HEALTH_FIRST_DELAY_SEC = 600    # not right at logon (network / Teams still starting)
HEALTH_DISK_GB = 5.0
HEALTH_MISSED_MIN_SEC = 180     # a Teams mic use this long without any recording = missed meeting
TASK_NAME = "Teams Meeting Recorder"
RUN_VALUE = "TeamsMeetingRecorder"

HEALTH_TEXT = {
    "autostart": "Chương trình KHÔNG còn tự khởi động cùng Windows (tác vụ bị tắt hoặc bị xóa). "
                 "Khởi động lại máy là sẽ không ghi âm nữa.\n→ Bấm đúp CAI_DAT.cmd trong thư mục cài.",
    "claude_missing": "Không tìm thấy Claude Code: cuộc họp vẫn được ghi và chép lời nhưng KHÔNG có biên bản.\n"
                      "→ Bấm đúp CAI_DAT.cmd trong thư mục cài.",
    "claude_auth": "Claude không chấp nhận đăng nhập (token hết hạn hoặc bị thu hồi): sẽ KHÔNG có biên bản mới.\n"
                   "→ Bấm đúp \"Gia hạn đăng nhập Claude\" trên Desktop.",
    "claude_error": "Claude không trả lời được: biên bản có thể không được tạo.\n"
                    "→ Bấm đúp \"Gia hạn đăng nhập Claude\" trên Desktop; nếu vẫn lỗi, chụp \"Kiểm tra ghi âm cuộc họp\" gửi người hỗ trợ.",
    "disk": "Ổ đĩa sắp đầy (còn {free:.1f} GB): sắp không ghi âm được nữa.\n→ Xóa bớt file không cần trên ổ C.",
    "mic_privacy": "Windows đang CHẶN ứng dụng dùng micro: phần \"Tôi\" sẽ không được ghi.\n"
                   "→ Settings > Privacy & security > Microphone: bật \"Microphone access\" và "
                   "\"Let desktop apps access your microphone\".",
    "no_mic": "Không tìm thấy micro nào trên máy: phần \"Tôi\" sẽ không được ghi.\n→ Cắm tai nghe / kiểm tra micro trong Windows.",
    "missed": "Teams đã dùng micro lúc {when} ({mins} phút) nhưng chương trình KHÔNG ghi được cuộc họp đó.\n"
              "→ Bấm đúp \"Kiểm tra ghi âm cuộc họp\" trên Desktop, chụp màn hình gửi người hỗ trợ.",
    "quiet": "Đã {days} ngày làm việc (có mở Teams) mà chương trình không ghi được cuộc họp nào.\n"
             "Nếu trong những ngày này bạn CÓ họp bằng app Teams, có thể chương trình không còn nhận ra cuộc họp "
             "→ bấm đúp \"Kiểm tra ghi âm cuộc họp\" trên Desktop, chụp màn hình gửi người hỗ trợ. "
             "Nếu bạn không họp thì bỏ qua thông báo này.",
}
HEALTH_QUIET_DAYS = 5           # weekdays with Teams running but no meeting seen -> ask the user
TEAMS_DAYS_FILE = os.path.join(DATA_DIR, "teams_days.json")


def note_teams_running():
    """Remember the weekdays on which Teams was running (cheap, called hourly by the watcher)."""
    if datetime.date.today().weekday() >= 5:
        return
    try:
        if _teams_started_after() is None:
            return
    except Exception:
        return
    today = datetime.date.today().isoformat()
    days = read_json(TEAMS_DAYS_FILE, []) or []
    if today not in days:
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            write_json(TEAMS_DAYS_FILE, (days + [today])[-60:])
        except OSError:
            pass


def _health_quiet(state):
    """(marker, days) when Teams ran on >= HEALTH_QUIET_DAYS weekdays after the last meeting the
    recorder saw (recorded, skipped, too short...) - a detection silently broken by a Teams update
    would otherwise go unnoticed. Asked once per quiet streak."""
    known = _known_meeting_starts()
    last = datetime.date.fromtimestamp(max(known)).isoformat() if known else ""
    days = [d for d in (read_json(TEAMS_DAYS_FILE, []) or []) if d > last]
    if len(days) < HEALTH_QUIET_DAYS or state.get("quiet_reported") == (last or "none"):
        return None
    return last or "none", len(days)


def _health_autostart():
    """Problem key if nothing will start the recorder after the next logon."""
    import subprocess
    try:
        r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME, "/XML"], capture_output=True,
                           timeout=30, creationflags=CREATE_NO_WINDOW)
        xml = r.stdout.decode("utf-16", "ignore") if r.stdout[:2] in (b"\xff\xfe", b"\xfe\xff") \
            else r.stdout.decode("utf-8", "ignore")
        if r.returncode == 0 and "<Exec>" in xml:
            settings = xml.split("<Settings>", 1)[-1].split("</Settings>", 1)[0]
            if "<Enabled>false</Enabled>" not in settings:
                return None
    except Exception as e:
        log.warning("health: schtasks query failed: %s", e)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run") as k:
            if winreg.QueryValueEx(k, RUN_VALUE)[0]:
                return None
    except OSError:
        pass
    return "autostart"


_AUTH_HINTS = ("401", "403", "auth", "oauth", "token", "log in", "login", "unauthorized", "credential",
               "invalid api key", "permission")
_NET_HINTS = ("enotfound", "econnrefused", "econnreset", "etimedout", "network", "fetch failed",
              "timed out", "timeout", "getaddrinfo", "socket", "proxy", "certificate", "unable to connect")


def _health_claude():
    """Problem key for Claude, None if fine, "offline" if only the network failed (not a popup)."""
    import subprocess, tempfile
    exe = find_claude()
    if not exe:
        return "claude_missing"
    if time.time() - _last_recap_ok < HEALTH_EVERY_SEC:
        return None  # a recap worked recently
    try:
        r = subprocess.run([exe, "-p", "Reply with the single word OK"] + CLAUDE_FLAGS,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
                           stdin=subprocess.DEVNULL, cwd=tempfile.gettempdir(), creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return "offline"
    except Exception as e:
        log.warning("health: claude check could not run: %s", e)
        return "claude_error"
    if r.returncode == 0 and (r.stdout or "").strip():
        return None
    msg = ((r.stderr or "") + " " + (r.stdout or "")).lower()
    log.warning("health: claude check failed rc=%s: %s", r.returncode, msg.strip()[:300])
    if any(h in msg for h in _NET_HINTS):
        return "offline"
    return "claude_auth" if any(h in msg for h in _AUTH_HINTS) else "claude_error"


def _health_mic():
    """mic_privacy if Windows blocks microphone access for desktop apps, no_mic if there is none."""
    for sub in ("", r"\NonPackaged"):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY + sub) as k:
                if str(winreg.QueryValueEx(k, "Value")[0]).lower() == "deny":
                    return "mic_privacy"
        except OSError:
            pass
    try:  # device list only: no stream is opened (no mic-in-use icon)
        import comtypes
        from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
        from pycaw.constants import CLSID_MMDeviceEnumerator
        comtypes.CoInitialize()
        try:
            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator,
                                             comtypes.CLSCTX_INPROC_SERVER)
            coll = enum.EnumAudioEndpoints(1, 1)  # eCapture, DEVICE_STATE_ACTIVE
            if coll.GetCount() == 0:
                return "no_mic"
        finally:
            comtypes.CoUninitialize()
    except Exception as e:
        log.warning("health: microphone list failed: %s", e)
    return None


def _teams_mic_uses():
    """(start, stop) epoch of the last FINISHED mic use of each Teams entry in the ConsentStore."""
    out = []
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY)
    except OSError:
        return out
    keys = []
    with root:
        keys += [(MIC_KEY, n) for n in _subkeys(root) if "teams" in n.lower()]
        try:
            with winreg.OpenKey(root, "NonPackaged") as np_key:
                keys += [(MIC_KEY + r"\NonPackaged", n) for n in _subkeys(np_key) if "teams" in n.lower()]
        except OSError:
            pass
    for parent, n in keys:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, parent + "\\" + n) as k:
                start = winreg.QueryValueEx(k, "LastUsedTimeStart")[0]
                stop = winreg.QueryValueEx(k, "LastUsedTimeStop")[0]
            if start > 0 and stop > start:
                out.append((_filetime_to_epoch(start), _filetime_to_epoch(stop)))
        except OSError:
            pass
    return out


def _known_meeting_starts():
    """Start times (epoch) of every meeting the recorder saw: session folders + the index of
    skipped / too short / declined calls."""
    starts = []
    for d in glob.glob(os.path.join(DATA_DIR, "*", "*", "*", "*")):
        try:
            starts.append(datetime.datetime.strptime(os.path.basename(d), "%Y-%m-%d_%H%M%S").timestamp())
        except ValueError:
            pass
    try:
        with open(os.path.join(DATA_DIR, "meetings_index.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    starts.append(datetime.datetime.strptime(json.loads(line)["stamp"], "%Y-%m-%d_%H%M%S").timestamp())
                except (ValueError, KeyError, TypeError):
                    pass
    except OSError:
        pass
    return starts


def _health_missed(watching_since, reported):
    """(key, info) for the latest Teams mic use >= HEALTH_MISSED_MIN_SEC while this watcher ran
    that no recording covers, else None. `reported` = start times already told to the user."""
    known = _known_meeting_starts()
    for start, stop in sorted(_teams_mic_uses(), reverse=True):
        if stop - start < HEALTH_MISSED_MIN_SEC or start < watching_since or time.time() - stop > 7 * 86400:
            continue
        if int(start) in reported:
            continue
        if not any(start - 600 <= k <= stop + 60 for k in known):
            return int(start), {"when": f"{datetime.datetime.fromtimestamp(start):%H:%M %d/%m}",
                                "mins": max(1, int((stop - start) // 60))}
    return None


def daily_health_check(watching_since, state):
    """Run the checks, return the problems to show: {key: format args}. `state` (health.json) keeps
    the pending (unconfirmed) problems and the missed meetings already reported."""
    found = {}
    k = _health_autostart()
    if k:
        found[k] = {}
    k = _health_claude()
    if k and k != "offline":
        found[k] = {}
    free = disk_free_gb()
    if free < HEALTH_DISK_GB:
        found["disk"] = {"free": free}
    k = _health_mic()
    if k:
        found[k] = {}
    reported = set(state.get("missed_reported", []))
    missed = _health_missed(watching_since, reported)
    if missed:
        found["missed"] = missed[1]
        state["missed_reported"] = sorted(reported | {missed[0]})[-50:]
    quiet = None if missed else _health_quiet(state)
    if quiet:
        found["quiet"] = {"days": quiet[1]}
        state["quiet_reported"] = quiet[0]
    # a problem is shown only when seen on two checks in a row (one hour apart): a reboot in
    # progress, a network blip or schtasks being slow must not scare the user
    pending = set(state.get("pending", []))
    show = {k: v for k, v in found.items() if k in pending or k in ("missed", "quiet", "disk", "mic_privacy")}
    state["pending"] = sorted(k for k in found if k not in show)
    state["last_problems"] = sorted(found)
    state["last_check"] = iso(now())
    log.info("health check: %s", ", ".join(sorted(found)) or "all OK")
    return show


def run_health_check(watching_since):
    """Thread body: check, store the result, pop up the confirmed problems (deferred: never
    during a meeting). Returns the delay until the next check."""
    state = read_json(HEALTH_FILE, {}) or {}
    show = daily_health_check(watching_since, state)
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        write_json(HEALTH_FILE, state)
    except OSError:
        pass
    if show and NOTIFY:
        lines = [HEALTH_TEXT[k].format(**v) for k, v in show.items()]
        popup("TỰ KIỂM TRA: có vấn đề cần sửa\n\n" + "\n\n".join(lines), 0x30, key="health")
    return HEALTH_RECHECK_SEC if state.get("pending") else HEALTH_EVERY_SEC


def delete_audio(sess_dir, transcribed_only=False):
    for p in chunk_wavs(sess_dir):
        if transcribed_only and not os.path.exists(p[:-4] + ".json"):
            continue  # transcription failed: this WAV is the only copy of the speech
        try:
            os.remove(p)
        except OSError:
            pass


def finalize_session(sess_dir, force=False):
    """Transcribe any chunk still missing, merge, recap with Claude, write the html.
    Safe to call again: finished chunks are reused from their JSON."""
    mp = manifest_path(sess_dir)
    m = read_json(mp, {}) or {"stamp": os.path.basename(sess_dir)}
    started = (datetime.datetime.fromisoformat(m["started"]) if "started" in m
               else datetime.datetime.fromtimestamp(os.path.getctime(sess_dir)))
    wavs = chunk_wavs(sess_dir)
    if "ended" not in m:  # process died while recording: use the last audio write
        last = max((os.path.getmtime(p) for p in wavs), default=0)
        # manual --process while the watcher may still be writing this meeting: refuse
        if force and time.time() - last < 60:
            slog(sess_dir, logging.WARNING, "finalize refused: session is still recording")
            return None
        ended = datetime.datetime.fromtimestamp(last or os.path.getmtime(mp))
        m.update(ended=iso(ended), interrupted=True)
        slog(sess_dir, logging.WARNING, "recovering session interrupted while recording")
    ended = datetime.datetime.fromisoformat(m["ended"])
    m["duration"] = round((ended - started).total_seconds())
    if force:  # manual retry: give failed chunks a fresh set of attempts
        for e in glob.glob(os.path.join(sess_dir, "chunk_*.err")):
            os.remove(e)
    m["finalize_attempts"] = m.get("finalize_attempts", 0) + 1
    m["status"] = "processing"
    write_json(mp, m)

    segs, failed = [], []
    audio = {"speaker": 0.0, "mic": 0.0}        # seconds of audio per track
    peaks = {"speaker": [], "mic": []}          # loudest sample per chunk (None if unknown)
    items = chunk_items(sess_dir)
    langs = {}  # detected language -> number of chunks (language = auto)
    for wav in items:
        _idx, kind = parse_chunk(wav)
        r = transcribe_chunk(sess_dir, wav)
        if r is None:
            off = chunk_offset(wav)
            dur = wav_duration(wav) or CHUNK_SEC
            audio[kind] += wav_duration(wav)
            failed.append(f"{SPEAKER_LABEL[kind]} {fmt_ts(off)}–{fmt_ts(off + dur)}")
        else:
            segs.extend(r["segments"])
            if r.get("language"):
                langs[r["language"]] = langs.get(r["language"], 0) + 1
            audio[kind] += float(r.get("duration") or 0)
            peaks[kind].append(r.get("peak"))
    segs = drop_outside_meeting(sess_dir, segs, started, ended, m.get("gaps"))
    segs = drop_echo(sess_dir, segs)
    segs = drop_muted(sess_dir, segs, started, m.get("muted"))
    silence_muted_audio(sess_dir, started, m.get("muted"))
    merged = merge_segments(segs)
    free_model_if_idle()
    # chunks also hold the ~30 s recorded after leaving (dropped above): never report more
    # audio than the meeting itself lasted
    audio_sec = min(max(audio.values()), max(0, m["duration"]))

    when = f"{started:%d/%m/%Y %H:%M}"
    gap_lines = []
    for g in m.get("gaps") or []:
        try:
            g0, g1 = datetime.datetime.fromisoformat(g["from"]), datetime.datetime.fromisoformat(g["to"])
        except (KeyError, ValueError):
            continue
        gap_lines.append(f"{g0:%H:%M:%S}–{g1:%H:%M:%S} ({fmt_ts((g1 - g0).total_seconds())}): "
                         f"{GAP_REASON.get(g.get('reason'), 'gián đoạn')}")
    if not gap_lines and len(m.get("parts") or []) > 1:  # sessions recorded before gaps were tracked
        gap_lines.append(f"{len(m['parts']) - 1} lần gián đoạn (Teams mất âm thanh)")
    silent = [k for k in ("speaker", "mic")
              if peaks[k] and all(p is not None for p in peaks[k]) and max(peaks[k]) < SILENT_PEAK]
    kinds_seen = {parse_chunk(w)[1] for w in items}
    missing = [k for k in ("speaker", "mic") if k not in kinds_seen]  # track never opened
    lines = [f"# Transcript cuộc họp {when}", "",
             f"- Bắt đầu: {started:%H:%M} | Kết thúc: {ended:%H:%M} | Thời lượng: {fmt_ts(m['duration'])}"
             f" | Có âm thanh: {fmt_ts(audio_sec)}",
             f"- Chép lời tự động bằng Whisper {m.get('model', MODEL)} (có thể sai tên riêng, thuật ngữ)",
             "- \"Tôi\" = mic của bạn, \"Người khác\" = âm thanh từ loa"]
    for gl in gap_lines:
        lines.append(f"- KHÔNG có ghi âm trong khoảng {gl}")
    for k in silent:
        lines.append(f"- Luồng \"{SPEAKER_LABEL[k]}\" gần như không có tiếng trong cả cuộc họp")
    if failed:
        lines.append("- Đoạn bị lỗi chép lời (thiếu nội dung): " + "; ".join(failed))
    lines += ["", "## Nội dung", ""]
    if not merged:
        lines.append("_(Không nhận dạng được lời nói)_")
    for st, _en, spk, txt in merged:
        lines += [f"**[{fmt_ts(st)}] {spk}:** {txt}", ""]
    transcript = "\n".join(lines) + "\n"
    with open(os.path.join(sess_dir, "transcript.md"), "w", encoding="utf-8") as f:
        f.write(transcript)

    slog(sess_dir, logging.INFO, "all %d chunk files processed (%d failed) -> Claude recap",
         len(items), len(failed))
    when_full = (f"{WEEKDAY_VI[started.weekday()]}, {started:%d/%m/%Y}, {started:%H:%M}–{ended:%H:%M} "
                 f"({max(1, round(m['duration'] / 60))} phút)")
    if not merged and not failed and audio_sec >= NO_AUDIO_MIN_SEC and \
            all(k in silent or k in missing for k in ("speaker", "mic")):
        # a long meeting where NO sound reached any track: the capture failed (wrong device,
        # mic privacy, ...). Unlike no_speech this must not stay silent.
        m.update(status="no_audio", segments=0, failed_chunks=[], audio_sec=round(audio_sec),
                 silent_tracks=silent, missing_tracks=missing, finalized=iso(now()))
        m.pop("html", None)
        write_json(mp, m)
        slog(sess_dir, logging.WARNING, "no sound captured in %d min -> user warned", audio_sec // 60)
        write_meeting_list()
        if not force:
            popup(f"Cuộc họp {when} ({round(audio_sec / 60)} phút) KHÔNG thu được âm thanh nào từ loa lẫn mic, "
                  "nên không có biên bản.\n\nCó thể Teams dùng loa/mic khác với mặc định của Windows "
                  "(tai nghe Bluetooth...). " + MIC_HELP, 0x30)
        return None
    if not merged and not failed:
        # nothing was said (ringing, notification sounds, an empty call): no html, no popup;
        # the data folder keeps the audio/transcript for troubleshooting
        m.update(status="no_speech", segments=0, failed_chunks=[], audio_sec=round(audio_sec),
                 silent_tracks=silent, finalized=iso(now()))
        m.pop("html", None)
        write_json(mp, m)
        slog(sess_dir, logging.INFO, "no speech recognized -> no recap/html written")
        write_meeting_list()
        return None
    recap = make_recap(transcript, when_full) if merged else None
    warnings = []
    if merged and recap is None:
        warnings.append("Chưa tạo được biên bản tự động (Claude lỗi hoặc chưa đăng nhập). "
                        "Transcript đầy đủ ở bên dưới. Chương trình tự thử lại (mỗi giờ trong 3 ngày đầu, "
                        "sau đó mỗi ngày, tới 30 ngày). Muốn tạo lại ngay: bấm đúp \"Gia han dang nhap Claude\" "
                        "(nếu đăng nhập hết hạn) hoặc \"Tao lai bien ban loi\" trên Desktop.")
    if failed:
        warnings.append("Một số đoạn ghi âm bị lỗi chép lời nên biên bản có thể thiếu: "
                        + "; ".join(failed) + ". Audio vẫn được giữ trong thư mục dữ liệu.")
    if gap_lines:
        warnings.append("Có khoảng KHÔNG ghi âm được trong cuộc họp, biên bản thiếu nội dung các khoảng này: "
                        + "; ".join(gap_lines) + ".")
    if "speaker" in silent:
        warnings.append("Không thu được âm thanh từ loa (phần \"Người khác\" trống). Teams có thể đang phát ra "
                        "thiết bị khác với loa/tai nghe mặc định của Windows: trong Teams > Cài đặt > Thiết bị, "
                        "chọn loa \"Default\" (Mặc định).")
    if "speaker" in missing:
        warnings.append("Không mở được âm thanh từ loa/tai nghe trong cuộc họp này: biên bản chỉ có lời của bạn (\"Tôi\").")
    if "mic" in missing:
        warnings.append("Không mở được mic trong cuộc họp này: biên bản chỉ có lời người khác. " + MIC_HELP)
    if "mic" in silent:
        warnings.append("Mic không thu được tiếng (phần \"Tôi\" trống): mic có thể bị tắt trong Windows hoặc "
                        "Teams dùng mic khác mic mặc định của Windows.")
    if m.get("interrupted"):
        warnings.append("Chương trình bị dừng đột ngột trong cuộc họp này (tắt máy, lỗi...); "
                        "phần đã ghi được giữ lại, giờ kết thúc là ước lượng.")
    title = recap_title(recap)
    if title:
        m["title"] = title
    html_path = _html_path(m, started, title)
    meta = (f"{started:%d/%m/%Y} | {started:%H:%M}–{ended:%H:%M} | thời lượng {fmt_ts(m['duration'])}"
            f" | có âm thanh {fmt_ts(audio_sec)} | {len(merged)} đoạn hội thoại")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(to_html(recap, f"Biên bản cuộc họp {when}", meta, transcript, sess_dir, warnings))

    if merged and recap is None:
        status = "recap_failed"
    elif failed:
        status = "partial"
    else:
        status = "done"
    m.update(status=status, html=html_path, segments=len(merged), failed_chunks=failed,
             audio_sec=round(audio_sec), silent_tracks=silent, finalized=iso(now()),
             languages=langs or None)
    write_json(mp, m)
    slog(sess_dir, logging.INFO if status == "done" else logging.WARNING,
         "finalized: status=%s, %d segs, html=%s", status, len(merged), html_path)
    # background meetings only (manual reprocess prints the result itself); a recap that keeps
    # failing is retried hourly, so only its FIRST failure pops up (then once more on giving up)
    if not force and not (status == "recap_failed" and m["finalize_attempts"] > 1):
        notify(status, html_path, when)
    if AUDIO_KEEP_DAYS == 0:
        delete_audio(sess_dir, transcribed_only=True)
    write_meeting_list()
    if recap is not None and not force:
        try:
            requeue_failed_recaps("Claude works again")
        except Exception:
            log.exception("could not re-queue failed recaps")
    return html_path


def all_sessions():
    return sorted(os.path.dirname(p) for p in
                  glob.glob(os.path.join(DATA_DIR, "*", "*", "*", "*", "session.json")))


def _recap_retry_allowed(sess_dir, m):
    """recap_failed (Claude offline / usage limit / login) is retried for RECAP_RETRY_DAYS;
    anything else (crash during finalize) only MAX_ATTEMPTS times."""
    if m.get("gave_up"):
        return False
    if m.get("finalize_attempts", 0) < MAX_ATTEMPTS:
        return True
    try:
        age = now() - _last_activity(sess_dir)
    except (OSError, ValueError):
        return False
    if m.get("status") != "recap_failed" or age >= datetime.timedelta(days=RECAP_RETRY_DAYS):
        return False
    if age >= datetime.timedelta(days=RECAP_HOURLY_DAYS):  # after 3 days: once a day
        try:
            last = datetime.datetime.fromisoformat(m.get("finalized") or "")
            return now() - last >= datetime.timedelta(hours=23)
        except ValueError:
            return True
    return True


def pending_sessions():
    """Sessions left unfinished by a crash / reboot / failed recap (bounded retries)."""
    out = []
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        if m.get("status") in TERMINAL_STATUS or not _recap_retry_allowed(d, m):
            continue
        out.append(d)
    return out


def requeue_failed_recaps(reason):
    """Claude works again (a recap just succeeded, or the token was renewed): re-run every
    recap_failed meeting of the last RECAP_RETRY_DAYS days now, even ones given up on."""
    n = 0
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        if m.get("status") != "recap_failed" or d in _queued_finalize:
            continue
        try:
            if now() - _last_activity(d) >= datetime.timedelta(days=RECAP_RETRY_DAYS):
                continue
        except (OSError, ValueError):
            continue
        if m.pop("gave_up", None):
            write_json(manifest_path(d), m)
        slog(d, logging.INFO, "re-queued: %s", reason)
        queue_finalize(d)
        n += 1
    if n:
        log.info("%d failed recap(s) re-queued (%s)", n, reason)


_queued_finalize = set()


def queue_finalize(d):
    _queued_finalize.add(d)
    _jobs.put(("finalize", d, None))


def retry_failed_recaps():
    """Hourly while idle: laptops are usually closed/opened, not rebooted, so retrying only at
    watcher start could leave a recap missing for days. Gives up (one popup) after
    RECAP_RETRY_DAYS."""
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        if m.get("status") not in ("recap_failed", "processing") or m.get("gave_up"):
            continue
        if d in _queued_finalize:
            continue
        if _recap_retry_allowed(d, m):
            slog(d, logging.INFO, "retrying the recap (attempt %d)", m.get("finalize_attempts", 0) + 1)
            queue_finalize(d)
        elif m.get("status") == "recap_failed":
            m["gave_up"] = iso(now())
            write_json(manifest_path(d), m)
            slog(d, logging.WARNING, "recap still failing after %d days -> giving up", RECAP_RETRY_DAYS)
            started = datetime.datetime.fromisoformat(m["started"]) if m.get("started") else None
            notify("gave_up", m.get("html"), f"{started:%d/%m/%Y %H:%M}" if started else m.get("stamp", ""))


def _last_activity(sess_dir):
    m = read_json(manifest_path(sess_dir), {})
    if m.get("ended"):
        return datetime.datetime.fromisoformat(m["ended"])
    last = max((os.path.getmtime(p) for p in chunk_wavs(sess_dir)),
               default=os.path.getmtime(manifest_path(sess_dir)))
    return datetime.datetime.fromtimestamp(last)


def _audio_cleanup_eligible(sess_dir, m):
    """True when nothing will write or re-transcribe this session's audio automatically anymore."""
    st = m.get("status")
    if st in TERMINAL_STATUS or st == "recap_failed" or m.get("finalize_attempts", 0) >= MAX_ATTEMPTS:
        return True
    # recording / paused / processing: only if abandoned (crash long ago, never adopted)
    return now() - _last_activity(sess_dir) > datetime.timedelta(days=STALE_SESSION_DAYS)


def _remove_wavs(paths):
    freed, removed = 0, 0
    for w in paths:
        try:
            size = os.path.getsize(w)
            os.remove(w)
            freed += size; removed += 1
        except OSError:
            pass
    return freed, removed


def cleanup_audio():
    """Periodic audio retention (runs at start, after each meeting and every 6 h while idle).
    Text (chunk JSON, transcript, html) is always kept; it is enough to rebuild a recap.
    1. Age: transcribed chunk WAVs are deleted AUDIO_KEEP_DAYS after the meeting, whatever the
       status (done, no_speech, recap_failed, partial, abandoned); a WAV whose transcription
       failed (no chunk JSON) is kept FAILED_AUDIO_KEEP_DAYS for a manual reprocess.
    2. Size: if all WAVs together still exceed AUDIO_MAX_GB, the oldest are deleted (failed ones
       included, age ignored) until the total is under the cap.
    A session that is still recording / waiting for a rejoin / being processed is never touched."""
    keep = datetime.timedelta(days=max(AUDIO_KEEP_DAYS, 0))
    keep_failed = datetime.timedelta(days=max(AUDIO_KEEP_DAYS, FAILED_AUDIO_KEEP_DAYS))
    total_freed, total = 0, 0
    candidates = []  # (last_activity, sess_dir, manifest, wavs) of sessions safe to clean
    for d in all_sessions():
        wavs = chunk_wavs(d)
        if not wavs:
            continue
        try:
            total += sum(os.path.getsize(w) for w in wavs)
            m = read_json(manifest_path(d), {})
            if not _audio_cleanup_eligible(d, m):
                continue
            last = _last_activity(d)
        except (OSError, ValueError):
            continue  # no/unreadable session.json: leave it alone
        candidates.append((last, d, m, wavs))
    candidates.sort(key=lambda c: c[0])  # oldest meeting first

    if AUDIO_KEEP_DAYS >= 0:
        for i, (last, d, m, wavs) in enumerate(candidates):
            age = now() - last
            if age < keep:
                continue
            old = [w for w in wavs if age >= keep_failed or os.path.exists(w[:-4] + ".json")]
            if not old:
                continue
            freed, n = _remove_wavs(old)
            total_freed += freed; total -= freed
            left = chunk_wavs(d)
            candidates[i] = (last, d, m, left)
            m["audio_deleted"] = iso(now())
            write_json(manifest_path(d), m)
            slog(d, logging.INFO, "audio deleted: %d file(s), older than %d days%s", n, AUDIO_KEEP_DAYS,
                 f"; {len(left)} untranscribed file(s) kept until {FAILED_AUDIO_KEEP_DAYS} days"
                 if left else "")

    cap = AUDIO_MAX_GB * 1e9
    if cap > 0 and total > cap:
        log.warning("audio uses %.1f GB > limit %g GB -> deleting the oldest audio", total / 1e9, AUDIO_MAX_GB)
        for last, d, m, wavs in candidates:
            if total <= cap:
                break
            batch = []
            for w in wavs:  # chunk order = oldest first inside the meeting
                if total <= cap:
                    break
                try:
                    total -= os.path.getsize(w)
                except OSError:
                    continue
                batch.append(w)
            if not batch:
                continue
            freed, n = _remove_wavs(batch)
            total_freed += freed
            m["audio_deleted"] = iso(now())
            write_json(manifest_path(d), m)
            slog(d, logging.WARNING, "audio deleted: %d file(s) (total audio over the %g GB limit)",
                 n, AUDIO_MAX_GB)
        if total > cap:
            log.warning("audio still %.1f GB: the rest belongs to meetings in progress", total / 1e9)
    if total_freed:
        log.info("audio cleanup freed %.1f GB (audio now %.1f GB)", total_freed / 1e9, max(total, 0) / 1e9)


# ---------------- background worker ----------------

_jobs = queue.Queue()
_recording = threading.Event()   # set while a meeting is open (recording OR in grace period)
_shutdown = threading.Event()    # used by tests / clean exit


def free_model_if_idle():
    if _jobs.empty() and not _recording.is_set():
        free_model()  # release ~3 GB VRAM until the next meeting


def enqueue_chunk(sess_dir, wav):
    """Transcribe this chunk only (never recap)."""
    _jobs.put(("chunk", sess_dir, wav))
    slog(sess_dir, logging.INFO, "%s closed -> transcription queued (queue=%d)",
         os.path.basename(wav), _jobs.qsize())


def worker_loop():
    """Single worker, FIFO: a meeting's 'finalize' job is queued only once the meeting
    is over for good (grace period elapsed), so it always runs after every chunk job."""
    while True:
        kind, sess_dir, arg = _jobs.get()
        try:
            if kind == "chunk":
                transcribe_chunk(sess_dir, arg)
            elif kind == "finalize":
                _queued_finalize.discard(sess_dir)
                finalize_session(sess_dir)
        except Exception:
            log.exception("worker job %s failed for %s", kind, sess_dir)
        finally:
            _jobs.task_done()
        free_model_if_idle()


def _mutex(name):
    import ctypes
    k32 = ctypes.windll.kernel32
    h = k32.CreateMutexW(None, False, name)
    return h if k32.GetLastError() != 183 else None  # ERROR_ALREADY_EXISTS


def _try_device(sess, action, ok_msg):
    """Run a device (re)open action; on failure keep the meeting open and let the next
    poll retry (never end the meeting because a device is briefly unavailable)."""
    try:
        action()
        slog(sess.dir, logging.INFO, ok_msg)
        return True
    except Exception as e:
        if time.time() - getattr(sess, "_last_fail_log", 0) > 60:  # do not flood the log
            slog(sess.dir, logging.WARNING, "could not open audio devices yet (%s) -> retrying every %ss",
                 e, POLL_SEC)
            sess._last_fail_log = time.time()
        return False


SKIPPED_TEXT = ("Đã BỎ QUA cuộc họp này: không ghi âm, không tạo biên bản (phần đã ghi, nếu có, đã bị "
                "xóa).\n\nCuộc họp sau sẽ được ghi bình thường.")


CONSENT_TEXT = ("Bạn đang trong một cuộc họp / cuộc gọi Teams.\n"
                "Có GHI ÂM và TÓM TẮT cuộc họp này không?\n\n"
                "Không ghi: xóa phần vừa ghi, không tạo biên bản.\n"
                "Không trả lời (hoặc đóng thông báo) = tự động ghi âm.")


def consent_key(sess):
    return "consent:" + sess.stamp


def ask_consent(sess):
    """Ask once the call has lasted CONSENT_DELAY_SEC (non-blocking). Recording already runs
    from the start; "No" writes a skip flag bound to THIS meeting, handled by the watch loop.
    No answer / closed card = keep recording. The card is closed when the call ends."""
    sess.consent_asked = True
    if not ASK_CONSENT:
        return
    stamp = sess.stamp

    def _no():
        try:
            with open(SKIP_FLAG, "w", encoding="utf-8") as f:
                f.write("stamp:" + stamp)
        except OSError:
            log.exception("could not write skip flag")
    slog(sess.dir, logging.INFO, "asking the user whether to record this meeting (%ds)", CONSENT_TIMEOUT_SEC)
    popup(CONSENT_TEXT, 0x04 | 0x20, on_no=_no, defer=False, default_yes=True,
          timeout_ms=CONSENT_TIMEOUT_SEC * 1000, key=consent_key(sess), labels=("Có, ghi âm", "Không ghi"))


def log_meeting_event(stamp, status, note=""):
    """Meetings whose folder is deleted (skipped, too short) still get a line in the list."""
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(os.path.join(DATA_DIR, "meetings_index.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps({"stamp": stamp, "status": status, "note": note,
                                "at": iso(now())}, ensure_ascii=False) + "\n")
    except OSError:
        pass
    write_meeting_list()


STATUS_VI = {
    "done": ("Có biên bản", "ok"),
    "partial": ("Có biên bản (một vài đoạn bị lỗi chép lời)", "warn"),
    "no_speech": ("Không có lời nói – không tạo biên bản", "muted"),
    "no_audio": ("Không thu được âm thanh – kiểm tra mic/loa", "bad"),
    "processing": ("Đang tạo biên bản…", "muted"),
    "recording": ("Đang ghi âm…", "muted"),
    "paused": ("Đang chờ (vừa rời Teams)…", "muted"),
    "skipped": ("Đã bỏ qua theo yêu cầu – không ghi", "muted"),
    "short": ("Cuộc gọi dưới 1 phút – không ghi", "muted"),
}


def _next_retry_text(d, m):
    if m.get("gave_up"):
        return f"Đã thử {RECAP_RETRY_DAYS} ngày, không tạo được – bấm đúp \"Tao lai bien ban loi\" trên Desktop"
    try:
        last = datetime.datetime.fromisoformat(m.get("finalized") or "")
        age = now() - _last_activity(d)
        nxt = last + (datetime.timedelta(hours=24) if age >= datetime.timedelta(days=RECAP_HOURLY_DAYS)
                      else datetime.timedelta(seconds=RECAP_RETRY_SEC))
        return f"Chưa tạo được biên bản (Claude lỗi) – sẽ tự thử lại khoảng {nxt:%H:%M %d/%m}"
    except (ValueError, OSError):
        return "Chưa tạo được biên bản (Claude lỗi) – sẽ tự thử lại"


def meeting_list_path():
    return os.path.join(OUT_DIR, "Danh sach cuoc hop.html")


def write_meeting_list(days=60):
    """OUT_DIR\\Danh sach cuoc hop.html: every detected meeting of the last `days` days with a
    plain Vietnamese status, so "no recap appeared" always has a visible reason."""
    import html as H
    rows = []
    cutoff = now() - datetime.timedelta(days=days)
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        try:
            started = datetime.datetime.fromisoformat(m["started"])
        except (KeyError, ValueError):
            continue
        if started < cutoff or m.get("status") == "discarded":
            continue
        st = m.get("status", "")
        text, cls = STATUS_VI.get(st, (st, "muted"))
        if st == "recap_failed":
            text, cls = _next_retry_text(d, m), "bad"
        dur = f"{max(1, round(m['duration'] / 60))} phút" if m.get("duration") else ""
        rows.append((started, m.get("title") or "", dur, text, cls, m.get("html")))
    try:
        with open(os.path.join(DATA_DIR, "meetings_index.jsonl"), encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                    started = datetime.datetime.strptime(e["stamp"], "%Y-%m-%d_%H%M%S")
                except (ValueError, KeyError):
                    continue
                if started >= cutoff:
                    text, cls = STATUS_VI.get(e.get("status"), (e.get("status"), "muted"))
                    rows.append((started, e.get("note", ""), "", text, cls, None))
    except OSError:
        pass
    rows.sort(key=lambda r: r[0], reverse=True)
    body = []
    for started, title, dur, text, cls, html_file in rows:
        link = (f'<a href="{H.escape(pathlib_uri(html_file))}">Mở biên bản</a>'
                if html_file and os.path.exists(html_file) else "")
        body.append(f"<tr><td>{started:%d/%m/%Y %H:%M}</td><td>{H.escape(title)}</td><td>{dur}</td>"
                    f'<td class="{cls}">{H.escape(text)}</td><td>{link}</td></tr>')
    page = f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8">
<title>Danh sách cuộc họp</title><style>
body{{font-family:"Segoe UI",Arial,sans-serif;max-width:1000px;margin:24px auto;padding:0 16px;color:#1f2328}}
h1{{font-size:22px;color:#0f6e56}} table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid #d0d7de;padding:7px 9px;text-align:left;vertical-align:top}}
th{{background:#e1f5ee}} .ok{{color:#0f6e56}} .warn{{color:#9a6700}} .bad{{color:#cf222e;font-weight:600}}
.muted{{color:#57606a}} .meta{{color:#57606a;font-size:13px}}</style></head><body>
<h1>Danh sách cuộc họp ({days} ngày gần nhất)</h1>
<p class="meta">Cập nhật lúc {now():%H:%M %d/%m/%Y}. Cuộc họp mới nhất ở trên cùng.</p>
<table><tr><th>Thời gian</th><th>Chủ đề</th><th>Thời lượng</th><th>Trạng thái</th><th></th></tr>
{"".join(body) or '<tr><td colspan="5" class="muted">Chưa có cuộc họp nào.</td></tr>'}
</table></body></html>"""
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        tmp = meeting_list_path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(page)
        os.replace(tmp, meeting_list_path())
    except OSError as e:
        log.warning("could not write the meeting list: %s", e)


def pathlib_uri(p):
    import pathlib
    return pathlib.Path(p).as_uri()


def skip_session(sess, quiet=False):
    """User asked not to record this meeting: stop and delete everything recorded so far."""
    close_popup(consent_key(sess))
    sess.on_chunk = None  # the last chunks must not be queued for transcription
    try:
        sess._close_part()
    finally:
        _recording.clear()
        sess.discard()
    log.info("meeting %s skipped by the user: recording stopped and deleted", sess.stamp)
    log_meeting_event(sess.stamp, "skipped")
    if not quiet:
        popup(SKIPPED_TEXT, 0x40, defer=False)


def skip_current_part(sess):
    """Skip requested while the open meeting has several parts (a call joined within the grace
    period was merged into it): delete only the CURRENT part and keep / finalize the earlier
    ones, so a private call never takes the previous meeting down with it."""
    m = read_json(manifest_path(sess.dir), {})
    parts = m.get("parts") or [{"start_idx": 1, "offset": 0}]
    first_idx = parts[-1]["start_idx"]
    cut = sess.part_started or now()
    sess.on_chunk = None
    sess._close_part(cut)
    for f in glob.glob(os.path.join(sess.dir, "chunk_*")):
        idx, _kind = parse_chunk(os.path.splitext(f)[0] + ".wav")
        if idx is not None and idx >= first_idx:
            try:
                os.remove(f)
            except OSError:
                pass
    m = read_json(manifest_path(sess.dir), {})
    m["parts"] = [p for p in (m.get("parts") or []) if p["start_idx"] < first_idx] or parts[:1]
    write_json(manifest_path(sess.dir), m)
    sess._gap_from, sess._gap_reason = cut, "skipped"  # the meeting ends where the skipped part began
    slog(sess.dir, logging.INFO, "skip requested: only the current part (from %s) deleted, the earlier "
         "meeting is kept", f"{cut:%H:%M:%S}")
    end_session(sess)
    popup("Đã BỎ QUA cuộc gọi hiện tại (không ghi, không tạo biên bản).\n\n"
          "Cuộc họp trước đó vẫn được giữ và sẽ có biên bản như bình thường.", 0x40, defer=False)


REJOIN_TEXT = ("Bạn vừa quay lại Teams sau {sec} giây.\n"
               "Đây là CÙNG cuộc họp lúc nãy (rớt mạng, vào lại) hay một cuộc họp KHÁC?\n\n"
               "Không trả lời = cùng cuộc họp (ghi tiếp vào cùng biên bản).")
_user_actions = queue.Queue()   # answers from notification cards, handled by the watch loop


def ask_rejoin(sess, away_sec):
    """Teams came back during the grace period: by default the SAME meeting continues (network
    drop). Ask, because it may be a different call (back-to-back, a 1:1 right after)."""
    stamp = sess.stamp
    slog(sess.dir, logging.INFO, "asking whether this is the same meeting (away %ds)", away_sec)
    popup(REJOIN_TEXT.format(sec=int(away_sec)), 0x04 | 0x20, defer=False, default_yes=True,
          on_no=lambda: _user_actions.put(("split", stamp)), timeout_ms=CONSENT_TIMEOUT_SEC * 1000,
          key="rejoin:" + stamp, labels=("Cùng cuộc họp", "Cuộc họp khác"))


def split_off_current_part(old):
    """The user said the call after the rejoin is a DIFFERENT meeting: move the current part
    into a new meeting (chunks renumbered from 001, re-transcribed), finalize the old meeting
    ending where that part began, keep recording into the new one and ask for its consent."""
    m = read_json(manifest_path(old.dir), {})
    parts = m.get("parts") or [{"start_idx": 1, "offset": 0}]
    if len(parts) < 2:
        return old
    first_idx, cut = parts[-1]["start_idx"], old.part_started or now()
    old.on_chunk = None
    old._close_part()
    new = Session.__new__(Session)
    new._init_state(enqueue_chunk)
    new.started, new.stamp = cut, cut.strftime("%Y-%m-%d_%H%M%S")
    new.dir = os.path.join(day_dir(DATA_DIR, cut), new.stamp)
    os.makedirs(new.dir, exist_ok=True)
    moved, dur = [], 0.0
    for f in sorted(glob.glob(os.path.join(old.dir, "chunk_*"))):
        idx, kind = parse_chunk(os.path.splitext(f)[0] + ".wav")
        if idx is None or idx < first_idx:
            continue
        if f.endswith(".wav"):
            dst = chunk_path(new.dir, idx - first_idx + 1, kind)
            shutil.move(f, dst)
            moved.append(dst)
            if kind == "mic":
                dur += wav_duration(dst)
        else:  # transcripts carry the old meeting's timestamps: re-transcribe in the new one
            try:
                os.remove(f)
            except OSError:
                pass
    new.recorded, new.paused_at = dur, None
    write_json(manifest_path(new.dir), {
        "stamp": new.stamp, "started": iso(cut), "status": "recording", "chunk_sec": CHUNK_SEC,
        "model": MODEL, "language": LANGUAGE, "parts": [{"start_idx": 1, "offset": 0}],
        "recorded_sec": round(dur), "split_from": old.stamp})
    m = read_json(manifest_path(old.dir), {})
    m["parts"] = [p for p in m.get("parts") or [] if p["start_idx"] < first_idx] or parts[:1]
    end_at = cut
    gaps = m.get("gaps") or []
    if gaps and gaps[-1].get("to") == iso(cut):  # the drop before the rejoin = the real end of A
        end_at = datetime.datetime.fromisoformat(gaps[-1]["from"])
        m["gaps"] = gaps[:-1]
    write_json(manifest_path(old.dir), m)
    old._gap_from, old._gap_reason = end_at, "teams_dropped"
    slog(old.dir, logging.INFO, "user: the call after the rejoin is another meeting -> split off as %s", new.stamp)
    end_session(old)
    _recording.set()
    try:
        new._reopen()          # keeps recording (chunk numbers continue after the moved ones)
    except Exception as e:     # devices busy: 'broken' state, retried every poll by the loop
        slog(new.dir, logging.WARNING, "could not reopen devices after the split: %s", e)
    for w in moved:
        enqueue_chunk(new.dir, w)
    slog(new.dir, logging.INFO, "meeting split off from %s (started %s) -> recording", old.stamp, f"{cut:%H:%M:%S}")
    new.consent_asked = False
    new.consent_due = 0        # ask right away: the user is already looking at the screen
    return new


def read_skip_flag():
    """(target, age_sec) of a pending skip request, or (None, 0). target = "next" for the
    Desktop shortcut, or the stamp of the meeting the user answered "No" for."""
    try:
        with open(SKIP_FLAG, encoding="utf-8", errors="replace") as f:
            txt = f.read().strip()
        age = time.time() - os.path.getmtime(SKIP_FLAG)
    except OSError:
        return None, 0
    return (txt[6:].strip() if txt.startswith("stamp:") else "next"), age


def remove_skip_flag():
    try:
        os.remove(SKIP_FLAG)
    except OSError:
        pass


def disk_free_gb():
    try:
        return shutil.disk_usage(BASE_DIR).free / 1e9
    except OSError:
        return 1e9


def record_mute(sess, final=False):
    """Move the MuteWatcher's muted intervals into session.json["muted"] (main thread only).
    final=True closes an interval still open (meeting over)."""
    if _mute_watcher is None:
        return
    closed, since = _mute_watcher.take()
    if final and since is not None:
        closed.append((since, now()))
    cands = sorted(_mute_watcher.candidates - getattr(sess, "_mute_cands", set()))
    if cands:
        sess._mute_cands = getattr(sess, "_mute_cands", set()) | set(cands)
        slog(sess.dir, logging.INFO, "Teams buttons mentioning mute/mic: %s", " || ".join(cands))
    label = _mute_watcher.label
    if label and label != getattr(sess, "_mute_label", None):
        sess._mute_label = label
        slog(sess.dir, logging.INFO, "Teams mic button found: %r", label)
    if since is not None and not getattr(sess, "_mute_open", False):
        slog(sess.dir, logging.INFO, "Teams mic muted -> \"Tôi\" speech from now on is dropped")
    elif since is None and getattr(sess, "_mute_open", False):
        slog(sess.dir, logging.INFO, "Teams mic unmuted")
    sess._mute_open = since is not None and not final
    if closed:
        m = read_json(manifest_path(sess.dir), {})
        m.setdefault("muted", []).extend({"from": iso(a), "to": iso(b)} for a, b in closed)
        write_json(manifest_path(sess.dir), m)


def check_silent_tracks(sess):
    """Teams' own meters show sound on a flow while our track of that flow has heard nothing
    for WRONG_DEVICE_POLLS polls in a row: we are recording the wrong device -> tell the user
    during the meeting (after the device-following logic had its chance)."""
    try:
        eps = teams_endpoints()
    except Exception:
        return
    tracks = {t.kind: t for t in sess.tracks}
    for flow, kind in ((0, "speaker"), (1, "mic")):
        t = tracks.get(kind)
        if t is None or getattr(t, "heard_sound", True):
            sess.wrong_device[kind] = 0
            continue
        teams_peak = max((pk for _n, pk in (eps.get(flow) or {}).values()), default=0.0)
        if teams_peak > 0.05:
            sess.wrong_device[kind] += 1
            if sess.wrong_device[kind] >= WRONG_DEVICE_POLLS:
                sess.warn_user(f"{kind}_silent", f"Teams peak {teams_peak:.2f}, track {t.name_} silent")


def end_session(sess):
    """Meeting over for good: finalize (or discard a too-short call)."""
    close_popup(consent_key(sess))
    close_popup("rejoin:" + sess.stamp)
    try:
        record_mute(sess, final=True)
    except Exception:
        log.exception("could not save muted intervals")
    rec = sess.finish()
    _recording.clear()
    if rec >= MIN_MEETING_SEC:
        slog(sess.dir, logging.INFO, "meeting over (recorded %.0fs) -> finalize queued", rec)
        _jobs.put(("finalize", sess.dir, None))
    else:
        log.info("call too short (%.0fs), discarded %s", rec, sess.stamp)
        log_meeting_event(sess.stamp, "short")
        sess.discard()
        free_model_if_idle()


def watch():
    if not _mutex("Global\\TeamsMeetingRecorder"):
        log.info("another watcher is running, exit"); return
    log.info("watcher started (model=%s, lang=%s, chunk=%ss, end_grace=%ss, out=%s, data=%s)",
             MODEL, LANGUAGE, CHUNK_SEC, END_GRACE_SEC, OUT_DIR, DATA_DIR)
    threading.Thread(target=worker_loop, daemon=True, name="worker").start()
    global _mute_watcher
    if DROP_MUTED and _mute_watcher is None:
        _mute_watcher = MuteWatcher()
        _mute_watcher.start()
    if not (os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or _user_env("CLAUDE_CODE_OAUTH_TOKEN")):
        log.warning("CLAUDE_CODE_OAUTH_TOKEN not set: the normal Claude login expires after a few days, "
                    "then recaps fail. Run CAI_DAT.cmd (token step) or: claude setup-token + setx.")
    try:
        write_meeting_list()
    except Exception:
        log.exception("meeting list failed")
    sess = None
    for d in pending_sessions():
        m = read_json(manifest_path(d), {})
        recent = (now() - _last_activity(d)).total_seconds() < END_GRACE_SEC
        if sess is None and m.get("status") in ("recording", "paused") and recent:
            try:  # restarted in the middle of a meeting: keep it open for a rejoin
                sess = Session(on_chunk=enqueue_chunk, existing_dir=d)
                _recording.set()
                for w in chunk_wavs(d):
                    if not os.path.exists(os.path.splitext(w)[0] + ".json"):
                        _jobs.put(("chunk", d, w))
                continue
            except Exception:
                log.exception("could not adopt %s", d)
                sess = None
        log.info("finish unfinished session %s", d)
        _jobs.put(("finalize", d, None))
    on_cnt = off_cnt = 0
    last_beat = last_clean = loop_errors = 0
    last_retry = time.time()  # pending sessions were just queued above
    last_token_check = None
    watching_since = time.time()
    health_due = max(watching_since + HEALTH_FIRST_DELAY_SEC,
                     float((read_json(HEALTH_FILE, {}) or {}).get("next_due", 0)))
    health_thread = None
    last_teams_note = 0.0
    last_poll = time.time()
    silence_block = skip_block = start_warned = disk_warned = continuing = False
    block_since = continuing_since = 0.0
    was_blocked = False
    last_disk = 0
    start_fails = 0
    last_active = now()
    while not _shutdown.is_set():
        t = time.time()
        if t - last_poll > SLEEP_DETECT_SEC and sess is not None and sess.paused_at is None:
            # Woke up from sleep/hibernate (lid closed). Nothing was recorded meanwhile: close
            # the part AT the moment the computer slept, so the duration is not inflated by the
            # sleep and the grace period counts from then (a long sleep ends the meeting there
            # instead of merging it with the next one).
            slept = datetime.datetime.fromtimestamp(last_poll)
            try:
                sess.pause(at=slept, reason="sleep")
                slog(sess.dir, logging.WARNING, "computer was asleep %s -> %s: recording paused at %s",
                     f"{slept:%H:%M:%S}", f"{now():%H:%M:%S}", f"{slept:%H:%M:%S}")
            except Exception:
                log.exception("pause after sleep failed")
            on_cnt = off_cnt = 0
        last_poll = t
        if t - last_beat > 1800:  # heartbeat every 30 min
            state = ("idle" if sess is None else "paused" if sess.paused_at
                     else "broken (retrying devices)" if sess.pa is None else "recording")
            log.info("alive (state=%s, queued jobs=%d)", state, _jobs.qsize())
            last_beat = t
        if t - last_clean > 6 * 3600 and sess is None:
            try:
                cleanup_audio()
            except Exception:
                log.exception("cleanup failed")
            last_clean = t
        if os.path.exists(RETRY_FLAG):
            try:
                os.remove(RETRY_FLAG)
                requeue_failed_recaps("requested by the user")
            except Exception:
                log.exception("retry request failed")
        if t - last_retry > RECAP_RETRY_SEC and sess is None and _jobs.unfinished_tasks == 0:
            try:
                retry_failed_recaps()
            except Exception:
                log.exception("recap retry failed")
            last_retry = t
        if datetime.date.today() != last_token_check and sess is None:  # once a day
            try:
                check_token_expiry()
            except Exception:
                log.exception("token expiry check failed")
            last_token_check = datetime.date.today()
        if t - last_teams_note > 3600:
            note_teams_running()
            last_teams_note = t
        if t >= health_due and sess is None and not (health_thread and health_thread.is_alive()):
            health_due = t + HEALTH_EVERY_SEC  # replaced by the thread's own schedule

            def _health():
                nonlocal health_due
                try:
                    delay = run_health_check(watching_since)
                except Exception:
                    log.exception("health check failed")
                    delay = HEALTH_EVERY_SEC
                health_due = time.time() + delay
                st = read_json(HEALTH_FILE, {}) or {}
                st["next_due"] = health_due
                try:
                    write_json(HEALTH_FILE, st)
                except OSError:
                    pass
            health_thread = threading.Thread(target=_health, daemon=True, name="health")
            health_thread.start()
        try:
            active = in_teams_call()
            (_teams_call.set if active else _teams_call.clear)()
            if sess is not None:
                try:
                    track_teams_windows(sess)  # diagnostics only: must never end a meeting
                except Exception as e:
                    log.warning("Teams window tracking failed: %s", e)
            while not _user_actions.empty():
                act, stamp = _user_actions.get_nowait()
                if act == "split" and sess is not None and sess.stamp == stamp and sess.paused_at is None:
                    sess = split_off_current_part(sess)
                    on_cnt = off_cnt = 0
            target, flag_age = read_skip_flag() if os.path.exists(SKIP_FLAG) else (None, 0)
            if target is None:
                pass
            elif skip_block:                                   # double click right after a skip
                remove_skip_flag()
            elif target != "next":                             # "No" answered for one meeting
                remove_skip_flag()
                if sess is not None and sess.stamp == target:
                    slog(sess.dir, logging.INFO, "user answered No -> meeting not recorded")
                    skip_session(sess, quiet=True)
                    sess, on_cnt, off_cnt, skip_block = None, 0, 0, True
            elif sess is not None and sess.paused_at is None and off_cnt == 0:  # in the call now
                remove_skip_flag()
                if len(read_json(manifest_path(sess.dir), {}).get("parts") or []) > 1:
                    skip_current_part(sess)                    # merged call: keep the earlier meeting
                else:
                    skip_session(sess)
                sess, on_cnt, off_cnt, skip_block = None, 0, 0, True
            elif sess is not None:
                # Already left this meeting (waiting for a rejoin): the user is preparing for the
                # NEXT one. Keep this meeting (finalized normally), skip the next one.
                slog(sess.dir, logging.INFO, "skip requested after leaving -> this meeting is kept, "
                     "the next one will be skipped")
                end_session(sess)
                sess, on_cnt, off_cnt = None, 0, 0
                try:
                    os.utime(SKIP_FLAG, None)                  # the 5-min window starts now
                except OSError:
                    pass
            elif flag_age > SKIP_FLAG_MAX_AGE:
                remove_skip_flag()                             # stale request, no meeting came
            elif active:                                       # next meeting starts: never record it
                remove_skip_flag()
                log.info("meeting skipped before recording (skip requested %.0fs earlier)", flag_age)
                log_meeting_event(f"{now():%Y-%m-%d_%H%M%S}", "skipped")  # also: not a "missed" call
                popup(SKIPPED_TEXT, 0x40, defer=False)
                on_cnt, skip_block = 0, True
            blocked = skip_block or silence_block
            if blocked and not was_blocked:
                block_since = t
            was_blocked = blocked
            if blocked and t - block_since > BLOCK_MAX_SEC:
                log.info("no new meeting allowed for %d h (Teams never released audio) -> watching again",
                         BLOCK_MAX_SEC // 3600)
                skip_block = silence_block = False
            if continuing and t - continuing_since > 30:
                continuing = False  # the 4-h follow-up did not start right away: next one is new
            if sess is None and skip_block:                    # skipped: wait until Teams hangs up
                if not active:
                    skip_block = False
                on_cnt = 0
            elif sess is None and silence_block:               # ended by silence, Teams still open
                # Do not start a new meeting from a stuck/forgotten Teams call; only when Teams
                # releases audio once, or someone is actually heard through Teams again.
                if not active:
                    silence_block = False
                elif teams_output_peak() > 0.02:
                    silence_block = False
                    log.info("sound in Teams again after the silence -> watching for a new meeting")
                on_cnt = 0
            elif sess is None:                                   # idle
                on_cnt = on_cnt + 1 if active else 0
                if not active:
                    start_fails, start_warned, disk_warned = 0, False, False
                    continuing = False  # Teams released audio: whatever comes next is a new meeting
                if on_cnt >= START_AFTER_POLLS and disk_free_gb() < DISK_STOP_GB:
                    cleanup_audio()
                    if disk_free_gb() < DISK_STOP_GB:
                        if not disk_warned:
                            disk_warned = True
                            log.warning("disk full (%.2f GB free): meeting not recorded", disk_free_gb())
                            popup(WARN_TEXT["disk_no_start"], 0x30, defer=False)
                        on_cnt = 0
                if on_cnt >= START_AFTER_POLLS:
                    try:
                        sess = Session(on_chunk=enqueue_chunk)
                    except Exception as e:
                        start_fails += 1
                        if start_fails == 1 or start_fails % 20 == 0:
                            log.warning("in a Teams call but recording cannot start (%d tries): %s", start_fails, e)
                        if start_fails >= START_FAIL_POPUP and not start_warned:
                            start_warned = True
                            popup(WARN_TEXT["cannot_start"], 0x30, defer=False)
                        sess = None  # retried next poll; _recording stays clear
                    else:
                        _recording.set()
                        sess.start(); on_cnt = off_cnt = 0
                        slog(sess.dir, logging.INFO, "meeting detected -> recording")
                        if continuing:
                            continuing = False  # follow-up of a 4-h meeting: already answered
                            sess.consent_asked = True
                        else:  # asked after CONSENT_DELAY_SEC: rings / 20-s calls never ask
                            sess.consent_due = time.time() + CONSENT_DELAY_SEC
                            sess.consent_asked = False
            elif sess.paused_at is None:                       # recording (or broken)
                off_cnt = 0 if active else off_cnt + 1
                if active:
                    last_active = now()
                if off_cnt >= STOP_AFTER_POLLS:
                    # audio after the last poll with Teams in the call is not part of the meeting
                    at = max(last_active, sess.part_started) if sess.part_started else last_active
                    sess.pause(at=min(at, now())); on_cnt = 0
                    slog(sess.dir, logging.INFO,
                         "Teams audio released -> recording paused, meeting kept open %ds for a rejoin",
                         END_GRACE_SEC)
                elif (now() - sess.started).total_seconds() >= MAX_MEETING_SEC:
                    slog(sess.dir, logging.WARNING, "meeting reached %d h -> closed here; recording "
                         "continues as a new meeting", MAX_MEETING_SEC // 3600)
                    end_session(sess)
                    sess, on_cnt, off_cnt = None, START_AFTER_POLLS - 1, 0  # next poll starts the follow-up
                    continuing, continuing_since = True, time.time()
                elif sess.last_sound() and time.time() - sess.last_sound() >= SILENCE_END_SEC:
                    quiet_from = datetime.datetime.fromtimestamp(sess.last_sound())
                    slog(sess.dir, logging.WARNING, "no sound at all since %s (%d min) -> meeting ended "
                         "(Teams call stuck or forgotten?)", f"{quiet_from:%H:%M:%S}", SILENCE_END_SEC // 60)
                    sess.pause(at=quiet_from)
                    end_session(sess)
                    sess, on_cnt, off_cnt, silence_block = None, 0, 0, True
                elif sess.pa is None:                          # devices lost earlier: retry
                    sess.broken_since = sess.broken_since or time.time()
                    if time.time() - sess.broken_since > BROKEN_POPUP_SEC:
                        sess.warn_user("broken")
                    _try_device(sess, sess.retry_open, "audio devices back -> recording continues")
                elif sess.tracks_dead():
                    slog(sess.dir, logging.WARNING, "audio track stopped (device error) -> reopening devices")
                    _try_device(sess, lambda: sess.switch("device_error"),
                                "devices reopened -> recording continues")
                elif sess.devices_changed():
                    slog(sess.dir, logging.WARNING, "Windows default speaker/mic changed -> switching devices")
                    _try_device(sess, lambda: sess.switch("device_changed"),
                                "switched to the new devices -> recording continues")
            else:                                              # paused (grace period)
                on_cnt = on_cnt + 1 if active else 0
                if on_cnt >= START_AFTER_POLLS:
                    away = (now() - sess.paused_at).total_seconds()
                    if _try_device(sess, sess.resume, "Teams back -> recording resumed in the same meeting"):
                        on_cnt = off_cnt = 0
                        if ASK_CONSENT:
                            ask_rejoin(sess, away)
                    else:  # Teams is back but the devices cannot be reopened
                        sess.broken_since = sess.broken_since or time.time()
                        if time.time() - sess.broken_since > BROKEN_POPUP_SEC:
                            sess.warn_user("broken")
                # evaluated even while Teams is back but resuming keeps failing: never stuck
                if sess.paused_at is not None and \
                        (now() - sess.paused_at).total_seconds() >= END_GRACE_SEC:
                    end_session(sess)
                    sess, on_cnt = None, 0
                    last_clean = 0  # check the audio size cap right after each meeting
            if sess is not None:
                record_mute(sess)
            if sess is not None and sess.paused_at is None and not getattr(sess, "consent_asked", True) \
                    and active and time.time() >= getattr(sess, "consent_due", 0):
                ask_consent(sess)
            if sess is not None and sess.paused_at is not None and not getattr(sess, "_consent_closed", False):
                sess._consent_closed = True
                close_popup(consent_key(sess))  # call over: an unanswered question is moot
            if sess is not None and sess.pa is not None and sess.paused_at is None:
                check_silent_tracks(sess)
                if t - last_disk > 60:                         # free space, once a minute
                    last_disk = t
                    free = disk_free_gb()
                    if free < DISK_WARN_GB:
                        cleanup_audio()
                        free = disk_free_gb()
                    if free < DISK_STOP_GB:
                        slog(sess.dir, logging.ERROR, "disk full (%.2f GB free) -> recording stopped", free)
                        sess.warn_user("disk_full")
                        end_session(sess)
                        sess, on_cnt, off_cnt, skip_block = None, 0, 0, True
                    elif free < DISK_WARN_GB:
                        sess.warn_user("disk_low", f"{free:.1f} GB free")
            loop_errors = 0
        except Exception:
            loop_errors += 1
            log.exception("watch loop error (%d in a row)", loop_errors)
            # A transient error (file locked by antivirus, COM hiccup) must not cut the meeting in
            # two: keep the session and try again next poll. Only a persistent error ends it.
            if sess is not None and loop_errors >= MAX_LOOP_ERRORS:
                slog(sess.dir, logging.ERROR, "%d errors in a row -> ending the meeting", loop_errors)
                try:
                    end_session(sess)
                except Exception:
                    log.exception("could not end session cleanly")
                _recording.clear()
                sess, on_cnt, off_cnt, loop_errors = None, 0, 0, 0
        _shutdown.wait(POLL_SEC)


def supervise(argv):
    """Keep the watcher alive: run it as a child process, restart it if it dies.
    Used by the scheduled task / Run key so a crash is fixed in seconds, not minutes."""
    import subprocess
    if not _mutex("Global\\TeamsMeetingRecorderSupervisor"):
        log.info("another supervisor is running, exit"); return
    child = ["meeting_recorder.py"] + [a for a in argv[1:] if a != "--supervise"]
    log.info("supervisor started (pid=%s)", os.getpid())
    fast_fails = 0
    while not _shutdown.is_set():
        t0 = time.time()
        try:
            p = subprocess.Popen([sys.executable, "-c", runpy_code(child)], cwd=_SCRIPT_DIR,
                                 creationflags=CREATE_NO_WINDOW)
            rc = p.wait()
        except Exception as e:
            log.error("supervisor could not start watcher: %s", e); rc = None
        ran = time.time() - t0
        fast_fails = fast_fails + 1 if ran < 120 else 0
        delay = 10 if fast_fails < 3 else 60  # back off only if it keeps dying right away
        log.warning("watcher exited (rc=%s after %.0fs) -> restart in %ds", rc, ran, delay)
        _shutdown.wait(delay)


def test(seconds):
    """Same pipeline as a real meeting: chunks are transcribed by the worker while
    recording; the recap starts only after recording stops and every chunk is done."""
    threading.Thread(target=worker_loop, daemon=True, name="worker").start()
    print(f"Recording {seconds}s (chunk = {CHUNK_SEC}s) ... speak or play audio")
    try:
        s = Session(on_chunk=enqueue_chunk)
    except RuntimeError as e:
        log.error("test: %s", e)
        print(f"\nERROR: {e}.\n"
              "Security software (e.g. Kaspersky) blocks Python from opening the microphone/speakers\n"
              "when it is started from a .cmd/.bat file. The background recorder (Task Scheduler) is\n"
              "not affected. To test exactly like the background mode run:  scripts\\selftest.cmd\n"
              "Permanent fix: ask IT to allow .venv\\Scripts\\python.exe and pythonw.exe.")
        sys.exit(2)
    _recording.set(); s.start()
    t_end = time.time() + seconds
    last_print = 0
    while time.time() < t_end:
        time.sleep(min(POLL_SEC, max(0, t_end - time.time())))
        # same device handling as a real meeting (plug/unplug a headset to test it)
        if s.pa is None:
            _try_device(s, s.retry_open, "audio devices back -> recording continues")
        elif s.tracks_dead():
            slog(s.dir, logging.WARNING, "audio track stopped (device error) -> reopening devices")
            _try_device(s, lambda: s.switch("device_error"), "devices reopened -> recording continues")
        elif s.devices_changed():
            slog(s.dir, logging.WARNING, "Windows default speaker/mic changed -> switching devices")
            _try_device(s, lambda: s.switch("device_changed"), "switched to the new devices -> recording continues")
        if time.time() - last_print >= 5:
            done = len(glob.glob(os.path.join(s.dir, "chunk_*.json")))
            print(f"  {int(t_end - time.time()):>5}s left | chunks transcribed so far: {done}")
            last_print = time.time()
    s.finish(); _recording.clear()
    print("Recording stopped -> finishing the last chunk, then Claude recap ...")
    _jobs.put(("finalize", s.dir, None))
    _jobs.join()
    m = read_json(manifest_path(s.dir), {})
    print("Status:", m.get("status"), "| HTML:", m.get("html"))
    print("Data:", s.dir)


def recap_standalone(md_path):
    """Recap for a transcript .md that is not inside a session folder (e.g. old version)."""
    with open(md_path, encoding="utf-8") as f:
        text = f.read()
    recap = make_recap(text)
    if recap is None:
        return None
    folder, name = os.path.split(md_path)
    out = os.path.join(folder, os.path.splitext(name.replace("Meeting_", "Recap_", 1))[0] + ".html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(to_html(recap, "Biên bản", os.path.basename(md_path), text, folder))
    return out


def main(argv):
    for stream in (sys.stdout, sys.stderr):  # None under pythonw; cmd consoles cannot print everything
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    argv = list(argv)
    if "--supervise" in argv:
        supervise(argv); return
    if "--chunk-min" in argv:  # already applied to CHUNK_SEC at import time
        i = argv.index("--chunk-min")
        del argv[i:i + 2]
    if len(argv) >= 3 and argv[1] == "--test":
        test(int(argv[2]))
    elif len(argv) >= 3 and argv[1] in ("--process", "--recap"):
        target = os.path.abspath(argv[2])
        if os.path.isfile(target) and os.path.exists(manifest_path(os.path.dirname(target))):
            target = os.path.dirname(target)  # transcript.md inside a session folder
        if os.path.isdir(target):
            print(finalize_session(target, force=True))
        else:
            print(recap_standalone(target))
    elif len(argv) >= 2 and argv[1] == "--download":
        get_model(); print("model ready")
    elif len(argv) >= 2 and argv[1] in ("-h", "--help"):
        print(__doc__)
    else:
        watch()


if __name__ == "__main__":
    main(sys.argv)
