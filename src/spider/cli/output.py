"""Output helpers: JSON vs table, errors, exit codes."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from datetime import datetime
from typing import Any

from .client import SpiderError

EXIT_OK, EXIT_ERR, EXIT_ARGS, EXIT_NOT_FOUND, EXIT_TIMEOUT, EXIT_NO_DAEMON = 0, 1, 2, 3, 4, 10

_mode: str | None = None  # "json" | "table" | None(auto)


def set_mode(mode: str | None) -> None:
    global _mode
    _mode = mode


def json_mode() -> bool:
    if _mode:
        return _mode == "json"
    return not sys.stdout.isatty()


def emit(data: Any, table: Callable[[Any], str] | None = None) -> None:
    if json_mode() or table is None:
        print(json.dumps(data, ensure_ascii=False, indent=None if not sys.stdout.isatty() else 2))
    else:
        print(table(data))


def exit_code_for(code: str) -> int:
    if code == "DAEMON_NOT_RUNNING":
        return EXIT_NO_DAEMON
    if code.endswith("NOT_FOUND"):
        return EXIT_NOT_FOUND
    if code == "TIMEOUT":
        return EXIT_TIMEOUT
    if code in ("BAD_REQUEST", "INVALID_RULE", "INVALID_PATCH", "INVALID_ARGS"):
        return EXIT_ARGS
    return EXIT_ERR


def fail(e: SpiderError) -> None:
    print(json.dumps(e.to_dict(), ensure_ascii=False), file=sys.stderr)
    raise SystemExit(exit_code_for(e.code))


def fmt_size(n: int | None) -> str:
    n = n or 0
    for unit in ("B", "K", "M"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}G"


def fmt_time(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M:%S") if ts else "-"


def table(rows: list[list[Any]], headers: list[str], max_widths: dict[int, int] | None = None) -> str:
    max_widths = max_widths or {}
    srows = [[("" if c is None else str(c)) for c in r] for r in rows]
    for r in srows:
        for i, c in enumerate(r):
            mw = max_widths.get(i)
            if mw and len(c) > mw:
                r[i] = c[: mw - 1] + "…"
    widths = [len(h) for h in headers]
    for r in srows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))
    line = lambda r: "  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip()  # noqa: E731
    out = [line(headers)] + [line(r) for r in srows]
    return "\n".join(out)


def flow_row(f: dict) -> list[Any]:
    status = f.get("status") if f.get("status") is not None else ("ERR" if f.get("error") else "-")
    return [f["id"], fmt_time(f.get("time")), f["method"], status, f"{f['ms']}ms" if f.get("ms") is not None else "-",
            fmt_size(f.get("size")), f.get("mocked_by") or "", f["url"]]


FLOW_HEADERS = ["ID", "TIME", "METHOD", "STATUS", "TIME_MS", "SIZE", "MOCK", "URL"]


def flows_table(data: dict) -> str:
    t = table([flow_row(f) for f in data["items"]], FLOW_HEADERS, {7: 100})
    foot = f"\n{len(data['items'])} of {data['total']} flows" + (" (truncated, use --limit/--offset)" if data.get(
        "truncated") else "")
    return t + foot


def compact_rule(r: dict) -> dict:
    return {
        "id": r["id"],
        "name": r.get("name"),
        "group": r.get("group"),
        "status": r.get("status"),
        "enabled": r.get("enabled"),
        "priority": r.get("priority"),
        "hits": r.get("hits"),
        "times": r.get("times"),
        "ttl_remaining": r.get("ttl_remaining"),
        "source": r.get("source"),
        "match_spec": r.get("match_spec"),
        "summary": r.get("summary"),
    }


def rules_table(data: dict) -> str:
    rows = []
    for r in data["items"]:
        hits = f"{r['hits']}/{r['times']}" if r.get("times") else str(r["hits"])
        ttl = f"{r['ttl_remaining']}s" if r.get("ttl_remaining") is not None else "∞"
        rows.append([r["id"], r.get("group") or "-", r["status"], r.get("source") or "", r.get("priority"), hits, ttl,
                     r["match_spec"], r["summary"]])
    return table(rows, ["ID", "GROUP", "STATUS", "SOURCE", "PRI", "HITS", "TTL", "MATCH", "ACTION"], {7: 55, 8: 45})
