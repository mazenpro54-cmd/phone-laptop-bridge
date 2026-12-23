"""Integrity checks for single-source PWA frontend and deployment config."""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLIC_DIR = ROOT / "public"
STATIC_DIR = PUBLIC_DIR / "static"


def test_duplicate_frontend_files_removed():
    assert not (ROOT / "static").exists(), "Legacy root static/ directory must be removed"
    assert not (STATIC_DIR / "index.html").exists(), "Duplicate public/static/index.html must be removed"
    assert not (STATIC_DIR / "manifest.json").exists(), "Duplicate public/static/manifest.json must be removed"


def test_required_frontend_files_exist():
    required = [
        PUBLIC_DIR / "index.html",
        PUBLIC_DIR / "manifest.json",
        PUBLIC_DIR / "sw.js",
        STATIC_DIR / "app.js",
        STATIC_DIR / "style.css",
        STATIC_DIR / "icon.svg",
        STATIC_DIR / "icon.png",
    ]
    missing = [str(p.relative_to(ROOT)) for p in required if not p.is_file()]
    assert not missing, f"Missing required frontend files: {missing}"


def test_manifest_is_valid_json():
    manifest_path = PUBLIC_DIR / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data.get("name")
    assert data.get("short_name")
    assert data.get("start_url") == "/"
    assert data.get("display") == "standalone"
    icons = data.get("icons", [])
    assert isinstance(icons, list) and len(icons) >= 1
    icon_srcs = {icon.get("src") for icon in icons if isinstance(icon, dict)}
    assert "/static/icon.svg" in icon_srcs
    assert "/static/icon.png" in icon_srcs


def test_no_hardcoded_mazen_laptop_local():
    targets = []
    for path in PUBLIC_DIR.rglob("*"):
        if path.is_file() and path.suffix.lower() in {".html", ".js", ".css", ".json", ".svg"}:
            targets.append(path)
    run_py = ROOT / "run.py"
    if run_py.is_file():
        targets.append(run_py)

    offenders = []
    for path in targets:
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "mazen-laptop.local" in text.lower():
            offenders.append(str(path.relative_to(ROOT)))

    assert not offenders, f"Found hardcoded mazen-laptop.local in: {offenders}"


def _strip_js_comments(js: str) -> str:
    # Remove /* ... */ block comments and // line comments (without disturbing URLs like https://)
    no_block = re.sub(r"/\*.*?\*/", "", js, flags=re.DOTALL)
    no_line = re.sub(r"(?<!:)//[^\n]*", "", no_block)
    return no_line


def test_no_native_alert_or_confirm_in_app_js():
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    cleaned = _strip_js_comments(app_js)

    # Disallow window.alert(, window.confirm(, bare alert(, bare confirm( (not method calls like foo.confirm()
    patterns = [
        (r"\bwindow\.alert\s*\(", "window.alert("),
        (r"\bwindow\.confirm\s*\(", "window.confirm("),
        (r"(?<![.\w$])alert\s*\(", "alert("),
        (r"(?<![.\w$])confirm\s*\(", "confirm("),
    ]
    found = []
    for pattern, label in patterns:
        if re.search(pattern, cleaned):
            found.append(label)

    assert not found, f"Forbidden native dialog calls in public/static/app.js: {found}"


def test_all_get_element_by_id_exist_in_html():
    html = (PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    app_js = (STATIC_DIR / "app.js").read_text(encoding="utf-8")
    cleaned_js = _strip_js_comments(app_js)

    html_ids = set(re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', html))
    js_ids = set(re.findall(r'document\.getElementById\(\s*["\']([^"\']+)["\']\s*\)', cleaned_js))

    assert js_ids, "Expected at least one document.getElementById call in app.js"
    missing = sorted(js_ids - html_ids)
    assert not missing, f"app.js references missing HTML element IDs: {missing}"


def test_vercel_json_valid_with_sw_headers():
    vercel_path = ROOT / "vercel.json"
    data = json.loads(vercel_path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)

    headers = data.get("headers", [])
    assert isinstance(headers, list), "vercel.json must define a headers list"

    sw_entry = next(
        (h for h in headers if isinstance(h, dict) and h.get("source") == "/sw.js"),
        None,
    )
    assert sw_entry is not None, "vercel.json must define headers for /sw.js"

    sw_headers = {
        item.get("key", "").lower(): item.get("value", "")
        for item in sw_entry.get("headers", [])
        if isinstance(item, dict)
    }
    assert sw_headers.get("service-worker-allowed") == "/", (
        f"Expected Service-Worker-Allowed: / for /sw.js, got {sw_headers}"
    )
    assert "no-cache" in sw_headers.get("cache-control", "").lower(), (
        f"Expected Cache-Control containing no-cache for /sw.js, got {sw_headers}"
    )
