@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\uvicorn.exe" (
    echo First-time setup: creating virtual environment and installing dependencies...
    python -m venv .venv
    .\.venv\Scripts\pip.exe install -r requirements.txt
)

where msedge >nul 2>nul
if %errorlevel%==0 (
    start "" msedge http://127.0.0.1:8765
) else (
    start "" http://127.0.0.1:8765
)
.\.venv\Scripts\uvicorn.exe app:app --host 127.0.0.1 --port 8765
