"""Unit tests for security.ConfigManager and security.LoginRateLimiter."""

from __future__ import annotations

import json
import time

import pytest

from security import ConfigManager, LoginRateLimiter


@pytest.fixture
def cfg_mgr(tmp_path, monkeypatch):
    config_file = tmp_path / "config.json"
    monkeypatch.setenv("BRIDGE_CONFIG_PATH", str(config_file))
    return ConfigManager()


def test_default_config_and_pin_hash_verify(cfg_mgr):
    cfg = cfg_mgr.load()
    assert cfg["server_pin_hash"] == ""
    assert cfg["server_pin_salt"] == ""
    assert len(cfg["auth_secret"]) >= 32
    assert cfg["screen_stream_fps"] == 15
    assert cfg["screen_quality"] == 60
    assert cfg["screen_max_width"] == 1280
    assert cfg_mgr.has_pin_protection() is False

    cfg_mgr.set_pin("2468")
    assert cfg_mgr.has_pin_protection() is True
    assert cfg_mgr.verify_pin("2468") is True
    assert cfg_mgr.verify_pin("9999") is False
    assert cfg_mgr.verify_pin("") is False

    raw = json.loads(open(cfg_mgr.config_path, "r", encoding="utf-8").read())
    assert "server_pin" not in raw
    assert raw["server_pin_hash"] != "2468"
    assert len(raw["server_pin_hash"]) == 64  # SHA-256 hex digest
    assert len(raw["server_pin_salt"]) == 32  # 16 random bytes hex

    cfg_mgr.clear_pin()
    assert cfg_mgr.has_pin_protection() is False
    assert cfg_mgr.verify_pin("2468") is False


def test_legacy_plaintext_server_pin_auto_migration(tmp_path, monkeypatch):
    config_file = tmp_path / "legacy_config.json"
    config_file.write_text(
        json.dumps({"server_pin": "1357", "windows_unlock_pin": "4321"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("BRIDGE_CONFIG_PATH", str(config_file))

    mgr = ConfigManager()
    assert mgr.has_pin_protection() is True
    assert mgr.verify_pin("1357") is True
    assert mgr.verify_pin("0000") is False

    persisted = json.loads(config_file.read_text(encoding="utf-8"))
    assert "server_pin" not in persisted, "Legacy plaintext server_pin must be removed after migration"
    assert persisted["server_pin_hash"]
    assert persisted["server_pin_salt"]
    assert persisted["windows_unlock_pin"] == "4321"
    assert persisted["auth_secret"]


def test_save_never_persists_plaintext_server_pin(cfg_mgr):
    cfg = cfg_mgr.load()
    cfg["server_pin"] = "secret"
    cfg_mgr.save(cfg)

    persisted = json.loads(open(cfg_mgr.config_path, "r", encoding="utf-8").read())
    assert "server_pin" not in persisted


def test_token_generation_verification_tampering_and_expiry(cfg_mgr):
    token = cfg_mgr.create_token(ttl_seconds=120)
    assert "." in token
    assert cfg_mgr.verify_token(token) is True

    # Tamper signature
    payload_b64, sig_b64 = token.split(".", 1)
    tampered_sig = sig_b64[:-1] + ("A" if sig_b64[-1] != "A" else "B")
    assert cfg_mgr.verify_token(f"{payload_b64}.{tampered_sig}") is False

    # Tamper payload
    tampered_payload = payload_b64[:-1] + ("A" if payload_b64[-1] != "A" else "B")
    assert cfg_mgr.verify_token(f"{tampered_payload}.{sig_b64}") is False

    # Malformed tokens
    assert cfg_mgr.verify_token("") is False
    assert cfg_mgr.verify_token("not-a-token") is False
    assert cfg_mgr.verify_token("a.b.c") is False

    # Expired token
    expired = cfg_mgr.create_token(ttl_seconds=-5)
    assert cfg_mgr.verify_token(expired) is False


def test_token_invalidated_when_auth_secret_changes(cfg_mgr):
    token = cfg_mgr.create_token(ttl_seconds=120)
    assert cfg_mgr.verify_token(token) is True

    cfg = cfg_mgr.load()
    cfg["auth_secret"] = "a" * 64
    cfg_mgr.save(cfg)
    assert cfg_mgr.verify_token(token) is False


def test_login_rate_limiter_blocks_after_5_failures_and_resets():
    limiter = LoginRateLimiter(max_attempts=5, window_seconds=60)
    ip = "192.168.1.50"

    for _ in range(5):
        assert limiter.check_allowed(ip) is True
        limiter.record_failure(ip)

    assert limiter.check_allowed(ip) is False
    # Different IP is unaffected
    assert limiter.check_allowed("192.168.1.51") is True

    limiter.reset(ip)
    assert limiter.check_allowed(ip) is True


def test_login_rate_limiter_window_expiry():
    limiter = LoginRateLimiter(max_attempts=2, window_seconds=0.05)
    ip = "10.0.0.5"
    limiter.record_failure(ip)
    limiter.record_failure(ip)
    assert limiter.check_allowed(ip) is False

    time.sleep(0.08)
    assert limiter.check_allowed(ip) is True
