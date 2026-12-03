# Local Meeting Scribe: Teams Meeting Recorder

Tự động **ghi âm cuộc họp Microsoft Teams** → **chép lời tiếng Việt bằng Whisper chạy ngay trên máy** → **Claude viết biên bản**, kết quả là **một file HTML duy nhất** cho mỗi cuộc họp.
Không cần bot vào phòng họp, không cần là host, âm thanh không rời khỏi máy.

> Đã chạy thực tế trên: Windows 11 Pro, Teams bản mới (app desktop), Python 3.12, GPU NVIDIA RTX 5070 Laptop, Claude Code 2.1.x.

---

## Chức năng

| Chức năng | Mô tả |
|---|---|
| Tự phát hiện cuộc họp | Mỗi 3 giây hỏi Windows Core Audio xem Teams có đang mở luồng loa/mic không (kể cả khi bạn tắt mic). Có ~6 giây là bắt đầu ghi |
| Ghi âm 2 luồng, cắt theo phút | **Loa** (= "Người khác") và **mic** (= "Tôi") được ghi thành các file WAV dài N phút (tham số `--chunk-min` / `-ChunkMin` / `MR_CHUNK_MIN`; **hiện để 2 phút để test**, dùng thật nên 10–20 phút). File được xoay vòng giữa hai lần đọc buffer nên **không mất âm thanh giữa 2 file** |
| Chép lời song song với ghi âm | Một bên ghi, một bên chép: mỗi khi xong một file, luồng nền đưa nó vào `faster-whisper large-v3` (GPU hoặc CPU) trong khi vẫn ghi tiếp. Họp xong chỉ còn đoạn cuối cần chép, biên bản ra sau vài phút dù họp 2 tiếng |
| Claude chỉ tóm tắt khi họp **thật sự** kết thúc | Xem mục [Khi nào Claude được tóm tắt](#khi-nào-claude-được-tóm-tắt) |
| Chịu lỗi | Một đoạn lỗi Whisper chỉ mất đoạn đó (tự thử lại tối đa 3 lần), các đoạn khác vẫn có. Script chết hoặc máy khởi động lại giữa cuộc họp → lần chạy sau **tự xử lý tiếp** phần đã ghi |
| Biên bản tự động | Gọi `claude -p` (Claude Code CLI) viết biên bản: tóm tắt, ý chính, quyết định, action items, vấn đề mở, độ tin cậy |
| **Một file HTML** cho người đọc | `Documents\MeetingNotes\YYYY\MM\DD\Recap_*.html`: biên bản + transcript gốc (thu gọn) + link tới thư mục dữ liệu. Claude lỗi thì HTML vẫn có transcript kèm cảnh báo |
| Dữ liệu và log để trace | Audio, transcript, log từng cuộc họp nằm riêng ở `data\YYYY\MM\DD\<giờ>\`; log ứng dụng theo ngày ở `logs\YYYY\MM\` |
| Chạy nền, tự hồi phục | Task Scheduler bật khi đăng nhập + kiểm tra mỗi 5 phút; mutex chống chạy 2 bản; log `alive` mỗi 30 phút |
| Riêng tư | Âm thanh không rời máy, tự xóa sau 7 ngày nếu xử lý thành công (cấu hình được). Chỉ phần chữ của transcript được gửi lên Anthropic qua Claude Code |

## Cách hoạt động

```
Task Scheduler (khi đăng nhập + mỗi 5 phút)
   │
   ▼
meeting_recorder.py (chạy nền, mỗi 3 giây kiểm tra Teams có đang dùng loa/mic)
   │  có ≥ 6 giây
   ▼
Ghi âm loa + mic ──► chunk_001 (10') ──► chunk_002 (10') ──► ... ──► chunk_N (đoạn cuối)
                        │                   │                          │
                        ▼                   ▼                          │
                 Whisper (luồng nền, chạy song song với cuộc họp)      │
                        │                   │                          │
                 chunk_001_*.json    chunk_002_*.json                  │
   │  Teams nhả âm thanh ≥ 30 giây (đã rời họp)                        │
   ▼                                                                    ▼
Chép đoạn cuối + gộp mọi đoạn ──► transcript.md ──► claude -p ──► Recap_*.html
```

### Khi nào Claude được tóm tắt

Cuộc họp dài thì file cứ sinh ra liên tục, nhưng **mỗi file chỉ được chép lời, không bao giờ kích hoạt Claude**. Claude chỉ chạy khi đủ cả 3 điều kiện:

1. **Cuộc họp đã kết thúc:** Teams nhả hết luồng loa/mic **liên tục ≥ 30 giây** (`STOP_AFTER_POLLS`). Lúc đó việc ghi dừng, file cuối được đóng, và **lúc này mới** xếp việc "tổng hợp" vào hàng đợi. Trong cuộc họp, luồng loa của Teams luôn mở kể cả khi mọi người im lặng hay bạn tắt mic, nên im lặng không bị hiểu nhầm là đã hết họp.
2. **Mọi đoạn đã chép lời xong:** hàng đợi chỉ có một worker chạy lần lượt, việc "tổng hợp" luôn nằm sau mọi đoạn của cuộc họp đó. Trước khi gọi Claude, bước tổng hợp còn kiểm tra lại và tự chép nốt đoạn cuối cùng cùng mọi đoạn còn thiếu.
3. Log ghi rõ từng mốc: `chunk_00X closed -> transcription queued` → `meeting ended -> finalize queued` → `all N chunk files processed -> Claude recap` → `finalized`.

Trường hợp đặc biệt: nếu Teams mất kết nối và nhả âm thanh > 30 giây rồi bạn vào lại, phần trước và phần sau sẽ thành **2 biên bản riêng** (không mất nội dung, chỉ bị tách).

### Bạn sẽ thấy gì

```
Documents\MeetingNotes\                      ← CHỈ có file .html để mở xem
  2026\12\03\
    Recap_2026-12-03_0900.html
    Recap_2026-12-03_1503.html

<thư mục cài>\data\                          ← dữ liệu gốc, dùng khi cần trace / sự cố
  2026\12\03\2026-12-03_150312\
    session.json            trạng thái: done / partial / recap_failed, đường dẫn html...
    session.log             log riêng của cuộc họp này
    chunk_001_speaker.wav   chunk_001_mic.wav      audio đoạn đầu (N phút)
    chunk_001_speaker.json  chunk_001_mic.json     kết quả chép lời của đoạn đó
    chunk_002_*.wav / .json ...
    chunk_003_mic.err       (nếu có) lỗi chép lời + số lần đã thử
    transcript.md           transcript đầy đủ đã gộp

<thư mục cài>\logs\                          ← log ứng dụng, mỗi ngày một file
  2026\12\recorder_2026-12-03.log
```

Cuối mỗi file HTML có link **"Dữ liệu gốc"** mở thẳng thư mục `data\...` của cuộc họp đó.

---

## Yêu cầu

| Thành phần | Yêu cầu |
|---|---|
| Hệ điều hành | Windows 10 (2004+) hoặc Windows 11 |
| Teams | **App desktop** (Teams mới hoặc classic). Teams trên trình duyệt **không** được hỗ trợ |
| Python | 3.12 (64-bit) |
| Claude | Tài khoản Claude có quyền dùng **Claude Code** (Pro/Team...) |
| GPU (khuyên dùng) | NVIDIA, VRAM ≥ 6 GB. Không có vẫn chạy bằng CPU nhưng chậm |
| Ổ đĩa | ~5 GB cài đặt (CUDA ~2 GB, model ~3 GB) + audio ~1,2 GB/giờ họp (giữ 7 ngày mặc định) |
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
git clone https://github.com/hahungdev99/tools-local-meeting-scribe.git $env:USERPROFILE\MeetingScribe
```

```powershell
cd $env:USERPROFILE\MeetingScribe
```

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1 -RegisterTask
```

Installer sẽ:
1. Tạo `.venv` và cài thư viện đã khóa phiên bản (`requirements.txt`).
2. Tự phát hiện GPU NVIDIA (`nvidia-smi`) và cài thêm thư viện CUDA (`requirements-gpu.txt`). Ép chế độ bằng `-Gpu` hoặc `-Cpu`.
3. Tải model Whisper một lần (~3 GB, lưu ở `%USERPROFILE%\.cache\huggingface\`). Bỏ qua bằng `-SkipModel`.
4. Kiểm tra Claude Code CLI.
5. Với `-RegisterTask`: đăng ký Scheduled Task **"Teams Meeting Recorder"** và chạy luôn. Nếu máy đã có task cùng tên (bản cũ), task sẽ được ghi đè để trỏ sang thư mục mới.

**Máy không có GPU NVIDIA:** dùng model nhẹ hơn (nhanh hơn nhiều, chất lượng gần bằng) **trước khi** chạy installer:

```powershell
setx MR_MODEL large-v3-turbo
```

(mở PowerShell mới để biến có hiệu lực).

### 4. Test thủ công

Phát một video có tiếng nói hoặc tự nói vào mic. Test nhanh 20 giây:

```powershell
.\scripts\test_record.ps1 -Seconds 20
```

Test luồng song song: ghi 5 phút, cắt mỗi 2 phút, sẽ ra 3 đoạn. Hai đoạn đầu được chép lời **ngay trong lúc đang ghi**, Claude chỉ chạy sau khi hết 5 phút:

```powershell
.\scripts\test_record.ps1 -Seconds 300 -ChunkMin 2
```

Lệnh in tiến độ (số đoạn đã chép lời) mỗi 5 giây, cuối cùng in trạng thái, đường dẫn file HTML và thư mục dữ liệu.

### 5. Test với cuộc họp thật

1. Trong Teams bấm **Meet now**, **bật mic và nói vài câu thật** trong 1–2 phút (im lặng dễ khiến Whisper "bịa" câu).
2. Rời cuộc họp, chờ 2–3 phút.
3. Mở `Documents\MeetingNotes\<năm>\<tháng>\<ngày>\`.

Nếu không có file, xem trạng thái và log:

```powershell
.\scripts\status.ps1
```

Log một lần chạy thành công (`logs\YYYY\MM\recorder_YYYY-MM-DD.log`):

```
INFO watcher started (model=large-v3, lang=vi, chunk=120s, ...)
INFO [2026-12-03_150312] recording: out=Speakers (...) | mic=Microphone Array (...) | chunk=120s
INFO [2026-12-03_150312] meeting detected -> recording
INFO [2026-12-03_150312] chunk_001_speaker.wav closed -> transcription queued (queue=1)
INFO [2026-12-03_150312] chunk_001_mic.wav closed -> transcription queued (queue=2)
INFO whisper large-v3 on CUDA
INFO [2026-12-03_150312] chunk_001_speaker.wav: 9 segs (120s audio, 14s)
INFO [2026-12-03_150312] chunk_001_mic.wav: 4 segs (120s audio, 11s)
...
INFO [2026-12-03_150312] meeting ended (1520s) -> finalize queued
INFO [2026-12-03_150312] all 26 chunk files processed (0 failed) -> Claude recap
INFO [2026-12-03_150312] finalized: status=done, 96 segs, html=...\Recap_2026-12-03_1503.html
INFO whisper model released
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

Sau khi cài, **không cần làm gì**: cứ họp bằng Teams desktop, file HTML sẽ xuất hiện trong `Documents\MeetingNotes` vài phút sau khi rời họp.

| Việc | Lệnh |
|---|---|
| Xem trạng thái (task, tiến trình, 5 cuộc họp gần nhất, log hôm nay) | `.\scripts\status.ps1` |
| Ghi thử N giây (tùy chọn số phút cắt) | `.\scripts\test_record.ps1 -Seconds 300 -ChunkMin 2` |
| Xử lý lại một cuộc họp (thử lại đoạn lỗi, viết lại biên bản) | `.\scripts\reprocess.ps1 ".\data\2026\12\03\2026-12-03_150312"` |
| Khởi động lại sau khi sửa cấu hình | `.\scripts\restart.ps1` |
| Đổi số phút cắt cho chạy nền (ví dụ sau khi test xong 2 phút) | `.\scripts\register_task.ps1 -ChunkMin 10` |
| Đăng ký lại Scheduled Task (sau khi đổi thư mục cài) | `.\scripts\register_task.ps1` |

CLI của script (`python meeting_recorder.py ...`):

```
meeting_recorder.py                 # chạy nền, theo dõi Teams
meeting_recorder.py --test 20       # ghi 20 giây ngay rồi xử lý
meeting_recorder.py --download      # tải model Whisper một lần
meeting_recorder.py --process DIR   # xử lý lại một thư mục cuộc họp trong data\
meeting_recorder.py --recap X.md    # tạo biên bản cho một transcript .md bất kỳ
# mọi chế độ đều nhận thêm:  --chunk-min N   (số phút mỗi file, ví dụ 2, 10, 20)
```

### Trạng thái một cuộc họp (`session.json` → `status`)

| Status | Ý nghĩa | Tự xử lý |
|---|---|---|
| `recording` / `processing` | Đang ghi / đang chép lời. Nếu script chết ở trạng thái này | Lần khởi động sau tự xử lý tiếp (tối đa 3 lần) |
| `done` | Thành công | Audio tự xóa sau `MR_AUDIO_KEEP_DAYS` ngày |
| `partial` | Có biên bản nhưng một số đoạn lỗi chép lời 3 lần (HTML ghi rõ đoạn nào) | Audio được **giữ lại**; chạy `reprocess.ps1` để thử lại |
| `recap_failed` | Có transcript nhưng Claude lỗi; HTML chỉ có transcript + cảnh báo | Lần khởi động sau tự thử lại; hoặc `reprocess.ps1` |

---

## Cấu hình

Đặt bằng biến môi trường (`setx TEN "giatri"`, rồi `.\scripts\restart.ps1`) hoặc sửa khối config đầu file [meeting_recorder.py](meeting_recorder.py).

| Biến môi trường | Mặc định | Ý nghĩa |
|---|---|---|
| `MR_OUT_DIR` | `%USERPROFILE%\Documents\MeetingNotes` | Nơi chứa file HTML (tự chia `YYYY\MM\DD`) |
| `MR_HOME` | thư mục cài (repo) | Nơi chứa `data\` và `logs\` |
| `MR_CHUNK_MIN` | `2` (đang test) | Độ dài mỗi file ghi âm (phút, tối thiểu 0,5). Thứ tự ưu tiên: tham số `--chunk-min` > biến `MR_CHUNK_MIN` > `DEFAULT_CHUNK_MIN` trong code. Dùng thật nên 10–20 |
| `MR_AUDIO_KEEP_DAYS` | `7` | Giữ audio của cuộc họp thành công bao nhiêu ngày. `0` = xóa ngay, `-1` = giữ mãi. Cuộc họp lỗi luôn giữ audio |
| `MR_LANG` | `vi` | Ngôn ngữ chép lời (`en`, `ja`...) |
| `MR_MODEL` | `large-v3` | `large-v3-turbo` cho máy chỉ có CPU |

Hằng số trong file:

| Hằng số | Mặc định | Ý nghĩa |
|---|---|---|
| `START_AFTER_POLLS` | `2` | ~6 giây có âm thanh Teams thì bắt đầu ghi |
| `STOP_AFTER_POLLS` | `10` | ~30 giây không có âm thanh Teams thì dừng |
| `MIN_MEETING_SEC` | `60` | Cuộc gọi ngắn hơn bị bỏ qua (chuông, âm báo) |
| `MAX_ATTEMPTS` | `3` | Số lần thử lại cho mỗi đoạn chép lời / mỗi lần hoàn tất cuộc họp |
| `RECAP_PROMPT` | tiếng Việt | Prompt cho Claude, sửa để đổi cấu trúc biên bản |
| `HALLUCINATIONS` | danh sách | Các câu "bịa" quen thuộc của Whisper sẽ bị lọc |

---

## Xử lý sự cố

Bắt đầu bằng `.\scripts\status.ps1`, rồi mở `session.log` trong thư mục `data\...` của cuộc họp (link ở cuối file HTML).

| Triệu chứng | Nguyên nhân | Cách xử lý |
|---|---|---|
| Không có `meeting detected` dù đã họp | Họp bằng Teams trên trình duyệt; hoặc script không chạy | Dùng app Teams desktop. Xem `status.ps1`: task có `Ready/Running`, có tiến trình `pythonw`, có dòng `alive` |
| `[Errno -9996] Invalid device` | Phần mềm bảo mật (Kaspersky...) chặn Python mở mic/loa | Các script trong `scripts\` đã chạy qua `runpy` (`python -c`). Tốt nhất xin IT thêm ngoại lệ cho `.venv\Scripts\pythonw.exe` |
| `unexpected keyword argument 'metadata_errors'` | PyAV quá mới | `pip install av==18.1.1` |
| `CUDA failed (...) -> CPU int8` | Không có GPU NVIDIA, thiếu thư viện CUDA, lỗi driver | Cài `requirements-gpu.txt`, cập nhật driver; hoặc dùng CPU với `MR_MODEL=large-v3-turbo` |
| HTML có cảnh báo "Chưa tạo được biên bản" (`recap_failed`) | Claude Code chưa đăng nhập / token hết hạn, mất mạng, hết hạn mức | Chạy lại lệnh test ở bước 2; dùng `claude setup-token`; rồi `reprocess.ps1` |
| HTML có cảnh báo "đoạn bị lỗi chép lời" (`partial`) | Whisper lỗi trên đoạn đó (thiếu VRAM, file hỏng...) | Xem `chunk_XXX_*.err` (có traceback), sửa nguyên nhân rồi `reprocess.ps1` |
| `claude CLI not found` | Claude Code chưa cài hoặc không có trong PATH / `%USERPROFILE%\.local\bin` | Cài lại theo bước 2 |
| Transcript có câu kiểu "hãy đăng ký kênh..." | Whisper bịa câu khi gặp im lặng/nhiễu | Script đã lọc các câu quen thuộc; luôn đọc lại biên bản |
| Phần "Người khác" trống | Teams phát ra thiết bị khác loa mặc định của Windows | Đặt tai nghe làm thiết bị mặc định **trước** khi họp; trong Teams chọn thiết bị "Default" |
| Transcript bị lặp nội dung | Dùng loa ngoài nên mic thu lại tiếng loa | Dùng tai nghe |
| Một cuộc họp ra 2 file HTML | Script bị dừng giữa cuộc họp rồi tự bật lại: phần trước được khôi phục thành một biên bản riêng | Bình thường, cả hai phần đều có |

---

## Giới hạn và lưu ý (đọc trước khi dùng)

**Quyền riêng tư và tuân thủ**
- Đây là **ghi âm cuộc họp**. Hãy **báo cho người tham dự** và tuân thủ quy định của công ty.
- Script **không hiện diện trong phòng họp**, người khác không biết đang bị ghi.
- **Tắt mic (mute) trong Teams không làm script ngừng ghi mic**, vì script mở mic trực tiếp từ Windows.
- Luồng loa ghi **mọi âm thanh phát ra loa** (nhạc, video, âm báo), không riêng Teams.
- Audio được giữ trên máy 7 ngày (mặc định) trong `data\`. Đặt `MR_AUDIO_KEEP_DAYS=0` nếu muốn xóa ngay sau khi xử lý xong.
- Phần chữ của transcript được gửi lên Anthropic qua Claude Code. Âm thanh thì không rời máy.

**Kỹ thuật**
- Chỉ nhận diện **app Teams desktop**. Teams web, Zoom, Google Meet chưa được hỗ trợ.
- "Tôi" / "Người khác" chỉ tách theo nguồn (mic hay loa), **không tách được từng người** trong nhóm "Người khác".
- Ở ranh giới giữa 2 file, một từ đang nói dở có thể bị Whisper nghe sai (âm thanh không mất, chỉ bị cắt đôi).
- Dùng **loa/mic mặc định của Windows tại thời điểm bắt đầu họp**. Cắm/rút tai nghe giữa chừng có thể mất một luồng.
- Máy ngủ giữa cuộc họp thì mất phần ghi trong lúc ngủ.
- Chép lời chạy trong lúc họp: trên GPU gần như không ảnh hưởng; trên CPU, Whisper dùng một nửa số nhân để chừa chỗ cho Teams và có thể chậm hơn thời lượng họp (phần còn lại xử lý tiếp sau khi họp).
- Tốc độ đo thực tế với large-v3: GPU RTX 5070 ~**12× nhanh hơn thời lượng họp**; CPU i7-14700HX ~**0,5×**.
- Whisper có thể bịa câu khi gặp đoạn im lặng ("Careless Whisper", FAccT 2024). **Luôn đọc lại biên bản trước khi gửi.**

---

## Gỡ cài đặt

```powershell
.\scripts\uninstall.ps1
```

Xóa Scheduled Task, dừng tiến trình, xóa `.venv`. Thêm `-RemoveData` để xóa `data\` + `logs\`, `-RemoveModel` để xóa model Whisper. File HTML trong `Documents\MeetingNotes` **không bao giờ** bị xóa.

---

## Cấu trúc repo

```
meeting_recorder.py      # toàn bộ logic: phát hiện họp, ghi chunk, worker chép lời, recap, html
requirements.txt         # thư viện đã khóa phiên bản
requirements-gpu.txt     # thư viện CUDA (chỉ máy có GPU NVIDIA)
scripts/
  install.ps1            # cài đặt một lệnh
  register_task.ps1      # đăng ký Scheduled Task chạy nền
  status.ps1             # xem trạng thái + log
  test_record.ps1        # ghi thử N giây
  reprocess.ps1          # xử lý lại một cuộc họp
  restart.ps1            # khởi động lại tiến trình nền
  uninstall.ps1          # gỡ cài đặt
data/  logs/             # tạo khi chạy, không commit (.gitignore)
```

## Hướng phát triển

- **Chỉ ghi âm thanh của Teams**, không phụ thuộc thiết bị: Windows process loopback (`ActivateAudioInterfaceAsync`, mẫu ApplicationLoopback của Microsoft; thư viện Python: ProcTap).
- **Nén audio** (Opus/FLAC) sau khi chép lời để giảm dung lượng lưu trữ.
- **Model tiếng Việt chuyên biệt**: PhoWhisper (VinAI). Nên so sánh với large-v3 trên bản ghi thật.
- **Tách từng người nói**: WhisperX + pyannote (cần token HuggingFace, tốn thêm VRAM).
- **Thông báo Windows** khi lỗi (mic bị chặn, token hết hạn, ổ đầy).
- **Hỗ trợ Zoom / Google Meet / Teams web**.
