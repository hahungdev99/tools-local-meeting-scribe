"""Auto meeting recorder for Microsoft Teams.

- Detects a Teams call via Windows Core Audio sessions (works even when muted),
  with the microphone consent registry as a fallback.
- Records 2 tracks locally: speakers (loopback = other people) and mic (= you),
  split into CHUNK_SEC files (default 10 min) with no gap between files.
- A background worker transcribes each finished chunk with faster-whisper while
  the meeting is still going. A failed chunk is retried; it never loses the rest.
- When the meeting ends, the chunk transcripts are merged, Claude Code (claude -p)
  writes the recap, and ONE html file is written to OUT_DIR\\YYYY\\MM\\DD\\.
- Everything else (audio chunks, per-chunk JSON, transcript.md, session.json,
  session.log) lives in DATA_DIR\\YYYY\\MM\\DD\\<stamp>\\; daily logs in
  LOG_DIR\\YYYY\\MM\\. Unfinished meetings are resumed automatically on start.

Usage:
  pythonw meeting_recorder.py                 # run in background (watch Teams)
  python  meeting_recorder.py --test 20       # record 20s now, then process
  python  meeting_recorder.py --download      # download the Whisper model once
  python  meeting_recorder.py --process DIR   # (re)process a session folder:
                                              #   retry failed chunks + recap + html
  python  meeting_recorder.py --recap X.md    # recap for a standalone transcript
  Any mode accepts  --chunk-min N  (chunk length in minutes, e.g. 2, 10, 20).

Configuration: edit the block below, or set environment variables
(MR_HOME, MR_OUT_DIR, MR_LANG, MR_MODEL, MR_CHUNK_MIN, MR_AUDIO_KEEP_DAYS).
"""
import os, sys, re, time, glob, json, wave, queue, shutil, logging, threading
import datetime, traceback, winreg

# ---------------- config ----------------
HOME = os.path.expanduser("~")
try:
    _SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:  # e.g. exec() without __file__
    _SCRIPT_DIR = os.getcwd()
BASE_DIR = os.environ.get("MR_HOME", _SCRIPT_DIR)
OUT_DIR = os.environ.get("MR_OUT_DIR", os.path.join(HOME, "Documents", "MeetingNotes"))  # only .html
DATA_DIR = os.path.join(BASE_DIR, "data")   # audio chunks, transcripts, session logs
LOG_DIR = os.path.join(BASE_DIR, "logs")    # daily app logs
LANGUAGE = os.environ.get("MR_LANG", "vi")
MODEL = os.environ.get("MR_MODEL", "large-v3")             # "large-v3-turbo" for CPU-only machines
DEFAULT_CHUNK_MIN = 2      # TESTING value. Switch to 10 (or 20) once the 2-min test looks good.


def _cli_option(name):
    """Value of `--name VALUE` in sys.argv, or None."""
    if name in sys.argv:
        i = sys.argv.index(name)
        if i + 1 < len(sys.argv):
            return sys.argv[i + 1]
    return None


# chunk length: --chunk-min N  >  env MR_CHUNK_MIN  >  DEFAULT_CHUNK_MIN  (minutes, >= 0.5)
CHUNK_MIN = float(_cli_option("--chunk-min") or os.environ.get("MR_CHUNK_MIN") or DEFAULT_CHUNK_MIN)
CHUNK_SEC = max(30, int(CHUNK_MIN * 60))
AUDIO_KEEP_DAYS = int(os.environ.get("MR_AUDIO_KEEP_DAYS", "7"))  # -1 = forever, 0 = delete when done
MAX_ATTEMPTS = 3           # per chunk transcription and per session finalize
POLL_SEC = 3
START_AFTER_POLLS = 2      # ~6s of Teams audio before recording starts
STOP_AFTER_POLLS = 10      # ~30s without Teams audio before stopping
MIN_MEETING_SEC = 60       # ignore very short calls/tests (except --test)
# ----------------------------------------

SPEAKER_LABEL = {"speaker": "Người khác", "mic": "Tôi"}
TERMINAL_STATUS = ("done", "partial", "discarded")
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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def manifest_path(sess_dir):
    return os.path.join(sess_dir, "session.json")


def iso(dt):
    return dt.isoformat(timespec="seconds")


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


# ---------------- meeting detection ----------------

MIC_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"


