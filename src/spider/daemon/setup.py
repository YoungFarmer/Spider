"""Out-of-the-box setup helpers: LAN IP, QR code, macOS sysproxy/cert, ADB, and read-only phone cert portal."""

from __future__ import annotations

import io
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, Response
from starlette.routing import Route

from .. import config
from ..sysproxy.macos import _services, set_proxy


def detect_lan_ip() -> str:
    """Return the primary non-loopback LAN IPv4 address (no network packets sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    return "127.0.0.1"


def sysproxy_status(expected_port: int | None = None) -> dict[str, Any]:
    if sys.platform != "darwin" or not shutil.which("networksetup"):
        return {"supported": False, "enabled": False, "services": []}
    enabled_services: list[str] = []
    for svc in _services():
        try:
            out = subprocess.run(
                ["networksetup", "-getwebproxy", svc], capture_output=True, text=True, check=False
            ).stdout
        except OSError:
            continue
        is_on = "Enabled: Yes" in out
        if not is_on:
            continue
        if expected_port is not None:
            m = re.search(r"Port:\s*(\d+)", out)
            if m and int(m.group(1)) == expected_port:
                enabled_services.append(svc)
        else:
            enabled_services.append(svc)
    return {"supported": True, "enabled": bool(enabled_services), "services": enabled_services}


def toggle_sysproxy(enabled: bool, host: str = "127.0.0.1", port: int = config.DEFAULT_PROXY_PORT) -> dict[str, Any]:
    return set_proxy(enabled, host=host, port=port)


def install_macos_cert() -> dict[str, Any]:
    src = config.ca_cert_path()
    if not src.exists():
        raise RuntimeError("CA certificate not generated yet")
    if sys.platform != "darwin":
        raise RuntimeError("Automatic cert install is only supported on macOS")
    keychain = str(Path.home() / "Library/Keychains/login.keychain-db")
    res = subprocess.run(
        ["security", "add-trusted-cert", "-r", "trustRoot", "-k", keychain, str(src)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "security add-trusted-cert failed")
    return {"installed": True, "cert": str(src)}


def adb_devices() -> list[dict[str, str]]:
    if not shutil.which("adb"):
        return []
    res = subprocess.run(["adb", "devices", "-l"], capture_output=True, text=True, check=False, timeout=5)
    if res.returncode != 0:
        return []
    devices: list[dict[str, str]] = []
    for line in res.stdout.splitlines()[1:]:
        line = line.strip()
        if not line or "\t" not in line and " device " not in line:
            continue
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        serial = parts[0]
        kv = dict(p.split(":", 1) for p in parts[2:] if ":" in p)
        ver = ""
        try:
            v = subprocess.run(
                ["adb", "-s", serial, "shell", "getprop", "ro.build.version.release"],
                capture_output=True,
                text=True,
                check=False,
                timeout=3,
            )
            ver = v.stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            pass
        devices.append(
            {
                "serial": serial,
                "model": kv.get("model") or kv.get("product") or serial,
                "android_version": ver,
            }
        )
    return devices


def adb_push_cert(serial: str) -> dict[str, Any]:
    if not shutil.which("adb"):
        raise RuntimeError("adb not found in PATH")
    src = config.ca_cert_path()
    if not src.exists():
        raise RuntimeError("CA certificate not found")
    remote = "/sdcard/Download/spider-ca-cert.crt"
    res = subprocess.run(
        ["adb", "-s", serial, "push", str(src), remote], capture_output=True, text=True, check=False, timeout=10
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or res.stdout.strip() or "adb push failed")
    return {"serial": serial, "remote_path": remote, "output": res.stdout.strip()}


def adb_reverse_proxy(serial: str, port: int, enabled: bool) -> dict[str, Any]:
    if not shutil.which("adb"):
        raise RuntimeError("adb not found in PATH")
    if enabled:
        r1 = subprocess.run(
            ["adb", "-s", serial, "reverse", f"tcp:{port}", f"tcp:{port}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r1.returncode != 0:
            raise RuntimeError(r1.stderr.strip() or "adb reverse failed")
        r2 = subprocess.run(
            ["adb", "-s", serial, "shell", "settings", "put", "global", "http_proxy", f"127.0.0.1:{port}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if r2.returncode != 0:
            raise RuntimeError(r2.stderr.strip() or "setting Android http_proxy failed")
    else:
        subprocess.run(
            ["adb", "-s", serial, "reverse", "--remove", f"tcp:{port}"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        subprocess.run(
            ["adb", "-s", serial, "shell", "settings", "put", "global", "http_proxy", ":0"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    return {"serial": serial, "enabled": enabled, "proxy": f"127.0.0.1:{port}" if enabled else None}


def make_qr_svg(data: str) -> str:
    import segno

    qr = segno.make(data)
    buf = io.BytesIO()
    qr.save(buf, kind="svg", scale=5, border=2, dark="#0f1117", light="#ffffff", xmldecl=False)
    return buf.getvalue().decode("utf-8")


# ---------------------------------------------------------------- read-only phone cert portal
def create_cert_portal_app(proxy_port: int) -> Starlette:
    """Minimal read-only LAN server exclusively for mobile CA certificate download."""

    async def landing(request: Request):
        ip = detect_lan_ip()
        html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Spider CA Certificate</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, sans-serif; background: #0f1117; color: #e6e9f2;
           margin: 0; padding: 24px 16px; line-height: 1.6; }}
    .card {{ max-width: 440px; margin: 0 auto; background: #171a23; border: 1px solid #2a3040;
            border-radius: 14px; padding: 22px; }}
    h1 {{ font-size: 20px; margin: 0 0 8px; }}
    .addr {{ font-family: ui-monospace, monospace; background: #0f1117; padding: 10px 12px;
             border-radius: 8px; border: 1px solid #2a3040; margin: 12px 0; font-size: 15px; }}
    .btn {{ display: block; text-align: center; background: #6366f1; color: #fff; text-decoration: none;
            padding: 13px; border-radius: 10px; font-weight: 600; margin: 16px 0; font-size: 15px; }}
    .steps {{ font-size: 13px; color: #9aa4bc; padding-left: 18px; }}
    .steps li {{ margin-bottom: 6px; }}
    code {{ color: #e6e9f2; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>🕷️ Spider 手机代理配置</h1>
    <div class="addr">代理地址：<strong>{ip}:{proxy_port}</strong></div>
    <a class="btn" href="/spider-ca-cert.crt">下载 CA 根证书 (.crt)</a>
    <ol class="steps">
      <li><strong>iOS</strong>：下载后在「设置 → 通用 → VPN与设备管理」安装描述文件，再到「关于本机 → 证书信任设置」开启完全信任。</li>
      <li><strong>Android</strong>：在「设置 → 安全 → 加密与凭据 → 安装证书 → CA 证书」选择刚下载的 <code>spider-ca-cert.crt</code>。</li>
      <li><strong>Wi-Fi 代理</strong>：在当前 Wi-Fi 详情将代理设为「手动」，主机填 <code>{ip}</code>，端口填 <code>{proxy_port}</code>。</li>
    </ol>
  </div>
</body>
</html>"""
        return HTMLResponse(html)

    async def download_cert(request: Request):
        p = config.ca_cert_path()
        if not p.exists():
            return Response("CA certificate not generated yet", status_code=404)
        return FileResponse(p, media_type="application/x-x509-ca-cert", filename="spider-ca-cert.crt")

    return Starlette(
        routes=[
            Route("/", landing),
            Route("/spider-ca-cert.crt", download_cert),
            Route("/cert", download_cert),
        ]
    )
