"""Windows system control, input injection, capture, telemetry, and WoL helpers."""

import ctypes
from ctypes import wintypes
import io
import os
import re
import socket
import struct
import subprocess
import threading
import time
from typing import Optional

import mss
from PIL import Image, ImageDraw
import psutil
import pyautogui

# Disable PyAutoGUI fail-safe delay to ensure real-time trackpad responsiveness
pyautogui.PAUSE = 0.001
pyautogui.FAILSAFE = False

# Windows Virtual-Key Codes for Media & System
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_SPACE = 0x20
VK_RETURN = 0x0D
VK_SHIFT = 0x10

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("_input",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("_input", _INPUT_UNION),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


# Windows API bindings (64-bit safe prototypes)
user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
ole32 = ctypes.windll.ole32

user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT

user32.GetCursorPos.argtypes = (ctypes.POINTER(POINT),)
user32.GetCursorPos.restype = wintypes.BOOL

user32.OpenClipboard.argtypes = (wintypes.HWND,)
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = ()
user32.CloseClipboard.restype = wintypes.BOOL
user32.EmptyClipboard.argtypes = ()
user32.EmptyClipboard.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = (wintypes.UINT,)
user32.GetClipboardData.restype = ctypes.c_void_p
user32.SetClipboardData.argtypes = (wintypes.UINT, ctypes.c_void_p)
user32.SetClipboardData.restype = ctypes.c_void_p

kernel32.GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
kernel32.GlobalAlloc.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = (ctypes.c_void_p,)
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = (ctypes.c_void_p,)
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = (ctypes.c_void_p,)
kernel32.GlobalFree.restype = ctypes.c_void_p

ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
ole32.CoInitializeEx.restype = ctypes.c_long
ole32.CoUninitialize.argtypes = ()
ole32.CoUninitialize.restype = None
ole32.CLSIDFromString.argtypes = (wintypes.LPCOLESTR, ctypes.POINTER(GUID))
ole32.CLSIDFromString.restype = ctypes.c_long
ole32.CoCreateInstance.argtypes = (
    ctypes.POINTER(GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(GUID),
    ctypes.POINTER(ctypes.c_void_p),
)
ole32.CoCreateInstance.restype = ctypes.c_long

_COINIT_MULTITHREADED = 0x0
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
_CLSCTX_ALL = 23
_E_RENDER = 0
_E_CONSOLE = 0

_CLSID_MM_DEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
_IID_IMM_DEVICE_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"
_IID_IAUDIO_ENDPOINT_VOLUME = "{5CDF2C82-841E-4546-9722-0CF74078229A}"

_RELEASE_FUNC = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)
_GET_DEFAULT_AUDIO_ENDPOINT_FUNC = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.c_void_p),
)
_ACTIVATE_FUNC = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.POINTER(GUID),
    wintypes.DWORD,
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
)
_SET_MASTER_VOL_SCALAR_FUNC = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.c_float, ctypes.c_void_p
)
_GET_MASTER_VOL_SCALAR_FUNC = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float)
)

# Allowlisted applications exposed to the client
APP_CATALOG: tuple[dict, ...] = (
    {"id": "browser", "label": "Browser", "icon": "globe", "cmd": "start https://www.google.com"},
    {"id": "explorer", "label": "Explorer", "icon": "folder", "cmd": "explorer"},
    {"id": "taskmgr", "label": "Task Mgr", "icon": "activity", "cmd": "taskmgr"},
    {"id": "notepad", "label": "Notepad", "icon": "file-text", "cmd": "notepad"},
    {"id": "terminal", "label": "Terminal", "icon": "terminal", "cmd": "wt"},
    {"id": "cmd", "label": "CMD", "icon": "square-terminal", "cmd": "start cmd"},
    {"id": "calculator", "label": "Calc", "icon": "calculator", "cmd": "calc"},
    {"id": "settings", "label": "Settings", "icon": "settings", "cmd": "start ms-settings:"},
    {"id": "vscode", "label": "VS Code", "icon": "code", "cmd": "start code"},
    {"id": "snippingtool", "label": "Snipping", "icon": "scissors", "cmd": "snippingtool"},
)
_APP_COMMANDS = {entry["id"]: entry["cmd"] for entry in APP_CATALOG}

