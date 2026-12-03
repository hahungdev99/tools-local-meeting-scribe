"""Auto meeting recorder for Microsoft Teams.

- Detects a Teams call via Windows Core Audio sessions (works even when muted),
  with the microphone consent registry as a fallback.
- Records 2 tracks locally: speakers (loopback = other people) and mic (= you).
- When the meeting ends, transcribes with faster-whisper (Vietnamese by default),
  writes <OUT_DIR>\\YYYY\\MM\\DD\\Meeting_*.md, then asks Claude Code (claude -p)
  to write Recap_*.html. Audio is deleted unless KEEP_AUDIO is on.

Usage:
  pythonw meeting_recorder.py              # run in background (watch Teams)
  python  meeting_recorder.py --test 20    # record 20s now, then transcribe
  python  meeting_recorder.py --download   # download the Whisper model once
  python  meeting_recorder.py --recap X.md # (re)build recap for a transcript

Configuration: edit the block below, or set environment variables
(MR_HOME, MR_OUT_DIR, MR_LANG, MR_MODEL, MR_KEEP_AUDIO).
"""
import os, sys, time, glob, wave, logging, threading, datetime, winreg

# ---------------- config ----------------
HOME = os.path.expanduser("~")
try:
    _SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
except NameError:  # e.g. exec() without __file__
    _SCRIPT_DIR = os.getcwd()
BASE_DIR = os.environ.get("MR_HOME", _SCRIPT_DIR)          # audio/ and recorder.log live here
OUT_DIR = os.environ.get("MR_OUT_DIR", os.path.join(HOME, "Documents", "MeetingNotes"))
AUDIO_DIR = os.path.join(BASE_DIR, "audio")
LOG_FILE = os.path.join(BASE_DIR, "recorder.log")
LANGUAGE = os.environ.get("MR_LANG", "vi")
MODEL = os.environ.get("MR_MODEL", "large-v3")             # "large-v3-turbo" for CPU-only machines
KEEP_AUDIO = os.environ.get("MR_KEEP_AUDIO", "0").lower() in ("1", "true", "yes")
POLL_SEC = 3
START_AFTER_POLLS = 2      # ~6s of Teams audio before recording starts
STOP_AFTER_POLLS = 10      # ~30s without Teams audio before stopping
MIN_MEETING_SEC = 60       # ignore very short calls/tests (except --test)
# ----------------------------------------

