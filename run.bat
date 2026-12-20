@echo off
setlocal
set "PY=%~dp0.venv\Scripts\python.exe"

if /i "%~1"=="test" (
    "%PY%" -m pytest -v
    exit /b %errorlevel%
)

"%PY%" -m uvicorn app:app --host 127.0.0.1 --port 8000
