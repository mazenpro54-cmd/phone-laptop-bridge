@echo off
setlocal
title Laptop Remote - Bridge ^& Tunnel
cd /d "%~dp0"
set "PYTHONUTF8=1"

set "PORT=8000"
if defined BRIDGE_PORT set "PORT=%BRIDGE_PORT%"

:: Detect optional --port argument so Cloudflare Tunnel targets the same port
set "NEXT_IS_PORT=0"
for %%A in (%*) do (
    if "%NEXT_IS_PORT%"=="1" (
        set "PORT=%%~A"
        set "NEXT_IS_PORT=0"
    ) else if /I "%%~A"=="--port" (
        set "NEXT_IS_PORT=1"
    )
)

echo ========================================================
echo        STARTING LAPTOP REMOTE BRIDGE ^& TUNNEL
echo ========================================================
echo.

if not exist "venv\Scripts\python.exe" (
    echo [!] Virtual environment not found. Running setup.bat first...
    call "%~dp0setup.bat" --no-pause
    if errorlevel 1 (
        echo [!] Setup failed. Cannot start Laptop Remote.
        pause
        exit /b 1
    )
)

:: Safe port check instead of killing unrelated processes
netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul 2>nul
if not errorlevel 1 (
    echo [!] WARNING: Port %PORT% appears to already be in use.
    echo     Close the previous bridge window or pass --port ^<NUM^> to avoid conflicts.
    echo.
)

set "CLOUDFLARED="
if exist "%~dp0bin\cloudflared.exe" (
    set "CLOUDFLARED=%~dp0bin\cloudflared.exe"
) else if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe" (
    set "CLOUDFLARED=%LOCALAPPDATA%\Microsoft\WinGet\Links\cloudflared.exe"
) else if exist "C:\Program Files (x86)\cloudflared\cloudflared.exe" (
    set "CLOUDFLARED=C:\Program Files (x86)\cloudflared\cloudflared.exe"
) else if exist "C:\Program Files\cloudflared\cloudflared.exe" (
    set "CLOUDFLARED=C:\Program Files\cloudflared\cloudflared.exe"
) else (
    where cloudflared >nul 2>nul
    if not errorlevel 1 set "CLOUDFLARED=cloudflared"
)

echo [1/2] Starting Python Bridge Server on port %PORT%...
start "1. Bridge Server (Python)" cmd /k "set PYTHONUTF8=1 && ""%~dp0venv\Scripts\python.exe"" ""%~dp0run.py"" %*"

echo Waiting 2 seconds for server to initialize...
timeout /t 2 /nobreak >nul

if defined CLOUDFLARED (
    echo [2/2] Starting Cloudflare Tunnel to http://127.0.0.1:%PORT%...
    start "2. Cloudflare Tunnel" cmd /k """%CLOUDFLARED%"" tunnel --url http://127.0.0.1:%PORT%"
) else (
    echo [2/2] SKIPPED Cloudflare Tunnel (cloudflared not found).
    echo       To enable remote access outside Wi-Fi, install with:
    echo       winget install --id Cloudflare.cloudflared
    echo       Then run start_tunnel.bat %PORT%
)

echo.
echo ========================================================
echo LAUNCH COMPLETE!
echo.
echo Local Wi-Fi : Scan the QR code or use the URL in window 1
if defined CLOUDFLARED (
    echo Remote Web  : Copy the .trycloudflare.com URL from window 2
    echo               and paste it into your Vercel PWA (e.g.
    echo               https://phone-laptop-bridge.vercel.app^)
)
echo.
echo Close the spawned windows (or press Ctrl+C inside them^)
echo to stop the services safely.
echo ========================================================
echo.
pause
