@echo off
setlocal
title Cloudflare Tunnel (Remote Phone Access)
cd /d "%~dp0"

set "PORT=8000"
if defined BRIDGE_PORT set "PORT=%BRIDGE_PORT%"
if not "%~1"=="" set "PORT=%~1"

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

if not defined CLOUDFLARED (
    echo [!] ERROR: cloudflared was not found.
    echo     Install it with: winget install --id Cloudflare.cloudflared
    echo     Or download from: https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/
    pause
    exit /b 1
)

echo ========================================================
echo      CLOUDFLARE TUNNEL - REMOTE PHONE ACCESS
echo ========================================================
echo.
echo Forwarding tunnel to: http://127.0.0.1:%PORT%
echo Look for the URL ending with .trycloudflare.com below,
echo then open it on your phone or paste it into your Vercel PWA.
echo Press Ctrl+C to stop the tunnel.
echo.
"%CLOUDFLARED%" tunnel --url http://127.0.0.1:%PORT%
pause
