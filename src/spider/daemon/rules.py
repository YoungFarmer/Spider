"""Mock rule model, validation and matching."""

from __future__ import annotations

import base64
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from ..config import parse_duration
from .patch import PatchError, validate_op

METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "CONNECT", "TRACE", "*"}
ACTION_TYPES = {"replace", "patch", "error", "fault"}
FAULT_KINDS = {"delay", "timeout", "reset"}


class RuleError(ValueError):
    def __init__(self, message: str, code: str = "INVALID_RULE"):
        super().__init__(message)
        self.code = code


# ---------------------------------------------------------------- matching helpers
_glob_cache: dict[str, re.Pattern] = {}


def glob_to_regex(pattern: str) -> re.Pattern:
    rx = _glob_cache.get(pattern)
    if rx is None:
        parts = [re.escape(p) for p in pattern.split("*")]
        rx = re.compile("^" + ".*".join(parts) + "$", re.IGNORECASE | re.DOTALL)
        _glob_cache[pattern] = rx
    return rx


def glob_match(pattern: str, value: str) -> bool:
    if pattern in ("*", ""):
        return True
    return bool(glob_to_regex(pattern).match(value or ""))


def parse_match_spec(spec: str) -> dict:
    """'GET */v1/user/*' -> {'method': 'GET', 'url': '*/v1/user/*'}"""
    spec = (spec or "").strip()
    if not spec:
        raise RuleError("empty match spec")
    parts = spec.split(None, 1)
    if len(parts) == 2 and parts[0].upper() in METHODS:
        return {"method": parts[0].upper(), "url": parts[1].strip()}
    if len(parts) == 1 and parts[0].upper() in METHODS:
        return {"method": parts[0].upper(), "url": "*"}
    return {"method": "*", "url": spec}


def url_matches(pattern: str, scheme: str, host: str, port: int | None, path: str, query: str) -> bool:
    pattern = (pattern or "*").strip()
    if pattern == "*":
        return True
    with_query = "?" in pattern
    suffix = path + (("?" + query) if (with_query and query) else "")
    if pattern.startswith("/"):
        return glob_match(pattern, suffix)
    if "://" not in pattern and not pattern.startswith("*"):
        pattern = "*://" + pattern
    default_port = {"http": 80, "https": 443}.get(scheme)
    candidates = [f"{scheme}://{host}{suffix}"]
    if port and port != default_port:
        candidates.append(f"{scheme}://{host}:{port}{suffix}")
    return any(glob_match(pattern, c) for c in candidates)


def match_request(
    match: dict,
    method: str,
    scheme: str,
    host: str,
    port: int | None,
    path: str,
    query: str,
    query_items: dict[str, str],
    headers: dict[str, str],
) -> bool:
    m = (match.get("method") or "*").upper()
    if m != "*" and m != method.upper():
        return False
    if not url_matches(match.get("url") or "*", scheme, host, port, path, query):
        return False
    for k, v in (match.get("query") or {}).items():
        if k not in query_items or not glob_match(str(v), query_items[k]):
            return False
    lower = {k.lower(): v for k, v in headers.items()}
    for k, v in (match.get("header") or {}).items():
        actual = lower.get(k.lower())
        if actual is None or not glob_match(str(v), actual):
            return False
    return True


# ---------------------------------------------------------------- validation
def _norm_headers(h: Any) -> dict[str, str]:
    if h is None:
        return {}
    if isinstance(h, list):
        out = {}
        for item in h:
            if isinstance(item, str) and ":" in item:
                k, v = item.split(":", 1)
                out[k.strip()] = v.strip()
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                out[str(item[0])] = str(item[1])
            else:
                raise RuleError(f"invalid header: {item!r}")
        return out
    if isinstance(h, dict):
        return {str(k): str(v) for k, v in h.items()}
    raise RuleError("headers must be an object")


