@echo off
rem Renew the long-lived Claude token (double-click). Failed recaps are re-created afterwards.
call "%~dp0_python.cmd"
title Gia han dang nhap Claude
set "CLAUDE="
for /f "delims=" %%C in ('where claude 2^>nul') do if not defined CLAUDE set "CLAUDE=%%C"
if not defined CLAUDE if exist "%USERPROFILE%\.local\bin\claude.exe" set "CLAUDE=%USERPROFILE%\.local\bin\claude.exe"
if not defined CLAUDE (
    echo Khong tim thay Claude Code. Hay chay lai CAI_DAT.cmd.
    pause
    exit /b 1
)
echo.
echo  GIA HAN DANG NHAP CLAUDE (dung khi bien ban bao loi dang nhap / het han)
echo.
echo  1. Nhan phim bat ky: trinh duyet se mo trang dang nhap Claude. Dang nhap.
echo  2. Cua so nay se hien mot token bat dau bang  sk-ant-oat01-...
echo     Boi den TOAN BO token va COPY (Ctrl+C).
echo  3. Dan token vao dong ben duoi (chuot phai hoac Ctrl+V), Enter.
pause
"%CLAUDE%" setup-token
echo.
set "TOKEN="
set /p "TOKEN=Dan token vao day roi nhan Enter (bo trong de huy): "
if not defined TOKEN exit /b 0
%VPY% "%ROOT%\setup_tool.py" set-token "%TOKEN%"
echo.
pause