def _in_use(key):
    try:
        stop, _ = winreg.QueryValueEx(key, "LastUsedTimeStop")
        start, _ = winreg.QueryValueEx(key, "LastUsedTimeStart")
        return stop == 0 and start > 0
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
    """True if new Teams (packaged) or classic Teams currently holds the mic."""
    try:
        root = winreg.OpenKey(winreg.HKEY_CURRENT_USER, MIC_KEY)
    except OSError:
        return False
    with root:
        for n in list(_subkeys(root)):
            if "teams" in n.lower():
                with winreg.OpenKey(root, n) as k:
                    if _in_use(k):
                        return True
        try:  # classic Teams = NonPackaged\<path#to#Teams.exe>
            with winreg.OpenKey(root, "NonPackaged") as np_key:
                for n in list(_subkeys(np_key)):
                    if "teams" in n.lower():
                        with winreg.OpenKey(np_key, n) as k:
                            if _in_use(k):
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


def teams_audio_active():
    """True if Teams has an ACTIVE audio session on any speaker or mic endpoint.
    Works even when you join muted (speaker stream is open during a call)."""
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
    for flow in (0, 1):  # 0 = render (speaker), 1 = capture (mic)
        coll = enum.EnumAudioEndpoints(flow, 1)  # DEVICE_STATE_ACTIVE
        for i in range(coll.GetCount()):
            unk = coll.Item(i).Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
            mgr = unk.QueryInterface(IAudioSessionManager2)  # proper AddRef (cast() double-frees)
            se = mgr.GetSessionEnumerator()
            for j in range(se.GetCount()):
                ctl = se.GetSession(j).QueryInterface(IAudioSessionControl2)
                if ctl.GetState() != 1:  # AudioSessionStateActive
                    continue
                pid = ctl.GetProcessId()
                if pid and pid != me and _is_teams_proc(pid):
                    return True
    return False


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


class TrackWriter(threading.Thread):
    """Reads one input stream and writes 16-bit WAV chunks of CHUNK_SEC.
    Files are rotated between two buffer reads, so no audio is lost between chunks.
    Python's wave module re-patches the header on every write, so a chunk stays
    readable even if the process is killed mid-meeting."""

    def __init__(self, pa, device, kind, sess_dir, on_chunk=None):
        super().__init__(daemon=True)
        import pyaudiowpatch as pyaudio
        self.kind, self.sess_dir, self.on_chunk = kind, sess_dir, on_chunk
        self.ch = max(1, min(2, int(device["maxInputChannels"])))
        self.rate = int(device["defaultSampleRate"])
        self.frames = 1024
        self.chunk_frames = CHUNK_SEC * self.rate
        self.stop_evt = threading.Event()
        self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch,
                              rate=self.rate, input=True, frames_per_buffer=self.frames,
                              input_device_index=device["index"])
        self.name_ = f"{kind} {device['name']}"

    def _open(self, idx):
        wf = wave.open(chunk_path(self.sess_dir, idx, self.kind), "wb")
        wf.setnchannels(self.ch); wf.setsampwidth(2); wf.setframerate(self.rate)
        return wf

    def run(self):
        idx, written = 1, 0
        wf = self._open(idx)
        try:
            while not self.stop_evt.is_set():
                try:
                    data = self.stream.read(self.frames, exception_on_overflow=False)
                except Exception as e:  # device unplugged etc.
                    slog(self.sess_dir, logging.WARNING, "track %s read error: %s", self.name_, e)
                    break
                wf.writeframes(data)
                written += self.frames
                if written >= self.chunk_frames:
                    wf.close()
                    done = chunk_path(self.sess_dir, idx, self.kind)
                    idx, written = idx + 1, 0
                    wf = self._open(idx)
                    if self.on_chunk:
                        self.on_chunk(self.sess_dir, done)
        finally:
            wf.close()  # the last (partial) chunk is picked up by finalize_session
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