def normalize_match(match: Any) -> dict:
    if isinstance(match, str):
        match = parse_match_spec(match)
    if not isinstance(match, dict):
        raise RuleError("match must be an object or 'METHOD url' string")
    out = {
        "method": str(match.get("method") or "*").upper(),
        "url": str(match.get("url") or "*").strip(),
    }
    if out["method"] not in METHODS:
        raise RuleError(f"unsupported method: {out['method']}")
    if match.get("query"):
        if not isinstance(match["query"], dict):
            raise RuleError("match.query must be an object")
        out["query"] = {str(k): str(v) for k, v in match["query"].items()}
    if match.get("header"):
        out["header"] = _norm_headers(match["header"])
    return out


def normalize_action(action: Any) -> dict:
    if not isinstance(action, dict):
        raise RuleError("action must be an object")
    t = action.get("type")
    if t not in ACTION_TYPES:
        raise RuleError(f"action.type must be one of {sorted(ACTION_TYPES)}")
    out: dict[str, Any] = {"type": t}
    delay = action.get("delay_ms")
    if delay not in (None, ""):
        try:
            out["delay_ms"] = max(0, int(delay))
        except (TypeError, ValueError) as e:
            raise RuleError("delay_ms must be an integer") from e

    def body_fields() -> None:
        given = [k for k in ("body", "body_json", "body_b64") if k in action and action[k] is not None]
        if len(given) > 1:
            raise RuleError(f"only one of body / body_json / body_b64 allowed, got {given}")
        if given:
            k = given[0]
            if k == "body":
                out["body"] = str(action["body"])
            elif k == "body_b64":
                try:
                    base64.b64decode(action["body_b64"], validate=True)
                except Exception as e:
                    raise RuleError("body_b64 is not valid base64") from e
                out["body_b64"] = action["body_b64"]
            else:
                out["body_json"] = action["body_json"]

    if t in ("replace", "error"):
        try:
            out["status"] = int(action.get("status") or (200 if t == "replace" else 500))
        except (TypeError, ValueError) as e:
            raise RuleError("status must be an integer") from e
        if not 100 <= out["status"] <= 599:
            raise RuleError("status must be between 100 and 599")
        out["headers"] = _norm_headers(action.get("headers"))
        body_fields()
    elif t == "patch":
        ops = action.get("ops") or []
        if isinstance(ops, str):
            ops = [ops]
        for op in ops:
            try:
                validate_op(op)
            except PatchError as e:
                raise RuleError(str(e), "INVALID_PATCH") from e
        out["ops"] = list(ops)
        if action.get("merge") is not None:
            out["merge"] = action["merge"]
        if not out["ops"] and "merge" not in out and not action.get("status") and not action.get("headers"):
            raise RuleError("patch action requires ops, merge, status or headers")
        if action.get("status"):
            out["status"] = int(action["status"])
        if action.get("headers"):
            out["headers"] = _norm_headers(action["headers"])
    elif t == "fault":
        kind = action.get("kind") or "delay"
        if kind not in FAULT_KINDS:
            raise RuleError(f"fault.kind must be one of {sorted(FAULT_KINDS)}")
        out["kind"] = kind
        if kind == "delay" and not out.get("delay_ms"):
            raise RuleError("fault delay requires delay_ms > 0")
    return out


def match_spec_str(match: dict) -> str:
    s = f"{match.get('method', '*')} {match.get('url', '*')}"
    if match.get("query"):
        s += " ?" + "&".join(f"{k}={v}" for k, v in match["query"].items())
    if match.get("header"):
        s += " " + " ".join(f"[{k}: {v}]" for k, v in match["header"].items())
    return s


def action_summary(action: dict) -> str:
    t = action["type"]
    delay = f" +{action['delay_ms']}ms" if action.get("delay_ms") and t != "fault" else ""
    if t == "replace":
        return f"replace {action['status']}{delay}"
    if t == "error":
        return f"error {action['status']}{delay}"
    if t == "patch":
        bits = list(action.get("ops") or [])
        if "merge" in action:
            bits.append("merge")
        if action.get("status"):
            bits.append(f"status={action['status']}")
        return "patch " + "; ".join(bits) + delay
    if action["kind"] == "delay":
        return f"delay {action.get('delay_ms', 0)}ms"
    return f"fault {action['kind']}" + (f" after {action['delay_ms']}ms" if action.get("delay_ms") else "")


