@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run setup.bat first.
  pause
  exit /b 1
)
if not exist ".env" (
  echo .env is missing. Run setup.bat and add DISCORD_TOKEN.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -c "import discord, dotenv" >nul 2>nul
if errorlevel 1 (
  echo Bot packages are missing. Installing requirements into .venv...
  ".venv\Scripts\python.exe" -m ensurepip --upgrade
  if errorlevel 1 (
    echo Could not enable pip in .venv. Run setup.bat again.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 (
    echo Package install failed. Check your internet connection and run setup.bat again.
    pause
    exit /b 1
  )
)
".venv\Scripts\python.exe" bot.py
if errorlevel 1 pause
