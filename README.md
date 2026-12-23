# Phone-to-Laptop Bridge (v2)

Control, monitor, wake, unlock, and transfer files to your Windows laptop directly from your phone — over local Wi-Fi (with mDNS/QR pairing) or remotely through a Cloudflare Tunnel + Vercel PWA.

## Key Features (v2)

- **Security PIN & Bearer Token Auth**: Protect bridge API endpoints with a server PIN stored in `config.json` (hashed) and session Bearer tokens, so only authorized phones can control your laptop.
- **Live System Telemetry**: Real-time CPU, RAM, disk usage, battery percentage/charging state, and system uptime indicators.
- **Multi-Monitor Screen Mirror**: Stream any connected monitor to your phone browser with tap-to-click, live quality and FPS controls, cursor overlay toggle, and pinch/button zoom.
- **Upgraded Trackpad & Unicode Keyboard**:
  - 1-finger move with configurable sensitivity and tap-to-click
  - 2-finger tap right-click and 2-finger vertical/horizontal scrolling
  - Drag-lock toggle for selecting text and moving windows
  - Sticky modifier keys (`Ctrl`, `Alt`, `Shift`, `Win`) and quick hotkeys (`Esc`, `Win+D`, `Alt+Tab`, etc.)
  - Full Unicode text input support for typing non-ASCII characters and symbols
- **Two-Way Clipboard Sync**: Read your laptop clipboard from your phone or push phone clipboard text straight to your laptop.
- **File Transfer**: Upload files from your phone and browse/download/manage shared files directly from the browser (defaults to `~/Downloads/PhoneBridge`, configurable via `BRIDGE_SHARED_DIR`).
- **Display Brightness & Media/Volume Controls**: Adjust screen brightness, system volume/mute, and play/pause/next/previous media keys.
- **Dynamic App Launchers**: Launch common Windows apps (Browser, File Explorer, Task Manager, Notepad, Terminal, and configured custom launchers) with one tap.
- **Power Management & Wake-on-LAN**: Lock, sleep, restart, shutdown, one-tap Windows unlock, and WoL setup info (MAC address + UDP broadcast magic packet details).
- **Installable PWA with Service Worker**: Single-source frontend under `public/` with `manifest.json` and `sw.js` for home-screen installation and offline shell caching on iOS and Android.

---

## Project Layout

```text
phone-laptop-bridge/
├── public/                 # Single-source PWA frontend (index.html, manifest.json, sw.js)
│   └── static/             # CSS, JS, and app icons
├── server.py               # FastAPI backend API & WebSocket/streaming endpoints
├── system_control.py       # OS control, telemetry, screen capture, input, network info
├── file_manager.py         # Shared file transfer helpers (BRIDGE_SHARED_DIR)
├── security.py             # PIN hashing, config management, Bearer auth
├── run.py                  # CLI launcher with mDNS broadcast, auth status & QR banner
├── requirements.txt        # Python dependencies
├── setup.bat               # Creates venv and installs dependencies
├── start_bridge.bat        # Starts the local bridge server (auto-runs setup if needed)
├── start_tunnel.bat        # Starts Cloudflare Tunnel for remote access
├── RUN_LAPTOP_REMOTE.bat   # Launches both bridge server and Cloudflare Tunnel safely
├── vercel.json             # Static PWA hosting & service worker headers for Vercel
└── tests/                  # Automated pytest suite
```

---

## Quick Start

### 1. First-Time Setup

Double-click **`setup.bat`**, or run in PowerShell:

```powershell
python -m venv venv
venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Start the Bridge Server

Double-click **`start_bridge.bat`**, or run manually:

```powershell
venv\Scripts\python.exe run.py
```

The startup banner displays:
- **mDNS Hostname URL** (e.g. `http://<hostname>.local:8000`) — stays stable even when your Wi-Fi IP changes
- **Direct LAN IP URL** (e.g. `http://192.168.x.x:8000`)
- **MAC Address & Wake-on-LAN info**
- **Auth Status** (PIN protection enabled or open/unprotected warning)
- **ASCII QR Code** for instant phone camera pairing

