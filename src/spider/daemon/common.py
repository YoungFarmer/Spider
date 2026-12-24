"""Event bus, flow filters and flow views shared by API and addon."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from typing import Any

from .patch import PatchError, get_path
from .rules import glob_match, parse_match_spec, url_matches

TEXT_TYPES = ("json", "xml", "text/", "javascript", "html", "x-www-form-urlencoded", "graphql", "csv", "yaml")


# ---------------------------------------------------------------- event bus
class EventBus:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.subscribers: set[asyncio.Queue] = set()

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=2000)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def _dispatch(self, event: str, data: Any) -> None:
        for q in list(self.subscribers):
            try:
                q.put_nowait((event, data))
            except asyncio.QueueFull:
                pass

    def publish(self, event: str, data: Any) -> None:
        if self.loop is None:
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self._dispatch(event, data)
        else:
            self.loop.call_soon_threadsafe(self._dispatch, event, data)


# ---------------------------------------------------------------- views
def build_url(d: dict) -> str:
    default_port = {"http": 80, "https": 443}.get(d.get("scheme"))
    port = d.get("port")
    hostport = d.get("host") or ""
    if port and port != default_port:
        hostport += f":{port}"
    q = d.get("query")
    return f"{d.get('scheme')}://{hostport}{d.get('path') or ''}" + (f"?{q}" if q else "")


def summary(d: dict) -> dict:
    out = {
        "id": d["id"],
        "time": round(d["ts_start"], 3),
        "method": d["method"],
        "url": build_url(d),
        "host": d["host"],
        "path": d["path"],
        "status": d["status"],
        "ms": round(d["duration_ms"]) if d.get("duration_ms") is not None else None,
        "size": d.get("resp_size") or 0,
        "type": (d.get("content_type") or "").split(";")[0] or None,
    }
    if d.get("mocked_by"):
        out["mocked_by"] = d["mocked_by"]
    if d.get("error"):
        out["error"] = d["error"]
    return out


def is_text(content_type: str | None, body: bytes) -> bool:
    ct = (content_type or "").lower()
    if any(t in ct for t in TEXT_TYPES):
        return True
    if not body:
        return True
    try:
        body[:4096].decode("utf-8")
        return b"\x00" not in body[:4096]
    except UnicodeDecodeError:
        return False


def header_value(headers: list, name: str) -> str | None:
    for k, v in headers or []:
        if k.lower() == name.lower():
            return v
    return None


def body_view(body: bytes, content_type: str | None, max_bytes: int) -> dict:
    size = len(body)
    out: dict[str, Any] = {"size": size}
    if not is_text(content_type, body):
        out["binary"] = True
        if max_bytes == 0:
            out["base64"] = base64.b64encode(body).decode()
        else:
            out["note"] = "binary body omitted; use the raw body endpoint to download"
        return out
    text = body.decode("utf-8", errors="replace")
    if max_bytes and size > max_bytes:
        out["text"] = body[:max_bytes].decode("utf-8", errors="ignore")
        out["truncated"] = True
        out["full_size"] = size
    else:
        out["text"] = text
    return out


def parse_json_body(body: bytes) -> Any:
    return json.loads(body.decode("utf-8", errors="strict"))


def flow_detail(
    store,
    row,
    headers: bool = True,
    body: bool = True,
    side: str = "both",
    max_bytes: int = 4096,
    path: str | None = None,
) -> dict:
    d = dict(row)
    base = summary(d)
    if path:
        s = "resp" if side in ("both", "resp") else "req"
        raw = store.read_body(row, s)
        try:
            doc = parse_json_body(raw)
        except (ValueError, UnicodeDecodeError):
            return {"id": d["id"], "side": s, "path": path, "error": "body is not JSON"}
        try:
            found, value = get_path(doc, path)
        except PatchError as e:
            return {"id": d["id"], "side": s, "path": path, "error": str(e)}
        out = {"id": d["id"], "side": s, "path": path, "found": found, "value": value}
        enc = json.dumps(value, ensure_ascii=False) if found else ""
        if max_bytes and len(enc) > max_bytes:
            out["value"] = enc[:max_bytes]
            out["truncated"] = True
            out["full_size"] = len(enc)
        return out
    base["ts_end"] = d.get("ts_end")
    base["http_version"] = d.get("http_version")
    base["req_size"] = d.get("req_size") or 0
    req_h = json.loads(d["req_headers"]) if d.get("req_headers") else []
    resp_h = json.loads(d["resp_headers"]) if d.get("resp_headers") else []
    if side in ("both", "req"):
        req: dict[str, Any] = {}
        if headers:
            req["headers"] = req_h
        if body:
            req["body"] = body_view(store.read_body(row, "req"), header_value(req_h, "content-type"), max_bytes)
        if req:
            base["request"] = req
    if side in ("both", "resp"):
        resp: dict[str, Any] = {}
        if headers:
            resp["headers"] = resp_h
        if body:
            resp["body"] = body_view(store.read_body(row, "resp"), d.get("content_type"), max_bytes)
        if resp:
            base["response"] = resp
    return base


# ---------------------------------------------------------------- filters
def _status_clauses(spec: str) -> tuple[list[str], list[Any]]:
    clauses, params = [], []
    for part in str(spec).split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part == "error":
            clauses.append("error IS NOT NULL")
        elif len(part) == 3 and part.endswith("xx") and part[0].isdigit():
            lo = int(part[0]) * 100
            clauses.append("(status BETWEEN ? AND ?)")
            params += [lo, lo + 99]
        else:
            clauses.append("status = ?")
            params.append(int(part))
    return clauses, params


def _status_pred(spec: str, status: int | None, error: str | None) -> bool:
    for part in str(spec).split(","):
        part = part.strip().lower()
        if not part:
            continue
        if part == "error":
            if error:
                return True
        elif part.endswith("xx"):
            if status is not None and status // 100 == int(part[0]):
                return True
        elif status is not None and status == int(part):
            return True
    return False


def _like_or_glob(value: str) -> tuple[str, str]:
    """Return (sql operator, sql pattern). '*' -> glob semantics via LIKE."""
    v = value.replace("%", r"\%").replace("_", r"\_")
    if "*" in value:
        return "LIKE", v.replace("*", "%")
    return "LIKE", f"%{v}%"


def sql_filters(f: dict) -> tuple[list[str], list[Any]]:
    where: list[str] = []
    params: list[Any] = []
    if f.get("host"):
        op, pat = _like_or_glob(f["host"])
        where.append(f"host {op} ? ESCAPE '\\'")
        params.append(pat)
    if f.get("method"):
        where.append("UPPER(method) = ?")
        params.append(f["method"].upper())
    if f.get("path"):
        op, pat = _like_or_glob(f["path"])
        where.append(f"path {op} ? ESCAPE '\\'")
        params.append(pat)
    if f.get("q"):
        op, pat = _like_or_glob(f["q"])
        where.append(f"(host || path || COALESCE('?' || query, '')) {op} ? ESCAPE '\\'")
        params.append(pat)
    if f.get("status"):
        c, p = _status_clauses(f["status"])
        if c:
            where.append("(" + " OR ".join(c) + ")")
            params += p
    if f.get("since"):
        where.append("ts_start >= ?")
        params.append(time.time() - float(f["since"]))
    if f.get("mocked"):
        where.append("mocked_by IS NOT NULL")
    if f.get("rule"):
        where.append("mocked_by = ?")
        params.append(f["rule"])
    if f.get("after"):
        where.append("seq > ?")
        params.append(int(str(f["after"]).lstrip("f")))
    return where, params


def _contains_or_glob(pattern: str, value: str) -> bool:
    if "*" in pattern:
        return glob_match(pattern, value or "")
    return pattern.lower() in (value or "").lower()


def flow_pred(f: dict, s: dict) -> bool:
    """Python-side equivalent of sql_filters for a summary-like dict (raw columns)."""
    if f.get("host") and not _contains_or_glob(f["host"], s.get("host")):
        return False
    if f.get("method") and (s.get("method") or "").upper() != f["method"].upper():
        return False
    if f.get("path") and not _contains_or_glob(f["path"], s.get("path")):
        return False
    if f.get("q"):
        hay = (s.get("host") or "") + (s.get("path") or "") + (("?" + s["query"]) if s.get("query") else "")
        if not _contains_or_glob(f["q"], hay):
            return False
    if f.get("status") and not _status_pred(f["status"], s.get("status"), s.get("error")):
        return False
    if f.get("mocked") and not s.get("mocked_by"):
        return False
    if f.get("rule") and s.get("mocked_by") != f["rule"]:
        return False
    return True


def match_spec_pred(spec: str, s: dict) -> bool:
    m = parse_match_spec(spec)
    if m["method"] != "*" and (s.get("method") or "").upper() != m["method"]:
        return False
    return url_matches(m["url"], s.get("scheme") or "", s.get("host") or "", s.get("port"),
                       s.get("path") or "", s.get("query") or "")
