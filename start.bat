@echo off
cd /d "%~dp0"
if not exist .venv (
  echo First-time setup...
  python -m venv .venv
  .venv\Scripts\python -m pip install -r requirements.txt
  .venv\Scripts\python -m playwright install chromium
) else (
  rem Pick up newly added dependencies such as google-genai.
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
  .venv\Scripts\python -m playwright install chromium
)
.venv\Scripts\python run.py %*
