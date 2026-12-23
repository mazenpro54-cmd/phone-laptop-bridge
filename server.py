import asyncio
import json
import os
import time
from typing import Optional

from fastapi import (
    Depends,
    FastAPI,
    File,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from file_manager import FileManager, MAX_UPLOAD_BYTES
from security import ConfigManager, DEFAULT_TOKEN_TTL, LoginRateLimiter
from system_control import SystemController, get_system_network_info, send_wol_magic_packet

app = FastAPI(title="Phone-to-Laptop Bridge", version="2.0.0")

# Allow Cross-Origin requests from Vercel and all remote clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = os.path.join(BASE_DIR, "public")
STATIC_DIR = os.path.join(PUBLIC_DIR, "static")

# Module-level singletons (easily monkeypatched in tests)
config_mgr = ConfigManager()
rate_limiter = LoginRateLimiter(max_attempts=5, window_seconds=60)
sys_ctrl = SystemController()
file_mgr = FileManager()

# Mount static assets
os.makedirs(STATIC_DIR, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# --- Auth Helpers ---
def extract_token_from_request(request: Request) -> Optional[str]:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token

    bridge_token = request.headers.get("X-Bridge-Token", "").strip()
    if bridge_token:
        return bridge_token

    query_token = request.query_params.get("token", "").strip()
    if query_token:
        return query_token

    return None


def _get_client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


async def require_auth(request: Request) -> None:
    if config_mgr.has_pin_protection():
        token = extract_token_from_request(request)
        if not token or not config_mgr.verify_token(token):
            raise HTTPException(status_code=401, detail="Authentication required")


async def verify_ws_auth(websocket: WebSocket) -> bool:
    if config_mgr.has_pin_protection():
        token = websocket.query_params.get("token", "").strip()
        if not token or not config_mgr.verify_token(token):
            await websocket.close(code=4401)
            return False
    return True


# --- Frontend & PWA Routes ---
@app.get("/", response_class=HTMLResponse)
async def serve_index():
    index_file = os.path.join(PUBLIC_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(index_file)
    return HTMLResponse("<h1>Phone-to-Laptop Bridge</h1><p>UI loading...</p>")


@app.get("/manifest.json")
async def serve_manifest():
    manifest_file = os.path.join(PUBLIC_DIR, "manifest.json")
    if not os.path.exists(manifest_file):
        raise HTTPException(status_code=404, detail="manifest.json not found")
    return FileResponse(manifest_file, media_type="application/manifest+json")


@app.get("/sw.js")
async def serve_sw():
    sw_file = os.path.join(PUBLIC_DIR, "sw.js")
    if not os.path.exists(sw_file):
        raise HTTPException(status_code=404, detail="sw.js not found")
    return FileResponse(
        sw_file,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


# --- Authentication Endpoints ---
class LoginRequest(BaseModel):
    pin: str


@app.get("/api/auth/status")
async def auth_status(request: Request):
    pin_required = config_mgr.has_pin_protection()
    token = extract_token_from_request(request)
    authenticated = (not pin_required) or bool(token and config_mgr.verify_token(token))
    return {
        "pin_required": pin_required,
        "authenticated": authenticated,
    }


@app.post("/api/auth/login")
async def auth_login(req: LoginRequest, request: Request):
    client_ip = _get_client_ip(request)
    if not rate_limiter.check_allowed(client_ip):
        raise HTTPException(
            status_code=429,
            detail="Too many failed login attempts. Please try again later.",
        )

    if config_mgr.has_pin_protection():
        if not config_mgr.verify_pin(req.pin):
            rate_limiter.record_failure(client_ip)
            raise HTTPException(status_code=401, detail="Invalid PIN")

    rate_limiter.reset(client_ip)
    token = config_mgr.create_token(DEFAULT_TOKEN_TTL)
    return {
        "status": "ok",
        "token": token,
        "expires_in": DEFAULT_TOKEN_TTL,
    }


@app.post("/api/auth/logout")
async def auth_logout():
    return {"status": "ok"}


# --- Info, Telemetry & Config ---
@app.get("/api/info", dependencies=[Depends(require_auth)])
async def get_info(request: Request):
    cfg = config_mgr.load()
    net_info = await asyncio.to_thread(get_system_network_info)
    system = dict(net_info)
    port = request.url.port or int(os.environ.get("BRIDGE_PORT", "8000"))
    mdns_hostname = system.get("mdns_hostname")
    if not mdns_hostname:
        raw_host = str(system.get("hostname", "laptop")).lower().replace(" ", "-")
        mdns_hostname = f"{raw_host}-laptop.local"
    system["mdns_hostname"] = mdns_hostname
    system["mdns_url"] = f"http://{mdns_hostname}:{port}"

    return {
        "status": "online",
        "version": "2.0.0",
        "system": system,
        "screen": {
            "width": sys_ctrl.screen_width,
            "height": sys_ctrl.screen_height,
            "monitors": sys_ctrl.list_monitors(),
        },
        "apps": sys_ctrl.list_apps(),
        "has_pin_protection": config_mgr.has_pin_protection(),
        "has_saved_unlock_pin": bool(cfg.get("windows_unlock_pin")),
        "config": {
            "screen_stream_fps": cfg.get("screen_stream_fps", 15),
            "screen_quality": cfg.get("screen_quality", 60),
            "screen_max_width": cfg.get("screen_max_width", 1280),
        },
    }


@app.get("/api/stats", dependencies=[Depends(require_auth)])
async def get_stats():
    return await asyncio.to_thread(sys_ctrl.get_system_stats)


class ConfigUpdateRequest(BaseModel):
    server_pin: Optional[str] = None
    clear_server_pin: Optional[bool] = False
    windows_unlock_pin: Optional[str] = None
    clear_unlock_pin: Optional[bool] = False
    screen_stream_fps: Optional[int] = None
    screen_quality: Optional[int] = None
    screen_max_width: Optional[int] = None


@app.post("/api/config", dependencies=[Depends(require_auth)])
async def update_config(req: ConfigUpdateRequest):
    cfg = config_mgr.load()

    if req.clear_unlock_pin:
        cfg["windows_unlock_pin"] = ""
    elif req.windows_unlock_pin is not None:
        cfg["windows_unlock_pin"] = req.windows_unlock_pin.strip()

    if req.screen_stream_fps is not None:
        cfg["screen_stream_fps"] = max(1, min(30, int(req.screen_stream_fps)))
    if req.screen_quality is not None:
        cfg["screen_quality"] = max(20, min(95, int(req.screen_quality)))
    if req.screen_max_width is not None:
        cfg["screen_max_width"] = max(480, min(1920, int(req.screen_max_width)))

    config_mgr.save(cfg)

    new_token: Optional[str] = None
    if req.clear_server_pin:
        config_mgr.clear_pin()
    elif req.server_pin is not None:
        pin_val = req.server_pin.strip()
        if pin_val:
            config_mgr.set_pin(pin_val)
            new_token = config_mgr.create_token(DEFAULT_TOKEN_TTL)
        else:
            config_mgr.clear_pin()

    updated = config_mgr.load()
    resp = {
        "status": "success",
        "message": "Configuration updated",
        "has_pin_protection": config_mgr.has_pin_protection(),
        "has_saved_unlock_pin": bool(updated.get("windows_unlock_pin")),
        "config": {
            "screen_stream_fps": updated.get("screen_stream_fps", 15),
            "screen_quality": updated.get("screen_quality", 60),
            "screen_max_width": updated.get("screen_max_width", 1280),
        },
    }
    if new_token is not None:
        resp["token"] = new_token
        resp["expires_in"] = DEFAULT_TOKEN_TTL
    return resp


# --- Power Controls ---
class PowerActionRequest(BaseModel):
    action: str
    pin: Optional[str] = None


async def async_delayed_sleep():
    await asyncio.sleep(1.0)
    await asyncio.to_thread(sys_ctrl.sleep_pc)


@app.post("/api/power", dependencies=[Depends(require_auth)])
async def power_control(req: PowerActionRequest):
    action = req.action.lower().strip()
    cfg = config_mgr.load()

    if action == "lock":
        await asyncio.to_thread(sys_ctrl.lock_workstation)
        return {"status": "ok", "message": "Workstation locked"}

    elif action == "wake":
        await asyncio.to_thread(sys_ctrl.wake_display)
        return {"status": "ok", "message": "Display wake triggered"}

    elif action == "unlock":
        unlock_pin = (req.pin or "").strip() or cfg.get("windows_unlock_pin", "")
        if not unlock_pin:
            raise HTTPException(
                status_code=400,
                detail="No PIN provided or configured for unlock",
            )
        await asyncio.to_thread(sys_ctrl.unlock_with_pin, unlock_pin)
        return {"status": "ok", "message": "Unlock sequence sent"}

    elif action == "sleep":
        asyncio.create_task(async_delayed_sleep())
        return {"status": "ok", "message": "Entering sleep mode"}

    elif action == "restart":
        await asyncio.to_thread(sys_ctrl.restart_pc)
        return {"status": "ok", "message": "Restarting in 3 seconds"}

    elif action == "shutdown":
        await asyncio.to_thread(sys_ctrl.shutdown_pc)
        return {"status": "ok", "message": "Shutting down in 3 seconds"}

    elif action == "cancel":
        await asyncio.to_thread(sys_ctrl.cancel_shutdown)
        return {"status": "ok", "message": "Pending shutdown cancelled"}

    raise HTTPException(status_code=400, detail=f"Unknown action: {action}")


# --- Media, Volume & Brightness ---
class MediaActionRequest(BaseModel):
    action: str
    steps: Optional[int] = 2
    level: Optional[int] = None


@app.get("/api/media/volume", dependencies=[Depends(require_auth)])
async def get_volume():
    return await asyncio.to_thread(sys_ctrl.get_volume)


@app.post("/api/media", dependencies=[Depends(require_auth)])
async def media_control(req: MediaActionRequest):
    act = req.action.lower().strip()
    if act == "vol_up":
        steps = max(1, min(50, req.steps or 2))
        await asyncio.to_thread(sys_ctrl.volume_up, steps)
    elif act == "vol_down":
        steps = max(1, min(50, req.steps or 2))
        await asyncio.to_thread(sys_ctrl.volume_down, steps)
    elif act == "mute":
        await asyncio.to_thread(sys_ctrl.volume_mute)
    elif act == "play_pause":
        await asyncio.to_thread(sys_ctrl.media_play_pause)
    elif act == "next":
        await asyncio.to_thread(sys_ctrl.media_next)
    elif act == "prev":
        await asyncio.to_thread(sys_ctrl.media_prev)
    elif act == "set_volume":
        if req.level is None:
            raise HTTPException(status_code=400, detail="Volume level is required")
        result = await asyncio.to_thread(sys_ctrl.set_volume, int(req.level))
        payload = {"status": "ok"}
        if isinstance(result, dict):
            payload.update(result)
        return payload
    else:
        raise HTTPException(status_code=400, detail=f"Unknown media action: {act}")
    return {"status": "ok"}


class BrightnessRequest(BaseModel):
    level: int


@app.get("/api/brightness", dependencies=[Depends(require_auth)])
async def get_brightness():
    return await asyncio.to_thread(sys_ctrl.get_brightness)


@app.post("/api/brightness", dependencies=[Depends(require_auth)])
async def set_brightness(req: BrightnessRequest):
    return await asyncio.to_thread(sys_ctrl.set_brightness, int(req.level))


# --- Apps & Wake-on-LAN ---
@app.post("/api/apps/{app_name}", dependencies=[Depends(require_auth)])
async def launch_app(app_name: str):
    success = await asyncio.to_thread(sys_ctrl.launch_app, app_name)
    if not success:
        raise HTTPException(status_code=404, detail=f"Unknown app shortcut: {app_name}")
    return {"status": "ok", "message": f"Launched {app_name}"}


@app.post("/api/wol/send", dependencies=[Depends(require_auth)])
async def trigger_wol(mac: Optional[str] = None):
    net_info = await asyncio.to_thread(get_system_network_info)
    target_mac = mac or net_info.get("mac_address")
    if not target_mac or target_mac == "Unknown":
        raise HTTPException(status_code=400, detail="MAC address unknown")
    try:
        await asyncio.to_thread(send_wol_magic_packet, target_mac)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"status": "ok", "message": f"Magic packet sent to {target_mac}"}


# --- Clipboard ---
class ClipboardRequest(BaseModel):
    text: str
    auto_paste: bool = False


@app.get("/api/clipboard", dependencies=[Depends(require_auth)])
async def get_clipboard():
    text = await asyncio.to_thread(sys_ctrl.get_clipboard_text)
    return {"text": text}


@app.post("/api/clipboard", dependencies=[Depends(require_auth)])
async def set_clipboard(req: ClipboardRequest):
    ok = await asyncio.to_thread(sys_ctrl.set_clipboard_text, req.text, req.auto_paste)
    return {
        "status": "ok" if ok else "error",
        "length": len(req.text),
        "auto_paste": req.auto_paste,
    }


# --- File Transfer ---
@app.get("/api/files", dependencies=[Depends(require_auth)])
async def list_files(path: str = ""):
    try:
        entries = await asyncio.to_thread(file_mgr.list_files, path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return {"path": path, "files": entries}


@app.post("/api/files/upload", dependencies=[Depends(require_auth)])
async def upload_file(file: UploadFile = File(...)):
    chunks = []
    total = 0
    chunk_size = 1024 * 1024
    try:
        while True:
            chunk = await file.read(chunk_size)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_UPLOAD_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail=f"File too large; exceeds {MAX_UPLOAD_BYTES} bytes",
                )
            chunks.append(chunk)
    finally:
        await file.close()

    data = b"".join(chunks)
    try:
        meta = await asyncio.to_thread(
            file_mgr.save_upload,
            file.filename or "upload.bin",
            data,
        )
    except ValueError as e:
        msg = str(e).lower()
        status_code = 413 if ("exceed" in msg or "too large" in msg) else 400
        raise HTTPException(status_code=status_code, detail=str(e))
    return {"status": "ok", "file": meta}


@app.get("/api/files/download", dependencies=[Depends(require_auth)])
async def download_file(path: str):
    try:
        file_path = await asyncio.to_thread(file_mgr.get_file_path, path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    return FileResponse(path=str(file_path), filename=file_path.name)


@app.delete("/api/files", dependencies=[Depends(require_auth)])
async def delete_file(path: str):
    try:
        deleted = await asyncio.to_thread(file_mgr.delete_file, path)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e))
    if not deleted:
        raise HTTPException(status_code=404, detail="File not found")
    return {"status": "ok", "deleted": path}


# --- Screen Snapshot ---
@app.get("/api/screen/shot", dependencies=[Depends(require_auth)])
async def get_screenshot(
    quality: int = 60,
    width: int = 1024,
    monitor: int = 1,
    cursor: bool = False,
):
    q = max(20, min(95, quality))
    w = max(240, min(2560, width))
    jpeg_bytes = await asyncio.to_thread(
        sys_ctrl.capture_screen_jpeg,
        quality=q,
        max_width=w,
        monitor_index=monitor,
        draw_cursor=cursor,
    )
    return Response(content=jpeg_bytes, media_type="image/jpeg")


# --- WebSocket for Real-time Touchpad & Keyboard ---
@app.websocket("/ws/input")
async def websocket_input_endpoint(websocket: WebSocket):
    if not await verify_ws_auth(websocket):
        return
    await websocket.accept()
    try:
        while True:
            data = await websocket.receive_text()
            try:
                cmd = json.loads(data)
            except json.JSONDecodeError as e:
                await websocket.send_json(
                    {"type": "error", "message": f"Invalid JSON: {e.msg}"}
                )
                continue

            if not isinstance(cmd, dict):
                await websocket.send_json(
                    {"type": "error", "message": "Command must be a JSON object"}
                )
                continue

            action_type = cmd.get("type")

            try:
                if action_type == "ping":
                    await websocket.send_json({"type": "pong", "ts": cmd.get("ts")})

                elif action_type == "move":
                    dx = float(cmd.get("dx", 0))
                    dy = float(cmd.get("dy", 0))
                    await asyncio.to_thread(sys_ctrl.move_mouse, dx, dy)

                elif action_type == "move_abs":
                    x_norm = float(cmd.get("x", cmd.get("x_norm", 0.5)))
                    y_norm = float(cmd.get("y", cmd.get("y_norm", 0.5)))
                    monitor = int(cmd.get("monitor", 1))
                    await asyncio.to_thread(sys_ctrl.move_mouse_abs, x_norm, y_norm, monitor)

                elif action_type == "click":
                    btn = cmd.get("button", "left")
                    await asyncio.to_thread(sys_ctrl.mouse_click, btn)

                elif action_type == "click_at":
                    x_norm = float(cmd.get("x", cmd.get("x_norm", 0.5)))
                    y_norm = float(cmd.get("y", cmd.get("y_norm", 0.5)))
                    btn = cmd.get("button", "left")
                    double = bool(cmd.get("double", False))
                    monitor = int(cmd.get("monitor", 1))
                    await asyncio.to_thread(
                        sys_ctrl.click_at, x_norm, y_norm, btn, double, monitor
                    )

                elif action_type == "dblclick":
                    await asyncio.to_thread(sys_ctrl.mouse_double_click)

                elif action_type == "scroll":
                    dy = int(cmd.get("dy", 0))
                    await asyncio.to_thread(sys_ctrl.mouse_scroll, dy)

                elif action_type == "hscroll":
                    dx = int(cmd.get("dx", cmd.get("clicks", 0)))
                    await asyncio.to_thread(sys_ctrl.mouse_hscroll, dx)

                elif action_type == "mousedown":
                    btn = cmd.get("button", "left")
                    await asyncio.to_thread(sys_ctrl.mouse_down, btn)

                elif action_type == "mouseup":
                    btn = cmd.get("button", "left")
                    await asyncio.to_thread(sys_ctrl.mouse_up, btn)

                elif action_type == "key":
                    key = cmd.get("key")
                    if key:
                        await asyncio.to_thread(sys_ctrl.key_tap, str(key))

                elif action_type == "keydown":
                    key = cmd.get("key")
                    if key:
                        await asyncio.to_thread(sys_ctrl.key_down, str(key))

                elif action_type == "keyup":
                    key = cmd.get("key")
                    if key:
                        await asyncio.to_thread(sys_ctrl.key_up, str(key))

                elif action_type == "type":
                    text = cmd.get("text", "")
                    if text:
                        await asyncio.to_thread(sys_ctrl.type_text, str(text))

                elif action_type == "hotkey":
                    keys = cmd.get("keys", [])
                    if isinstance(keys, list) and keys:
                        await asyncio.to_thread(sys_ctrl.hotkey, *[str(k) for k in keys])

            except (ValueError, TypeError) as e:
                await websocket.send_json({"type": "error", "message": str(e)})

    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"WS Input error: {e}")


# --- WebSocket for Live Screen Stream ---
@app.websocket("/ws/screen")
async def websocket_screen_endpoint(websocket: WebSocket):
    if not await verify_ws_auth(websocket):
        return
    await websocket.accept()

    cfg = config_mgr.load()
    state = {
        "fps": max(1, min(30, int(cfg.get("screen_stream_fps", 15)))),
        "quality": max(20, min(95, int(cfg.get("screen_quality", 60)))),
        "max_width": max(480, min(1920, int(cfg.get("screen_max_width", 1280)))),
        "monitor": 1,
        "paused": False,
        "cursor": False,
    }
    stop_event = asyncio.Event()

    async def control_listener():
        try:
            while not stop_event.is_set():
                msg = await websocket.receive_text()
                try:
                    cmd = json.loads(msg)
                except json.JSONDecodeError:
                    continue
                if not isinstance(cmd, dict):
                    continue
                if "fps" in cmd:
                    try:
                        state["fps"] = max(1, min(30, int(cmd["fps"])))
                    except (ValueError, TypeError):
                        pass
                if "quality" in cmd:
                    try:
                        state["quality"] = max(20, min(95, int(cmd["quality"])))
                    except (ValueError, TypeError):
                        pass
                if "max_width" in cmd:
                    try:
                        state["max_width"] = max(480, min(1920, int(cmd["max_width"])))
                    except (ValueError, TypeError):
                        pass
                if "monitor" in cmd:
                    try:
                        state["monitor"] = max(1, int(cmd["monitor"]))
                    except (ValueError, TypeError):
                        pass
                if "paused" in cmd:
                    state["paused"] = bool(cmd["paused"])
                if "cursor" in cmd:
                    state["cursor"] = bool(cmd["cursor"])
        except (WebSocketDisconnect, asyncio.CancelledError):
            stop_event.set()
        except Exception:
            stop_event.set()

    listener_task = asyncio.create_task(control_listener())
    try:
        while not stop_event.is_set():
            if state["paused"]:
                await asyncio.sleep(0.1)
                continue

            t0 = time.monotonic()
            jpeg_bytes = await asyncio.to_thread(
                sys_ctrl.capture_screen_jpeg,
                quality=state["quality"],
                max_width=state["max_width"],
                monitor_index=state["monitor"],
                draw_cursor=state["cursor"],
            )
            await websocket.send_bytes(jpeg_bytes)

            elapsed = time.monotonic() - t0
            target_delay = 1.0 / max(1, state["fps"])
            sleep_for = max(0.001, target_delay - elapsed)
            await asyncio.sleep(sleep_for)

    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"WS Screen error: {e}")
    finally:
        stop_event.set()
        if not listener_task.done():
            listener_task.cancel()
        try:
            await listener_task
        except asyncio.CancelledError:
            pass
