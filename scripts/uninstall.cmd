@echo off
rem Remove autostart, stop the recorder, delete .venv.
rem   uninstall.cmd [--remove-data] [--remove-model]
rem   --remove-data   also delete data\ (audio, transcripts) and logs\
rem   --remove-model  also delete the cached Whisper model
rem Html recaps in Documents\MeetingNotes are never touched.
setlocal
call "%~dp0_python.cmd"
%VPY% "%ROOT%\setup_tool.py" uninstall %*
if exist "%ROOT%\.venv" rmdir /s /q "%ROOT%\.venv"
endlocal
