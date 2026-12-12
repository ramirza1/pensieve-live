@echo off
REM ============================================================
REM  Pensieve Note Generator launcher
REM  Place this file in the project ROOT folder.
REM  Runs scripts\note_form.py regardless of where it's launched from.
REM ============================================================
cd /d "%~dp0"
REM Prefer the project venv (venv or .venv) so the right packages are used
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "scripts\note_form.py"
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\note_form.py"
) else (
    python "scripts\note_form.py"
)
pause
