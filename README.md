# Local Meeting Scribe: Teams Meeting Recorder

Tự động **ghi âm cuộc họp Microsoft Teams** → **chép lời tiếng Việt bằng Whisper chạy ngay trên máy** → **Claude viết biên bản HTML**.
Không cần bot vào phòng họp, không cần là host, âm thanh không rời khỏi máy.

> Đã chạy thực tế trên: Windows 11 Pro, Teams bản mới (app desktop), Python 3.12, GPU NVIDIA RTX 5070 Laptop, Claude Code 2.1.x.

---

## Chức năng

| Chức năng | Mô tả |
|---|---|
| Tự phát hiện cuộc họp | Mỗi 3 giây hỏi Windows Core Audio xem Teams có đang mở luồng loa/mic không (kể cả khi bạn tắt mic). Có ~6 giây là bắt đầu ghi |
| Ghi âm 2 luồng | **Loa** (loopback = "Người khác") và **mic** (= "Tôi") ra file WAV cục bộ |
| Tự dừng | Teams nhả âm thanh ≥ 30 giây (đã rời họp) thì dừng ghi. Cuộc gọi < 60 giây bị bỏ qua |
| Chép lời offline | `faster-whisper large-v3` trên GPU NVIDIA (hoặc CPU), có VAD và bộ lọc câu "bịa" (ảo giác) của Whisper |
| Biên bản tự động | Gọi `claude -p` (Claude Code CLI) để viết biên bản: tóm tắt, ý chính, quyết định, action items, vấn đề mở, độ tin cậy |
| Kết quả | `Documents\MeetingNotes\YYYY\MM\DD\Meeting_*.md` (transcript) và `Recap_*.html` (biên bản, kèm transcript gốc) |
| Chạy nền, tự hồi phục | Task Scheduler bật khi đăng nhập + kiểm tra mỗi 5 phút; mutex chống chạy 2 bản; log `alive` mỗi 30 phút |
| Riêng tư | File âm thanh bị **xóa ngay sau khi chép lời**. Chỉ phần chữ của transcript được gửi lên Anthropic qua Claude Code |

## Cách hoạt động

```
Task Scheduler (khi đăng nhập + mỗi 5 phút)
   │
   ▼
meeting_recorder.py (chạy nền, mỗi 3 giây kiểm tra Teams có đang dùng loa/mic)
   │  có ≥ 6 giây
   ▼
Ghi âm 2 luồng ra WAV:  loa (= "Người khác")  +  mic (= "Tôi")
   │  Teams nhả âm thanh ≥ 30 giây (đã rời họp)
   ▼
faster-whisper large-v3 (GPU, hoặc CPU)
   │
   ▼
Documents\MeetingNotes\YYYY\MM\DD\Meeting_YYYY-MM-DD_HHMM.md   (transcript)
   │  claude -p  (Claude Code CLI, dùng tài khoản Claude của bạn)
   ▼
Documents\MeetingNotes\YYYY\MM\DD\Recap_YYYY-MM-DD_HHMM.html   (biên bản)
```

Chép lời chạy **sau khi họp xong** (batch), không realtime. Claude không nghe được âm thanh nên bước Whisper là bắt buộc.

---

## Yêu cầu

| Thành phần | Yêu cầu |
|---|---|
| Hệ điều hành | Windows 10 (2004+) hoặc Windows 11 |
| Teams | **App desktop** (Teams mới hoặc classic). Teams trên trình duyệt **không** được hỗ trợ |
| Python | 3.12 (64-bit) |
| Claude | Tài khoản Claude có quyền dùng **Claude Code** (Pro/Team...) |
| GPU (khuyên dùng) | NVIDIA, VRAM ≥ 6 GB. Không có vẫn chạy bằng CPU nhưng chậm |
| Ổ đĩa | ~6 GB (CUDA ~2 GB, model ~3 GB, file ghi tạm ~1 GB/giờ họp) |
| Quyền | Không cần admin |

---

## Cài đặt nhanh

### 1. Cài Python 3.12

```powershell
winget install -e --id Python.Python.3.12
```

