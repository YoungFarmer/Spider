"""Lightweight MCP server (stdio) for Spider."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from .. import config
from ..cli.client import Client, SpiderError
from ..rulebuild import build_rule

mcp = MCPServer("spider")


def _cli() -> Client:
    return Client(client_name="mcp")


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False)


def _call(fn) -> str:
    try:
        return _dump(fn())
    except SpiderError as e:
        return _dump(e.to_dict())


@mcp.tool()
def spider_status() -> str:
    """Get Spider daemon status, proxy port, Web UI URL, flow count, and active rule count."""
    return _call(lambda: _cli().get("/api/v1/status"))


@mcp.tool()
def flows_list(
    host: str | None = None,
    method: str | None = None,
    path: str | None = None,
    status: str | None = None,
    since: str | None = None,
    mocked: bool = False,
    rule: str | None = None,
    limit: int = 20,
) -> str:
    """List captured HTTP/HTTPS flows (compact summaries to save tokens).

    Use `host`, `method`, `path` (substring or `*` glob), `status` (e.g. '2xx', '500', 'error'),
    `since` (e.g. '5m'), or `mocked=True` to narrow results before calling `flows_show`.
    """
    params = {
        "host": host,
        "method": method,
        "path": path,
        "status": status,
        "since": since,
        "mocked": "1" if mocked else None,
        "rule": rule,
        "limit": limit,
    }
    return _call(lambda: _cli().get("/api/v1/flows", params=params))


@mcp.tool()
def flows_show(
    flow_id: str,
    path: str | None = None,
    headers: bool = False,
    body: bool = True,
    side: str = "resp",
    max_bytes: int = 4096,
) -> str:
    """Inspect a captured flow by ID (e.g. 'f12').

    To save tokens on large JSON responses, pass `path` (e.g. '.data.user' or '.items[*].id')
    to extract just the fields you need. `side` can be 'req', 'resp', or 'both'.
    """
    params: dict[str, Any] = {
        "view": "full" if (headers or body) else "summary",
        "headers": "1" if headers else None,
        "body": "1" if body else None,
        "side": side,
        "max_bytes": max_bytes,
        "path": path,
    }
    return _call(lambda: _cli().get(f"/api/v1/flows/{flow_id}", params=params))


@mcp.tool()
def flows_wait(
    match: str | None = None,
    rule: str | None = None,
    timeout: float = 30.0,
    since: str | None = None,
    status: str | None = None,
    mocked: bool = False,
) -> str:
    """Wait until a matching flow is captured (by `match` pattern or `rule` ID) or timeout."""
    payload = {"match": match, "rule": rule, "timeout": timeout, "since": since, "status": status, "mocked": mocked}
    return _call(lambda: _cli().post("/api/v1/flows/wait", payload, timeout=timeout + 5))


@mcp.tool()
def flows_clear() -> str:
    """Clear all captured flows."""
    return _call(lambda: _cli().delete("/api/v1/flows"))


@mcp.tool()
def mock_add(
    match: str,
    body_json: Any = None,
    body: str | None = None,
    patch: list[str] | None = None,
    merge: dict[str, Any] | None = None,
    status: int | None = None,
    headers: dict[str, str] | None = None,
    delay_ms: int | None = None,
    fault: str | None = None,
    times: int | None = None,
    ttl: str = config.DEFAULT_TTL,
    priority: int = 0,
    name: str | None = None,
    group: str | None = None,
    disabled: bool = False,
) -> str:
    """Add a mock rule for API testing (returns compact summary to save tokens).

    Set `group` to organize a suite of rules for one endpoint, and `disabled=True` when
    creating multiple variants before switching between them with `mock_solo`.
    """
    def _do():
        payload = build_rule(
            match,
            body=body,
            body_json=body_json,
            patch=patch,
            merge=merge,
            status=status,
            headers=headers,
            delay_ms=delay_ms,
            fault=fault,
            times=times,
            ttl=ttl,
            priority=priority,
            name=name,
            group=group,
            enabled=not disabled,
        )
        return _cli().post("/api/v1/rules", payload, params={"compact": "1"})

    return _call(_do)


@mcp.tool()
def mock_from_flow(
    flow_id: str,
    patch: list[str] | None = None,
    merge: dict[str, Any] | None = None,
    status: int | None = None,
    delay_ms: int | None = None,
    times: int | None = None,
    ttl: str = config.DEFAULT_TTL,
    name: str | None = None,
    group: str | None = None,
    disabled: bool = False,
) -> str:
    """Create a mock rule based on an existing captured flow (full replace or JSON patch)."""
    payload = {
        "patch": patch or [],
        "merge": merge,
        "status": status,
        "delay_ms": delay_ms,
        "times": times,
        "ttl": ttl,
        "name": name,
        "group": group,
        "enabled": not disabled,
    }
    return _call(lambda: _cli().post(f"/api/v1/rules/from-flow/{flow_id}", payload))


@mcp.tool()
def mock_list(status: str | None = None, group: str | None = None) -> str:
    """List mock rules (compact summaries; filter by status or group)."""
    return _call(lambda: _cli().get("/api/v1/rules", params={"status": status, "group": group, "compact": "1"}))


@mcp.tool()
def mock_solo(rule_id: str, all_rules: bool = False) -> str:
    """Enable one rule exclusively and disable competing rules (same group or URL, or all_rules=True)."""
    return _call(lambda: _cli().post(f"/api/v1/rules/{rule_id}/solo", {"all": all_rules}))


@mcp.tool()
def mock_wait(rule_id: str, timeout: float = 30.0, since: str | None = None) -> str:
    """Block until a request hits `rule_id` and return the matched flow summary."""
    return _call(
        lambda: _cli().post("/api/v1/flows/wait", {"rule": rule_id, "timeout": timeout, "since": since}, timeout=timeout + 5)
    )


@mcp.tool()
def mock_hits(rule_id: str) -> str:
    """Check how many times a rule was hit and which flow IDs matched it."""
    return _call(lambda: _cli().get(f"/api/v1/rules/{rule_id}/hits"))


@mcp.tool()
def mock_toggle(rule_id: str, enabled: bool) -> str:
    """Enable or disable a mock rule (returns compact summary)."""
    def _do():
        r = _cli().patch(f"/api/v1/rules/{rule_id}", {"enabled": enabled})
        return {k: r.get(k) for k in ("id", "name", "group", "status", "enabled", "hits", "times")}

    return _call(_do)


@mcp.tool()
def mock_remove(rule_id: str | None = None, group: str | None = None, all_rules: bool = False) -> str:
    """Delete a mock rule by ID, all rules in a `group`, or set `all_rules=True` to clear all."""
    if all_rules or group:
        return _call(lambda: _cli().delete("/api/v1/rules", params={"group": group}))
    if not rule_id:
        return _dump({"error": {"code": "INVALID_ARGS", "message": "provide rule_id, group, or set all_rules=True"}})
    return _call(lambda: _cli().delete(f"/api/v1/rules/{rule_id}"))


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
