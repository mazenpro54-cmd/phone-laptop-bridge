"""FastAPI endpoint and WebSocket tests for server.py with full hardware mocking."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import file_manager
import server
from security import LoginRateLimiter

FAKE_JPEG = b"\xff\xd8\xff\xe0FAKEJPEG\xff\xd9"


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    shared_dir = tmp_path / "shared"
    monkeypatch.setenv("BRIDGE_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("BRIDGE_SHARED_DIR", str(shared_dir))

    # Fresh rate limiter per test
    monkeypatch.setattr(server, "rate_limiter", LoginRateLimiter(max_attempts=5, window_seconds=60))

    # Mock ALL destructive/hardware methods on sys_ctrl
    mock_ctrl = MagicMock()
    mock_ctrl.screen_width = 1920
    mock_ctrl.screen_height = 1080
    mock_ctrl.list_monitors.return_value = [
        {"index": 1, "width": 1920, "height": 1080, "left": 0, "top": 0, "is_primary": True}
    ]
    mock_ctrl.list_apps.return_value = [
        {"id": "browser", "label": "Browser", "icon": "globe"},
        {"id": "notepad", "label": "Notepad", "icon": "file-text"},
    ]
    mock_ctrl.get_system_stats.return_value = {
        "cpu_percent": 12.5,
        "memory": {"used_gb": 8.0, "total_gb": 16.0, "percent": 50.0},
        "disk": {"used_gb": 100.0, "total_gb": 500.0, "percent": 20.0},
        "battery": {"percent": 85, "plugged_in": True, "secs_left": None, "available": True},
        "uptime_seconds": 3600,
    }
    mock_ctrl.get_volume.return_value = {"supported": True, "level": 55}
    mock_ctrl.set_volume.return_value = {"supported": True, "level": 70}
    mock_ctrl.get_brightness.return_value = {"supported": True, "level": 65}
    mock_ctrl.set_brightness.return_value = {"supported": True, "level": 80}
    mock_ctrl.get_clipboard_text.return_value = "clipboard content"
    mock_ctrl.set_clipboard_text.return_value = True
    mock_ctrl.launch_app.side_effect = lambda name: name in {"browser", "notepad"}
    mock_ctrl.capture_screen_jpeg.return_value = FAKE_JPEG

    monkeypatch.setattr(server, "sys_ctrl", mock_ctrl)

    # Mock network info and Wake-on-LAN
    mock_net_info = MagicMock(
        return_value={
            "hostname": "TESTPC",
            "mdns_hostname": "testpc-laptop.local",
            "primary_ip": "192.168.1.42",
            "local_ips": ["192.168.1.42"],
            "mac_address": "AA:BB:CC:DD:EE:FF",
            "broadcast_ip": "192.168.1.255",
            "wol_port": 9,
        }
    )
    mock_wol = MagicMock()
    monkeypatch.setattr(server, "get_system_network_info", mock_net_info)
    monkeypatch.setattr(server, "send_wol_magic_packet", mock_wol)

    # Mock delayed sleep coroutine so no background task sleeps/calls hardware
    async def fake_delayed_sleep():
        mock_ctrl.sleep_pc()

    monkeypatch.setattr(server, "async_delayed_sleep", fake_delayed_sleep)

    with TestClient(server.app) as client:
        yield {
            "client": client,
            "ctrl": mock_ctrl,
            "net_info": mock_net_info,
            "wol": mock_wol,
            "cfg_path": cfg_path,
            "shared_dir": shared_dir,
        }


def test_auth_unauthenticated_vs_pin_protected_and_rate_limit(isolated_env):
    client = isolated_env["client"]

    # Initially no PIN protection
    res = client.get("/api/auth/status")
    assert res.status_code == 200
    assert res.json() == {"pin_required": False, "authenticated": True}
    assert client.get("/api/stats").status_code == 200

    # Enable PIN protection
    server.config_mgr.set_pin("1234")
    res = client.get("/api/auth/status")
    assert res.status_code == 200
    assert res.json() == {"pin_required": True, "authenticated": False}
    assert client.get("/api/stats").status_code == 401
    assert client.get("/api/info").status_code == 401

    # Login with valid PIN
    login = client.post("/api/auth/login", json={"pin": "1234"})
    assert login.status_code == 200
    body = login.json()
    assert body["status"] == "ok"
    token = body["token"]
    assert token

    # Auth status + protected endpoint with Bearer, X-Bridge-Token, and query token
    assert client.get(
        "/api/auth/status", headers={"Authorization": f"Bearer {token}"}
    ).json() == {"pin_required": True, "authenticated": True}
    assert client.get(
        "/api/stats", headers={"Authorization": f"Bearer {token}"}
    ).status_code == 200
    assert client.get(
        "/api/stats", headers={"X-Bridge-Token": token}
    ).status_code == 200
    assert client.get(f"/api/stats?token={token}").status_code == 200

    # Logout endpoint
    assert client.post("/api/auth/logout").json() == {"status": "ok"}

    # 5 wrong attempts -> 401, 6th -> 429
    for _ in range(5):
        bad = client.post("/api/auth/login", json={"pin": "0000"})
        assert bad.status_code == 401

    blocked = client.post("/api/auth/login", json={"pin": "1234"})
    assert blocked.status_code == 429


def test_info_and_stats(isolated_env):
    client = isolated_env["client"]

    info = client.get("/api/info")
    assert info.status_code == 200
    data = info.json()
    assert data["status"] == "online"
    assert data["version"] == "2.0.0"
    assert data["system"]["mdns_hostname"] == "testpc-laptop.local"
    assert data["system"]["mdns_url"].startswith("http://testpc-laptop.local:")
    assert len(data["screen"]["monitors"]) == 1
    assert len(data["apps"]) == 2
    assert set(data["config"].keys()) == {
        "screen_stream_fps",
        "screen_quality",
        "screen_max_width",
    }

    stats = client.get("/api/stats")
    assert stats.status_code == 200
    assert stats.json()["cpu_percent"] == 12.5


def test_config_pin_token_clear_and_clamping(isolated_env):
    client = isolated_env["client"]

    # Setting PIN returns fresh token & clamps values high
    res = client.post(
        "/api/config",
        json={
            "server_pin": "5678",
            "windows_unlock_pin": "9876",
            "screen_stream_fps": 999,
            "screen_quality": 200,
            "screen_max_width": 5000,
        },
    )
    assert res.status_code == 200
    data = res.json()
    assert data["has_pin_protection"] is True
    assert data["has_saved_unlock_pin"] is True
    assert "token" in data and data["token"]
    assert data["config"] == {
        "screen_stream_fps": 30,
        "screen_quality": 95,
        "screen_max_width": 1920,
    }
    token = data["token"]

    # Subsequent request works with returned token and clamps low
    res2 = client.post(
        "/api/config",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "clear_server_pin": True,
            "clear_unlock_pin": True,
            "screen_stream_fps": 0,
            "screen_quality": 1,
            "screen_max_width": 100,
        },
    )
    assert res2.status_code == 200
    data2 = res2.json()
    assert data2["has_pin_protection"] is False
    assert data2["has_saved_unlock_pin"] is False
    assert data2["config"] == {
        "screen_stream_fps": 1,
        "screen_quality": 20,
        "screen_max_width": 480,
    }
    assert "token" not in data2


def test_power_actions(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]

    assert client.post("/api/power", json={"action": "lock"}).status_code == 200
    ctrl.lock_workstation.assert_called_once()

    assert client.post("/api/power", json={"action": "wake"}).status_code == 200
    ctrl.wake_display.assert_called_once()

    # Unlock without PIN -> 400
    assert client.post("/api/power", json={"action": "unlock"}).status_code == 400

    # Unlock with explicit PIN -> 200
    assert client.post("/api/power", json={"action": "unlock", "pin": "1122"}).status_code == 200
    ctrl.unlock_with_pin.assert_called_once_with("1122")

    assert client.post("/api/power", json={"action": "sleep"}).status_code == 200
    ctrl.sleep_pc.assert_called_once()

    assert client.post("/api/power", json={"action": "restart"}).status_code == 200
    ctrl.restart_pc.assert_called_once()

    assert client.post("/api/power", json={"action": "shutdown"}).status_code == 200
    ctrl.shutdown_pc.assert_called_once()

    assert client.post("/api/power", json={"action": "cancel"}).status_code == 200
    ctrl.cancel_shutdown.assert_called_once()

    assert client.post("/api/power", json={"action": "explode"}).status_code == 400


def test_media_and_volume(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]

    vol = client.get("/api/media/volume")
    assert vol.status_code == 200
    assert vol.json() == {"supported": True, "level": 55}

    for action, mock_fn in [
        ("vol_up", ctrl.volume_up),
        ("vol_down", ctrl.volume_down),
        ("mute", ctrl.volume_mute),
        ("play_pause", ctrl.media_play_pause),
        ("next", ctrl.media_next),
        ("prev", ctrl.media_prev),
    ]:
        res = client.post("/api/media", json={"action": action})
        assert res.status_code == 200
        mock_fn.assert_called_once()

    # set_volume missing level -> 400
    assert client.post("/api/media", json={"action": "set_volume"}).status_code == 400

    # set_volume valid
    res = client.post("/api/media", json={"action": "set_volume", "level": 70})
    assert res.status_code == 200
    assert res.json()["level"] == 70
    ctrl.set_volume.assert_called_once_with(70)

    assert client.post("/api/media", json={"action": "invalid"}).status_code == 400


def test_brightness_and_clipboard(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]

    b_get = client.get("/api/brightness")
    assert b_get.status_code == 200
    assert b_get.json() == {"supported": True, "level": 65}

    b_post = client.post("/api/brightness", json={"level": 80})
    assert b_post.status_code == 200
    assert b_post.json() == {"supported": True, "level": 80}
    ctrl.set_brightness.assert_called_once_with(80)

    c_get = client.get("/api/clipboard")
    assert c_get.status_code == 200
    assert c_get.json() == {"text": "clipboard content"}

    c_post = client.post("/api/clipboard", json={"text": "hello", "auto_paste": True})
    assert c_post.status_code == 200
    assert c_post.json() == {"status": "ok", "length": 5, "auto_paste": True}
    ctrl.set_clipboard_text.assert_called_once_with("hello", True)


def test_apps_wol_and_screenshot(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]
    wol = isolated_env["wol"]

    assert client.post("/api/apps/browser").status_code == 200
    ctrl.launch_app.assert_called_with("browser")
    assert client.post("/api/apps/nonexistent").status_code == 404

    res_wol = client.post("/api/wol/send")
    assert res_wol.status_code == 200
    wol.assert_called_once_with("AA:BB:CC:DD:EE:FF")

    shot = client.get("/api/screen/shot?quality=70&width=800&monitor=1&cursor=true")
    assert shot.status_code == 200
    assert shot.headers["content-type"] == "image/jpeg"
    assert shot.content == FAKE_JPEG
    ctrl.capture_screen_jpeg.assert_called_with(
        quality=70, max_width=800, monitor_index=1, draw_cursor=True
    )


def test_files_endpoints_and_errors(isolated_env, monkeypatch):
    client = isolated_env["client"]

    # Initially empty
    res = client.get("/api/files")
    assert res.status_code == 200
    assert res.json()["files"] == []

    # Upload
    up = client.post(
        "/api/files/upload",
        files={"file": ("hello.txt", b"hello bridge", "text/plain")},
    )
    assert up.status_code == 200
    meta = up.json()["file"]
    assert meta["name"] == "hello.txt"

    # List
    listed = client.get("/api/files")
    assert len(listed.json()["files"]) == 1

    # Download
    dl = client.get("/api/files/download", params={"path": "hello.txt"})
    assert dl.status_code == 200
    assert dl.content == b"hello bridge"

    # Traversal -> 400
    assert client.get("/api/files/download", params={"path": "../secret.txt"}).status_code == 400
    assert client.delete("/api/files", params={"path": "..\\secret.txt"}).status_code == 400
    assert client.get("/api/files", params={"path": "../outside"}).status_code == 400

    # Missing -> 404
    assert client.get("/api/files/download", params={"path": "nope.txt"}).status_code == 404
    assert client.delete("/api/files", params={"path": "nope.txt"}).status_code == 404

    # Delete
    dele = client.delete("/api/files", params={"path": "hello.txt"})
    assert dele.status_code == 200
    assert client.get("/api/files").json()["files"] == []

    # Oversized -> 413
    monkeypatch.setattr(server, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(file_manager, "MAX_UPLOAD_BYTES", 10)
    too_big = client.post(
        "/api/files/upload",
        files={"file": ("huge.bin", b"0123456789ABCDEF", "application/octet-stream")},
    )
    assert too_big.status_code == 413


def test_ws_input_commands_and_error_handling(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]

    with client.websocket_connect("/ws/input") as ws:
        ws.send_json({"type": "ping", "ts": 12345})
        assert ws.receive_json() == {"type": "pong", "ts": 12345}

        # Invalid JSON returns error without dropping socket
        ws.send_text("{bad json")
        err = ws.receive_json()
        assert err["type"] == "error"

        ws.send_json({"type": "click_at", "x": 0.25, "y": 0.75, "button": "right", "double": True, "monitor": 1})
        ws.send_json({"type": "move_abs", "x": 0.5, "y": 0.5, "monitor": 1})
        ws.send_json({"type": "hscroll", "dx": -3})
        ws.send_json({"type": "keydown", "key": "ctrl"})
        ws.send_json({"type": "keyup", "key": "ctrl"})
        ws.send_json({"type": "hotkey", "keys": ["ctrl", "c"]})

        # Flush with a second ping so all prior commands have been processed
        ws.send_json({"type": "ping", "ts": 999})
        assert ws.receive_json() == {"type": "pong", "ts": 999}

    ctrl.click_at.assert_called_once_with(0.25, 0.75, "right", True, 1)
    ctrl.move_mouse_abs.assert_called_once_with(0.5, 0.5, 1)
    ctrl.mouse_hscroll.assert_called_once_with(-3)
    ctrl.key_down.assert_called_once_with("ctrl")
    ctrl.key_up.assert_called_once_with("ctrl")
    ctrl.hotkey.assert_called_once_with("ctrl", "c")


def test_ws_screen_frame_and_control_update(isolated_env):
    client = isolated_env["client"]
    ctrl = isolated_env["ctrl"]

    with client.websocket_connect("/ws/screen") as ws:
        first_frame = ws.receive_bytes()
        assert first_frame == FAKE_JPEG

        ws.send_json({"quality": 85, "max_width": 640, "monitor": 2, "cursor": True, "fps": 20})
        # Receive frames until control message takes effect (avoid race with in-flight frame)
        matched = False
        for _ in range(10):
            frame = ws.receive_bytes()
            assert frame == FAKE_JPEG
            if ctrl.capture_screen_jpeg.call_args.kwargs == {
                "quality": 85,
                "max_width": 640,
                "monitor_index": 2,
                "draw_cursor": True,
            }:
                matched = True
                break
        assert matched, f"Expected updated capture kwargs, got {ctrl.capture_screen_jpeg.call_args}"


def test_ws_auth_close_4401(isolated_env):
    client = isolated_env["client"]
    server.config_mgr.set_pin("4321")

    for path in ("/ws/input", "/ws/screen"):
        with pytest.raises(WebSocketDisconnect) as exc_info:
            with client.websocket_connect(path) as ws:
                ws.receive_text()
        assert exc_info.value.code == 4401