class Session:
    """One meeting: a folder DATA_DIR\\YYYY\\MM\\DD\\<stamp> with chunks + session.json."""

    def __init__(self, on_chunk=None):
        import pyaudiowpatch as pyaudio
        self.started = datetime.datetime.now()
        self.ended = None
        self.stamp = self.started.strftime("%Y-%m-%d_%H%M%S")
        self.dir = os.path.join(day_dir(DATA_DIR, self.started), self.stamp)
        os.makedirs(self.dir, exist_ok=True)
        write_json(manifest_path(self.dir), {
            "stamp": self.stamp, "started": iso(self.started), "status": "recording",
            "chunk_sec": CHUNK_SEC, "model": MODEL, "language": LANGUAGE})
        self.pa = pyaudio.PyAudio()
        try:
            wasapi = self.pa.get_host_api_info_by_type(pyaudio.paWASAPI)
            out_dev = self.pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
            in_dev = self.pa.get_device_info_by_index(wasapi["defaultInputDevice"])
            loop_dev = None
            for d in self.pa.get_loopback_device_info_generator():
                if out_dev["name"] in d["name"]:
                    loop_dev = d; break
            self.tracks, self.keeper = [], None
            if loop_dev:
                for attempt in range(3):
                    try:
                        self.tracks.append(TrackWriter(self.pa, loop_dev, "speaker", self.dir, on_chunk))
                        break
                    except OSError as e:
                        slog(self.dir, logging.WARNING, "loopback open failed (try %d): %s", attempt + 1, e)
                        time.sleep(1)
                try:
                    self.keeper = SilenceKeeper(self.pa, out_dev)
                except OSError as e:
                    slog(self.dir, logging.WARNING, "silence keeper failed: %s", e)
            else:
                slog(self.dir, logging.WARNING, "no loopback device found for %s", out_dev["name"])
            try:
                self.tracks.append(TrackWriter(self.pa, in_dev, "mic", self.dir, on_chunk))
            except OSError as e:
                slog(self.dir, logging.WARNING, "mic open failed: %s", e)
            if not self.tracks:
                raise RuntimeError("could not open any audio track (speaker loopback or mic)")
        except Exception:
            self.pa.terminate()
            shutil.rmtree(self.dir, ignore_errors=True)
            raise
        slog(self.dir, logging.INFO, "recording: out=%s | mic=%s | chunk=%ss",
             out_dev["name"], in_dev["name"], CHUNK_SEC)

    def start(self):
        if self.keeper:
            self.keeper.start()
        for t in self.tracks:
            t.start()

    def stop(self):
        for t in self.tracks:
            t.stop()
        for t in self.tracks:
            t.join(timeout=15)
            if t.is_alive():
                slog(self.dir, logging.WARNING, "track %s did not stop within 15s", t.name_)
        if self.keeper:
            self.keeper.stop(); self.keeper.join(timeout=5)
        self.pa.terminate()
        self.ended = datetime.datetime.now()
        dur = (self.ended - self.started).total_seconds()
        m = read_json(manifest_path(self.dir), {})
        m.update(ended=iso(self.ended), duration=round(dur), status="processing")
        write_json(manifest_path(self.dir), m)
        return dur

    def discard(self):
        shutil.rmtree(self.dir, ignore_errors=True)


# ---------------- transcription ----------------

_model = None
_model_lock = threading.Lock()


def get_model():
    global _model
    with _model_lock:
        if _model is None:
            add_cuda_dlls()
            from faster_whisper import WhisperModel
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


