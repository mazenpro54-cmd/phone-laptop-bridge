@echo off
setlocal
title Phone-to-Laptop Bridge - Setup
cd /d "%~dp0"

set "NO_PAUSE=0"
if /I "%~1"=="--no-pause" set "NO_PAUSE=1"

echo ========================================================
echo        PHONE-TO-LAPTOP BRIDGE - ENVIRONMENT SETUP
echo ========================================================
echo.

if not exist "venv\Scripts\python.exe" (
    where python >nul 2>nul
    if errorlevel 1 (
        echo [!] ERROR: Python was not found on PATH.
        echo     Please install Python 3.10+ from https://www.python.org/downloads/
        echo     and check "Add Python to PATH" during installation.
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )

    echo [1/2] Creating virtual environment in .\venv ...
    python -m venv venv
    if errorlevel 1 (
        echo [!] ERROR: Failed to create virtual environment.
        if "%NO_PAUSE%"=="0" pause
        exit /b 1
    )
) else (
    echo [1/2] Existing virtual environment found in .\venv.
)

echo [2/2] Installing dependencies from requirements.txt ...
"venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [!] ERROR: Failed to install one or more dependencies.
    if "%NO_PAUSE%"=="0" pause
    exit /b 1
)

echo.
echo [+] Setup complete! Run start_bridge.bat or RUN_LAPTOP_REMOTE.bat to launch.
echo.
if "%NO_PAUSE%"=="0" pause
exit /b 0
