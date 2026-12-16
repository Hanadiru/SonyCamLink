@echo off
rem Run from source. First run creates .venv and installs dependencies.
cd /d "%~dp0"
if not exist .venv (
  echo [1/2] Creating Python virtual environment...
  py -3 -m venv .venv || python -m venv .venv || (echo Please install Python 3.10 or later. & pause & exit /b 1)
  echo [2/2] Installing dependencies...
  .venv\Scripts\python -m pip install --upgrade pip >nul
  .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
start "" .venv\Scripts\pythonw.exe run_app.py
