"""mitmproxy addon: rule execution and flow recording."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time

from mitmproxy import http

from .. import config
from .common import EventBus
from .patch import PatchError, apply_patch
from .rules import RuleEngine
from .store import Store

log = logging.getLogger("spider.addon")

DEFAULT_TIMEOUT_MS = 30_000


def _body_bytes(action: dict) -> tuple[bytes, str | None]:
    if "body_json" in action:
        return json.dumps(action["body_json"], ensure_ascii=False).encode(), "application/json; charset=utf-8"
    if "body_b64" in action:
        return base64.b64decode(action["body_b64"]), None
    if "body" in action:
        return action["body"].encode(), None
    return b"", None


def build_mock_response(rule: dict) -> http.Response:
    action = rule["action"]
    content, default_ct = _body_bytes(action)
    headers = dict(action.get("headers") or {})
    if default_ct and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = default_ct
    headers["x-spider-mock"] = rule["id"]
    return http.Response.make(action["status"], content, headers)


class SpiderAddon:
    def __init__(self, store: Store, engine: RuleEngine, bus: EventBus):
        self.store = store
        self.engine = engine
        self.bus = bus

    # ------------------------------------------------------------ hooks
    async def request(self, flow: http.HTTPFlow) -> None:
        req = flow.request
        if req.pretty_host == "spider.cert":
            p = config.ca_cert_path()
            if p.exists():
                flow.response = http.Response.make(
                    200,
                    p.read_bytes(),
                    {
                        "content-type": "application/x-x509-ca-cert",
                        "content-disposition": 'attachment; filename="spider-ca-cert.crt"',
                    },
                )
                return
        path, _, query = req.path.partition("?")
        try:
            rule = self.engine.find_match(
                method=req.method,
                scheme=req.scheme,
                host=req.pretty_host,
                port=req.port,
                path=path,
                query=query,
                query_items={k: v for k, v in req.query.items()},
                headers={k: v for k, v in req.headers.items()},
            )
        except Exception:  # never break traffic because of a rule bug
            log.exception("rule matching failed")
            return
        if not rule:
            return
        flow.metadata["spider_rule"] = rule["id"]
        action = rule["action"]
        t = action["type"]
        delay = (action.get("delay_ms") or 0) / 1000
        if t in ("replace", "error"):
            if delay:
                await asyncio.sleep(delay)
            flow.response = build_mock_response(rule)
        elif t == "patch":
            flow.metadata["spider_patch"] = action
        elif t == "fault":
            kind = action["kind"]
            if kind == "delay":
                await asyncio.sleep(delay)
            elif kind == "timeout":
                await asyncio.sleep(delay or DEFAULT_TIMEOUT_MS / 1000)
                flow.metadata["spider_note"] = "mock: simulated timeout"
                flow.kill()
            elif kind == "reset":
                if delay:
                    await asyncio.sleep(delay)
                flow.metadata["spider_note"] = "mock: simulated connection reset"
                flow.kill()

    async def response(self, flow: http.HTTPFlow) -> None:
        action = flow.metadata.get("spider_patch")
        if action and flow.response is not None:
            delay = (action.get("delay_ms") or 0) / 1000
            if delay:
                await asyncio.sleep(delay)
            self._apply_patch(flow, action)
        self._record(flow)

    def error(self, flow: http.HTTPFlow) -> None:
        self._record(flow)

    # ------------------------------------------------------------ helpers
    def _apply_patch(self, flow: http.HTTPFlow, action: dict) -> None:
        resp = flow.response
        rule_id = flow.metadata.get("spider_rule")
        if action.get("ops") or "merge" in action:
            raw = resp.get_content(strict=False) or b""
            try:
                doc = json.loads(raw.decode("utf-8")) if raw.strip() else None
            except (ValueError, UnicodeDecodeError):
                flow.metadata["spider_note"] = "mock: patch skipped, response body is not JSON (use replace)"
                doc = PatchError
            if doc is not PatchError:
                try:
                    doc = apply_patch(doc, action.get("ops"), action.get("merge"))
                    resp.content = json.dumps(doc, ensure_ascii=False).encode()
                except PatchError as e:
                    flow.metadata["spider_note"] = f"mock: patch failed: {e}"
        if action.get("status"):
            resp.status_code = int(action["status"])
        for k, v in (action.get("headers") or {}).items():
            resp.headers[k] = v
        resp.headers["x-spider-mock"] = rule_id or ""

    def _record(self, flow: http.HTTPFlow) -> None:
        if flow.metadata.get("spider_recorded"):
            return
        flow.metadata["spider_recorded"] = True
        try:
            rec = self._build_record(flow)
            raw = {k: v for k, v in rec.items() if not k.endswith("_bytes") and k not in ("req_headers", "resp_headers")}
            self.store.insert_flow(rec)
            self.bus.publish("flow", raw)
        except Exception:
            log.exception("failed to record flow")

    def _build_record(self, flow: http.HTTPFlow) -> dict:
        req = flow.request
        resp = flow.response
        seq, fid = self.store.next_flow_id()
        path, _, query = req.path.partition("?")
        req_body = req.get_content(strict=False) or b""
        resp_body = (resp.get_content(strict=False) or b"") if resp is not None else b""
        ts_start = req.timestamp_start or time.time()
        ts_end = (resp.timestamp_end if resp is not None else None) or time.time()
        err = None
        if flow.error is not None:
            err = flow.error.msg
        note = flow.metadata.get("spider_note")
        if note:
            err = note if not err or "killed" in err.lower() else f"{note}; {err}"
        return {
            "seq": seq,
            "id": fid,
            "ts_start": ts_start,
            "ts_end": ts_end,
            "method": req.method,
            "scheme": req.scheme,
            "host": req.pretty_host,
            "port": req.port,
            "path": path,
            "query": query or None,
            "http_version": req.http_version,
            "req_headers": [[k, v] for k, v in req.headers.items(multi=True)],
            "req_body_bytes": req_body,
            "req_size": len(req_body),
            "status": resp.status_code if resp is not None else None,
            "resp_headers": [[k, v] for k, v in resp.headers.items(multi=True)] if resp is not None else None,
            "resp_body_bytes": resp_body,
            "resp_size": len(resp_body),
            "content_type": resp.headers.get("content-type") if resp is not None else None,
            "duration_ms": max(0.0, (ts_end - ts_start) * 1000),
            "error": err,
            "mocked_by": flow.metadata.get("spider_rule"),
        }