os.makedirs(OUT_DIR, exist_ok=True)
os.makedirs(AUDIO_DIR, exist_ok=True)
logging.basicConfig(filename=LOG_FILE, level=logging.INFO, encoding="utf-8",
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("rec")
for _n in ("httpx", "huggingface_hub", "faster_whisper"):
    logging.getLogger(_n).setLevel(logging.WARNING)
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
if "--download" not in sys.argv:
    os.environ.setdefault("HF_HUB_OFFLINE", "1")  # model already cached; no network calls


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

class TrackWriter(threading.Thread):
    """Reads one input stream and writes it to a 16-bit WAV file."""

    def __init__(self, pa, device, path, loopback=False):
        super().__init__(daemon=True)
        import pyaudiowpatch as pyaudio
        self.ch = max(1, min(2, int(device["maxInputChannels"])))
        self.rate = int(device["defaultSampleRate"])
        self.path = path
        self.stop_evt = threading.Event()
        self.frames = 1024
        self.stream = pa.open(format=pyaudio.paInt16, channels=self.ch,
                              rate=self.rate, input=True, frames_per_buffer=self.frames,
                              input_device_index=device["index"])
        self.name_ = ("loopback " if loopback else "mic ") + device["name"]

    def run(self):
        with wave.open(self.path, "wb") as wf:
            wf.setnchannels(self.ch); wf.setsampwidth(2); wf.setframerate(self.rate)
            while not self.stop_evt.is_set():
                try:
                    data = self.stream.read(self.frames, exception_on_overflow=False)
                    wf.writeframes(data)
                except Exception as e:  # device unplugged etc.
                    log.warning("track %s read error: %s", self.name_, e)
                    break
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
    """One meeting: start/stop recording of both tracks."""

    def __init__(self):
        import pyaudiowpatch as pyaudio
        self.pa = pyaudio.PyAudio()
        self.started = datetime.datetime.now()
        self.ended = None
        stamp = self.started.strftime("%Y-%m-%d_%H%M")
        self.mic_path = os.path.join(AUDIO_DIR, f"{stamp}_mic.wav")
        self.spk_path = os.path.join(AUDIO_DIR, f"{stamp}_speaker.wav")
        self.stamp = stamp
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
                    self.tracks.append(TrackWriter(self.pa, loop_dev, self.spk_path, loopback=True))
                    break
                except OSError as e:
                    log.warning("loopback open failed (try %d): %s", attempt + 1, e)
                    time.sleep(1)
            try:
                self.keeper = SilenceKeeper(self.pa, out_dev)
            except OSError as e:
                log.warning("silence keeper failed: %s", e)
        else:
            log.warning("no loopback device found for %s", out_dev["name"])
        try:
            self.tracks.append(TrackWriter(self.pa, in_dev, self.mic_path))
        except OSError as e:
            log.warning("mic open failed: %s", e)
        if not self.tracks:
            self.pa.terminate()
            raise RuntimeError("could not open any audio track (speaker loopback or mic)")
        log.info("recording: out=%s | mic=%s", out_dev["name"], in_dev["name"])

    def start(self):
        if self.keeper:
            self.keeper.start()
        for t in self.tracks:
            t.start()

    def stop(self):
        for t in self.tracks:
            t.stop()
        for t in self.tracks:
            t.join(timeout=5)
        if self.keeper:
            self.keeper.stop(); self.keeper.join(timeout=5)
        self.pa.terminate()
        self.ended = datetime.datetime.now()
        return (self.ended - self.started).total_seconds()

    def delete_audio(self):
        for p in (self.spk_path, self.mic_path):
            if os.path.exists(p):
                os.remove(p)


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
                _model = WhisperModel(MODEL, device="cpu", compute_type="int8")
        return _model


def free_model():
    global _model
    with _model_lock:
        _model = None
    import gc; gc.collect()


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
        log.info("%s: dropped %d hallucinated segments", speaker, dropped)
    return out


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
## Ghi chú độ tin cậy (chỗ nào transcript mơ hồ, có thể nghe sai)

Quy tắc: chỉ dùng thông tin có trong transcript, không bịa. Mục nào không có thì ghi "Không có".
Chỉ trả về nội dung biên bản, không giải thích thêm.

=== TRANSCRIPT ===
"""


def find_claude():
    import shutil
    for cand in (shutil.which("claude"),
                 os.path.join(HOME, ".local", "bin", "claude.exe")):
        if cand and os.path.exists(cand):
            return cand
    return None


def make_recap(transcript_md, when=""):
    """Ask local Claude Code CLI to write a recap next to the transcript."""
    import subprocess, tempfile
    exe = find_claude()
    if not exe:
        log.warning("claude CLI not found, skip recap"); return None
    with open(transcript_md, encoding="utf-8") as f:
        text = f.read()
    prompt = RECAP_PROMPT.format(when=when) + text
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
    folder, name = os.path.split(transcript_md)
    recap = os.path.join(folder, os.path.splitext(name.replace("Meeting_", "Recap_", 1))[0] + ".html")
    with open(recap, "w", encoding="utf-8") as f:
        f.write(to_html(out, transcript_md, text))
    log.info("recap written %s", recap)
    return recap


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
pre{{white-space:pre-wrap;font-family:inherit;font-size:14px;background:#f6f8fa;padding:12px;border-radius:6px}}
@media print{{details{{display:none}}}}
</style></head><body>
{body}
<p class="meta">Biên bản do Claude tạo tự động từ transcript Whisper - cần đối chiếu trước khi gửi.</p>
<details><summary>Xem transcript gốc ({src})</summary><pre>{transcript}</pre></details>
</body></html>
"""


def to_html(recap_md, transcript_md, transcript_text):
    import html, markdown, re
    recap_md = re.sub(r"^```[a-zA-Z]*\s*\n|\n```\s*$", "", recap_md.strip())
    body = markdown.markdown(recap_md, extensions=["tables", "sane_lists"])
    title = recap_md.strip().splitlines()[0].lstrip("# ").strip() if recap_md.strip() else "Biên bản"
    return HTML_TMPL.format(title=html.escape(title), body=body,
                            src=html.escape(os.path.basename(transcript_md)),
                            transcript=html.escape(transcript_text))


# ---------------- pipeline ----------------

def fmt_ts(sec):
    sec = int(sec)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def write_transcript(sess, duration, merged):
    day = os.path.join(OUT_DIR, f"{sess.started:%Y}", f"{sess.started:%m}", f"{sess.started:%d}")
    os.makedirs(day, exist_ok=True)
    md = os.path.join(day, f"Meeting_{sess.stamp}.md")
    with open(md, "w", encoding="utf-8") as f:
        f.write(f"# Transcript cuộc họp {sess.started:%d/%m/%Y %H:%M}\n\n")
        f.write(f"- Bắt đầu: {sess.started:%H:%M} | Kết thúc: {sess.ended:%H:%M}"
                f" | Thời lượng: {fmt_ts(duration)}\n")
        f.write("- Nguồn: ghi âm cục bộ, chép lời tự động bằng Whisper "
                f"{MODEL} (có thể sai tên riêng, thuật ngữ)\n")
        f.write("- \"Tôi\" = mic của bạn, \"Người khác\" = âm thanh từ loa\n\n")
        f.write("## Nội dung\n\n")
        if not merged:
            f.write("_(Không nhận dạng được lời nói)_\n")
        for st, _en, spk, txt in merged:
            f.write(f"**[{fmt_ts(st)}] {spk}:** {txt}\n\n")
    return md


def process_session(sess, duration):
    t0 = time.time()
    try:
        segs = transcribe_file(sess.spk_path, "Người khác")
        segs += transcribe_file(sess.mic_path, "Tôi")
        merged = merge_segments(segs)
        md = write_transcript(sess, duration, merged)
        log.info("transcript written %s (%d segs, %.0fs)", md, len(merged), time.time() - t0)
        free_model()  # release ~3 GB VRAM until the next meeting
        if not KEEP_AUDIO:
            sess.delete_audio()
        if merged:
            make_recap(md, f"{sess.started:%d/%m/%Y %H:%M}")
        return md
    except Exception:
        log.exception("transcription failed; audio kept in %s", AUDIO_DIR)
        return None


def single_instance():
    import ctypes
    ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\TeamsMeetingRecorder")
    return ctypes.windll.kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def watch():
    if not single_instance():
        log.info("another instance is running, exit"); return
    log.info("watcher started (model=%s, lang=%s, out=%s)", MODEL, LANGUAGE, OUT_DIR)
    sess, on_cnt, off_cnt = None, 0, 0
    last_beat = 0
    while True:
        if time.time() - last_beat > 1800:  # heartbeat every 30 min
            log.info("alive (recording=%s)", sess is not None); last_beat = time.time()
        try:
            active = in_teams_call()
            if sess is None:
                on_cnt = on_cnt + 1 if active else 0
                if on_cnt >= START_AFTER_POLLS:
                    sess = Session(); sess.start(); off_cnt = 0
                    log.info("meeting detected -> recording %s", sess.stamp)
                    # warm up Whisper during the meeting so transcription starts right after
                    threading.Thread(target=get_model, daemon=True).start()
            else:
                off_cnt = 0 if active else off_cnt + 1
                if off_cnt >= STOP_AFTER_POLLS:
                    dur = sess.stop()
                    log.info("meeting ended (%.0fs)", dur)
                    if dur >= MIN_MEETING_SEC:
                        threading.Thread(target=process_session, args=(sess, dur),
                                         daemon=False).start()
                    else:
                        threading.Thread(target=free_model, daemon=True).start()
                        sess.delete_audio()
                    sess, on_cnt = None, 0
        except Exception:
            log.exception("watch loop error")
            if sess is not None:  # don't leave recording threads running
                try:
                    sess.stop()
                except Exception:
                    pass
            sess, on_cnt = None, 0
        time.sleep(POLL_SEC)


def test(seconds):
    print(f"Recording {seconds}s ... speak or play audio")
    s = Session(); s.start(); time.sleep(seconds); dur = s.stop()
    print("Transcribing ..."); md = process_session(s, dur)
    print("Output:", md)


def main(argv):
    if len(argv) >= 3 and argv[1] == "--test":
        test(int(argv[2]))
    elif len(argv) >= 3 and argv[1] == "--recap":
        print(make_recap(argv[2]))
    elif len(argv) >= 2 and argv[1] == "--download":
        get_model(); print("model ready")
    elif len(argv) >= 2 and argv[1] in ("-h", "--help"):
        print(__doc__)
    else:
        watch()


if __name__ == "__main__":
    main(sys.argv)
