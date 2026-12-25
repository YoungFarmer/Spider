"""Control API + SSE + static web UI."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from .. import __version__, config
from . import setup as setup_mod
from .common import EventBus, flow_detail, flow_pred, header_value, match_spec_pred, sql_filters, summary
from .rules import RuleEngine, RuleError
from .store import Store


def _resolve_static_dir() -> Path:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / "spider" / "static"
        if p.exists():
            return p
    return Path(__file__).resolve().parent.parent / "static"


STATIC_DIR = _resolve_static_dir()
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


@dataclass
class AppState:
    store: Store
    engine: RuleEngine
    bus: EventBus
    token: str
    proxy_host: str = config.DEFAULT_HOST
    proxy_port: int = config.DEFAULT_PROXY_PORT
    api_host: str = config.DEFAULT_HOST
    api_port: int = config.DEFAULT_API_PORT
    cert_port: int = config.DEFAULT_CERT_PORT
    set_lan_enabled: Callable[[bool], str] | None = None
    started_at: float = field(default_factory=time.time)


def err(code: str, message: str, status: int = 400, hint: str | None = None) -> JSONResponse:
    e: dict[str, Any] = {"code": code, "message": message}
    if hint:
        e["hint"] = hint
    return JSONResponse({"error": e}, status_code=status)


def _bool(v: str | None) -> bool:
    return str(v).lower() in ("1", "true", "yes", "on") if v is not None else False


def _int(v: Any, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def create_app(state: AppState) -> Starlette:
    store, engine, bus = state.store, state.engine, state.bus

    def st(request: Request) -> AppState:  # noqa: ARG001
        return state

    async def read_json(request: Request) -> dict:
        try:
            body = await request.body()
            return json.loads(body) if body else {}
        except ValueError as e:
            raise RuleError(f"invalid JSON body: {e}", "BAD_REQUEST") from e

    # ------------------------------------------------------------ status
    async def status(request: Request):
        return JSONResponse(
            {
                "version": __version__,
                "pid": os.getpid(),
                "proxy": f"{state.proxy_host}:{state.proxy_port}",
                "proxy_host": state.proxy_host,
                "proxy_port": state.proxy_port,
                "ui": f"http://{state.api_host}:{state.api_port}/",
                "started_at": state.started_at,
                "uptime_s": round(time.time() - state.started_at),
                "flows": store.count_flows(),
                "rules": {"total": len(engine.rules), "active": engine.active_count()},
                "cert": str(config.ca_cert_path()),
                "data_dir": str(config.home()),
            }
        )

    # ------------------------------------------------------------ flows
    def filters_from(qp) -> dict:
        f = {k: qp.get(k) for k in ("host", "method", "path", "status", "q", "rule", "after")}
        if qp.get("since"):
            from ..config import parse_duration

            f["since"] = parse_duration(qp["since"])
        f["mocked"] = _bool(qp.get("mocked"))
        return f

    async def flows_list(request: Request):
        qp = request.query_params
        try:
            f = filters_from(qp)
            where, params = sql_filters(f)
        except ValueError as e:
            return err("BAD_REQUEST", str(e))
        limit = max(1, min(_int(qp.get("limit"), 20), 1000))
        offset = max(0, _int(qp.get("offset"), 0))
        order = "ASC" if qp.get("order") == "asc" else "DESC"
        total, rows = store.query_flows(where, params, limit, offset, order)
        return JSONResponse(
            {"total": total, "truncated": total > offset + len(rows), "items": [summary(r) for r in rows]}
        )

    async def flows_clear(request: Request):
        n = store.clear_flows()
        bus.publish("clear", {"deleted": n})
        return JSONResponse({"deleted": n})

    async def flow_show(request: Request):
        fid = request.path_params["id"]
        row = store.get_flow(fid)
        if not row:
            return err("FLOW_NOT_FOUND", f"flow {fid} not found", 404, "run `spider flows list`")
        qp = request.query_params
        view = qp.get("view", "full")
        side = qp.get("side", "both")
        if side not in ("both", "req", "resp"):
            return err("BAD_REQUEST", "side must be req, resp or both")
        headers = view in ("full", "headers") or _bool(qp.get("headers"))
        body = view in ("full", "body") or _bool(qp.get("body"))
        if view == "summary":
            headers = _bool(qp.get("headers"))
            body = _bool(qp.get("body"))
        max_bytes = max(0, _int(qp.get("max_bytes"), 4096))
        return JSONResponse(
            flow_detail(store, row, headers=headers, body=body, side=side, max_bytes=max_bytes, path=qp.get("path"))
        )

    async def flow_body(request: Request):
        fid = request.path_params["id"]
        row = store.get_flow(fid)
        if not row:
            return err("FLOW_NOT_FOUND", f"flow {fid} not found", 404)
        side = request.query_params.get("side", "resp")
        data = store.read_body(row, "req" if side == "req" else "resp")
        if side == "req":
            ct = header_value(json.loads(row["req_headers"] or "[]"), "content-type")
        else:
            ct = row["content_type"]
        headers = {}
        if _bool(request.query_params.get("download")):
            headers["Content-Disposition"] = f'attachment; filename="{fid}.{side}"'
        return Response(data, media_type=ct or "application/octet-stream", headers=headers)

    async def flows_stream(request: Request):
        try:
            f = filters_from(request.query_params)
        except ValueError as e:
            return err("BAD_REQUEST", str(e))
        q = bus.subscribe()

        async def gen():
            try:
                yield ": connected\n\n"
                while True:
                    try:
                        event, data = await asyncio.wait_for(q.get(), timeout=15)
                    except TimeoutError:
                        if await request.is_disconnected():
                            break
                        yield ": ping\n\n"
                        continue
                    if event == "flow":
                        if not flow_pred(f, data):
                            continue
                        data = summary(data)
                    yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
            finally:
                bus.unsubscribe(q)

        return StreamingResponse(
            gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
        )

    async def flows_wait(request: Request):
        payload = await read_json(request)
        spec = payload.get("match")
        timeout = float(payload.get("timeout") or 30)
        f = {k: payload.get(k) for k in ("host", "method", "path", "status", "rule")}
        f["mocked"] = bool(payload.get("mocked"))

        def ok(d: dict) -> bool:
            if spec and not match_spec_pred(spec, d):
                return False
            return flow_pred(f, d)

        q = bus.subscribe()
        try:
            since = payload.get("since")
            if since:
                from ..config import parse_duration

                total, rows = store.query_flows(
                    *sql_filters({"since": parse_duration(since)}), limit=1000, offset=0, order="ASC"
                )
                for r in rows:
                    full = dict(store.get_flow(r["id"]))
                    if ok(full):
                        return JSONResponse({"flow": summary(full)})
            deadline = time.monotonic() + timeout
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    event, data = await asyncio.wait_for(q.get(), timeout=remaining)
                except TimeoutError:
                    break
                if event == "flow" and ok(data):
                    return JSONResponse({"flow": summary(data)})
        finally:
            bus.unsubscribe(q)
        return err("TIMEOUT", f"no matching flow within {timeout:g}s", 408, "check the match pattern and proxy config")

    # ------------------------------------------------------------ rules
    async def rules_list(request: Request):
        qp = request.query_params
        items = engine.list(group=qp.get("group"), status=qp.get("status"), compact=_bool(qp.get("compact")))
        return JSONResponse({"total": len(items), "items": items})

    async def rules_create(request: Request):
        payload = await read_json(request)
        src = payload.pop("source", None) or request.headers.get("x-spider-client", "api")
        rule = engine.create(payload, source=src)
        if _bool(request.query_params.get("compact")):
            rule = engine.compact(engine.rules[rule["id"]])
        return JSONResponse(rule, status_code=201)

    async def rules_clear(request: Request):
        qp = request.query_params
        group = qp.get("group")
        if _bool(qp.get("disable_only")):
            return JSONResponse({"disabled": engine.disable_all(group=group), "group": group})
        ids = engine.delete_all(group=group)
        return JSONResponse({"deleted": len(ids), "ids": ids, "group": group})

    async def rules_batch(request: Request):
        payload = await read_json(request)
        op = payload.get("op")
        group = payload.get("group")
        ids = payload.get("ids")
        if op == "create":
            items = payload.get("rules") or []
            src = payload.get("source") or request.headers.get("x-spider-client", "api")
            created = []
            for item in items:
                if group and not item.get("group"):
                    item = {**item, "group": group}
                r = engine.create(item, source=src)
                created.append(engine.compact(engine.rules[r["id"]]))
            return JSONResponse({"created": len(created), "items": created}, status_code=201)
        if op == "enable":
            changed = engine.set_enabled_bulk(True, ids=ids, group=group)
            return JSONResponse({"enabled": len(changed), "ids": changed})
        if op == "disable":
            changed = engine.set_enabled_bulk(False, ids=ids, group=group)
            return JSONResponse({"disabled": len(changed), "ids": changed})
        if op == "delete":
            if ids is not None:
                deleted = [engine.delete(rid)["id"] for rid in ids]
            else:
                deleted = engine.delete_all(group=group)
            return JSONResponse({"deleted": len(deleted), "ids": deleted})
        return err("BAD_REQUEST", "op must be one of: create, enable, disable, delete")

    async def rule_solo(request: Request):
        payload = await read_json(request)
        return JSONResponse(engine.solo(request.path_params["id"], all_rules=bool(payload.get("all"))))

    async def rule_get(request: Request):
        rid = request.path_params["id"]
        r = engine.get(rid)
        if not r:
            return err("RULE_NOT_FOUND", f"rule {rid} not found", 404, "run `spider mock list`")
        return JSONResponse(r)

    async def rule_update(request: Request):
        payload = await read_json(request)
        return JSONResponse(engine.update(request.path_params["id"], payload))

    async def rule_delete(request: Request):
        return JSONResponse(engine.delete(request.path_params["id"]))

    async def rule_hits(request: Request):
        rid = request.path_params["id"]
        r = engine.get(rid)
        if not r:
            return err("RULE_NOT_FOUND", f"rule {rid} not found", 404)
        return JSONResponse(
            {"id": rid, "hits": r["hits"], "times": r["times"], "status": r["status"], "flows": store.flows_for_rule(rid)}
        )

    async def rule_from_flow(request: Request):
        fid = request.path_params["id"]
        row = store.get_flow(fid)
        if not row:
            return err("FLOW_NOT_FOUND", f"flow {fid} not found", 404)
        if row["status"] is None:
            return err("BAD_REQUEST", f"flow {fid} has no response to mock from")
        payload = await read_json(request)
        d = dict(row)
        default_port = {"http": 80, "https": 443}.get(d["scheme"])
        hostport = d["host"] + (f":{d['port']}" if d["port"] and d["port"] != default_port else "")
        url = f"{d['scheme']}://{hostport}{d['path']}"
        if payload.get("with_query") and d.get("query"):
            url += "?" + d["query"]
        match = {"method": d["method"], "url": url}
        ops = payload.get("patch") or payload.get("ops") or []
        if isinstance(ops, str):
            ops = [ops]
        if ops or payload.get("merge") is not None:
            action: dict[str, Any] = {"type": "patch", "ops": ops}
            if payload.get("merge") is not None:
                action["merge"] = payload["merge"]
        else:
            body = store.read_body(row, "resp")
            action = {"type": "replace", "status": d["status"], "headers": {}}
            if d.get("content_type"):
                action["headers"]["Content-Type"] = d["content_type"]
            try:
                action["body"] = body.decode("utf-8")
            except UnicodeDecodeError:
                action["body_b64"] = base64.b64encode(body).decode()
        if payload.get("status"):
            action["status"] = int(payload["status"])
        if payload.get("delay_ms"):
            action["delay_ms"] = int(payload["delay_ms"])
        rule_payload = {
            "name": payload.get("name") or f"from {fid}",
            "group": payload.get("group") or None,
            "match": match,
            "action": action,
            "times": payload.get("times"),
            "ttl": payload.get("ttl"),
            "priority": payload.get("priority") or 0,
            "enabled": bool(payload.get("enabled", True)),
        }
        src = payload.get("source") or request.headers.get("x-spider-client", "api")
        return JSONResponse(engine.create(rule_payload, source=src), status_code=201)

    async def cert(request: Request):
        p = config.ca_cert_path()
        if not p.exists():
            return err("NOT_FOUND", "CA certificate not generated yet", 404)
        return FileResponse(p, media_type="application/x-x509-ca-cert", filename="spider-ca-cert.crt")

    # ------------------------------------------------------------ setup & phone wizard
    async def setup_info(request: Request):
        lan_ip = setup_mod.detect_lan_ip()
        sp = setup_mod.sysproxy_status(state.proxy_port)
        cert_url = f"http://{lan_ip}:{state.cert_port}/" if state.cert_port else None
        return JSONResponse(
            {
                "lan_ip": lan_ip,
                "proxy_host": state.proxy_host,
                "proxy_port": state.proxy_port,
                "lan_enabled": state.proxy_host in ("0.0.0.0", "::"),
                "sysproxy": sp,
                "cert_port": state.cert_port,
                "cert_url": cert_url,
                "cert_path": str(config.ca_cert_path()),
                "adb_devices": setup_mod.adb_devices(),
            }
        )

    async def setup_qr(request: Request):
        lan_ip = setup_mod.detect_lan_ip()
        target = f"http://{lan_ip}:{state.cert_port}/" if state.cert_port else f"http://{lan_ip}:{state.proxy_port}"
        svg = setup_mod.make_qr_svg(target)
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})

    async def setup_sysproxy(request: Request):
        payload = await read_json(request)
        enabled = bool(payload.get("enabled"))
        try:
            res = setup_mod.toggle_sysproxy(enabled, host="127.0.0.1", port=state.proxy_port)
        except RuntimeError as e:
            return err("UNSUPPORTED", str(e))
        return JSONResponse(res)

    async def setup_lan(request: Request):
        payload = await read_json(request)
        enabled = bool(payload.get("enabled"))
        if not state.set_lan_enabled:
            return err("UNSUPPORTED", "dynamic listen host switch not available")
        host = state.set_lan_enabled(enabled)
        return JSONResponse({"lan_enabled": enabled, "proxy_host": host, "proxy_port": state.proxy_port})

    async def setup_cert_install(request: Request):
        try:
            res = setup_mod.install_macos_cert()
        except RuntimeError as e:
            return err("CERT_INSTALL_FAILED", str(e))
        return JSONResponse(res)

    async def setup_adb_push(request: Request):
        payload = await read_json(request)
        serial = payload.get("serial")
        if not serial:
            return err("BAD_REQUEST", "serial is required")
        try:
            res = setup_mod.adb_push_cert(serial)
        except RuntimeError as e:
            return err("ADB_FAILED", str(e))
        return JSONResponse(res)

    async def setup_adb_reverse(request: Request):
        payload = await read_json(request)
        serial = payload.get("serial")
        if not serial:
            return err("BAD_REQUEST", "serial is required")
        enabled = bool(payload.get("enabled", True))
        try:
            res = setup_mod.adb_reverse_proxy(serial, state.proxy_port, enabled)
        except RuntimeError as e:
            return err("ADB_FAILED", str(e))
        return JSONResponse(res)

    # ------------------------------------------------------------ ui
    async def index(request: Request):
        p = STATIC_DIR / "index.html"
        if not p.exists():
            return Response("Spider web UI not found", status_code=404)
        resp = FileResponse(p, headers={"Cache-Control": "no-cache"})
        resp.set_cookie("spider_token", state.token, httponly=True, samesite="strict", path="/")
        return resp

    routes = [
        Route("/", index),
        Route("/api/v1/status", status),
        Route("/api/v1/cert", cert),
        Route("/api/v1/setup", setup_info),
        Route("/api/v1/setup/qr", setup_qr),
        Route("/api/v1/setup/sysproxy", setup_sysproxy, methods=["POST"]),
        Route("/api/v1/setup/lan", setup_lan, methods=["POST"]),
        Route("/api/v1/setup/cert-install", setup_cert_install, methods=["POST"]),
        Route("/api/v1/setup/adb/push-cert", setup_adb_push, methods=["POST"]),
        Route("/api/v1/setup/adb/reverse", setup_adb_reverse, methods=["POST"]),
        Route("/api/v1/flows", flows_list, methods=["GET"]),
        Route("/api/v1/flows", flows_clear, methods=["DELETE"]),
        Route("/api/v1/flows/stream", flows_stream),
        Route("/api/v1/flows/wait", flows_wait, methods=["POST"]),
        Route("/api/v1/flows/{id}", flow_show),
        Route("/api/v1/flows/{id}/body", flow_body),
        Route("/api/v1/rules", rules_list, methods=["GET"]),
        Route("/api/v1/rules", rules_create, methods=["POST"]),
        Route("/api/v1/rules", rules_clear, methods=["DELETE"]),
        Route("/api/v1/rules/batch", rules_batch, methods=["POST"]),
        Route("/api/v1/rules/from-flow/{id}", rule_from_flow, methods=["POST"]),
        Route("/api/v1/rules/{id}", rule_get, methods=["GET"]),
        Route("/api/v1/rules/{id}", rule_update, methods=["PATCH"]),
        Route("/api/v1/rules/{id}", rule_delete, methods=["DELETE"]),
        Route("/api/v1/rules/{id}/solo", rule_solo, methods=["POST"]),
        Route("/api/v1/rules/{id}/hits", rule_hits),
    ]
    if STATIC_DIR.exists():
        routes.append(Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"))

    async def rule_error(request: Request, exc: RuleError):
        status = 404 if exc.code.endswith("NOT_FOUND") else 400
        return err(exc.code, str(exc), status)

    _ = st
    app = Starlette(routes=routes, exception_handlers={RuleError: rule_error})
    return GuardMiddleware(app, state.token)


def _host_only(host_header: str) -> str:
    if host_header.startswith("["):
        return host_header.split("]")[0] + "]"
    return host_header.rsplit(":", 1)[0] if ":" in host_header else host_header


class GuardMiddleware:
    """Pure ASGI middleware: localhost Host check (anti DNS-rebinding) + token auth for /api/."""

    def __init__(self, app, token: str):
        self.app = app
        self.token = token

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        if _host_only(request.headers.get("host") or "") not in ALLOWED_HOSTS:
            return await err("FORBIDDEN_HOST", "requests must target localhost", 403)(scope, receive, send)
        if scope["path"].startswith("/api/"):
            auth = request.headers.get("authorization", "")
            tok = auth[7:] if auth.lower().startswith("bearer ") else request.cookies.get("spider_token")
            if tok != self.token:
                resp = err("UNAUTHORIZED", "missing or invalid token", 401, f"token is stored in {config.token_path()}")
                return await resp(scope, receive, send)
        return await self.app(scope, receive, send)