# ---------------------------------------------------------------- engine
class RuleEngine:
    def __init__(self, store, on_change: Callable[[str, dict], None] | None = None):
        self.store = store
        self.on_change = on_change or (lambda kind, rule: None)
        self.lock = threading.RLock()
        self.rules: dict[str, dict] = {r["id"]: r for r in store.load_rules()}

    @staticmethod
    def status_of(rule: dict, now: float | None = None) -> str:
        now = now or time.time()
        if not rule["enabled"]:
            return "disabled"
        if rule.get("expires_at") and rule["expires_at"] <= now:
            return "expired"
        if rule.get("times") is not None and rule["hits"] >= rule["times"]:
            return "exhausted"
        return "active"

    def public(self, rule: dict) -> dict:
        now = time.time()
        out = {k: v for k, v in rule.items() if k != "seq"}
        out["status"] = self.status_of(rule, now)
        out["ttl_remaining"] = (
            max(0, round(rule["expires_at"] - now)) if rule.get("expires_at") else None
        )
        out["match_spec"] = match_spec_str(rule["match"])
        out["summary"] = action_summary(rule["action"])
        return out

    def compact(self, rule: dict) -> dict:
        pub = self.public(rule)
        return {
            "id": pub["id"],
            "name": pub["name"],
            "group": pub.get("group"),
            "status": pub["status"],
            "enabled": pub["enabled"],
            "priority": pub["priority"],
            "hits": pub["hits"],
            "times": pub["times"],
            "ttl_remaining": pub["ttl_remaining"],
            "source": pub["source"],
            "match_spec": pub["match_spec"],
            "summary": pub["summary"],
        }

    def ordered(self) -> list[dict]:
        with self.lock:
            return sorted(self.rules.values(), key=lambda r: (-(r.get("priority") or 0), -r["seq"]))

    def list(self, group: str | None = None, status: str | None = None, compact: bool = False) -> list[dict]:
        out = []
        for r in self.ordered():
            if group and r.get("group") != group:
                continue
            pub = self.compact(r) if compact else self.public(r)
            if status and pub["status"] != status:
                continue
            out.append(pub)
        return out

    def get(self, rule_id: str) -> dict | None:
        with self.lock:
            r = self.rules.get(rule_id)
            return self.public(r) if r else None

    def active_count(self) -> int:
        now = time.time()
        with self.lock:
            return sum(1 for r in self.rules.values() if self.status_of(r, now) == "active")

    def create(self, payload: dict, source: str = "api") -> dict:
        match = normalize_match(payload.get("match"))
        action = normalize_action(payload.get("action"))
        times = payload.get("times")
        if times in ("", 0, "0"):
            times = None
        if times is not None:
            try:
                times = int(times)
            except (TypeError, ValueError) as e:
                raise RuleError("times must be an integer") from e
            if times < 1:
                raise RuleError("times must be >= 1")
        expires_at = payload.get("expires_at")
        if expires_at is None and payload.get("ttl") not in (None, ""):
            try:
                ttl = parse_duration(payload["ttl"])
            except ValueError as e:
                raise RuleError(str(e)) from e
            expires_at = time.time() + ttl if ttl else None
        seq, rid = self.store.next_rule_id()
        rule = {
            "seq": seq,
            "id": rid,
            "name": payload.get("name") or None,
            "group": payload.get("group") or None,
            "priority": int(payload.get("priority") or 0),
            "match": match,
            "action": action,
            "times": times,
            "hits": 0,
            "expires_at": expires_at,
            "enabled": bool(payload.get("enabled", True)),
            "source": payload.get("source") or source,
            "created_at": time.time(),
        }
        with self.lock:
            self.rules[rid] = rule
            self.store.save_rule(rule)
        pub = self.public(rule)
        self.on_change("created", pub)
        return pub

    def update(self, rule_id: str, payload: dict) -> dict:
        with self.lock:
            rule = self.rules.get(rule_id)
            if not rule:
                raise RuleError(f"rule {rule_id} not found", "RULE_NOT_FOUND")
            new = dict(rule)
            if "match" in payload:
                new["match"] = normalize_match(payload["match"])
            if "action" in payload:
                new["action"] = normalize_action(payload["action"])
            if "name" in payload:
                new["name"] = payload["name"] or None
            if "group" in payload:
                new["group"] = payload["group"] or None
            if "priority" in payload:
                new["priority"] = int(payload["priority"] or 0)
            if "enabled" in payload:
                new["enabled"] = bool(payload["enabled"])
            if "times" in payload:
                t = payload["times"]
                new["times"] = int(t) if t not in (None, "", 0, "0") else None
            if payload.get("reset_hits"):
                new["hits"] = 0
            if "ttl" in payload:
                try:
                    ttl = parse_duration(payload["ttl"])
                except ValueError as e:
                    raise RuleError(str(e)) from e
                new["expires_at"] = time.time() + ttl if ttl else None
            self.rules[rule_id] = new
            self.store.save_rule(new)
        pub = self.public(new)
        self.on_change("updated", pub)
        return pub

    def delete(self, rule_id: str) -> dict:
        with self.lock:
            rule = self.rules.pop(rule_id, None)
            if not rule:
                raise RuleError(f"rule {rule_id} not found", "RULE_NOT_FOUND")
            self.store.delete_rule(rule_id)
        pub = self.public(rule)
        self.on_change("deleted", pub)
        return pub

    def delete_all(self, group: str | None = None) -> list[str]:
        with self.lock:
            if not group:
                ids = list(self.rules.keys())
                self.rules.clear()
                self.store.delete_all_rules()
            else:
                ids = [rid for rid, r in list(self.rules.items()) if r.get("group") == group]
                for rid in ids:
                    self.rules.pop(rid, None)
                    self.store.delete_rule(rid)
        self.on_change("cleared", {"group": group, "ids": ids})
        return ids

    def set_enabled_bulk(self, enabled: bool, ids: list[str] | None = None, group: str | None = None) -> list[str]:
        changed: list[str] = []
        with self.lock:
            if ids is not None:
                for rid in ids:
                    r = self.rules.get(rid)
                    if not r:
                        raise RuleError(f"rule {rid} not found", "RULE_NOT_FOUND")
                targets = [self.rules[rid] for rid in ids]
            else:
                targets = [r for r in self.rules.values() if not group or r.get("group") == group]
            for r in targets:
                if r["enabled"] != enabled:
                    r["enabled"] = enabled
                    self.store.save_rule(r)
                    changed.append(r["id"])
        self.on_change("cleared", {"enabled": enabled, "ids": changed})
        return changed

    def disable_all(self, group: str | None = None) -> int:
        return len(self.set_enabled_bulk(False, group=group))

    def enable_all(self, group: str | None = None) -> int:
        return len(self.set_enabled_bulk(True, group=group))

    def solo(self, rule_id: str, all_rules: bool = False) -> dict:
        """Enable rule_id and disable competing rules (same group, or same match URL, or all)."""
        disabled: list[str] = []
        with self.lock:
            target = self.rules.get(rule_id)
            if not target:
                raise RuleError(f"rule {rule_id} not found", "RULE_NOT_FOUND")
            t_group = target.get("group")
            t_url = target["match"].get("url")
            t_method = target["match"].get("method")
            if not target["enabled"]:
                target["enabled"] = True
                self.store.save_rule(target)
            for rid, r in self.rules.items():
                if rid == rule_id or not r["enabled"]:
                    continue
                same_group = bool(t_group and r.get("group") == t_group)
                same_target = (
                    r["match"].get("url") == t_url
                    and (t_method == "*" or r["match"].get("method") in (t_method, "*"))
                )
                if all_rules or same_group or same_target:
                    r["enabled"] = False
                    self.store.save_rule(r)
                    disabled.append(rid)
            pub = self.compact(target)
        self.on_change("cleared", {"solo": rule_id, "disabled": disabled})
        return {"rule": pub, "disabled": disabled}

    def find_match(self, **req) -> dict | None:
        """Find the first active rule matching the request and count a hit."""
        now = time.time()
        with self.lock:
            for rule in self.ordered():
                if self.status_of(rule, now) != "active":
                    continue
                if match_request(rule["match"], **req):
                    rule["hits"] += 1
                    self.store.update_hits(rule["id"], rule["hits"])
                    hit = dict(rule)
                    break
            else:
                return None
        self.on_change("hit", self.public(hit))
        return hit