Mở lại PowerShell, kiểm tra `python --version`.

### 2. Cài và đăng nhập Claude Code CLI

```powershell
irm https://claude.ai/install.ps1 | iex
```

```powershell
claude
```

Đăng nhập trên trình duyệt, xong gõ `/exit`. Kiểm tra chế độ không tương tác (script dùng đúng lệnh này):

```powershell
"Trả lời đúng một từ: OK" | claude -p --output-format text
```

**Để chạy nền lâu dài** (phiên đăng nhập thường chỉ vài ngày), tạo token dài hạn:

```powershell
claude setup-token
```

```powershell
setx CLAUDE_CODE_OAUTH_TOKEN "<dán token vào đây>"
```

Sau đó đăng xuất rồi đăng nhập lại Windows để biến môi trường có hiệu lực.

### 3. Clone repo và chạy installer

```powershell
git clone https://github.com/hahungdev99/tools-local-meeting-scribe.git $env:USERPROFILE\MeetingRecorder
```

```powershell
cd $env:USERPROFILE\MeetingRecorder
```

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -RegisterTask
```

Installer sẽ:
1. Tạo `.venv` và cài thư viện đã khóa phiên bản (`requirements.txt`).
2. Tự phát hiện GPU NVIDIA (`nvidia-smi`) và cài thêm thư viện CUDA (`requirements-gpu.txt`). Ép chế độ bằng `-Gpu` hoặc `-Cpu`.
3. Tải model Whisper một lần (~3 GB, lưu ở `%USERPROFILE%\.cache\huggingface\`). Bỏ qua bằng `-SkipModel`.
4. Kiểm tra Claude Code CLI.
5. Với `-RegisterTask`: đăng ký Scheduled Task **"Teams Meeting Recorder"** và chạy luôn.

**Máy không có GPU NVIDIA:** dùng model nhẹ hơn (nhanh hơn nhiều, chất lượng gần bằng) **trước khi** chạy installer:

```powershell
setx MR_MODEL large-v3-turbo
```

(mở PowerShell mới để biến có hiệu lực).

### 4. Test thủ công (ghi 20 giây)

Phát một video có tiếng nói hoặc tự nói vào mic, rồi chạy:

```powershell
.\scripts\test_record.ps1 -Seconds 20
```

Kết quả: `Meeting_*.md` và `Recap_*.html` trong `Documents\MeetingNotes\YYYY\MM\DD\`.

### 5. Test với cuộc họp thật

1. Trong Teams bấm **Meet now**, **bật mic và nói vài câu thật** trong 1–2 phút (im lặng dễ khiến Whisper "bịa" câu).
2. Rời cuộc họp, chờ 2–3 phút.
3. Mở `Documents\MeetingNotes\<năm>\<tháng>\<ngày>\`.

Nếu không có file, xem log:

```powershell
Get-Content .\recorder.log -Tail 20
```

Log một lần chạy thành công:

```
INFO recording: out=Speakers (...) | mic=Microphone Array (...)
INFO meeting detected -> recording 2026-12-03_1503
INFO meeting ended (271s)
INFO whisper large-v3 on CUDA
INFO transcript written ...\2026\12\03\Meeting_2026-12-03_1503.md (12 segs, 25s)
INFO recap written ...\2026\12\03\Recap_2026-12-03_1503.html
```

<details>
<summary>Cài đặt thủ công (không dùng installer)</summary>

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
# chỉ khi có GPU NVIDIA:
.\.venv\Scripts\python.exe -m pip install -r requirements-gpu.txt
.\.venv\Scripts\python.exe meeting_recorder.py --download
.\scripts\register_task.ps1
```

</details>

---

## Sử dụng hằng ngày

Sau khi cài, **không cần làm gì**: cứ họp bằng Teams desktop, biên bản sẽ xuất hiện trong `Documents\MeetingNotes` vài phút sau khi rời họp.

