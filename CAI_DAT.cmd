@echo off
rem ======================================================================
rem  CAI DAT - bam dup (double-click) file nay de cai. Khong can quyen admin.
rem ======================================================================
title Cai dat - Teams Meeting Recorder
setlocal EnableExtensions
cd /d "%~dp0"
echo ======================================================================
echo   CAI DAT TU DONG GHI AM + BIEN BAN CUOC HOP MICROSOFT TEAMS
echo ----------------------------------------------------------------------
echo   - Lan dau mat khoang 10-30 phut (tai thu vien + model ~5 GB).
echo   - Khong can quyen admin. Cu de cua so nay chay, dung tat.
echo   - Cai xong: moi cuoc hop Teams (app desktop) se TU DONG duoc ghi am,
echo     chep loi va tom tat. Khong can bat gi ca, ke ca sau khi khoi dong lai may.
echo   - Bien ban (file .html) nam trong:  Documents\MeetingNotes
echo   - LUU Y: hay bao cho nguoi tham du biet cuoc hop dang duoc ghi am.
echo ======================================================================
echo.
call "%~dp0scripts\install.cmd"
if errorlevel 1 goto :failed
call "%~dp0scripts\_python.cmd"

echo.
%VPY% "%ROOT%\setup_tool.py" shortcuts

echo.
echo ----------------------------------------------------------------------
echo  QUAN TRONG: dang nhap Claude thong thuong TU HET HAN sau vai ngay.
echo  Khong co token dai han thi sau vai ngay se KHONG con bien ban tu dong.
echo  Hay chon Y va lam theo huong dan (mat khoang 1 phut).
echo ----------------------------------------------------------------------
choice /c YN /m "Tao token dang nhap Claude dai han"
if errorlevel 2 goto :test
call :token

:test
echo.
echo ----------------------------------------------------------------------
echo  Ghi thu 60 giay de kiem tra mic/loa. Trong luc ghi hay NOI vai cau
echo  hoac MO mot video co tieng noi. Sau do cho Claude viet bien ban thu.
echo ----------------------------------------------------------------------
choice /c YN /m "Ghi thu ngay bay gio"
if errorlevel 2 goto :done
%VPY% "%ROOT%\setup_tool.py" selftest 60

:done
echo.
echo ======================================================================
echo   CAI DAT XONG.
echo   - Tu nay chi can hop Teams binh thuong. Vai phut sau khi roi cuoc hop
echo     se co thong bao "Bien ban da san sang".
echo   - Tren Desktop co cac loi tat:
echo       "Bien ban cuoc hop"          : danh sach cuoc hop + bien ban
echo       "Kiem tra ghi am cuoc hop"   : khi nghi co loi
echo       "Bo qua cuoc hop nay"        : cuoc hop rieng tu, khong ghi
echo       "Gia han dang nhap Claude"   : khi bien ban bao loi dang nhap
echo       "Tao lai bien ban loi"       : tao lai cac bien ban bi loi
echo   - Khi vao hop se co thong bao nho o goc man hinh hoi co ghi am khong.
echo   - Cap nhat ban moi: bam dup  CAP_NHAT.cmd
echo   - Go cai dat: bam dup  GO_CAI_DAT.cmd
echo ======================================================================
pause
exit /b 0

:failed
echo.
echo ======================================================================
echo   CAI DAT KHONG THANH CONG. Hay chup man hinh cua so nay gui cho
echo   nguoi ho tro (thuong do mang cong ty chan tai file, hoac het dung luong o dia).
echo ======================================================================
pause
exit /b 1

rem ----------------------------------------------------------------------
:token
set "CLAUDE="
for /f "delims=" %%C in ('where claude 2^>nul') do if not defined CLAUDE set "CLAUDE=%%C"
if not defined CLAUDE if exist "%USERPROFILE%\.local\bin\claude.exe" set "CLAUDE=%USERPROFILE%\.local\bin\claude.exe"
if not defined CLAUDE (
    echo Claude Code chua duoc cai, bo qua buoc nay.
    exit /b 0
)
echo.
echo  1. Nhan phim bat ky: trinh duyet se mo trang dang nhap Claude. Dang nhap.
echo  2. Cua so nay se hien mot token bat dau bang  sk-ant-oat01-...
echo     Boi den toan bo token va COPY (Ctrl+C).
echo  3. Dan token vao dong "Dan token" ben duoi (chuot phai hoac Ctrl+V), Enter.
pause
"%CLAUDE%" setup-token
echo.
set "TOKEN="
set /p "TOKEN=Dan token vao day roi nhan Enter (bo trong de bo qua): "
if not defined TOKEN exit /b 0
%VPY% "%ROOT%\setup_tool.py" set-token "%TOKEN%"
exit /b 0
