"""macOS system proxy control via networksetup."""

from __future__ import annotations

import shutil
import subprocess


def _services() -> list[str]:
    out = subprocess.run(["networksetup", "-listallnetworkservices"], capture_output=True, text=True, check=True)
    services = []
    for line in out.stdout.splitlines()[1:]:
        line = line.strip()
        if not line or line.startswith("*"):  # '*' = disabled service
            continue
        services.append(line)
    return services


def _run(*args: str) -> None:
    subprocess.run(["networksetup", *args], capture_output=True, text=True, check=True)


def set_proxy(enable: bool, host: str = "127.0.0.1", port: int = 8888) -> dict:
    if not shutil.which("networksetup"):
        raise RuntimeError("networksetup not found (macOS only)")
    changed = []
    for svc in _services():
        try:
            if enable:
                _run("-setwebproxy", svc, host, str(port))
                _run("-setsecurewebproxy", svc, host, str(port))
            else:
                _run("-setwebproxystate", svc, "off")
                _run("-setsecurewebproxystate", svc, "off")
            changed.append(svc)
        except subprocess.CalledProcessError:
            continue
    return {"enabled": enable, "proxy": f"{host}:{port}" if enable else None, "services": changed}