### 3. Connect from Your Phone

1. Connect your phone to the same Wi-Fi network (or mobile hotspot) as your laptop.
2. Scan the QR code shown in the terminal, or open the mDNS/LAN URL in Safari or Chrome.
3. Tap **Add to Home Screen** to install it as a full-screen Progressive Web App.
4. If PIN protection is enabled, enter your server PIN to obtain a Bearer session token.

---

## CLI Flags (`run.py`)

| Flag | Env Var | Default | Description |
| --- | --- | --- | --- |
| `--host` | — | `0.0.0.0` | Network interface to bind the server to |
| `--port` | `BRIDGE_PORT` | `8000` | Port to listen on |
| `--no-mdns` | — | off | Disable Zeroconf/mDNS `.local` broadcasting |
| `--reload` | — | off | Enable Uvicorn auto-reload for development |

Additional environment variables:
- `BRIDGE_CONFIG_PATH`: Override path to `config.json` (default: `<repo>/config.json`).
- `BRIDGE_SHARED_DIR`: Override shared file transfer root directory (default: `~/Downloads/PhoneBridge`).

Examples:

```powershell
# Run on a custom port without mDNS
venv\Scripts\python.exe run.py --port 8080 --no-mdns

# Run using environment variable
$env:BRIDGE_PORT = "9000"
venv\Scripts\python.exe run.py

# Pass flags through start_bridge.bat
.\start_bridge.bat --port 8080 --reload
```

---

## Remote Access (Vercel + Cloudflare Tunnel)

Use this setup to control your laptop from cellular data or another Wi-Fi network:

1. **Deploy Frontend to Vercel** (optional if using your own copy):
   - Connect this repository to Vercel.
   - `vercel.json` serves `public/` with `"cleanUrls": true` and sets `Cache-Control: no-cache` and `Service-Worker-Allowed: /` headers for `/sw.js`.
2. **Install Cloudflare Tunnel (`cloudflared`)**:
   ```powershell
   winget install --id Cloudflare.cloudflared
   ```
3. **Launch Bridge + Tunnel Together**:
   - Double-click **`RUN_LAPTOP_REMOTE.bat`** (auto-runs `setup.bat` if `venv` is missing, checks if the port is already in use without force-killing unrelated processes, and opens both windows).
   - Copy the generated `https://<random>.trycloudflare.com` URL from the **Cloudflare Tunnel** window.
   - Paste it into your Vercel PWA (or open it directly on your phone).
   - Alternatively, run **`start_tunnel.bat [port]`** separately alongside an already-running bridge.

> **Security Tip:** Always enable PIN/Bearer authentication before exposing the bridge through a public tunnel URL.

---

## Wake-on-LAN Setup

1. Open **Device Manager** (`Win + X`) -> **Network adapters** -> right-click your Wi-Fi/Ethernet adapter -> **Properties**.
2. Under **Power Management**, enable:
   - *Allow this device to wake the computer*
   - *Only allow a magic packet to wake the computer*
3. Under **Advanced**, set **Wake on Magic Packet** to **Enabled**.
4. *(Optional)* In Windows Power Options, set *When I close the lid* to **Do Nothing** for lid-closed access.
5. Use any WoL app (e.g. *Wolow* on iOS, *Wake On Lan* on Android) or Apple Shortcuts with the MAC address printed at startup (UDP broadcast `255.255.255.255`, port `9`).

---

## Running Tests

Run the automated test suite with `pytest`:

```powershell
venv\Scripts\python.exe -m pytest -v
```

---

## Notes on Ignored Local Data

The following files/directories are excluded from Git via `.gitignore`:
- `venv/`, `.venv/`, `__pycache__/`, `*.pyc`, `.pytest_cache/`
- `config.json` (local PIN hash, tokens, and settings)
- `shared_files/` (uploaded/shared user files)
- `.env`, `*.log`