# Network MAC cache
_MAC_CACHE_TTL_SECONDS = 60.0
_net_cache_lock = threading.Lock()
_net_cache: dict = {"mac_address": None, "timestamp": 0.0}


def press_media_key(vk_code: int):
    """Simulates a Windows media key press using user32.keybd_event."""
    user32.keybd_event(vk_code, 0, 0, 0)
    time.sleep(0.01)
    user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)


def _vtable_func(ptr: ctypes.c_void_p, index: int, prototype):
    vtable = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return prototype(vtable[index])


def _com_release(ptr: ctypes.c_void_p) -> None:
    if ptr and ptr.value:
        try:
            _vtable_func(ptr, 2, _RELEASE_FUNC)(ptr)
        except Exception:
            pass


def _parse_guid(guid_str: str) -> GUID:
    guid = GUID()
    hr = ole32.CLSIDFromString(guid_str, ctypes.byref(guid))
    if hr < 0:
        raise OSError(f"CLSIDFromString failed for {guid_str}: hr={hr:#x}")
    return guid


def _with_audio_endpoint(action):
    """Opens default render IAudioEndpointVolume via Core Audio COM and invokes action(ptr)."""
    hr_init = ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
    should_uninit = hr_init in (0, 1)
    if hr_init < 0 and hr_init != _RPC_E_CHANGED_MODE:
        raise OSError(f"CoInitializeEx failed: hr={hr_init:#x}")

    p_enum = ctypes.c_void_p()
    p_dev = ctypes.c_void_p()
    p_vol = ctypes.c_void_p()
    try:
        clsid_enum = _parse_guid(_CLSID_MM_DEVICE_ENUMERATOR)
        iid_enum = _parse_guid(_IID_IMM_DEVICE_ENUMERATOR)
        iid_vol = _parse_guid(_IID_IAUDIO_ENDPOINT_VOLUME)

        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_enum),
            None,
            _CLSCTX_ALL,
            ctypes.byref(iid_enum),
            ctypes.byref(p_enum),
        )
        if hr < 0 or not p_enum.value:
            raise OSError(f"CoCreateInstance failed: hr={hr:#x}")

        hr = _vtable_func(p_enum, 4, _GET_DEFAULT_AUDIO_ENDPOINT_FUNC)(
            p_enum, _E_RENDER, _E_CONSOLE, ctypes.byref(p_dev)
        )
        if hr < 0 or not p_dev.value:
            raise OSError(f"GetDefaultAudioEndpoint failed: hr={hr:#x}")

        hr = _vtable_func(p_dev, 3, _ACTIVATE_FUNC)(
            p_dev, ctypes.byref(iid_vol), _CLSCTX_ALL, None, ctypes.byref(p_vol)
        )
        if hr < 0 or not p_vol.value:
            raise OSError(f"IMMDevice.Activate failed: hr={hr:#x}")

        return action(p_vol)
    finally:
        _com_release(p_vol)
        _com_release(p_dev)
        _com_release(p_enum)
        if should_uninit:
            ole32.CoUninitialize()


def _make_unicode_input(code_unit: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=0, wScan=code_unit, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def _make_vk_input(vk: int, key_up: bool = False) -> INPUT:
    flags = KEYEVENTF_KEYUP if key_up else 0
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def _send_unicode_text_win32(text: str) -> bool:
    """Sends Unicode text (including non-BMP surrogate pairs) via Win32 SendInput."""
    if not text:
        return True

    events: list[INPUT] = []
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "\r":
            if i + 1 < length and text[i + 1] == "\n":
                i += 1
            events.append(_make_vk_input(VK_RETURN, key_up=False))
            events.append(_make_vk_input(VK_RETURN, key_up=True))
        elif ch == "\n":
            events.append(_make_vk_input(VK_RETURN, key_up=False))
            events.append(_make_vk_input(VK_RETURN, key_up=True))
        else:
            raw = ch.encode("utf-16-le")
            units = struct.unpack(f"<{len(raw) // 2}H", raw)
            # Press all UTF-16 code units in order, then release (handles surrogate pairs)
            for unit in units:
                events.append(_make_unicode_input(unit, key_up=False))
            for unit in units:
                events.append(_make_unicode_input(unit, key_up=True))
        i += 1

    if not events:
        return True

    input_array = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), input_array, ctypes.sizeof(INPUT))
    return sent == len(events)


