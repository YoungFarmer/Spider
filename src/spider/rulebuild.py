"""Build rule payloads from CLI / MCP style arguments."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .cli.client import SpiderError


def _bad(msg: str) -> SpiderError:
    return SpiderError("INVALID_ARGS", msg)


def read_at(value: str, base: Path | None = None) -> str:
    """'@file' -> file contents, otherwise the literal value."""
    if value.startswith("@"):
        p = Path(value[1:]).expanduser()
        if base and not p.is_absolute():
            p = base / p
        try:
            return p.read_text()
        except OSError as e:
            raise _bad(f"cannot read {p}: {e}") from e
    return value


def parse_json_arg(value: str, what: str) -> Any:
    raw = read_at(value)
    try:
        return json.loads(raw)
    except ValueError as e:
        raise _bad(f"{what} is not valid JSON: {e}") from e


def parse_kv(items: list[str] | None, sep: str, what: str) -> dict[str, str]:
    out = {}
    for it in items or []:
        if sep not in it:
            raise _bad(f"invalid {what} {it!r}, expected KEY{sep}VALUE")
        k, v = it.split(sep, 1)
        out[k.strip()] = v.strip()
    return out


def build_rule(
    spec: str,
    *,
    body: str | None = None,
    body_json: Any = None,
    patch: list[str] | None = None,
    merge: Any = None,
    status: int | None = None,
    headers: dict[str, str] | None = None,
    delay_ms: int | None = None,
    fault: str | None = None,
    times: int | None = None,
    ttl: str | None = None,
    priority: int | None = None,
    name: str | None = None,
    group: str | None = None,
    enabled: bool = True,
    match_query: dict[str, str] | None = None,
    match_header: dict[str, str] | None = None,
) -> dict:
    from .daemon.rules import parse_match_spec

    try:
        match = parse_match_spec(spec)
    except ValueError as e:
        raise _bad(str(e)) from e
    if match_query:
        match["query"] = match_query
    if match_header:
        match["header"] = match_header
    headers = dict(headers or {})
    action: dict[str, Any]
    if body is not None and body_json is not None:
        raise _bad("use either --body or --body-json, not both")
    if patch or merge is not None:
        if body is not None or body_json is not None:
            raise _bad("--patch/--merge cannot be combined with --body/--body-json")
        action = {"type": "patch", "ops": list(patch or [])}
        if merge is not None:
            action["merge"] = merge
        if status:
            action["status"] = status
        if headers:
            action["headers"] = headers
    elif body is not None or body_json is not None:
        action = {"type": "replace", "status": status or 200, "headers": headers}
        if body_json is not None:
            action["body_json"] = body_json
        else:
            action["body"] = body
            stripped = body.strip()
            if stripped[:1] in ("{", "[") and not any(k.lower() == "content-type" for k in headers):
                try:
                    json.loads(stripped)
                    headers["Content-Type"] = "application/json; charset=utf-8"
                except ValueError:
                    pass
    elif fault:
        action = {"type": "fault", "kind": fault}
    elif status:
        action = {"type": "error" if status >= 400 else "replace", "status": status, "headers": headers}
    elif delay_ms:
        action = {"type": "fault", "kind": "delay"}
    else:
        raise _bad("no action given: use --body, --body-json, --patch, --merge, --status, --fault or --delay")
    if delay_ms:
        action["delay_ms"] = delay_ms
    payload: dict[str, Any] = {"match": match, "action": action}
    if times:
        payload["times"] = times
    if ttl is not None:
        payload["ttl"] = ttl
    if priority:
        payload["priority"] = priority
    if name:
        payload["name"] = name
    if group:
        payload["group"] = group
    if not enabled:
        payload["enabled"] = False
    return payload


def rules_from_yaml(text: str, base: Path) -> list[dict]:
    import yaml

    data = yaml.safe_load(text) or []
    items = data.get("rules", []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise _bad("rules file must be a list or {rules: [...]}")
    out = []
    for i, r in enumerate(items):
        if not isinstance(r, dict) or "match" not in r or "action" not in r:
            raise _bad(f"rule #{i + 1}: requires 'match' and 'action'")
        r = dict(r)
        action = dict(r["action"])
        if "body_file" in action:
            action["body"] = read_at("@" + str(action.pop("body_file")), base)
            if "headers" not in action and action["body"].strip()[:1] in "{[":
                action["headers"] = {"Content-Type": "application/json; charset=utf-8"}
        if "delay_ms" in r and "delay_ms" not in action:
            action["delay_ms"] = r.pop("delay_ms")
        r["action"] = action
        out.append({k: r[k] for k in ("name", "group", "match", "action", "times", "ttl", "priority", "enabled") if k in r})
    return out


def rule_to_yaml_obj(rule: dict) -> dict:
    o: dict[str, Any] = {}
    if rule.get("name"):
        o["name"] = rule["name"]
    if rule.get("group"):
        o["group"] = rule["group"]
    o["match"] = rule["match"]
    o["action"] = rule["action"]
    for k in ("times", "priority"):
        if rule.get(k):
            o[k] = rule[k]
    if rule.get("ttl_remaining"):
        o["ttl"] = f"{rule['ttl_remaining']}s"
    if not rule.get("enabled", True):
        o["enabled"] = False
    return o


YAML_SCHEMA_EXAMPLE = """# Spider mock rules YAML format (load with: spider mock load rules.yaml)
rules:
  - name: case-1-vip
    group: userProfile       # optional group for batch list / solo / rm
    enabled: false           # optional (default: true); create disabled for multi-case suites
    priority: 10             # optional (default: 0); higher matches first
    times: 1                 # optional; auto-exhaust after N hits
    ttl: 30m                 # optional; e.g. 10m, 2h, 0 (permanent)
    match:
      method: GET            # GET / POST / PUT / PATCH / DELETE / *
      url: "*://api.example.com/v1/user/*"
      query: { env: "test" } # optional partial match
      header: { X-Env: "qa" }# optional partial match
    action:
      type: replace          # replace | patch | error | fault
      status: 200
      headers: { Content-Type: "application/json" }
      body_json: { code: 0, data: { vip: true } }  # or body / body_file
      delay_ms: 0            # optional

  - name: case-2-patch
    group: userProfile
    enabled: false
    match: "GET */v1/user/*" # shorthand string also supported
    action:
      type: patch
      ops:
        - ".data.vip = true"
        - "del(.data.ads)"
      merge: { code: 0 }     # optional RFC 7386 JSON Merge Patch

  - name: case-3-error
    group: userProfile
    enabled: false
    match: "POST */v1/order"
    action:
      type: error
      status: 500
      body_json: { code: 50001, msg: "simulated error" }

  - name: case-4-fault
    group: userProfile
    enabled: false
    match: "GET */v1/slow"
    action:
      type: fault
      kind: delay            # delay | timeout | reset
      delay_ms: 2000
"""
