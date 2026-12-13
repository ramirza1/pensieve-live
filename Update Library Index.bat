@echo off
REM ============================================================
REM  Pensieve: update the private library index
REM  (vault notes + Zotero full text) used by the Claude Desktop
REM  connector. Keep Zotero and Ollama open while it runs.
REM  Only new or changed papers are processed.
REM ============================================================
cd /d "%~dp0"
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" "scripts\build_library_index.py" %*
) else if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\build_library_index.py" %*
) else (
    python "scripts\build_library_index.py" %*
)
pause
