# Local Meeting Scribe: Teams Meeting Recorder

Tự động **ghi âm cuộc họp Microsoft Teams** → **chép lời (tự nhận tiếng Việt / tiếng Anh, kể cả xen kẽ) bằng Whisper chạy ngay trên máy** → **Claude viết biên bản bằng tiếng Việt**, kết quả là **một file HTML duy nhất** cho mỗi cuộc họp.
Không cần bot vào phòng họp, không cần là host, âm thanh không rời khỏi máy.
Cài đặt và vận hành **chỉ bằng Command Prompt (cmd)**: không cần PowerShell, không cần quyền admin.

> Đã chạy thực tế trên: Windows 11 Pro, Teams bản mới (app desktop), Python 3.12, GPU NVIDIA RTX 5070 Laptop, Claude Code 2.1.x.

---

## Dành cho người không biết code (3 bước)

1. **Tải về:** trên trang GitHub bấm **Code → Download ZIP**, giải nén vào một thư mục cố định, ví dụ `C:\Users\<tên bạn>\MeetingScribe`. Đừng để trong Downloads rồi xóa.
2. **Bấm đúp `CAI_DAT.cmd`** và làm theo chữ trên màn hình:
   - Tự cài Python và Claude Code nếu máy chưa có. Không cần quyền admin, không cần PowerShell.
   - Lần đầu mất khoảng 10–30 phút. Cứ để cửa sổ chạy.
   - Khi được hỏi, đăng nhập tài khoản Claude trên trình duyệt.
   - **Câu hỏi "token dài hạn": chọn `Y`.** Đăng nhập thường tự hết hạn sau vài ngày; không có token thì sau vài ngày sẽ không còn biên bản tự động.
   - Có thể chọn ghi thử 60 giây để kiểm tra.
3. **Xong.** Từ nay cứ họp Teams (app desktop) bình thường:
   - Không cần mở hay bật gì, kể cả sau khi khởi động lại máy.
   - Sau khoảng 45 giây trong cuộc họp, một **thông báo nhỏ ở góc dưới bên phải** hỏi **"Có GHI ÂM và TÓM TẮT cuộc họp này không?"**: **Có, ghi âm** = ghi như bình thường, **Không ghi** = xóa phần vừa ghi, không tạo biên bản (cuộc gọi nhanh, chuyện riêng). Không bấm gì, bấm ✕ hoặc cúp máy trước khi trả lời = tự động ghi. Chuông gọi hay cuộc gọi dưới 45 giây sẽ không hỏi.
   - Rời họp rồi quay lại trong 3 phút: thông báo hỏi **"Cùng cuộc họp"** (ghi tiếp vào cùng biên bản, mặc định) hay **"Cuộc họp khác"** (tách thành biên bản riêng và hỏi có ghi âm không).
   - Vài phút sau khi rời họp sẽ hiện thông báo **"Biên bản cuộc họp đã sẵn sàng. Mở ngay?"**
   - Trên Desktop có 5 lối tắt:
     - **"Biên bản cuộc họp"**: trang **Danh sách cuộc họp**, ghi trạng thái từng cuộc bằng tiếng Việt (có biên bản / không có lời nói / đã bỏ qua / lỗi, sẽ thử lại lúc mấy giờ) và link mở biên bản. Tên file biên bản có chủ đề cuộc họp.
     - **"Kiểm tra ghi âm cuộc họp"**: dòng **KẾT LUẬN** ở đầu cho biết mọi thứ bình thường hay cần sửa gì.
     - **"Bỏ qua cuộc họp này (không ghi âm)"**: cuộc họp riêng tư, phần đã ghi bị xóa.
     - **"Gia hạn đăng nhập Claude"**: khi biên bản báo lỗi đăng nhập; xong là các biên bản lỗi tự được tạo lại.
     - **"Tạo lại biên bản lỗi"**: tạo lại ngay các biên bản lỗi trong 30 ngày.
   - **Cập nhật bản mới**: bấm đúp `CAP_NHAT.cmd` trong thư mục cài (giữ nguyên cấu hình và dữ liệu; cài bằng ZIP cũng được).
   - Có sự cố (không mở được mic, đổi tai nghe mà không ghi được, ổ đĩa đầy...) sẽ hiện thông báo **ngay trong lúc họp** để bạn sửa kịp.

Gỡ cài đặt: bấm đúp `GO_CAI_DAT.cmd`. Biên bản đã có được giữ lại.

> Hãy báo cho người tham dự biết cuộc họp đang được ghi âm.

---

## Chức năng

