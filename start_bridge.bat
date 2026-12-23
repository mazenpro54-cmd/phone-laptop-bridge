@echo off
setlocal
title Phone-to-Laptop Bridge
cd /d "%~dp0"
set "PYTHONUTF8=1"

if not exist "venv\Scripts\python.exe" (
    echo [!] Virtual environment not found. Running setup.bat first...
    call "%~dp0setup.bat" --no-pause
    if errorlevel 1 (
        echo [!] Setup failed. Cannot start Phone-to-Laptop Bridge.
        pause
        exit /b 1
    )
)

echo Starting Phone-to-Laptop Bridge...
echo Tip: You can pass flags such as --port 8000 --host 0.0.0.0 --no-mdns --reload
echo.
"venv\Scripts\python.exe" run.py %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [!] Bridge exited with code %EXIT_CODE%.
)
pause
exit /b %EXIT_CODE%
