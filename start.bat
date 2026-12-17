@echo off
setlocal
cd /d "%~dp0"
set "STAMP=.venv\.requirements.sha256"
set "TMPHASH=%TEMP%\reelforge_requirements.sha256"

if not exist .venv (
  echo First-time setup...
  python -m venv .venv
  if errorlevel 1 goto :error
  call :install_deps
  if errorlevel 1 goto :error
  .venv\Scripts\python -m playwright install chromium
  if errorlevel 1 goto :error
) else (
  call :needs_install
  if errorlevel 1 (
    echo Updating dependencies...
    call :install_deps
    if errorlevel 1 goto :error
  )
)

if not exist "assets\library\manifest.json" (
  echo Downloading the free asset library ^(fonts, icons, map, GPU transitions, presenter, 3D models, depth model; about 60 MB, once^)...
  .venv\Scripts\python -m reelforge.library fetch
  if errorlevel 1 echo Asset library download failed. Reels still render with system fonts; start.bat retries next time.
) else if not exist "assets\library\fx\gl-transitions.json" (
  echo Adding the new free assets ^(GPU transitions, presenter, 3D models, depth model; about 50 MB, once^)...
  .venv\Scripts\python -m reelforge.library extras
  if errorlevel 1 echo Extra assets download failed. Reels still render without them; start.bat retries next time.
)
.venv\Scripts\python run.py %*
exit /b %errorlevel%

:install_deps
.venv\Scripts\python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1
call :write_stamp
exit /b 0

:needs_install
if not exist "%STAMP%" exit /b 1
.venv\Scripts\python -c "import hashlib,pathlib;print(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest())" > "%TMPHASH%"
fc /b "%STAMP%" "%TMPHASH%" >nul
if errorlevel 1 exit /b 1
exit /b 0

:write_stamp
.venv\Scripts\python -c "import hashlib,pathlib;print(hashlib.sha256(pathlib.Path('requirements.txt').read_bytes()).hexdigest())" > "%STAMP%"
exit /b 0

:error
echo.
echo Setup failed. Fix the error above and run start.bat again.
pause
exit /b 1