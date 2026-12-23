import argparse
import json
import os
from pathlib import Path
import re
import socket
import sys
from typing import Optional

import qrcode
import uvicorn
from zeroconf import ServiceInfo, Zeroconf

from system_control import get_system_network_info


def _configure_console_utf8() -> None:
    """Avoid UnicodeEncodeError on legacy Windows codepages."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _resolve_default_port() -> int:
    raw = os.environ.get("BRIDGE_PORT", "").strip()
    if not raw:
        return 8000
    try:
        port = int(raw)
        if 1 <= port <= 65535:
            return port
    except ValueError:
        pass
    print(f"[!] Warning: Invalid BRIDGE_PORT={raw!r}; defaulting to 8000.")
    return 8000


def _sanitize_dns_label(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]+", "-", value.lower().strip()).strip("-")
    return cleaned or "laptop"


def _normalize_mdns_domain(hostname: str, mdns_hostname: Optional[str] = None) -> str:
    if mdns_hostname:
        domain = mdns_hostname.strip().rstrip(".")
        if domain.lower().endswith(".local"):
            label = _sanitize_dns_label(domain[:-6])
            return f"{label}.local"
        return f"{_sanitize_dns_label(domain)}.local"
    return f"{_sanitize_dns_label(hostname)}-laptop.local"


def get_auth_status() -> tuple[bool, str]:
    """
    Check whether server PIN/Bearer authentication is configured.
    Prefers security.ConfigManager().has_pin_protection() and falls back to
    inspecting config.json directly so run.py remains resilient to import order.
    """
    try:
        from security import ConfigManager  # type: ignore

        manager = ConfigManager()
        has_pin = bool(manager.has_pin_protection())
        if has_pin:
            return True, "ENABLED (PIN / Bearer token required)"
        return False, "OPEN (no server PIN set — enable before exposing via tunnel)"
    except Exception:
        pass

    config_path = Path(__file__).resolve().parent / "config.json"
    if config_path.is_file():
        try:
            with config_path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and (data.get("server_pin_hash") or data.get("server_pin")):
                return True, "ENABLED (PIN detected in config.json)"
        except Exception:
            return False, "UNKNOWN (could not read config.json)"

    return False, "OPEN (no server PIN set — enable before exposing via tunnel)"


def start_mdns_broadcast(
    ip: str,
    port: int,
    hostname: str,
    mdns_hostname: Optional[str] = None,
):
    """
    Register an mDNS / Bonjour _http._tcp service so iPhones and Apple devices
    can reach the bridge by hostname without tracking dynamic LAN IPs.
    """
    mdns_domain = _normalize_mdns_domain(hostname, mdns_hostname)
    label = mdns_domain[:-6] if mdns_domain.lower().endswith(".local") else _sanitize_dns_label(mdns_domain)
    try:
        zc = Zeroconf()
        ip_bytes = socket.inet_aton(ip)
        info = ServiceInfo(
            "_http._tcp.local.",
            f"Laptop Remote ({label})._http._tcp.local.",
            addresses=[ip_bytes],
            port=port,
            server=f"{mdns_domain}.",
            properties={"path": "/"},
        )
        zc.register_service(info)
        return zc, info, mdns_domain
    except Exception as e:
        print(f"[!] Warning: Could not register mDNS service: {e}")
        return None, None, mdns_domain


def stop_mdns_broadcast(zc: Optional[Zeroconf], info: Optional[ServiceInfo]) -> None:
    if zc and info:
        try:
            zc.unregister_service(info)
        except Exception:
            pass
    if zc:
        try:
            zc.close()
        except Exception:
            pass


def print_banner(
    host: str,
    ip: str,
    port: int,
    mac: str,
    wol_broadcast: str,
    wol_port: int,
    mdns_domain: Optional[str],
    auth_enabled: bool,
    auth_detail: str,
    mdns_enabled: bool,
    reload_enabled: bool,
) -> None:
    ip_url = f"http://{ip}:{port}"
    mdns_url = f"http://{mdns_domain}:{port}" if mdns_domain else None
    qr_target = mdns_url if (mdns_enabled and mdns_url) else ip_url

    print("=" * 64)
    print("       PHONE-TO-LAPTOP BRIDGE SERVER (v2)")
    print("=" * 64)
    if mdns_enabled and mdns_url:
        print(f"\n[*] mDNS Hostname URL  : {mdns_url}")
        print("    (Stable across LAN IP changes on iOS/macOS)")
    else:
        print("\n[*] mDNS Hostname URL  : Disabled (--no-mdns)")
    print(f"[+] Direct LAN IP URL  : {ip_url}")
    print(f"[+] Bind Address       : {host}:{port}" + (" [reload]" if reload_enabled else ""))
    print(f"[+] Laptop MAC Address : {mac}")
    print(f"[+] WoL Broadcast      : {wol_broadcast}:{wol_port} (UDP)")
    auth_tag = "[LOCKED]" if auth_enabled else "[WARN]"
    print(f"[+] Auth Status        : {auth_tag} {auth_detail}\n")

    print("Scan this QR code with your phone camera to connect:")
    print("-" * 64)
    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(qr_target)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
    except Exception as e:
        print(f"(Could not render ASCII QR code: {e})")
    print("-" * 64)
    if mdns_enabled and mdns_url:
        print(f"Phone URL: {mdns_url}  or  {ip_url}\n")
    else:
        print(f"Phone URL: {ip_url}\n")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    default_port = _resolve_default_port()
    parser = argparse.ArgumentParser(
        description="Phone-to-Laptop Bridge v2 server launcher with mDNS and QR pairing."
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Host interface to bind to (default: 0.0.0.0).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=default_port,
        help=f"Port to listen on (default: {default_port}, honors BRIDGE_PORT).",
    )
    parser.add_argument(
        "--no-mdns",
        action="store_true",
        help="Disable Zeroconf/mDNS .local service advertising.",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable Uvicorn auto-reload for local development.",
    )
    args = parser.parse_args(argv)
    if not (1 <= args.port <= 65535):
        parser.error("--port must be between 1 and 65535")
    return args


def main(argv: Optional[list[str]] = None) -> None:
    _configure_console_utf8()
    args = parse_args(argv)

    net_info = get_system_network_info() or {}
    ip = net_info.get("primary_ip", "127.0.0.1")
    mac = net_info.get("mac_address", "Unknown")
    hostname = net_info.get("hostname", "laptop")
    mdns_hostname = net_info.get("mdns_hostname")
    wol_broadcast = net_info.get("broadcast_ip", "255.255.255.255")
    wol_port = int(net_info.get("wol_port", 9))

    auth_enabled, auth_detail = get_auth_status()

    zc = None
    info = None
    mdns_domain = None
    if not args.no_mdns:
        zc, info, mdns_domain = start_mdns_broadcast(
            ip=ip,
            port=args.port,
            hostname=hostname,
            mdns_hostname=mdns_hostname,
        )

    print_banner(
        host=args.host,
        ip=ip,
        port=args.port,
        mac=mac,
        wol_broadcast=wol_broadcast,
        wol_port=wol_port,
        mdns_domain=mdns_domain,
        auth_enabled=auth_enabled,
        auth_detail=auth_detail,
        mdns_enabled=not args.no_mdns,
        reload_enabled=args.reload,
    )

    try:
        uvicorn.run(
            "server:app",
            host=args.host,
            port=args.port,
            log_level="info",
            reload=args.reload,
        )
    finally:
        stop_mdns_broadcast(zc, info)


if __name__ == "__main__":
    main()
