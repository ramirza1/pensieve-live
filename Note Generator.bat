@echo off
REM ============================================================
REM  Pensieve Note Generator launcher
REM  Place this file in the project ROOT folder.
REM  Runs scripts\note_form.py regardless of where it's launched from.
REM ============================================================
cd /d "%~dp0"
python "scripts\note_form.py"
pause
