import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from typing import Dict, List, Optional

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
PBKDF2_ITERATIONS = 200_000
DEFAULT_TOKEN_TTL = 7 * 86400


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + padding).encode("ascii"))


def _hash_pin(pin: str, salt_bytes: bytes) -> str:
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        pin.encode("utf-8"),
        salt_bytes,
        PBKDF2_ITERATIONS,
    )
    return digest.hex()


class ConfigManager:
    """Thread-safe JSON config manager with PBKDF2 PIN hashing and HMAC tokens."""

    def __init__(self, config_path: Optional[str] = None):
        self._explicit_path = config_path
        self._lock = threading.RLock()

    @property
    def config_path(self) -> str:
        if self._explicit_path is not None:
            return self._explicit_path
        env_path = os.environ.get("BRIDGE_CONFIG_PATH")
        return env_path if env_path else DEFAULT_CONFIG_PATH

    @staticmethod
    def _default_config() -> dict:
        return {
            "server_pin_hash": "",
            "server_pin_salt": "",
            "auth_secret": secrets.token_hex(32),
            "windows_unlock_pin": "",
            "screen_stream_fps": 15,
            "screen_quality": 60,
            "screen_max_width": 1280,
        }

    def _write_atomic(self, path: str, cfg: dict) -> None:
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = f"{path}.tmp"
        payload = json.dumps(cfg, indent=4)
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, path)

    def load(self) -> dict:
        with self._lock:
            path = self.config_path
            defaults = self._default_config()

            if not os.path.exists(path):
                self._write_atomic(path, defaults)
                return dict(defaults)

            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if not isinstance(raw, dict):
                    raw = {}
            except (OSError, json.JSONDecodeError):
                raw = {}

            dirty = False
            cfg = dict(raw)

            # Auto-migrate legacy plaintext server_pin if present
            if "server_pin" in cfg:
                legacy_pin = cfg.pop("server_pin")
                legacy_str = str(legacy_pin).strip() if legacy_pin is not None else ""
                if legacy_str and not (cfg.get("server_pin_hash") and cfg.get("server_pin_salt")):
                    salt_bytes = secrets.token_bytes(16)
                    cfg["server_pin_salt"] = salt_bytes.hex()
                    cfg["server_pin_hash"] = _hash_pin(legacy_str, salt_bytes)
                dirty = True

            # Fill any missing default keys (and ensure non-empty auth_secret)
            for key, value in defaults.items():
                if key not in cfg:
                    cfg[key] = value
                    dirty = True

            if not cfg.get("auth_secret") or not isinstance(cfg.get("auth_secret"), str):
                cfg["auth_secret"] = secrets.token_hex(32)
                dirty = True

            if dirty:
                self._write_atomic(path, cfg)

            return cfg

    def save(self, cfg: dict) -> dict:
        with self._lock:
            to_save = dict(cfg)
            if not to_save.get("auth_secret"):
                to_save["auth_secret"] = secrets.token_hex(32)
            # Never persist plaintext server_pin
            to_save.pop("server_pin", None)
            self._write_atomic(self.config_path, to_save)
            return to_save

    def has_pin_protection(self) -> bool:
        cfg = self.load()
        return bool(cfg.get("server_pin_hash")) and bool(cfg.get("server_pin_salt"))

    def set_pin(self, pin: str) -> None:
        with self._lock:
            cleaned = str(pin).strip() if pin is not None else ""
            if not cleaned:
                self.clear_pin()
                return
            cfg = self.load()
            salt_bytes = secrets.token_bytes(16)
            cfg["server_pin_salt"] = salt_bytes.hex()
            cfg["server_pin_hash"] = _hash_pin(cleaned, salt_bytes)
            cfg.pop("server_pin", None)
            self.save(cfg)

    def clear_pin(self) -> None:
        with self._lock:
            cfg = self.load()
            cfg["server_pin_salt"] = ""
            cfg["server_pin_hash"] = ""
            cfg.pop("server_pin", None)
            self.save(cfg)

    def verify_pin(self, pin: str) -> bool:
        if not isinstance(pin, str):
            return False
        cfg = self.load()
        stored_hash = cfg.get("server_pin_hash", "")
        stored_salt = cfg.get("server_pin_salt", "")
        if not stored_hash or not stored_salt:
            return False
        try:
            salt_bytes = bytes.fromhex(stored_salt)
        except ValueError:
            return False
        candidate_hash = _hash_pin(pin.strip(), salt_bytes)
        return hmac.compare_digest(candidate_hash, stored_hash)

    def create_token(self, ttl_seconds: int = DEFAULT_TOKEN_TTL) -> str:
        cfg = self.load()
        secret = cfg["auth_secret"]
        now = int(time.time())
        payload = {
            "iat": now,
            "exp": now + int(ttl_seconds),
            "jti": secrets.token_hex(16),
        }
        payload_b64 = _b64url_encode(
            json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        )
        sig = hmac.new(
            secret.encode("utf-8"),
            payload_b64.encode("ascii"),
            hashlib.sha256,
        ).digest()
        sig_b64 = _b64url_encode(sig)
        return f"{payload_b64}.{sig_b64}"

    def verify_token(self, token: str) -> bool:
        if not isinstance(token, str) or not token or token.count(".") != 1:
            return False
        payload_b64, sig_b64 = token.split(".", 1)
        if not payload_b64 or not sig_b64:
            return False
        cfg = self.load()
        secret = cfg.get("auth_secret", "")
        if not secret:
            return False
        try:
            expected_sig = hmac.new(
                secret.encode("utf-8"),
                payload_b64.encode("ascii"),
                hashlib.sha256,
            ).digest()
            expected_sig_b64 = _b64url_encode(expected_sig)
            if not hmac.compare_digest(sig_b64, expected_sig_b64):
                return False
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
            if not isinstance(payload, dict):
                return False
            exp = payload.get("exp")
            if not isinstance(exp, (int, float)):
                return False
            return exp > time.time()
        except Exception:
            return False


class LoginRateLimiter:
    """In-memory per-IP sliding window rate limiter for login attempts."""

    def __init__(self, max_attempts: int = 5, window_seconds: int = 60):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._attempts: Dict[str, List[float]] = {}
        self._lock = threading.Lock()

    def _prune(self, ip: str, now: float) -> List[float]:
        cutoff = now - self.window_seconds
        recent = [t for t in self._attempts.get(ip, []) if t > cutoff]
        if recent:
            self._attempts[ip] = recent
        else:
            self._attempts.pop(ip, None)
        return recent

    def check_allowed(self, ip: str) -> bool:
        with self._lock:
            now = time.monotonic()
            recent = self._prune(ip, now)
            return len(recent) < self.max_attempts

    def record_failure(self, ip: str) -> None:
        with self._lock:
            now = time.monotonic()
            recent = self._prune(ip, now)
            recent.append(now)
            self._attempts[ip] = recent

    def reset(self, ip: str) -> None:
        with self._lock:
            self._attempts.pop(ip, None)