def transcribe_file(path, speaker):
    """Returns [(start, end, speaker, text)] relative to the file, hallucinations dropped."""
    if not os.path.exists(path) or os.path.getsize(path) < 50_000:
        return []
    segs, _ = get_model().transcribe(path, language=LANGUAGE, beam_size=5,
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
    return out


def wav_duration(path):
    try:
        with wave.open(path, "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:
        return 0.0


def chunk_offset(wav):
    """Start time of a chunk in the meeting = total length of the earlier chunks of its track."""
    idx, kind = parse_chunk(wav)
    folder = os.path.dirname(wav)
    return sum(wav_duration(chunk_path(folder, i, kind)) for i in range(1, idx)
               if os.path.exists(chunk_path(folder, i, kind)))


def transcribe_chunk(sess_dir, wav):
    """Transcribe one chunk into chunk_XXX_kind.json (absolute meeting timestamps).
    Returns the JSON dict, or None if it failed / already failed MAX_ATTEMPTS times."""
    base = os.path.splitext(wav)[0]
    jpath, epath = base + ".json", base + ".err"
    done = read_json(jpath)
    if done is not None:
        return done
    if not os.path.exists(wav):
        return None
    attempts = read_json(epath, {}).get("attempts", 0)
    if attempts >= MAX_ATTEMPTS:
        return None
    _idx, kind = parse_chunk(wav)
    t0 = time.time()
    try:
        offset, dur = chunk_offset(wav), wav_duration(wav)
        segs = transcribe_file(wav, SPEAKER_LABEL[kind])
        data = {"offset": round(offset, 2), "duration": round(dur, 2),
                "segments": [[round(st + offset, 2), round(en + offset, 2), spk, txt]
                             for st, en, spk, txt in segs]}
        write_json(jpath, data)
        if os.path.exists(epath):
            os.remove(epath)
        slog(sess_dir, logging.INFO, "%s: %d segs (%.0fs audio, %.0fs)",
             os.path.basename(wav), len(segs), dur, time.time() - t0)
        return data
    except Exception as e:
        write_json(epath, {"attempts": attempts + 1, "error": str(e), "at": iso(datetime.datetime.now()),
                           "trace": traceback.format_exc()[-3000:]})
        slog(sess_dir, logging.ERROR, "%s: transcription failed (attempt %d/%d): %s",
             os.path.basename(wav), attempts + 1, MAX_ATTEMPTS, e)
        return None


def merge_segments(segs, gap=4.0):
    """Sort by time and merge consecutive lines of the same speaker (gap < `gap` s)."""
    merged = []
    for st, en, spk, txt in sorted(segs, key=lambda x: x[0]):
        if merged and merged[-1][2] == spk and st - merged[-1][1] < gap:
            merged[-1] = (merged[-1][0], en, spk, merged[-1][3] + " " + txt)
        else:
            merged.append((st, en, spk, txt))
    return merged


# ---------------- recap (Claude Code) ----------------

RECAP_PROMPT = """Bạn là thư ký cuộc họp. Dưới đây là transcript tự động (Whisper) của một cuộc họp
tiếng Việt, có thể sai chính tả, tên riêng, thuật ngữ. "Tôi" là người ghi, "Người khác" là
những người còn lại (không tách được từng người).

Viết biên bản bằng tiếng Việt, định dạng Markdown, gồm đúng các mục:
# Biên bản cuộc họp {when}
## Tóm tắt (3-5 câu)
## Các ý chính
## Quyết định đã chốt
## Action items (bảng: Việc | Người phụ trách | Hạn) - ghi "chưa rõ" nếu transcript không nói
## Vấn đề còn mở / cần làm rõ
## Ghi chú độ tin cậy (chỗ nào transcript mơ hồ, có thể nghe sai, đoạn nào bị thiếu)

Quy tắc: chỉ dùng thông tin có trong transcript, không bịa. Mục nào không có thì ghi "Không có".
Chỉ trả về nội dung biên bản, không giải thích thêm.

=== TRANSCRIPT ===
"""


def find_claude():
    for cand in (shutil.which("claude"),
                 os.path.join(HOME, ".local", "bin", "claude.exe")):
        if cand and os.path.exists(cand):
            return cand
    return None


def make_recap(transcript_text, when=""):
    """Ask the local Claude Code CLI for a Markdown recap. Returns None on failure."""
    import subprocess, tempfile
    exe = find_claude()
    if not exe:
        log.warning("claude CLI not found, skip recap"); return None
    prompt = RECAP_PROMPT.format(when=when) + transcript_text
    try:
        r = subprocess.run([exe, "-p", "--output-format", "text"], input=prompt,
                           capture_output=True, text=True, encoding="utf-8",
                           timeout=900, cwd=tempfile.gettempdir(),
                           creationflags=0x08000000)  # CREATE_NO_WINDOW
    except Exception as e:
        log.warning("recap failed: %s", e); return None
    out = (r.stdout or "").strip()
    if r.returncode != 0 or not out:
        log.warning("recap failed rc=%s err=%s", r.returncode, (r.stderr or "")[-500:])
        return None
    return re.sub(r"^```[a-zA-Z]*\s*\n|\n```\s*$", "", out)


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

def _html_path(m, started):
    """One html per meeting in OUT_DIR\\YYYY\\MM\\DD, chosen once and reused on retries."""
    if m.get("html"):
        return m["html"]
    folder = day_dir(OUT_DIR, started)
    os.makedirs(folder, exist_ok=True)
    base = f"Recap_{started:%Y-%m-%d_%H%M}"
    path, n = os.path.join(folder, base + ".html"), 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base}_{n}.html"); n += 1
    return path


def delete_audio(sess_dir):
    for p in chunk_wavs(sess_dir):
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
        if time.time() - last < 60:  # audio still being written = meeting in progress
            slog(sess_dir, logging.WARNING, "finalize refused: session is still recording")
            return None
        ended = datetime.datetime.fromtimestamp(last or os.path.getmtime(mp))
        m.update(ended=iso(ended), duration=round((ended - started).total_seconds()), recovered=True)
        slog(sess_dir, logging.WARNING, "recovering session interrupted while recording")
    ended = datetime.datetime.fromisoformat(m["ended"])
    if force:  # manual retry: give failed chunks a fresh set of attempts
        for e in glob.glob(os.path.join(sess_dir, "chunk_*.err")):
            os.remove(e)
    m["finalize_attempts"] = m.get("finalize_attempts", 0) + 1
    m["status"] = "processing"
    write_json(mp, m)

    segs, failed = [], []
    for wav in wavs:
        r = transcribe_chunk(sess_dir, wav)
        if r is None:
            idx, kind = parse_chunk(wav)
            off = chunk_offset(wav) if os.path.exists(wav) else (idx - 1) * CHUNK_SEC
            dur = wav_duration(wav) or CHUNK_SEC
            failed.append(f"{SPEAKER_LABEL[kind]} {fmt_ts(off)}–{fmt_ts(off + dur)}")
        else:
            segs.extend(r["segments"])
    merged = merge_segments(segs)
    free_model_if_idle()

    when = f"{started:%d/%m/%Y %H:%M}"
    lines = [f"# Transcript cuộc họp {when}", "",
             f"- Bắt đầu: {started:%H:%M} | Kết thúc: {ended:%H:%M} | Thời lượng: {fmt_ts(m['duration'])}",
             f"- Chép lời tự động bằng Whisper {m.get('model', MODEL)} (có thể sai tên riêng, thuật ngữ)",
             "- \"Tôi\" = mic của bạn, \"Người khác\" = âm thanh từ loa"]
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
         len(wavs), len(failed))
    recap = make_recap(transcript, when) if merged else None
    warnings = []
    if merged and recap is None:
        warnings.append("Chưa tạo được biên bản tự động (Claude lỗi hoặc chưa đăng nhập). "
                        "Transcript đầy đủ ở bên dưới. Script sẽ tự thử lại khi khởi động lại; "
                        "hoặc chạy scripts\\reprocess.ps1 với thư mục dữ liệu ở cuối trang.")
    if failed:
        warnings.append("Một số đoạn ghi âm bị lỗi chép lời nên biên bản có thể thiếu: "
                        + "; ".join(failed) + ". Audio vẫn được giữ trong thư mục dữ liệu.")
    if m.get("recovered"):
        warnings.append("Cuộc họp này được khôi phục sau khi chương trình bị dừng giữa chừng; "
                        "giờ kết thúc là ước lượng.")
    html_path = _html_path(m, started)
    meta = (f"{started:%d/%m/%Y} | {started:%H:%M}–{ended:%H:%M} | thời lượng {fmt_ts(m['duration'])}"
            f" | {len(merged)} đoạn hội thoại")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(to_html(recap, f"Biên bản cuộc họp {when}", meta, transcript, sess_dir, warnings))

    if merged and recap is None:
        status = "recap_failed"
    elif failed:
        status = "partial"
    else:
        status = "done"
    m.update(status=status, html=html_path, segments=len(merged), failed_chunks=failed,
             finalized=iso(datetime.datetime.now()))
    write_json(mp, m)
    slog(sess_dir, logging.INFO if status == "done" else logging.WARNING,
         "finalized: status=%s, %d segs, html=%s", status, len(merged), html_path)
    if status == "done" and AUDIO_KEEP_DAYS == 0:
        delete_audio(sess_dir)
    return html_path