def _open_clipboard_with_retry(retries: int = 5, delay: float = 0.01) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay)
    return False


class SystemController:
    def __init__(self):
        self._local = threading.local()
        try:
            self.screen_width, self.screen_height = pyautogui.size()
        except Exception:
            self.screen_width, self.screen_height = 1920, 1080
        # Prime psutil CPU percent baseline for non-blocking live readings
        try:
            psutil.cpu_percent(interval=None)
        except Exception:
            pass

    def _get_sct(self):
        sct = getattr(self._local, "sct", None)
        if sct is None:
            sct = mss.mss()
            self._local.sct = sct
        return sct

    def _reset_sct(self) -> None:
        sct = getattr(self._local, "sct", None)
        if sct is not None:
            try:
                sct.close()
            except Exception:
                pass
            self._local.sct = None

    # --- Power & Lock Functions ---
    def lock_workstation(self):
        """Locks the Windows workstation."""
        return user32.LockWorkStation() != 0

    def wake_display(self):
        """Wakes the display by simulating mouse movement and a key pulse."""
        user32.mouse_event(MOUSEEVENTF_MOVE, 1, 0, 0, 0)
        time.sleep(0.02)
        user32.mouse_event(MOUSEEVENTF_MOVE, -1, 0, 0, 0)
        user32.keybd_event(VK_SHIFT, 0, 0, 0)
        time.sleep(0.02)
        user32.keybd_event(VK_SHIFT, 0, KEYEVENTF_KEYUP, 0)
        return True

    def unlock_with_pin(self, pin: str):
        """
        Wakes display, dismisses the Windows lock screen,
        and inputs the configured PIN / password.
        """
        self.wake_display()
        time.sleep(0.3)
        user32.keybd_event(VK_SPACE, 0, 0, 0)
        user32.keybd_event(VK_SPACE, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.5)
        pyautogui.write(pin, interval=0.03)
        time.sleep(0.1)
        user32.keybd_event(VK_RETURN, 0, 0, 0)
        user32.keybd_event(VK_RETURN, 0, KEYEVENTF_KEYUP, 0)
        return True

    def sleep_pc(self):
        """Puts PC to sleep (Standby)."""
        subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "Add-Type -Assembly System.Windows.Forms; "
                "[System.Windows.Forms.Application]::SetSuspendState("
                "[System.Windows.Forms.PowerState]::Suspend, $false, $false)",
            ],
            creationflags=CREATE_NO_WINDOW,
        )
        return True

    def restart_pc(self):
        """Restarts the PC."""
        subprocess.run(["shutdown", "/r", "/t", "3"], shell=True, creationflags=CREATE_NO_WINDOW)
        return True

    def shutdown_pc(self):
        """Shuts down the PC."""
        subprocess.run(["shutdown", "/s", "/t", "3"], shell=True, creationflags=CREATE_NO_WINDOW)
        return True

    def cancel_shutdown(self):
        """Cancels a pending shutdown or restart."""
        subprocess.run(["shutdown", "/a"], shell=True, creationflags=CREATE_NO_WINDOW)
        return True

    # --- Media & Volume Controls ---
    def volume_up(self, steps=2):
        for _ in range(steps):
            press_media_key(VK_VOLUME_UP)
        return True

    def volume_down(self, steps=2):
        for _ in range(steps):
            press_media_key(VK_VOLUME_DOWN)
        return True

    def volume_mute(self):
        press_media_key(VK_VOLUME_MUTE)
        return True

    def media_play_pause(self):
        press_media_key(VK_MEDIA_PLAY_PAUSE)
        return True

    def media_next(self):
        press_media_key(VK_MEDIA_NEXT_TRACK)
        return True

    def media_prev(self):
        press_media_key(VK_MEDIA_PREV_TRACK)
        return True

    def get_volume(self) -> dict:
        """Returns current master output volume via Core Audio COM, or graceful fallback."""
        try:
            def _read(p_vol):
                scalar = ctypes.c_float(0.0)
                hr = _vtable_func(p_vol, 9, _GET_MASTER_VOL_SCALAR_FUNC)(
                    p_vol, ctypes.byref(scalar)
                )
                if hr < 0:
                    raise OSError(f"GetMasterVolumeLevelScalar failed: hr={hr:#x}")
                return int(round(max(0.0, min(1.0, float(scalar.value))) * 100))

            level = _with_audio_endpoint(_read)
            return {"supported": True, "level": level}
        except Exception:
            return {"supported": False, "level": None}

    def set_volume(self, level: int) -> dict:
        """Sets master output volume (0..100) via Core Audio COM, or graceful fallback."""
        clamped = max(0, min(100, int(level)))
        try:
            def _write(p_vol):
                scalar = ctypes.c_float(clamped / 100.0)
                hr = _vtable_func(p_vol, 7, _SET_MASTER_VOL_SCALAR_FUNC)(
                    p_vol, scalar, None
                )
                if hr < 0:
                    raise OSError(f"SetMasterVolumeLevelScalar failed: hr={hr:#x}")
                return clamped

            applied = _with_audio_endpoint(_write)
            return {"supported": True, "level": applied}
        except Exception:
            return {"supported": False, "level": clamped}

    # --- Brightness Controls ---
    def get_brightness(self) -> dict:
        """Reads display brightness via WMI (laptops/internal panels)."""
        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness "
                    "| Select-Object -First 1 -ExpandProperty CurrentBrightness",
                ],
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=2,
                creationflags=CREATE_NO_WINDOW,
            ).strip()
            if out:
                level = max(0, min(100, int(out.splitlines()[0].strip())))
                return {"supported": True, "level": level}
        except Exception:
            pass
        return {"supported": False, "level": None}

    def set_brightness(self, level: int) -> dict:
        """Sets display brightness (0..100) via WMI."""
        clamped = max(0, min(100, int(level)))
        ps_cmd = (
            "$m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods "
            "| Select-Object -First 1; "
            "if ($null -eq $m) { exit 1 }; "
            f"Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness "
            f"-Arguments @{{Timeout=[uint32]1; Brightness=[byte]{clamped}}} | Out-Null"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                creationflags=CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                return {"supported": True, "level": clamped}
        except Exception:
            pass
        return {"supported": False, "level": clamped}

    # --- Mouse & Trackpad Emulation ---
    def move_mouse(self, dx: float, dy: float):
        """Moves mouse relative to current position."""
        pyautogui.moveRel(dx, dy)

    def move_mouse_abs(self, x_norm: float, y_norm: float, monitor_index: int = 1):
        """Moves cursor to normalized coordinates [0.0..1.0] on the target monitor."""
        x_c = max(0.0, min(1.0, float(x_norm)))
        y_c = max(0.0, min(1.0, float(y_norm)))
        mon = self._get_monitor_rect(monitor_index)
        abs_x = int(round(mon["left"] + x_c * max(1, mon["width"] - 1)))
        abs_y = int(round(mon["top"] + y_c * max(1, mon["height"] - 1)))
        pyautogui.moveTo(abs_x, abs_y)
        return True

    def click_at(
        self,
        x_norm: float,
        y_norm: float,
        button: str = "left",
        double: bool = False,
        monitor_index: int = 1,
    ):
        """Moves cursor to normalized coordinates on the target monitor and clicks."""
        self.move_mouse_abs(x_norm, y_norm, monitor_index=monitor_index)
        if double:
            pyautogui.doubleClick()
        else:
            pyautogui.click(button=button)
        return True

    def mouse_click(self, button="left"):
        """Performs mouse click ('left', 'right', 'middle')."""
        pyautogui.click(button=button)

    def mouse_double_click(self):
        pyautogui.doubleClick()

    def mouse_down(self, button="left"):
        pyautogui.mouseDown(button=button)

    def mouse_up(self, button="left"):
        pyautogui.mouseUp(button=button)

    def mouse_scroll(self, clicks: int):
        """Scrolls vertically (positive = up, negative = down)."""
        pyautogui.scroll(clicks)

    def mouse_hscroll(self, clicks: int):
        """Scrolls horizontally (positive = right, negative = left)."""
        pyautogui.hscroll(int(clicks))

    # --- Keyboard Emulation ---
    def key_tap(self, key: str):
        """Taps a special key (e.g. 'enter', 'esc', 'backspace', 'tab')."""
        pyautogui.press(key)

    def key_down(self, key: str):
        """Presses and holds a key (for sticky modifiers like ctrl/shift/alt/win)."""
        pyautogui.keyDown(key)

    def key_up(self, key: str):
        """Releases a held key."""
        pyautogui.keyUp(key)

    def type_text(self, text: str):
        """Types full Unicode text via Win32 SendInput with pyautogui fallback."""
        if not text:
            return True
        try:
            if _send_unicode_text_win32(text):
                return True
        except Exception:
            pass
        pyautogui.write(text, interval=0.01)
        return True

    def hotkey(self, *keys):
        """Executes hotkey combination, e.g. ('win', 'd') or ('alt', 'tab')."""
        pyautogui.hotkey(*keys)

    # --- Two-Way Clipboard (Win32 CF_UNICODETEXT) ---
    def get_clipboard_text(self) -> str:
        """Reads Unicode text from the Windows clipboard."""
        if not _open_clipboard_with_retry():
            return ""
        try:
            handle = user32.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return ""
            ptr = kernel32.GlobalLock(handle)
            if not ptr:
                return ""
            try:
                return ctypes.wstring_at(ptr) or ""
            finally:
                kernel32.GlobalUnlock(handle)
        except Exception:
            return ""
        finally:
            user32.CloseClipboard()

    def set_clipboard_text(self, text: str, auto_paste: bool = False) -> bool:
        """Writes Unicode text to the Windows clipboard and optionally triggers Ctrl+V."""
        payload = ((text or "") + "\0").encode("utf-16-le")
        h_mem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(payload))
        if not h_mem:
            return False

        owns_mem = True
        try:
            ptr = kernel32.GlobalLock(h_mem)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, payload, len(payload))
            finally:
                kernel32.GlobalUnlock(h_mem)

            if not _open_clipboard_with_retry():
                return False
            try:
                user32.EmptyClipboard()
                if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                    return False
                # Ownership transferred to the OS on success
                owns_mem = False
            finally:
                user32.CloseClipboard()
        except Exception:
            return False
        finally:
            if owns_mem:
                kernel32.GlobalFree(h_mem)

        if auto_paste:
            time.sleep(0.05)
            self.hotkey("ctrl", "v")
        return True

    # --- System Telemetry ---
    def get_system_stats(self) -> dict:
        """Collects live CPU, memory, disk, battery, and uptime statistics."""
        cpu_percent = 0.0
        try:
            cpu_percent = round(float(psutil.cpu_percent(interval=None)), 1)
        except Exception:
            pass

        memory = {"used_gb": 0.0, "total_gb": 0.0, "percent": 0.0}
        try:
            vm = psutil.virtual_memory()
            memory = {
                "used_gb": round(vm.used / (1024 ** 3), 2),
                "total_gb": round(vm.total / (1024 ** 3), 2),
                "percent": round(float(vm.percent), 1),
            }
        except Exception:
            pass

        disk = {"used_gb": 0.0, "total_gb": 0.0, "percent": 0.0}
        try:
            drive = os.environ.get("SystemDrive", "C:")
            if not drive.endswith(("\\", "/")):
                drive = drive + "\\"
            du = psutil.disk_usage(drive)
            disk = {
                "used_gb": round(du.used / (1024 ** 3), 2),
                "total_gb": round(du.total / (1024 ** 3), 2),
                "percent": round(float(du.percent), 1),
            }
        except Exception:
            pass

        battery = {"percent": None, "plugged_in": None, "secs_left": None, "available": False}
        try:
            batt = psutil.sensors_battery()
            if batt is not None:
                secs_left = None
                if batt.secsleft is not None and batt.secsleft >= 0:
                    secs_left = int(batt.secsleft)
                battery = {
                    "percent": round(float(batt.percent), 1),
                    "plugged_in": bool(batt.power_plugged),
                    "secs_left": secs_left,
                    "available": True,
                }
        except Exception:
            pass

        uptime_seconds = 0
        try:
            uptime_seconds = int(max(0, time.time() - psutil.boot_time()))
        except Exception:
            pass

        return {
            "cpu_percent": cpu_percent,
            "memory": memory,
            "disk": disk,
            "battery": battery,
            "uptime_seconds": uptime_seconds,
        }

    # --- Quick App Launching ---
    def list_apps(self) -> list[dict]:
        """Returns metadata for all allowlisted quick-launch apps."""
        return [
            {"id": entry["id"], "label": entry["label"], "icon": entry["icon"]}
            for entry in APP_CATALOG
        ]

    def launch_app(self, app_name: str) -> bool:
        """Launches an allowlisted application by ID."""
        if not app_name:
            return False
        cmd = _APP_COMMANDS.get(app_name.lower().strip())
        if cmd:
            subprocess.Popen(cmd, shell=True, creationflags=CREATE_NO_WINDOW)
            return True
        return False

    # --- Multi-Monitor & Screen Capture (JPEG) ---
    def list_monitors(self) -> list[dict]:
        """Returns available display monitors (1-indexed), with safe fallback."""
        try:
            sct = self._get_sct()
            raw_monitors = sct.monitors[1:]
            if raw_monitors:
                return [
                    {
                        "index": idx,
                        "width": int(m["width"]),
                        "height": int(m["height"]),
                        "left": int(m["left"]),
                        "top": int(m["top"]),
                        "is_primary": idx == 1,
                    }
                    for idx, m in enumerate(raw_monitors, start=1)
                ]
        except Exception:
            self._reset_sct()

        return [
            {
                "index": 1,
                "width": int(self.screen_width),
                "height": int(self.screen_height),
                "left": 0,
                "top": 0,
                "is_primary": True,
            }
        ]

    def _get_monitor_rect(self, monitor_index: int = 1) -> dict:
        monitors = self.list_monitors()
        for mon in monitors:
            if mon["index"] == monitor_index:
                return mon
        return monitors[0]

    def _draw_cursor_indicator(
        self, img: Image.Image, monitor: dict, src_width: int, src_height: int
    ) -> None:
        pt = POINT()
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return
        rel_x = pt.x - monitor["left"]
        rel_y = pt.y - monitor["top"]
        if not (0 <= rel_x < src_width and 0 <= rel_y < src_height):
            return

        scale_x = img.width / float(max(1, src_width))
        scale_y = img.height / float(max(1, src_height))
        cx = int(round(rel_x * scale_x))
        cy = int(round(rel_y * scale_y))

        draw = ImageDraw.Draw(img)
        # Subtle highlight halo + crisp arrow pointer
        r = 7
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline="#38bdf8", width=2)
        arrow = [
            (cx, cy),
            (cx, cy + 16),
            (cx + 4, cy + 12),
            (cx + 8, cy + 19),
            (cx + 10, cy + 18),
            (cx + 6, cy + 11),
            (cx + 11, cy + 11),
        ]
        draw.polygon(arrow, fill="#0f172a", outline="#ffffff")

    def capture_screen_jpeg(
        self,
        quality: int = 60,
        max_width: int = 1024,
        monitor_index: int = 1,
        draw_cursor: bool = False,
    ) -> bytes:
        """
        Captures the selected monitor using thread-local mss and returns JPEG bytes.
        Falls back to a dark placeholder image if the screen is locked/sleeping.
        """
        safe_quality = max(1, min(95, int(quality)))
        safe_max_width = max(160, int(max_width))

        try:
            sct = self._get_sct()
            if len(sct.monitors) <= 1:
                raise RuntimeError("No active monitors detected")
            idx = int(monitor_index) if isinstance(monitor_index, (int, str)) else 1
            if idx < 1 or idx >= len(sct.monitors):
                idx = 1

            monitor = sct.monitors[idx]
            raw_screenshot = sct.grab(monitor)
            img = Image.frombytes(
                "RGB", raw_screenshot.size, raw_screenshot.bgra, "raw", "BGRX"
            )
            src_w, src_h = raw_screenshot.size
            if img.width > safe_max_width:
                ratio = safe_max_width / float(img.width)
                new_height = max(1, int(img.height * ratio))
                img = img.resize((safe_max_width, new_height), Image.Resampling.BILINEAR)

            if draw_cursor:
                self._draw_cursor_indicator(img, monitor, src_w, src_h)
        except Exception:
            self._reset_sct()
            ph_height = max(90, int(safe_max_width * 9 / 16))
            img = Image.new("RGB", (safe_max_width, ph_height), "#0f172a")
            draw = ImageDraw.Draw(img)
            msg = "Desktop is Locked or Screen is Off"
            draw.text((max(16, safe_max_width // 4), ph_height // 2 - 8), msg, fill="#94a3b8")

        buffer = io.BytesIO()
        img.save(buffer, format="JPEG", quality=safe_quality, optimize=False)
        return buffer.getvalue()


def _lookup_mac_address() -> str:
    try:
        output = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-NetAdapter | Where-Object { $_.Status -eq 'Up' -and "
                "$_.InterfaceAlias -match 'Wi-Fi|Ethernet' } | "
                "Select-Object -ExpandProperty MacAddress",
            ],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
            creationflags=CREATE_NO_WINDOW,
        ).strip().splitlines()
        if output:
            return output[0].strip()
    except Exception:
        pass
    return "Unknown"


def get_system_network_info(force_refresh: bool = False) -> dict:
    """Returns host network, mDNS, and WoL metadata with 60s MAC caching."""
    hostname = socket.gethostname()
    clean_hostname = re.sub(r"[^a-z0-9-]+", "-", hostname.lower().strip()).strip("-") or "pc"
    mdns_hostname = f"{clean_hostname}-laptop.local"

    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            primary_ip = s.getsockname()[0]
        finally:
            s.close()
    except Exception:
        primary_ip = "127.0.0.1"

    local_ips: list[str] = []
    if primary_ip and primary_ip != "127.0.0.1":
        local_ips.append(primary_ip)
    try:
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in local_ips:
                local_ips.append(ip)
    except Exception:
        pass
    if not local_ips:
        local_ips.append(primary_ip)

    now = time.monotonic()
    with _net_cache_lock:
        cached_mac = _net_cache["mac_address"]
        cache_age = now - _net_cache["timestamp"]
        should_refresh = (
            force_refresh
            or cached_mac is None
            or cache_age >= _MAC_CACHE_TTL_SECONDS
        )
        if should_refresh:
            mac = _lookup_mac_address()
            if mac != "Unknown" or cached_mac is None:
                _net_cache["mac_address"] = mac
                _net_cache["timestamp"] = now
            else:
                _net_cache["timestamp"] = now
                mac = cached_mac
        else:
            mac = cached_mac

    return {
        "hostname": hostname,
        "mdns_hostname": mdns_hostname,
        "primary_ip": primary_ip,
        "local_ips": local_ips,
        "mac_address": mac,
        "broadcast_ip": "255.255.255.255",
        "wol_port": 9,
    }


def send_wol_magic_packet(mac_address: str, broadcast_ip="255.255.255.255", port=9):
    """Sends a Wake-on-LAN magic packet."""
    cleaned_mac = mac_address.replace(":", "").replace("-", "")
    if len(cleaned_mac) != 12:
        raise ValueError("Invalid MAC address length")
    hw_addr = bytes.fromhex(cleaned_mac)
    magic_packet = b"\xff" * 6 + hw_addr * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.sendto(magic_packet, (broadcast_ip, port))
    return True
