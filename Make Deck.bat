@echo off
REM ============================================================
REM  Pensieve: Draft Anki flashcards for one module (asks which module and source)
REM  See CARDS_README.md
REM ============================================================
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "scripts\make_deck.py" %*
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\make_deck.py" %*
) else (
    python "scripts\make_deck.py" %*
)
pause
