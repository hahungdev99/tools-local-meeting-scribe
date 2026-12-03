@echo off
rem Go cai dat - bam dup file nay. Bien ban trong Documents\MeetingNotes duoc GIU LAI.
title Go cai dat - Teams Meeting Recorder
cd /d "%~dp0"
echo Go bo tu dong ghi am cuoc hop Teams.
echo Bien ban (Documents\MeetingNotes) se duoc giu lai.
choice /c YN /m "Ban chac chan muon go"
if errorlevel 2 exit /b 0
choice /c YN /m "Xoa luon du lieu ghi am + transcript trong thu muc data va logs"
if errorlevel 2 (
    call "%~dp0scripts\uninstall.cmd"
) else (
    call "%~dp0scripts\uninstall.cmd" --remove-data
)
echo.
echo Da go xong. Ban co the xoa thu muc nay.
pause
