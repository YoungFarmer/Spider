"""Shared paths and defaults."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path

DEFAULT_PROXY_PORT = 8888
DEFAULT_API_PORT = 9999
DEFAULT_CERT_PORT = 9998
DEFAULT_HOST = "127.0.0.1"
INLINE_BODY_LIMIT = 64 * 1024
DEFAULT_TTL = "30m"  # default ttl for rules created via CLI / MCP


def home() -> Path:
    p = Path(os.environ.get("SPIDER_HOME", Path.home() / ".spider")).expanduser()
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return home() / "spider.db"


def bodies_dir() -> Path:
    p = home() / "bodies"
    p.mkdir(parents=True, exist_ok=True)
    return p


def certs_dir() -> Path:
    p = home() / "certs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def ca_cert_path() -> Path:
    return certs_dir() / "mitmproxy-ca-cert.pem"


def pid_path() -> Path:
    return home() / "daemon.pid"


def log_path() -> Path:
    return home() / "daemon.log"


def runtime_path() -> Path:
    return home() / "daemon.json"


def token_path() -> Path:
    return home() / "token"


def get_or_create_token() -> str:
    p = token_path()
    if p.exists():
        t = p.read_text().strip()
        if t:
            return t
    t = secrets.token_urlsafe(24)
    p.write_text(t)
    os.chmod(p, 0o600)
    return t


def read_token() -> str | None:
    p = token_path()
    return p.read_text().strip() if p.exists() else None


def read_runtime() -> dict | None:
    p = runtime_path()
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def parse_duration(s: str | int | float | None) -> float | None:
    """'30s' / '10m' / '2h' / '1d' / 90 -> seconds. '0' or 0 -> None (no limit)."""
    if s is None or s == "":
        return None
    if isinstance(s, (int, float)):
        return float(s) or None
    s = str(s).strip().lower()
    units = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}
    for suffix in ("ms", "s", "m", "h", "d"):
        if s.endswith(suffix):
            num = s[: -len(suffix)]
            try:
                v = float(num) * units[suffix]
            except ValueError as e:
                raise ValueError(f"invalid duration: {s!r}") from e
            return v or None
    try:
        return float(s) or None
    except ValueError as e:
        raise ValueError(f"invalid duration: {s!r}") from e
