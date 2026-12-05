@echo off
setlocal EnableExtensions
title NIGHT FOX Bot Setup
cd /d "%~dp0"
set "PYTHON_EXE="

where py >nul 2>nul
if not errorlevel 1 (
  py -3.12 --version >nul 2>nul
  if not errorlevel 1 set "PYTHON_EXE=py -3.12"
)
if not defined PYTHON_EXE (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3.11 --version >nul 2>nul
    if not errorlevel 1 set "PYTHON_EXE=py -3.11"
  )
)
if not defined PYTHON_EXE (
  where python >nul 2>nul
  if not errorlevel 1 (
    python --version 2>nul | findstr /r "Python 3\.1[1-9] Python 3\.[2-9][0-9]" >nul
    if not errorlevel 1 set "PYTHON_EXE=python"
  )
)

if not defined PYTHON_EXE (
  echo Python 3.11+ not found. Installing Python 3.12 using winget...
  where winget >nul 2>nul
  if errorlevel 1 goto :no_winget
  winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements
  if errorlevel 1 goto :install_error
  if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set "PYTHON_EXE=%LocalAppData%\Programs\Python\Python312\python.exe"
  if not defined PYTHON_EXE (
    echo Python was installed. Close this window, open a new one, and run setup.bat again.
    pause
    exit /b 0
  )
)

echo Using %PYTHON_EXE%
%PYTHON_EXE% --version || goto :python_error
if not exist ".venv\Scripts\python.exe" (
  %PYTHON_EXE% -m venv .venv || goto :venv_error
)
".venv\Scripts\python.exe" -m ensurepip --upgrade || goto :pip_error
".venv\Scripts\python.exe" -m pip install --upgrade pip || goto :pip_error
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto :pip_error
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo Setup complete. Add DISCORD_TOKEN to .env, then run run.bat.
pause
exit /b 0

:no_winget
echo winget is unavailable. Install Python 3.11+ from python.org, then rerun this file.
pause
exit /b 1
:install_error
echo Python installation failed. Install Python 3.11+ and rerun this file.
pause
exit /b 1
:python_error
echo Could not run Python.
pause
exit /b 1
:venv_error
echo Could not create the virtual environment.
pause
exit /b 1
:pip_error
echo Dependency installation failed. Check internet access and retry.
pause
exit /b 1