| Việc | Lệnh |
|---|---|
| Ghi thử N giây | `.\scripts\test_record.ps1 -Seconds 20` |
| Tạo lại biên bản cho transcript có sẵn | `.\scripts\recap.ps1 "C:\...\Meeting_2026-12-03_1503.md"` |
| Khởi động lại sau khi sửa cấu hình | `.\scripts\restart.ps1` |
| Đăng ký lại Scheduled Task (sau khi đổi thư mục repo) | `.\scripts\register_task.ps1` |
| Xem log | `Get-Content .\recorder.log -Tail 20` |
| Kiểm tra task | `Get-ScheduledTask "Teams Meeting Recorder"` |

CLI của script (`python meeting_recorder.py ...`):

```
meeting_recorder.py              # chạy nền, theo dõi Teams
meeting_recorder.py --test 20    # ghi 20 giây ngay rồi chép lời
meeting_recorder.py --download   # tải model Whisper một lần
meeting_recorder.py --recap X.md # tạo lại biên bản cho transcript
```

---

## Cấu hình

Đặt bằng biến môi trường (`setx TEN "giatri"`, rồi `.\scripts\restart.ps1`) hoặc sửa khối config đầu file [meeting_recorder.py](meeting_recorder.py).

| Biến môi trường | Mặc định | Ý nghĩa |
|---|---|---|
| `MR_OUT_DIR` | `%USERPROFILE%\Documents\MeetingNotes` | Thư mục kết quả (tự chia `YYYY\MM\DD`) |
| `MR_LANG` | `vi` | Ngôn ngữ chép lời (`en`, `ja`...) |
| `MR_MODEL` | `large-v3` | `large-v3-turbo` cho máy chỉ có CPU |
| `MR_KEEP_AUDIO` | `0` | `1` để giữ file WAV trong `audio\` |
| `MR_HOME` | thư mục repo | Nơi chứa `audio\` và `recorder.log` |

Hằng số trong file:

| Hằng số | Mặc định | Ý nghĩa |
|---|---|---|
| `START_AFTER_POLLS` | `2` | ~6 giây có âm thanh Teams thì bắt đầu ghi |
| `STOP_AFTER_POLLS` | `10` | ~30 giây không có âm thanh Teams thì dừng |
| `MIN_MEETING_SEC` | `60` | Cuộc gọi ngắn hơn bị bỏ qua (chuông, âm báo) |
| `RECAP_PROMPT` | tiếng Việt | Prompt cho Claude, sửa để đổi cấu trúc biên bản |
| `HALLUCINATIONS` | danh sách | Các câu "bịa" quen thuộc của Whisper sẽ bị lọc |

---

## Xử lý sự cố

| Triệu chứng | Nguyên nhân | Cách xử lý |
|---|---|---|
| Không có `meeting detected` dù đã họp | Họp bằng Teams trên trình duyệt; hoặc script không chạy | Dùng app Teams desktop. Kiểm tra `Get-ScheduledTask "Teams Meeting Recorder"` và dòng `alive` cuối trong log |
| `[Errno -9996] Invalid device` | Phần mềm bảo mật (Kaspersky...) chặn Python mở mic/loa | Các script trong `scripts\` đã chạy qua `runpy` (`python -c`). Tốt nhất xin IT thêm ngoại lệ cho `.venv\Scripts\pythonw.exe` |
| `unexpected keyword argument 'metadata_errors'` | PyAV quá mới | `pip install av==18.1.1` |
| `CUDA failed (...) -> CPU int8` | Không có GPU NVIDIA, thiếu thư viện CUDA, lỗi driver | Cài `requirements-gpu.txt`, cập nhật driver; hoặc dùng CPU với `MR_MODEL=large-v3-turbo` |
| `recap failed rc=...` | Claude Code chưa đăng nhập / token hết hạn, mất mạng, hết hạn mức | Chạy lại lệnh test ở bước 2; dùng `claude setup-token`; tạo lại bằng `scripts\recap.ps1` |
| `claude CLI not found` | Claude Code chưa cài hoặc không có trong PATH / `%USERPROFILE%\.local\bin` | Cài lại theo bước 2 |
| Transcript có câu kiểu "hãy đăng ký kênh..." | Whisper bịa câu khi gặp im lặng/nhiễu | Script đã lọc các câu quen thuộc; luôn đọc lại biên bản |
| Phần "Người khác" trống | Teams phát ra thiết bị khác loa mặc định của Windows | Đặt tai nghe làm thiết bị mặc định **trước** khi họp; trong Teams chọn thiết bị "Default" |
| Transcript bị lặp nội dung | Dùng loa ngoài nên mic thu lại tiếng loa | Dùng tai nghe |
| `transcription failed; audio kept` | Thiếu RAM/VRAM, lỗi khác | File WAV được giữ trong `audio\`, xem traceback trong log |

---

## Giới hạn và lưu ý (đọc trước khi dùng)

**Quyền riêng tư và tuân thủ**
- Đây là **ghi âm cuộc họp**. Hãy **báo cho người tham dự** và tuân thủ quy định của công ty.
- Script **không hiện diện trong phòng họp**, người khác không biết đang bị ghi.
- **Tắt mic (mute) trong Teams không làm script ngừng ghi mic**, vì script mở mic trực tiếp từ Windows.
- Luồng loa ghi **mọi âm thanh phát ra loa** (nhạc, video, âm báo), không riêng Teams.
- Phần chữ của transcript được gửi lên Anthropic qua Claude Code. Âm thanh thì không rời máy.

**Kỹ thuật**
- Chỉ nhận diện **app Teams desktop**. Teams web, Zoom, Google Meet chưa được hỗ trợ.
- "Tôi" / "Người khác" chỉ tách theo nguồn (mic hay loa), **không tách được từng người** trong nhóm "Người khác".
- Dùng **loa/mic mặc định của Windows tại thời điểm bắt đầu họp**. Cắm/rút tai nghe giữa chừng có thể mất một luồng.
- Máy ngủ giữa cuộc họp thì mất phần ghi trong lúc ngủ.
- Tốc độ đo thực tế với large-v3: GPU RTX 5070 ~**12× nhanh hơn thời lượng họp** (họp 4,5 phút mất ~22 giây); CPU i7-14700HX ~**0,5×** (họp 1 giờ mất ~2 giờ).
- Whisper có thể bịa câu khi gặp đoạn im lặng ("Careless Whisper", FAccT 2024). **Luôn đọc lại biên bản trước khi gửi.**

---

## Gỡ cài đặt

```powershell
.\scripts\uninstall.ps1 -RemoveModel
```

Lệnh này xóa Scheduled Task, dừng tiến trình, xóa `.venv`, `audio\` và (với `-RemoveModel`) model Whisper. Thư mục `Documents\MeetingNotes` được giữ lại; sau đó có thể xóa thư mục repo.

---

## Cấu trúc repo

```
meeting_recorder.py      # toàn bộ logic: phát hiện họp, ghi âm, chép lời, recap
requirements.txt         # thư viện đã khóa phiên bản
requirements-gpu.txt     # thư viện CUDA (chỉ máy có GPU NVIDIA)
scripts/
  install.ps1            # cài đặt một lệnh
  register_task.ps1      # đăng ký Scheduled Task chạy nền
  test_record.ps1        # ghi thử N giây
  recap.ps1              # tạo lại biên bản
  restart.ps1            # khởi động lại tiến trình nền
  uninstall.ps1          # gỡ cài đặt
```

## Hướng phát triển

- **Chỉ ghi âm thanh của Teams**, không phụ thuộc thiết bị: Windows process loopback (`ActivateAudioInterfaceAsync`, mẫu ApplicationLoopback của Microsoft; thư viện Python: ProcTap).
- **Model tiếng Việt chuyên biệt**: PhoWhisper (VinAI). Nên so sánh với large-v3 trên bản ghi thật.
- **Tách từng người nói**: WhisperX + pyannote (cần token HuggingFace, tốn thêm VRAM).
- **Health check + thông báo Windows** khi lỗi (mic bị chặn, token hết hạn, ổ đầy).
- **Hỗ trợ Zoom / Google Meet / Teams web**.
- **Triển khai cho cả phòng ban**: bot tự host như Vexa hoặc Attendee.