def all_sessions():
    return sorted(os.path.dirname(p) for p in
                  glob.glob(os.path.join(DATA_DIR, "*", "*", "*", "*", "session.json")))


def pending_sessions():
    """Sessions left unfinished by a crash / reboot / failed recap (bounded retries)."""
    out = []
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        if m.get("status") in TERMINAL_STATUS or m.get("finalize_attempts", 0) >= MAX_ATTEMPTS:
            continue
        out.append(d)
    return out


def cleanup_audio():
    """Delete audio of successfully processed meetings older than AUDIO_KEEP_DAYS.
    Audio of failed/partial meetings is kept for troubleshooting."""
    if AUDIO_KEEP_DAYS < 0:
        return
    cutoff = datetime.datetime.now() - datetime.timedelta(days=AUDIO_KEEP_DAYS)
    for d in all_sessions():
        m = read_json(manifest_path(d), {})
        if m.get("status") != "done" or not m.get("ended") or not chunk_wavs(d):
            continue
        if datetime.datetime.fromisoformat(m["ended"]) < cutoff:
            delete_audio(d)
            m["audio_deleted"] = iso(datetime.datetime.now())
            write_json(manifest_path(d), m)
            slog(d, logging.INFO, "audio deleted (older than %d days)", AUDIO_KEEP_DAYS)


