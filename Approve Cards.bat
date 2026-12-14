@echo off
REM ============================================================
REM  Pensieve: Turn ticked draft cards in Study into Obsidian_to_Anki cards
REM  See CARDS_README.md
REM ============================================================
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "scripts\approve_cards.py" %*
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\approve_cards.py" %*
) else (
    python "scripts\approve_cards.py" %*
)
pause