| Chức năng | Mô tả |
|---|---|
| Tự phát hiện cuộc họp | Mỗi 3 giây hỏi Windows Core Audio xem Teams có đang mở luồng loa/mic không (kể cả khi bạn tắt mic). Có ~6 giây là bắt đầu ghi |
| Ghi âm 2 luồng, cắt theo phút | **Loa** (= "Người khác") và **mic** (= "Tôi") được ghi thành các file WAV dài `chunk_min` phút (mặc định **5 phút**). File được xoay vòng giữa hai lần đọc buffer nên **không mất âm thanh giữa 2 file** |
| Chép lời song song với ghi âm | Một bên ghi, một bên chép: xong file nào, luồng nền đưa file đó vào `faster-whisper large-v3` (GPU hoặc CPU) trong khi vẫn ghi tiếp |
| Chịu được rớt mạng | Teams mất âm thanh 30 giây → **tạm dừng ghi** (không ghi mic khi bạn đã rời họp). Vào lại trong **3 phút** → ghi tiếp vào **cùng cuộc họp** |
| Ghi đúng thiết bị Teams dùng | Ghi loa/mic mà **Teams đang thực sự dùng** (tai nghe Bluetooth, thiết bị chọn riêng trong Teams), không chỉ thiết bị mặc định của Windows. Teams chuyển thiết bị giữa chừng → ghi theo. Tắt mic trong Teams không làm đổi mic đang ghi |
| Chịu được cắm/rút tai nghe | Mỗi 3 giây kiểm tra: luồng ghi bị lỗi (thiết bị bị rút) hoặc thiết bị cần ghi đổi (cắm tai nghe, Bluetooth) → **tự mở lại thiết bị mới**, ghi tiếp vào cùng cuộc họp, chỉ mất vài giây. Thiết bị chưa sẵn sàng thì tự thử lại mỗi 3 giây |
| Gập máy (Sleep) | Nhận ra máy vừa ngủ dậy: phần ghi được chốt **đúng lúc gập máy** (giờ kết thúc không bị cộng thời gian ngủ). Ngủ quá 3 phút thì cuộc họp kết thúc ở đó, không gộp với cuộc họp sau |
| Không ghi mãi | Một cuộc họp tối đa **4 tiếng** (quá thì tách sang cuộc họp mới). Im lặng hoàn toàn **15 phút** (Teams bị treo, quên rời họp) → tự kết thúc |
| Báo lỗi ngay lúc họp | Thông báo hiện ngay khi: không mở được mic/loa, mất thiết bị quá 1 phút, Teams có tiếng mà trình ghi không thu được gì (sai thiết bị), ổ đĩa sắp đầy / đầy. Cuộc họp dài ≥ 10 phút mà không thu được âm thanh nào → báo lỗi thay vì im lặng bỏ qua |
| Biên bản minh bạch | HTML ghi rõ **mọi khoảng không ghi âm được** (giờ, độ dài, lý do), "thời lượng họp" và "thời gian có âm thanh", và cảnh báo khi luồng loa hoặc mic im lặng cả cuộc họp |
| Claude chỉ tóm tắt khi họp **thật sự** xong | Chỉ khi hết 3 phút chờ mà không vào lại, và mọi đoạn đã chép lời xong. Xem [Khi nào Claude được tóm tắt](#khi-nào-claude-được-tóm-tắt) |
| Biên bản theo mẫu **Action-Oriented Minutes** | Mẫu biên bản doanh nghiệp phổ biến (Atlassian, Asana): Mục tiêu · Nội dung chính (theo chủ đề) · Quyết định đã chốt · Việc cần làm (bảng: Việc / Người phụ trách / Hạn, mỗi việc đúng 1 người) · Câu hỏi còn mở · Độ tin cậy. Đổi mẫu: sửa `RECAP_PROMPT` trong `meeting_recorder.py` |
| Chịu lỗi | Một đoạn lỗi Whisper chỉ mất đoạn đó (tự thử lại tối đa 3 lần, kể cả khi Whisper làm sập chương trình). Script chết giữa cuộc họp → tự bật lại trong ~10 giây và **nhận lại** cuộc họp đang dở. Lỗi tạm thời (file bị khóa...) không cắt đôi cuộc họp. Tắt máy/khởi động lại → lần chạy sau tự xử lý nốt. Claude lỗi (mất mạng, hết lượt) → **tự thử lại mỗi giờ trong 3 ngày**. Claude trả về câu báo lỗi thay vì biên bản → bị loại, coi là lỗi để thử lại. `settings.ini` gõ sai một dòng → dùng giá trị mặc định, ghi cảnh báo vào log |
| **Một file HTML** cho người đọc | `Documents\MeetingNotes\YYYY\MM\DD\Recap_*.html`: biên bản, transcript gốc (thu gọn), link tới thư mục dữ liệu. Claude lỗi thì HTML vẫn có transcript kèm cảnh báo |
| Dữ liệu và log để trace | Audio, transcript, log từng cuộc họp ở `data\YYYY\MM\DD\<giờ>\`; log ứng dụng theo ngày ở `logs\YYYY\MM\` |
| Tự chạy, tự hồi phục | Task Scheduler (khi đăng nhập + kiểm tra mỗi 5 phút) → tiến trình giám sát → tiến trình ghi. Máy chặn Task Scheduler thì tự chuyển sang khóa registry `Run` |
| Riêng tư | Âm thanh không rời máy, lưu 16 kHz mono (~0,25 GB/giờ họp), tự xóa định kỳ sau 7 ngày (file chữ được giữ). Chỉ phần chữ của transcript được gửi lên Anthropic qua Claude Code. Lời nói **sau lúc rời Teams** (30 giây chờ xác nhận) bị bỏ khỏi transcript. Thông báo "biên bản đã sẵn sàng" chỉ hiện **khi không còn họp** (không lộ lên màn hình đang chia sẻ), không chiếm bàn phím, nút mặc định là "No" |

## Cách hoạt động

```
Đăng nhập Windows / mỗi 5 phút
   │  Task Scheduler (hoặc HKCU\...\Run nếu Task Scheduler bị chặn)
   ▼
supervisor  (pythonw ... --supervise)   ── watcher chết? bật lại sau ~10 giây
   │
   ▼
watcher: mỗi 3 giây kiểm tra Teams có đang dùng loa/mic
   │  có ≥ 6 giây
   ▼
GHI ÂM ──► chunk_001 ──► chunk_002 ──► ... (mỗi file chunk_min phút)
              │             │
              ▼             ▼
        Whisper chép lời từng file (luồng nền, song song với cuộc họp)
   │
   │  Teams nhả âm thanh ≥ 30 giây
   ▼
TẠM DỪNG ghi, chờ 5 phút ──► Teams quay lại? ──► có: GHI TIẾP, cùng cuộc họp
   │ không
   ▼
Chép nốt đoạn cuối + gộp ──► transcript.md ──► claude -p ──► Recap_*.html
```

### Khi nào Claude được tóm tắt

Cuộc họp dài thì file cứ sinh ra liên tục, nhưng **mỗi file chỉ được chép lời, không bao giờ kích hoạt Claude**. Claude chỉ chạy khi đủ cả các điều kiện sau:

1. **Teams nhả hết loa/mic liên tục ≥ 30 giây.** Trong cuộc họp, luồng loa của Teams luôn mở kể cả khi mọi người im lặng hay bạn tắt mic, nên im lặng không bị hiểu nhầm là hết họp. Lúc này việc ghi **tạm dừng**.
2. **Không quay lại trong `end_grace_min` phút** (mặc định 3). Rớt mạng, Teams treo, vào lại phòng: ghi tiếp vào **cùng cuộc họp**, HTML ghi chú "gián đoạn N lần".
3. **Mọi đoạn đã chép lời xong.** Hàng đợi chỉ có một worker chạy lần lượt, nên việc tổng hợp luôn nằm sau mọi đoạn của cuộc họp đó. Trước khi gọi Claude, bước tổng hợp còn kiểm tra lại và chép nốt các đoạn còn thiếu.

Log ghi rõ từng mốc: `chunk_00X closed -> transcription queued` → `Teams audio released -> recording paused` → (`Teams back -> recording resumed`) → `meeting over -> finalize queued` → `all N chunk files processed -> Claude recap` → `finalized`.

Lưu ý: hai cuộc họp liền nhau (rời cuộc A rồi vào cuộc B trong vòng `end_grace_min` phút) hiện **bị gộp chung một biên bản**. Đang thu thập tiêu đề cửa sổ Teams (`session.log`, dòng `Teams windows:`) để tự tách theo tên cuộc họp ở bản sau.

### Bạn sẽ thấy gì

```
Documents\MeetingNotes\                      ← CHỈ có file .html để mở xem
  2026\12\03\
    Recap_2026-12-03_0900.html
    Recap_2026-12-03_1503.html

<thư mục cài>\data\                          ← dữ liệu gốc, dùng khi cần trace / sự cố
  2026\12\03\2026-12-03_150312\
    session.json            trạng thái: done / partial / recap_failed, các phần ghi, đường dẫn html
    session.log             log riêng của cuộc họp này
    chunk_001_speaker.wav   chunk_001_mic.wav      audio đoạn đầu
    chunk_001_speaker.json  chunk_001_mic.json     kết quả chép lời của đoạn đó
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
| Python | 3.10+ (khuyên dùng 3.12, 64-bit) |
| Claude | Tài khoản Claude có quyền dùng **Claude Code** (Pro/Team...) |
| GPU (khuyên dùng) | NVIDIA, VRAM ≥ 6 GB. Không có vẫn chạy bằng CPU (installer tự chọn model `large-v3-turbo`) |
| Ổ đĩa | ~5 GB cài đặt (CUDA ~2 GB, model ~3 GB) + audio ~0,25 GB/giờ họp (giữ 7 ngày, tối đa 20 GB) |
| Quyền | Không cần admin. **Không cần PowerShell** |
| Mạng | Chỉ lúc cài (pip, tải model) và khi Claude viết biên bản |

---

## Cài đặt

Mọi lệnh dưới đây chạy trong **Command Prompt** (`Win + R` → gõ `cmd` → Enter). Chạy trong PowerShell hay Windows Terminal cũng được.

### 1. Cài Python

Tải Python 3.12 từ python.org và **tick "Add python.exe to PATH"** khi cài. Hoặc:

```
winget install -e --id Python.Python.3.12
```

Mở cửa sổ cmd mới, kiểm tra: `python --version` (hoặc `py --version`).

### 2. Cài và đăng nhập Claude Code CLI

Cài theo hướng dẫn chính thức (docs.claude.com > Claude Code > Setup). Máy chặn PowerShell thì dùng bản cài cho cmd trong cùng trang đó. Sau đó đăng nhập:

```
claude
```

Đăng nhập trên trình duyệt, xong gõ `/exit`. Kiểm tra chế độ không tương tác (script dùng đúng lệnh này):

```
echo Tra loi dung mot tu: OK | claude -p --output-format text
```

**Bắt buộc để chạy tự động lâu dài:** Claude Code tự cảnh báo *"this sign-in ends between … use claude setup-token for unattended jobs"*, tức đăng nhập thường hết hạn sau vài ngày. `CAI_DAT.cmd` có bước tạo token. Làm tay thì tạo token dài hạn rồi lưu vào biến môi trường:

```
claude setup-token
setx CLAUDE_CODE_OAUTH_TOKEN "<dán token vào đây>"
```

Đăng xuất rồi đăng nhập lại Windows để biến có hiệu lực.

**Token có hạn 1 năm** (theo tài liệu Claude Code; không chọn được thời hạn dài hơn, cũng không có lệnh xem ngày hết hạn). Khi tạo token qua `CAI_DAT.cmd`, ngày tạo được lưu vào `CLAUDE_CODE_OAUTH_TOKEN_CREATED`:
- `status.cmd` hiện ngày hết hạn ước tính.
- **Còn 30 ngày thì trình ghi hiện thông báo nhắc** (mỗi ngày một lần).
- Gia hạn: bấm đúp lại `CAI_DAT.cmd`, chọn `Y` ở câu hỏi token.

### 3. Lấy code và chạy installer

Có git:

```
git clone https://github.com/hahungdev99/tools-local-meeting-scribe.git "%USERPROFILE%\MeetingScribe"
cd /d "%USERPROFILE%\MeetingScribe"
```

Không có git: trên GitHub bấm **Code → Download ZIP**, giải nén vào `%USERPROFILE%\MeetingScribe`.

Chạy installer:

```
scripts\install.cmd
```

Installer sẽ:
1. Tìm Python (`py -3.12`, `py -3`, `python`, bản cài riêng người dùng). **Không có thì tự tải và cài Python 3.12 cho riêng người dùng** từ python.org (không cần admin).
2. Tạo `.venv`, cài thư viện đã khóa phiên bản.
3. Tự phát hiện GPU NVIDIA (`nvidia-smi`) và cài thêm thư viện CUDA. Máy chỉ có CPU thì đặt `model = large-v3-turbo`.
4. Tạo `settings.ini` từ `settings.example.ini`.
5. Tải model Whisper một lần (~3 GB, lưu ở `%USERPROFILE%\.cache\huggingface\`).
6. **Claude Code:** chưa có thì cài bằng bộ cài chính thức `claude.ai/install.cmd`; chưa đăng nhập thì mở cửa sổ đăng nhập.
7. **Đăng ký tự khởi động** và chạy luôn (xem [Tự khởi động](#tự-khởi-động-và-tự-hồi-phục)).

`CAI_DAT.cmd` chạy đúng installer này, rồi thêm: lối tắt Desktop, bước tạo token dài hạn, ghi thử 60 giây.

Tùy chọn: `scripts\install.cmd --cpu` / `--gpu` (ép chế độ), `--chunk-min 10`, `--no-task` (không tự khởi động), `--skip-model`, `--no-claude`.

Kiểm tra sau khi cài:

```
scripts\status.cmd
```

### 4. Test thủ công

Phát một video có tiếng nói hoặc tự nói vào mic, rồi chạy **selftest**: ghi thử **đúng như chế độ chạy nền** (một task tạm trong Task Scheduler, tự xóa sau khi xong). Ví dụ ghi 5 phút, cắt mỗi 2 phút, sẽ ra 3 đoạn: hai đoạn đầu được chép lời ngay trong lúc đang ghi, Claude chỉ chạy sau khi hết 5 phút.

```
scripts\selftest.cmd 300 2
```

Kết quả in ra gồm: các luồng đã ghi được (speaker, mic), trạng thái, đường dẫn file HTML và thư mục dữ liệu, cuối cùng là `SELF-TEST PASSED` hoặc `FAILED`.

Ngoài ra có `scripts\test_record.cmd 300 2`: ghi ngay trong cửa sổ cmd và in tiến độ mỗi 5 giây. **Trên máy có Kaspersky, cách này bị chặn mic/loa** (`[Errno -9996]`) vì Kaspersky chặn Python mở thiết bị âm thanh khi được khởi chạy từ file `.cmd`. Chế độ chạy nền và `selftest.cmd` không bị ảnh hưởng.

### 5. Test với cuộc họp thật

1. Trong Teams bấm **Meet now**, **bật mic và nói vài câu thật** trong vài phút (im lặng dễ khiến Whisper "bịa" câu).
2. Rời cuộc họp. Biên bản xuất hiện sau khoảng **3,5 phút** (30 giây nhận biết + 3 phút chờ) cộng thời gian Claude viết.
3. Mở `Documents\MeetingNotes\<năm>\<tháng>\<ngày>\`.

Nếu không có file: `scripts\status.cmd` rồi mở `session.log` của cuộc họp đó.

<details>
<summary>Log một lần chạy thành công</summary>

```
INFO supervisor started (pid=...)
INFO watcher started (model=large-v3, lang=vi, chunk=120s, end_grace=300s, ...)
INFO [2026-12-03_150312] recording part from chunk 001: out=Speakers (...) | mic=Microphone Array (...) | chunk=120s
INFO [2026-12-03_150312] meeting detected -> recording
INFO [2026-12-03_150312] chunk_001_speaker.wav closed -> transcription queued (queue=1)
INFO whisper large-v3 on CUDA
INFO [2026-12-03_150312] chunk_001_speaker.wav: 9 segs (120s audio, 14s)
INFO [2026-12-03_150312] Teams audio released -> recording paused, meeting kept open 300s for a rejoin
INFO [2026-12-03_150312] Teams back -> recording resumed in the same meeting
INFO [2026-12-03_150312] recording part from chunk 008: ...
INFO [2026-12-03_150312] Teams audio released -> recording paused, meeting kept open 300s for a rejoin
INFO [2026-12-03_150312] meeting over (recorded 1460s) -> finalize queued
INFO [2026-12-03_150312] all 26 chunk files processed (0 failed) -> Claude recap
INFO [2026-12-03_150312] finalized: status=done, 96 segs, html=...\Recap_2026-12-03_1503.html
INFO whisper model released
```

</details>

---

## Tự khởi động và tự hồi phục

`scripts\install.cmd` (hoặc `scripts\register_task.cmd`) cài 3 lớp bảo vệ:

| Lớp | Cơ chế | Khi nào có tác dụng |
|---|---|---|
| 1. Task Scheduler | Task **"Teams Meeting Recorder"** tạo bằng `schtasks.exe` (không cần admin, không cần PowerShell): chạy **khi đăng nhập** và **mỗi 5 phút**, `IgnoreNew` nên không chạy trùng; chạy cả khi dùng pin | Khởi động lại máy, đăng nhập lại, tiến trình giám sát bị tắt |
| 1'. Khóa `Run` (dự phòng) | Nếu IT chặn Task Scheduler, installer tự ghi `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` | Mỗi lần đăng nhập |
| 2. Supervisor | Tiến trình `--supervise` chạy watcher như tiến trình con, **watcher chết là bật lại sau ~10 giây** | Lỗi bất ngờ, crash thư viện âm thanh |
| 3. Mutex | `Global\TeamsMeetingRecorder` và `...Supervisor`: không bao giờ có 2 bản cùng ghi | Mọi lúc |

Phục hồi dữ liệu:
- Watcher chết **giữa cuộc họp** và được bật lại trong 5 phút → **nhận lại** cuộc họp đó, ghi tiếp vào cùng biên bản.
- Tắt máy giữa cuộc họp → lần đăng nhập sau xử lý nốt phần đã ghi và ra biên bản (có cảnh báo "bị dừng đột ngột").
- Claude lỗi → HTML có transcript + cảnh báo; tự thử lại ở các lần khởi động sau (tối đa 3 lần), hoặc chạy `scripts\reprocess.cmd`.

`scripts\status.cmd` cho biết đang dùng cơ chế nào, task có bị **Disabled** không, có bao nhiêu tiến trình đang chạy, và dòng `alive` cuối cùng (ghi mỗi 30 phút).

---

## Sử dụng hằng ngày

Sau khi cài, **không cần làm gì**: cứ họp bằng Teams desktop, file HTML xuất hiện trong `Documents\MeetingNotes` vài phút sau khi rời họp.

| Việc | Lệnh (cmd, trong thư mục cài) |
|---|---|
| Kiểm tra sức khỏe, cuộc họp gần nhất, log hôm nay | `scripts\status.cmd` |
| Ghi thử N giây, cắt mỗi M phút (giống chế độ chạy nền) | `scripts\selftest.cmd 300 2` |
| Xử lý lại một cuộc họp (thử lại đoạn lỗi, viết lại biên bản) | `scripts\reprocess.cmd "data\2026\12\03\2026-12-03_150312"` |
| Khởi động lại sau khi sửa `settings.ini` | `scripts\restart.cmd` |
| Đổi số phút cắt cho chạy nền (ví dụ sau khi test xong 2 phút) | `scripts\register_task.cmd 10` |
| Đăng ký lại tự khởi động (sau khi đổi thư mục cài) | `scripts\register_task.cmd` |
| Gỡ cài đặt | `scripts\uninstall.cmd` |

CLI của script, cho người muốn chạy trực tiếp:

```
meeting_recorder.py --supervise     # chạy nền: watcher + tự bật lại khi chết
meeting_recorder.py                 # chạy nền: chỉ watcher
meeting_recorder.py --test 20       # ghi 20 giây ngay rồi xử lý
meeting_recorder.py --download      # tải model Whisper một lần
meeting_recorder.py --process DIR   # xử lý lại một thư mục cuộc họp trong data\
meeting_recorder.py --recap X.md    # tạo biên bản cho một transcript .md bất kỳ
# mọi chế độ đều nhận thêm:  --chunk-min N
setup_tool.py register | unregister | start | stop | restart | status | set KEY VALUE | uninstall
```

> **Máy có Kaspersky** (đã kiểm tra thực tế): Python bị chặn mở mic/loa (`[Errno -9996] Invalid device`) khi chạy dạng `python meeting_recorder.py`, **hoặc khi được khởi chạy từ file `.cmd`/`.bat`**. Chế độ chạy nền (Task Scheduler gọi thẳng `pythonw -c "runpy..."`) **không bị chặn**, nên ghi âm tự động vẫn hoạt động; để thử, dùng `selftest.cmd`. Cách bền vững là xin IT thêm ngoại lệ cho `.venv\Scripts\python.exe` và `pythonw.exe`.

### Trạng thái một cuộc họp (`session.json` → `status`)

| Status | Ý nghĩa | Tự xử lý |
|---|---|---|
| `recording` / `paused` | Đang ghi / đang chờ 3 phút xem có vào lại không | Script bị tắt ở trạng thái này → lần chạy sau nhận lại (nếu chưa quá 3 phút) hoặc chốt luôn |
| `processing` | Đang chép lời / viết biên bản | Bị gián đoạn → lần chạy sau làm tiếp (tối đa 3 lần) |
| `done` | Thành công | Audio tự xóa sau `audio_keep_days` ngày (áp dụng cho mọi trạng thái, xem mục Dọn audio) |
| `partial` | Có biên bản nhưng một số đoạn lỗi chép lời 3 lần (HTML ghi rõ đoạn nào) | Audio của đoạn lỗi được **giữ 30 ngày**; chạy `reprocess.cmd` để thử lại |
| `recap_failed` | Có transcript nhưng Claude lỗi; HTML chỉ có transcript + cảnh báo | Tự thử lại mỗi giờ trong 3 ngày đầu, sau đó mỗi ngày, tới 30 ngày; **tạo lại ngay khi một biên bản khác chạy được** hoặc khi bấm "Gia hạn đăng nhập Claude" / "Tạo lại biên bản lỗi" |
| `no_speech` | Không nhận ra câu nói nào (chuông, âm báo, cuộc gọi trống): **không tạo HTML, không thông báo** | Phần chữ vẫn giữ trong `data\` để tra lại; audio xóa theo lịch |
| `no_audio` | Cuộc họp ≥ 10 phút mà **không thu được âm thanh nào** (sai thiết bị, mic bị chặn): không tạo HTML nhưng **có thông báo lỗi** | Kiểm tra mic/loa theo hướng dẫn trong thông báo |
| `discarded` | Cuộc gọi quá ngắn, hoặc bạn bấm **"Bỏ qua cuộc họp này"** | Dữ liệu bị xóa |

---

## Cấu hình: `settings.ini`

Mở `settings.ini` trong thư mục cài bằng Notepad, sửa, rồi chạy `scripts\restart.cmd`. Thứ tự ưu tiên: tham số dòng lệnh (`--chunk-min`) > biến môi trường `MR_*` > `settings.ini` > mặc định trong code.

| Khóa | Mặc định | Biến môi trường | Ý nghĩa |
|---|---|---|---|
| `chunk_min` | `5` | `MR_CHUNK_MIN` | Độ dài mỗi file ghi âm (phút, tối thiểu 0,5). Mỗi file được chép lời ngay khi đóng, nên biên bản chỉ cần chờ đoạn cuối |
| `end_grace_min` | `3` | `MR_END_GRACE_MIN` | Chờ bao nhiêu phút sau khi Teams nhả âm thanh trước khi chốt cuộc họp |
| `model` | `large-v3` | `MR_MODEL` | `large-v3-turbo` cho máy chỉ có CPU |
| `language` | `auto` | `MR_LANG` | Ngôn ngữ chép lời. `auto` = tự nhận từng đoạn ~30 giây (họp tiếng Việt, tiếng Anh hoặc xen kẽ). Có thể ép cố định `vi`, `en`, `ja`... Biên bản **luôn viết bằng tiếng Việt** (giữ nguyên tên riêng, thuật ngữ tiếng Anh) |
| `audio_keep_days` | `7` | `MR_AUDIO_KEEP_DAYS` | Giữ audio bao nhiêu ngày sau cuộc họp. `0` = xóa ngay khi xử lý xong, `-1` = giữ mãi. Xem mục Dọn audio |
| `audio_max_gb` | `20` | `MR_AUDIO_MAX_GB` | Tổng dung lượng audio tối đa; vượt thì xóa file cũ nhất trước. `0` = không giới hạn |
| `ask_consent` | `1` | `MR_ASK_CONSENT` | Hỏi "có ghi âm và tóm tắt cuộc họp này không?" khi vào họp (Yes/No; không trả lời = ghi). `0` = không hỏi |
| `consent_timeout_sec` | `60` | `MR_CONSENT_TIMEOUT_SEC` | Sau bao nhiêu giây không trả lời thì câu hỏi tự đóng và ghi âm |
| `consent_delay_sec` | `45` | `MR_CONSENT_DELAY_SEC` | Hỏi sau bao nhiêu giây trong cuộc gọi (vẫn ghi từ đầu; chuông / cuộc gọi ngắn không bị hỏi) |
| `drop_muted_speech` | `1` | `MR_DROP_MUTED` | Bỏ lời "Tôi" nói trong lúc đang tắt mic trên Teams (đọc nút mic của Teams) |
| `notify` | `1` | `MR_NOTIFY` | Hiện thông báo "Biên bản đã sẵn sàng. Mở ngay?" (hoặc báo lỗi Claude) khi xong một cuộc họp |
| `out_dir` | `%USERPROFILE%\Documents\MeetingNotes` | `MR_OUT_DIR` | Nơi chứa file HTML |
| `home` | thư mục cài | `MR_HOME` | Nơi chứa `data\` và `logs\` |

Hằng số trong [meeting_recorder.py](meeting_recorder.py): `START_AFTER_POLLS` (~6 giây để bắt đầu/ghi tiếp), `STOP_AFTER_POLLS` (~30 giây để tạm dừng), `MIN_MEETING_SEC` (60, cuộc gọi ngắn hơn bị bỏ), `MAX_ATTEMPTS` (3), `RECAP_PROMPT`, `HALLUCINATIONS`.

---

## Xử lý sự cố

Bắt đầu bằng `scripts\status.cmd`, rồi mở `session.log` trong thư mục `data\...` của cuộc họp (link ở cuối file HTML).

| Triệu chứng | Nguyên nhân | Cách xử lý |
|---|---|---|
| `status.cmd` báo `autostart: none` hoặc `(DISABLED)` | Chưa đăng ký, hoặc task bị tắt | `scripts\register_task.cmd` |
| `0 recorder process(es) running` | Tiến trình bị tắt | `scripts\restart.cmd`; xem log hôm nay |
| Không có `meeting detected` dù đã họp | Họp bằng Teams trên trình duyệt | Dùng app Teams desktop |
| `test_record.cmd`: `[Errno -9996] Invalid device` | Kaspersky chặn Python mở mic/loa khi khởi chạy từ file `.cmd` | Dùng `selftest.cmd` (chạy như chế độ nền); xin IT ngoại lệ cho `python.exe`/`pythonw.exe` trong `.venv` |
| `selftest.cmd` báo `FAIL: no recording was created` | Chế độ chạy nền cũng bị chặn mic/loa | Xem log hôm nay (`status.cmd`); bắt buộc xin IT ngoại lệ |
| `install.cmd`: `Python 3.10+ not found` | Chưa cài Python hoặc chưa thêm vào PATH | Cài lại Python, tick "Add python.exe to PATH" |
| `pip` lỗi kết nối khi cài | Mạng công ty chặn/proxy | Đặt `set HTTPS_PROXY=http://proxy:port` rồi chạy lại `install.cmd` |
| `unexpected keyword argument 'metadata_errors'` | PyAV quá mới | `.venv\Scripts\python.exe -m pip install av==18.1.1` |
| `CUDA failed (...) -> CPU int8` | Không có GPU NVIDIA, thiếu thư viện CUDA, lỗi driver | `scripts\install.cmd --gpu`, cập nhật driver; hoặc đặt `model = large-v3-turbo` |
| HTML có cảnh báo "Chưa tạo được biên bản" | Claude Code chưa đăng nhập / token hết hạn / mất mạng | Chạy lại lệnh test ở bước 2, `claude setup-token`, rồi `reprocess.cmd` |
| HTML có cảnh báo "đoạn bị lỗi chép lời" | Whisper lỗi trên đoạn đó | Xem `chunk_XXX_*.err` (có traceback), sửa rồi `reprocess.cmd` |
| Một cuộc họp ra 2 file HTML | Teams mất âm thanh lâu hơn `end_grace_min` | Tăng `end_grace_min` |
| Hai cuộc họp liền nhau thành 1 file HTML | Cách nhau dưới `end_grace_min` | Giảm `end_grace_min` |
| Phần "Người khác" trống (HTML cảnh báo "Không thu được âm thanh từ loa") | Teams phát ra thiết bị khác loa mặc định của Windows | Trong Teams > Cài đặt > Thiết bị chọn loa/mic **"Default"**, để Teams luôn dùng đúng thiết bị mà chương trình đang ghi |
| HTML có cảnh báo "Có khoảng KHÔNG ghi âm được" | Thiết bị bị rút/lỗi, đổi thiết bị, Teams rớt mạng, hoặc chương trình khởi động lại | Xem giờ và lý do trong cảnh báo. Đổi thiết bị thường chỉ mất vài giây; khoảng dài nghĩa là thiết bị không mở lại được (xem `session.log`) |
| Transcript bị lặp nội dung | Dùng loa ngoài nên mic thu lại tiếng loa | Dùng tai nghe |
| Câu kiểu "hãy đăng ký kênh..." | Whisper bịa câu khi gặp im lặng/nhiễu | Script đã lọc các câu quen thuộc; luôn đọc lại biên bản |

---

## Giới hạn và lưu ý (đọc trước khi dùng)

**Quyền riêng tư và tuân thủ**
- Đây là **ghi âm cuộc họp**. Hãy **báo cho người tham dự** và tuân thủ quy định của công ty.
- Script **không hiện diện trong phòng họp**, người khác không biết đang bị ghi.
- **Tắt mic (mute) trong Teams không làm script ngừng ghi mic** (script mở mic trực tiếp từ Windows), nhưng script đọc nút mic của Teams và **bỏ lời "Tôi" nói trong lúc đang tắt mic** khỏi transcript và biên bản (`drop_muted_speech`). Phần audio mic trong lúc tắt mic cũng bị **xóa âm (ghi đè im lặng)** trên máy. Nếu không đọc được nút mic (Teams đổi giao diện), log ghi rõ và lời nói được giữ nguyên.
- **Dùng loa laptop (không tai nghe)**: mic thu lại cả tiếng người khác phát ra loa. Script tự bỏ câu bên "Tôi" khi nó **lặp lại nguyên văn** câu bên "Người khác" cùng lúc (±1 giây, trùng từ 4 chữ liền trở lên), nên câu trả lời thật của bạn không bị bỏ nhầm; để việc của người khác không bị giao nhầm cho bạn. Đeo tai nghe vẫn cho kết quả tốt nhất.
- Cuộc họp/cuộc gọi riêng tư: bấm đúp lối tắt **"Bỏ qua cuộc họp này (không ghi âm)"** trên Desktop (bấm trước khi vào họp cũng được, có hiệu lực 5 phút).
- Luồng loa ghi **mọi âm thanh phát ra loa** (nhạc, video, âm báo), không riêng Teams.
- Audio được giữ trên máy 7 ngày (mặc định) trong `data\`. Đặt `audio_keep_days = 0` nếu muốn xóa ngay sau khi xử lý xong.

### Dọn audio định kỳ

File audio nặng hơn nhiều so với file chữ (16 kHz mono: ~0,12 GB mỗi giờ cho mỗi kênh). Script tự dọn **khi khởi động, sau mỗi cuộc họp và mỗi 6 giờ** (lúc không họp):

| Loại file | Giữ bao lâu |
|---|---|
| Audio đã chép lời xong (mọi trạng thái: `done`, `no_speech`, `recap_failed`, `partial`, phiên bị bỏ dở) | `audio_keep_days` ngày (mặc định 7) |
| Audio của đoạn chép lời bị lỗi (chưa có bản chữ, là bản duy nhất của lời nói đó) | 30 ngày, để còn chạy `reprocess.cmd` |
| **Tổng audio vượt `audio_max_gb` (mặc định 20 GB)** | Xóa ngay các file **cũ nhất** (kể cả audio đoạn lỗi, không chờ đủ 7 / 30 ngày) đến khi tổng dưới 20 GB |
| Bản chữ (`chunk_*.json`, `transcript.md`), biên bản HTML, log | Giữ mãi (vài KB mỗi cuộc họp) |

Không bao giờ xóa audio của cuộc họp đang ghi hoặc đang xử lý. `scripts\status.cmd` hiện dung lượng audio đang chiếm.
- Phần chữ của transcript được gửi lên Anthropic qua Claude Code. Âm thanh thì không rời máy.

**Kỹ thuật**
- Chỉ nhận diện **app Teams desktop**. Teams web, Zoom, Google Meet chưa được hỗ trợ.
- "Tôi" / "Người khác" chỉ tách theo nguồn (mic hay loa), **không tách được từng người** trong nhóm "Người khác".
- Ở ranh giới giữa 2 file, một từ đang nói dở có thể bị Whisper nghe sai (âm thanh không mất, chỉ bị cắt đôi).
- Chương trình ghi **loa/mic mặc định của Windows**. Khi thiết bị mặc định đổi (cắm/rút tai nghe, Bluetooth) nó tự chuyển theo trong vòng ~3 giây; vài giây đó không có âm thanh và được ghi chú trong biên bản. Nếu Teams được đặt dùng một thiết bị cố định khác với mặc định của Windows, phần "Người khác"/"Tôi" có thể trống: chọn "Default" trong Teams.
- Máy ngủ giữa cuộc họp thì mất phần ghi trong lúc ngủ.
- Biên bản ra sau khi rời họp khoảng `end_grace_min` phút + 30 giây + thời gian Claude viết.
- Chép lời chạy trong lúc họp: trên GPU gần như không ảnh hưởng; trên CPU Whisper dùng một nửa số nhân để chừa chỗ cho Teams.
- Tốc độ đo thực tế với large-v3: GPU RTX 5070 ~**12× nhanh hơn thời lượng họp**; CPU i7-14700HX ~**0,5×**.
- Whisper có thể bịa câu khi gặp đoạn im lặng ("Careless Whisper", FAccT 2024). **Luôn đọc lại biên bản trước khi gửi.**

---

## Gỡ cài đặt

```
scripts\uninstall.cmd
```

Gỡ tự khởi động (task và khóa Run), dừng tiến trình, xóa `.venv`. Thêm `--remove-data` để xóa `data\` + `logs\`, `--remove-model` để xóa model Whisper. File HTML trong `Documents\MeetingNotes` **không bao giờ** bị xóa.

---

## Cấu trúc repo

```
CAI_DAT.cmd              # bấm đúp để cài (người không biết code)
GO_CAI_DAT.cmd           # bấm đúp để gỡ
meeting_recorder.py      # logic chính: phát hiện họp, ghi chunk, tạm dừng/ghi tiếp, worker, recap, html, supervisor
setup_tool.py            # tự khởi động (schtasks XML / khóa Run), start/stop, status, settings (chỉ dùng stdlib)
settings.example.ini     # mẫu cấu hình (installer copy thành settings.ini)
requirements.txt         # thư viện đã khóa phiên bản
requirements-gpu.txt     # thư viện CUDA (chỉ máy có GPU NVIDIA)
scripts\                 # chạy bằng cmd.exe, không cần PowerShell
  install.cmd  register_task.cmd  status.cmd  selftest.cmd  test_record.cmd
  reprocess.cmd  restart.cmd  uninstall.cmd  _python.cmd (nội bộ)
data\  logs\  settings.ini  .venv\     # tạo khi chạy, không commit
```

## Hướng phát triển

- **Chỉ ghi âm thanh của Teams**, không phụ thuộc thiết bị: Windows process loopback (`ActivateAudioInterfaceAsync`; thư viện Python: ProcTap).
- **Nén audio** (Opus/FLAC) sau khi chép lời để giảm dung lượng.
- **Model tiếng Việt chuyên biệt**: PhoWhisper (VinAI). Nên so sánh với large-v3 trên bản ghi thật.
- **Tách từng người nói**: WhisperX + pyannote.
- **Thông báo Windows** khi lỗi (mic bị chặn, token hết hạn, ổ đầy).
- **Hỗ trợ Zoom / Google Meet / Teams web**.