# ---------------- background worker ----------------

_jobs = queue.Queue()
_recording = threading.Event()


def free_model_if_idle():
    if _jobs.empty() and not _recording.is_set():
        free_model()  # release ~3 GB VRAM until the next meeting


def enqueue_chunk(sess_dir, wav):
    """Called by a TrackWriter when it rotates: transcribe this chunk only (never recap)."""
    _jobs.put(("chunk", sess_dir, wav))
    slog(sess_dir, logging.INFO, "%s closed -> transcription queued (queue=%d)",
         os.path.basename(wav), _jobs.qsize())


def worker_loop():
    """Single worker, FIFO: a session's 'finalize' job is queued only after the meeting
    has ended, so it always runs after every chunk job of that meeting."""
    while True:
        kind, sess_dir, arg = _jobs.get()
        try:
            if kind == "chunk":
                transcribe_chunk(sess_dir, arg)
            elif kind == "finalize":
                finalize_session(sess_dir)
        except Exception:
            log.exception("worker job %s failed for %s", kind, sess_dir)
        finally:
            _jobs.task_done()
        free_model_if_idle()


def single_instance():
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\TeamsMeetingRecorder")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def watch():
    if not single_instance():
        log.info("another instance is running, exit"); return
    log.info("watcher started (model=%s, lang=%s, chunk=%ss, out=%s, data=%s)",
             MODEL, LANGUAGE, CHUNK_SEC, OUT_DIR, DATA_DIR)
    threading.Thread(target=worker_loop, daemon=True, name="worker").start()
    for d in pending_sessions():
        log.info("resume unfinished session %s", d)
        _jobs.put(("finalize", d, None))
    sess, on_cnt, off_cnt = None, 0, 0
    last_beat = last_clean = 0
    while True:
        now = time.time()
        if now - last_beat > 1800:  # heartbeat every 30 min
            log.info("alive (recording=%s, queued jobs=%d)", sess is not None, _jobs.qsize())
            last_beat = now
        if now - last_clean > 6 * 3600 and sess is None:
            try:
                cleanup_audio()
            except Exception:
                log.exception("cleanup failed")
            last_clean = now
        try:
            active = in_teams_call()
            if sess is None:
                on_cnt = on_cnt + 1 if active else 0
                if on_cnt >= START_AFTER_POLLS:
                    sess = Session(on_chunk=enqueue_chunk)
                    _recording.set()
                    sess.start(); off_cnt = 0
                    slog(sess.dir, logging.INFO, "meeting detected -> recording")
            else:
                off_cnt = 0 if active else off_cnt + 1
                if off_cnt >= STOP_AFTER_POLLS:
                    dur = sess.stop()
                    _recording.clear()
                    if dur >= MIN_MEETING_SEC:
                        slog(sess.dir, logging.INFO, "meeting ended (%.0fs) -> finalize queued", dur)
                        _jobs.put(("finalize", sess.dir, None))
                    else:
                        log.info("call too short (%.0fs), discarded %s", dur, sess.stamp)
                        sess.discard()
                        free_model_if_idle()
                    sess, on_cnt = None, 0
        except Exception:
            log.exception("watch loop error")
            if sess is not None:  # keep what was recorded and process it
                try:
                    sess.stop()
                    _jobs.put(("finalize", sess.dir, None))
                except Exception:
                    log.exception("could not stop session cleanly")
            _recording.clear()
            sess, on_cnt = None, 0
        time.sleep(POLL_SEC)


def test(seconds):
    """Same pipeline as a real meeting: chunks are transcribed by the worker while
    recording; the recap starts only after recording stops and every chunk is done."""
    threading.Thread(target=worker_loop, daemon=True, name="worker").start()
    print(f"Recording {seconds}s (chunk = {CHUNK_SEC}s) ... speak or play audio")
    s = Session(on_chunk=enqueue_chunk)
    _recording.set(); s.start()
    t_end = time.time() + seconds
    while time.time() < t_end:
        time.sleep(min(5, max(0, t_end - time.time())))
        done = len(glob.glob(os.path.join(s.dir, "chunk_*.json")))
        print(f"  {int(t_end - time.time()):>5}s left | chunks transcribed so far: {done}")
    s.stop(); _recording.clear()
    print("Meeting ended -> finishing the last chunk, then Claude recap ...")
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
    argv = list(argv)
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
