"""Spider CLI (Typer)."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from typing import Annotated, Any

import click
import typer
import yaml

from .. import __version__, config
from ..rulebuild import (
    YAML_SCHEMA_EXAMPLE,
    build_rule,
    parse_json_arg,
    parse_kv,
    read_at,
    rule_to_yaml_obj,
    rules_from_yaml,
)
from ..sysproxy.macos import set_proxy
from . import output as out
from .client import Client, SpiderError

app = typer.Typer(
    name="spider",
    help="Spider: Agent-first network interception & mock proxy with a built-in web UI.",
    no_args_is_help=True,
    add_completion=False,
)
flows_app = typer.Typer(help="Inspect intercepted HTTP/HTTPS flows.", no_args_is_help=True)
mock_app = typer.Typer(help="Create and manage mock rules.", no_args_is_help=True)
cert_app = typer.Typer(help="Manage the Spider root CA certificate.", no_args_is_help=True)
sysproxy_app = typer.Typer(help="Toggle macOS system HTTP/HTTPS proxy.", no_args_is_help=True)

app.add_typer(flows_app, name="flows")
app.add_typer(mock_app, name="mock")
app.add_typer(cert_app, name="cert")
app.add_typer(sysproxy_app, name="sysproxy")


def _client() -> Client:
    return Client(client_name="cli")


def _run(fn):
    try:
        return fn()
    except SpiderError as e:
        out.fail(e)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid() -> int | None:
    p = config.pid_path()
    if not p.exists():
        return None
    try:
        return int(p.read_text().strip())
    except (OSError, ValueError):
        return None


def _help_schema(cmd: click.Command) -> dict[str, Any]:
    info: dict[str, Any] = {"name": cmd.name, "help": (cmd.help or "").strip()}
    params = []
    for p in cmd.params:
        ptype = getattr(p, "type", None)
        params.append(
            {
                "name": p.name,
                "opts": list(p.opts),
                "required": p.required,
                "type": getattr(ptype, "name", str(ptype)) if ptype is not None else "string",
                "default": p.default if isinstance(p.default, (str, int, float, bool, type(None))) else None,
                "help": getattr(p, "help", None) or "",
            }
        )
    if params:
        info["params"] = params
    cmds = getattr(cmd, "commands", None)
    if isinstance(cmds, dict) and cmds:
        info["commands"] = {name: _help_schema(sub) for name, sub in cmds.items()}
    return info


@app.callback()
def root_options(
    json_out: Annotated[bool, typer.Option("--json", help="Force JSON output.")] = False,
    table_out: Annotated[bool, typer.Option("--table", help="Force human-readable table output.")] = False,
):
    if json_out and table_out:
        out.fail(SpiderError("INVALID_ARGS", "cannot pass both --json and --table"))
    if json_out:
        out.set_mode("json")
    elif table_out:
        out.set_mode("table")
    else:
        out.set_mode(None)


# ---------------------------------------------------------------- lifecycle
@app.command()
def start(
    port: Annotated[int, typer.Option("--port", "-p", help="Proxy listen port.")] = config.DEFAULT_PROXY_PORT,
    ui_port: Annotated[
        int, typer.Option("--ui-port", "--api-port", help="Control API & Web UI port.")
    ] = config.DEFAULT_API_PORT,
    listen_host: Annotated[str, typer.Option("--listen-host", help="Proxy bind host.")] = config.DEFAULT_HOST,
    ssl_insecure: Annotated[bool, typer.Option("--ssl-insecure", help="Skip upstream TLS verification.")] = False,
    open_ui: Annotated[bool, typer.Option("--open", help="Open Web UI in default browser after start.")] = False,
    foreground: Annotated[bool, typer.Option("--foreground", "-f", help="Run in foreground.")] = False,
):
    """Start the Spider proxy daemon and Web UI."""
    pid = _read_pid()
    if pid and _pid_alive(pid):
        try:
            st = _client().get("/api/v1/status")
            st["already_running"] = True
            if open_ui:
                webbrowser.open(st["ui"])
            out.emit(st, lambda d: f"Spider is already running (pid {d['pid']}) — proxy {d['proxy']}, UI {d['ui']}")
            return
        except SpiderError:
            pass

    cmd = [
        sys.executable,
        "-m",
        "spider.daemon.main",
        "--port",
        str(port),
        "--api-port",
        str(ui_port),
        "--listen-host",
        listen_host,
    ]
    if ssl_insecure:
        cmd.append("--ssl-insecure")

    if foreground:
        raise SystemExit(subprocess.call(cmd))

    log_f = open(config.log_path(), "ab")  # noqa: SIM115
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=log_f,
        stderr=log_f,
        start_new_session=True,
    )
    log_f.close()

    api_url = f"http://127.0.0.1:{ui_port}"
    deadline = time.monotonic() + 10.0
    st = None
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = ""
            try:
                tail = config.log_path().read_text()[-600:]
            except OSError:
                pass
            out.fail(
                SpiderError(
                    "START_FAILED",
                    f"spider daemon exited early (code {proc.returncode})",
                    tail.strip() or f"check {config.log_path()}",
                )
            )
        try:
            st = Client(url=api_url, client_name="cli").get("/api/v1/status", timeout=1.5)
            break
        except SpiderError:
            time.sleep(0.2)

    if not st:
        out.fail(SpiderError("TIMEOUT", "timed out waiting for spider daemon", f"check {config.log_path()}"))

    if open_ui:
        webbrowser.open(st["ui"])
    out.emit(
        st,
        lambda d: (
            f"Spider started (pid {d['pid']})\n"
            f"  Proxy:  http://{d['proxy']}\n"
            f"  Web UI: {d['ui']}\n"
            f"  Cert:   {d['cert']}"
        ),
    )


@app.command()
def stop():
    """Stop the running Spider daemon."""
    pid = _read_pid()
    if not pid or not _pid_alive(pid):
        for p in (config.pid_path(), config.runtime_path()):
            if p.exists():
                p.unlink(missing_ok=True)
        out.emit({"stopped": False, "reason": "not running"}, lambda _: "Spider is not running.")
        return

    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            break
        time.sleep(0.1)
    if _pid_alive(pid):
        os.kill(pid, signal.SIGKILL)
    out.emit({"stopped": True, "pid": pid}, lambda d: f"Spider stopped (pid {d['pid']}).")


@app.command()
def status():
    """Show Spider daemon status, ports, and active rules count."""
    st = _run(lambda: _client().get("/api/v1/status"))
    out.emit(
        st,
        lambda d: (
            f"Spider v{d['version']} (pid {d['pid']}, uptime {d['uptime_s']}s)\n"
            f"  Proxy:  http://{d['proxy']}\n"
            f"  Web UI: {d['ui']}\n"
            f"  Flows:  {d['flows']}\n"
            f"  Rules:  {d['rules']['active']} active / {d['rules']['total']} total\n"
            f"  Cert:   {d['cert']}"
        ),
    )


# ---------------------------------------------------------------- cert
@cert_app.command("path")
def cert_path():
    """Print the path to the Spider root CA certificate."""
    p = config.ca_cert_path()
    out.emit({"path": str(p), "exists": p.exists()}, lambda d: d["path"])


@cert_app.command("export")
def cert_export(
    output_file: Annotated[Path, typer.Option("-o", "--output", help="Destination path.")] = Path("spider-ca-cert.pem"),
):
    """Copy the Spider root CA certificate to a file."""
    src = config.ca_cert_path()
    if not src.exists():
        out.fail(SpiderError("NOT_FOUND", "CA certificate not found", "run `spider start` once to generate it"))
    shutil.copyfile(src, output_file)
    out.emit({"exported": str(output_file.resolve())}, lambda d: f"Exported CA cert to {d['exported']}")


@cert_app.command("install")
def cert_install():
    """Install and trust the Spider root CA certificate in macOS login keychain."""
    src = config.ca_cert_path()
    if not src.exists():
        out.fail(SpiderError("NOT_FOUND", "CA certificate not found", "run `spider start` once to generate it"))
    if sys.platform != "darwin":
        out.fail(SpiderError("UNSUPPORTED", "automatic cert install is only supported on macOS", f"import {src} manually"))
    keychain = str(Path.home() / "Library/Keychains/login.keychain-db")
    res = subprocess.run(
        ["security", "add-trusted-cert", "-r", "trustRoot", "-k", keychain, str(src)],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        out.fail(SpiderError("CERT_INSTALL_FAILED", res.stderr.strip() or "security add-trusted-cert failed"))
    out.emit({"installed": True, "cert": str(src), "keychain": keychain}, lambda d: f"Trusted CA cert: {d['cert']}")


# ---------------------------------------------------------------- sysproxy
@sysproxy_app.command("on")
def sysproxy_on(
    port: Annotated[int | None, typer.Option("--port", "-p", help="Proxy port.")] = None,
    host: Annotated[str, typer.Option("--host", help="Proxy host.")] = config.DEFAULT_HOST,
):
    """Enable macOS system HTTP/HTTPS proxy pointing to Spider."""
    if port is None:
        rt = config.read_runtime() or {}
        port = int(rt.get("proxy_port") or config.DEFAULT_PROXY_PORT)
    try:
        res = set_proxy(True, host=host, port=port)
    except RuntimeError as e:
        out.fail(SpiderError("UNSUPPORTED", str(e)))
    out.emit(res, lambda d: f"System proxy ON ({d['proxy']}) for: {', '.join(d['services'])}")


@sysproxy_app.command("off")
def sysproxy_off():
    """Disable macOS system HTTP/HTTPS proxy."""
    try:
        res = set_proxy(False)
    except RuntimeError as e:
        out.fail(SpiderError("UNSUPPORTED", str(e)))
    out.emit(res, lambda d: f"System proxy OFF for: {', '.join(d['services'])}")


# ---------------------------------------------------------------- flows
@flows_app.command("list")
def flows_list(
    host: Annotated[str | None, typer.Option("--host", help="Filter by host (substring or glob).")] = None,
    method: Annotated[str | None, typer.Option("--method", "-X", help="Filter by HTTP method.")] = None,
    path: Annotated[str | None, typer.Option("--path", help="Filter by path (substring or glob).")] = None,
    status_code: Annotated[str | None, typer.Option("--status", help="Filter by status (e.g. 200, 2xx, 5xx, error).")] = None,
    since: Annotated[str | None, typer.Option("--since", help="Only flows in last duration (e.g. 5m, 30s).")] = None,
    mocked: Annotated[bool, typer.Option("--mocked", help="Only flows hit by a mock rule.")] = False,
    rule: Annotated[str | None, typer.Option("--rule", help="Only flows hit by a specific rule ID.")] = None,
    q: Annotated[str | None, typer.Option("--q", help="Search substring in URL.")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max flows to return.")] = 20,
    offset: Annotated[int, typer.Option("--offset", help="Pagination offset.")] = 0,
):
    """List captured flows."""
    params = {
        "host": host,
        "method": method,
        "path": path,
        "status": status_code,
        "since": since,
        "mocked": "1" if mocked else None,
        "rule": rule,
        "q": q,
        "limit": limit,
        "offset": offset,
    }
    data = _run(lambda: _client().get("/api/v1/flows", params=params))
    out.emit(data, out.flows_table)


@flows_app.command("show")
def flows_show(
    flow_id: Annotated[str, typer.Argument(help="Flow ID, e.g. f12.")],
    headers: Annotated[bool, typer.Option("--headers", help="Include request/response headers.")] = False,
    body: Annotated[bool, typer.Option("--body", help="Include request/response body.")] = False,
    path: Annotated[str | None, typer.Option("--path", help="Extract JSON path from body, e.g. '.data.vip'.")] = None,
    side: Annotated[str, typer.Option("--side", help="Which side: req, resp, or both.")] = "both",
    max_bytes: Annotated[int, typer.Option("--max-bytes", help="Max body bytes (0 = unlimited).")] = 4096,
):
    """Show details of a captured flow."""
    view = "summary" if not (headers or body or path) else "full"
    params: dict[str, Any] = {"view": view, "side": side, "max_bytes": max_bytes}
    if headers:
        params["headers"] = "1"
    if body:
        params["body"] = "1"
    if path:
        params["path"] = path
    data = _run(lambda: _client().get(f"/api/v1/flows/{flow_id}", params=params))
    out.emit(data)


@flows_app.command("watch")
def flows_watch(
    host: Annotated[str | None, typer.Option("--host")] = None,
    method: Annotated[str | None, typer.Option("--method", "-X")] = None,
    path: Annotated[str | None, typer.Option("--path")] = None,
    status_code: Annotated[str | None, typer.Option("--status")] = None,
    mocked: Annotated[bool, typer.Option("--mocked")] = False,
    rule: Annotated[str | None, typer.Option("--rule")] = None,
    q: Annotated[str | None, typer.Option("--q")] = None,
):
    """Stream captured flows in real time (NDJSON when piped)."""
    params = {
        "host": host,
        "method": method,
        "path": path,
        "status": status_code,
        "mocked": "1" if mocked else None,
        "rule": rule,
        "q": q,
    }
    try:
        for ev, data in _client().stream("/api/v1/flows/stream", params=params):
            if ev != "flow":
                continue
            if out.json_mode():
                print(json.dumps(data, ensure_ascii=False), flush=True)
            else:
                r = out.flow_row(data)
                print(f"{r[0]:<5} {r[1]} {r[2]:<6} {str(r[3]):<4} {r[4]:<7} {r[5]:<7} {r[6]:<4} {r[7]}", flush=True)
    except KeyboardInterrupt:
        return
    except SpiderError as e:
        out.fail(e)


@flows_app.command("wait")
def flows_wait(
    match: Annotated[str | None, typer.Option("--match", "-m", help="Pattern like 'POST */order'.")] = None,
    rule: Annotated[str | None, typer.Option("--rule", help="Wait for next flow hit by rule ID (e.g. m1).")] = None,
    timeout: Annotated[float, typer.Option("--timeout", "-t", help="Timeout in seconds.")] = 30.0,
    since: Annotated[str | None, typer.Option("--since", help="Also match recent flows from last duration.")] = None,
    status_code: Annotated[str | None, typer.Option("--status")] = None,
    mocked: Annotated[bool, typer.Option("--mocked")] = False,
):
    """Block until a matching flow arrives, or exit with code 4 on timeout."""
    payload = {
        "match": match,
        "rule": rule,
        "timeout": timeout,
        "since": since,
        "status": status_code,
        "mocked": mocked,
    }
    data = _run(lambda: _client().post("/api/v1/flows/wait", payload, timeout=timeout + 5))
    out.emit(data)


@flows_app.command("clear")
def flows_clear():
    """Delete all captured flows."""
    data = _run(lambda: _client().delete("/api/v1/flows"))
    out.emit(data, lambda d: f"Cleared {d['deleted']} flows.")


# ---------------------------------------------------------------- mock
@mock_app.command("add")
def mock_add(
    spec: Annotated[str, typer.Argument(help="Match pattern, e.g. 'GET */api/v1/user/*' or '*/login'.")],
    body: Annotated[str | None, typer.Option("--body", help="Response body text or @filepath.")] = None,
    body_json: Annotated[str | None, typer.Option("--body-json", help="Response JSON string or @filepath.")] = None,
    patch: Annotated[list[str] | None, typer.Option("--patch", help="Patch expression, e.g. '.data.vip = true'.")] = None,
    merge: Annotated[str | None, typer.Option("--merge", help="JSON Merge Patch object or @filepath.")] = None,
    status_code: Annotated[int | None, typer.Option("--status", help="HTTP status code.")] = None,
    header: Annotated[list[str] | None, typer.Option("--header", "-H", help="Response header 'K: V'.")] = None,
    match_query: Annotated[list[str] | None, typer.Option("--match-query", help="Match query param 'k=v'.")] = None,
    match_header: Annotated[list[str] | None, typer.Option("--match-header", help="Match request header 'K: V'.")] = None,
    delay: Annotated[int | None, typer.Option("--delay", help="Response delay in milliseconds.")] = None,
    fault: Annotated[str | None, typer.Option("--fault", help="Fault type: delay, timeout, reset.")] = None,
    times: Annotated[int | None, typer.Option("--times", help="Max number of hits before expiring.")] = None,
    ttl: Annotated[str, typer.Option("--ttl", help="Time-to-live (e.g. 10m, 30m, 0 for permanent).")] = config.DEFAULT_TTL,
    priority: Annotated[int, typer.Option("--priority", help="Higher priority matches first.")] = 0,
    name: Annotated[str | None, typer.Option("--name", help="Optional label for this rule.")] = None,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Optional group name for batch management.")] = None,
    disabled: Annotated[bool, typer.Option("--disabled", help="Create the rule in disabled state.")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full action/body in JSON output.")] = False,
):
    """Add a mock rule."""
    def _do():
        b = read_at(body) if body is not None else None
        bj = parse_json_arg(body_json, "--body-json") if body_json is not None else None
        mg = parse_json_arg(merge, "--merge") if merge is not None else None
        payload = build_rule(
            spec,
            body=b,
            body_json=bj,
            patch=patch,
            merge=mg,
            status=status_code,
            headers=parse_kv(header, ":", "--header"),
            delay_ms=delay,
            fault=fault,
            times=times,
            ttl=ttl,
            priority=priority,
            name=name,
            group=group,
            enabled=not disabled,
            match_query=parse_kv(match_query, "=", "--match-query"),
            match_header=parse_kv(match_header, ":", "--match-header"),
        )
        return _client().post("/api/v1/rules", payload, params={"compact": "1"} if not verbose else None)

    rule = _run(_do)
    out.emit(rule, lambda r: f"Created rule {r['id']} ({r['status']}): {r['match_spec']} -> {r['summary']}")


@mock_app.command("from-flow")
def mock_from_flow(
    flow_id: Annotated[str, typer.Argument(help="Existing flow ID to turn into a mock rule.")],
    patch: Annotated[list[str] | None, typer.Option("--patch", help="Patch expression(s) instead of full replace.")] = None,
    merge: Annotated[str | None, typer.Option("--merge", help="JSON Merge Patch object or @filepath.")] = None,
    status_code: Annotated[int | None, typer.Option("--status", help="Override HTTP status code.")] = None,
    delay: Annotated[int | None, typer.Option("--delay", help="Delay in ms.")] = None,
    times: Annotated[int | None, typer.Option("--times", help="Max hits.")] = None,
    ttl: Annotated[str, typer.Option("--ttl", help="TTL (e.g. 30m, 0 for permanent).")] = config.DEFAULT_TTL,
    priority: Annotated[int, typer.Option("--priority")] = 0,
    name: Annotated[str | None, typer.Option("--name")] = None,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Optional group name.")] = None,
    disabled: Annotated[bool, typer.Option("--disabled", help="Create in disabled state.")] = False,
    with_query: Annotated[bool, typer.Option("--with-query", help="Include query string in URL match.")] = False,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full action/body in JSON output.")] = False,
):
    """Create a mock rule based on an already captured flow."""
    def _do():
        payload: dict[str, Any] = {
            "patch": patch or [],
            "status": status_code,
            "delay_ms": delay,
            "times": times,
            "ttl": ttl,
            "priority": priority,
            "name": name,
            "group": group,
            "enabled": not disabled,
            "with_query": with_query,
        }
        if merge is not None:
            payload["merge"] = parse_json_arg(merge, "--merge")
        r = _client().post(f"/api/v1/rules/from-flow/{flow_id}", payload)
        return r if verbose else out.compact_rule(r)

    rule = _run(_do)
    out.emit(rule, lambda r: f"Created rule {r['id']} from {flow_id}: {r['match_spec']} -> {r['summary']}")


@mock_app.command("list")
def mock_list(
    status_filter: Annotated[str | None, typer.Option("--status", help="Filter: active, disabled, expired, exhausted.")] = None,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Filter by group name.")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full action/body in JSON output.")] = False,
):
    """List mock rules (compact summaries by default; use --verbose for full body)."""
    params = {"status": status_filter, "group": group, "compact": None if verbose else "1"}
    data = _run(lambda: _client().get("/api/v1/rules", params=params))
    out.emit(data, out.rules_table)


@mock_app.command("show")
def mock_show(rule_id: Annotated[str, typer.Argument(help="Rule ID, e.g. m1.")]):
    """Show full details (including action body) of a mock rule."""
    data = _run(lambda: _client().get(f"/api/v1/rules/{rule_id}"))
    out.emit(data)


@mock_app.command("rm")
def mock_rm(
    rule_ids: Annotated[list[str] | None, typer.Argument(help="One or more rule IDs to delete.")] = None,
    all_rules: Annotated[bool, typer.Option("--all", help="Delete all mock rules.")] = False,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Delete all rules in a group.")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full deleted rule in output.")] = False,
):
    """Delete one or more mock rules, a group, or all rules."""
    if all_rules or group:
        data = _run(lambda: _client().delete("/api/v1/rules", params={"group": group}))
        out.emit(data, lambda d: f"Deleted {d['deleted']} rules.")
        return
    if not rule_ids:
        out.fail(SpiderError("INVALID_ARGS", "provide rule ID(s), --group, or --all"))
    if len(rule_ids) == 1:
        r = _run(lambda: _client().delete(f"/api/v1/rules/{rule_ids[0]}"))
        data = r if verbose else out.compact_rule(r)
        out.emit(data, lambda d: f"Deleted rule {d['id']}.")
        return
    data = _run(lambda: _client().post("/api/v1/rules/batch", {"op": "delete", "ids": rule_ids}))
    out.emit(data, lambda d: f"Deleted {d['deleted']} rules: {', '.join(d['ids'])}.")


@mock_app.command("enable")
def mock_enable(
    rule_ids: Annotated[list[str] | None, typer.Argument(help="One or more rule IDs to enable.")] = None,
    all_rules: Annotated[bool, typer.Option("--all", help="Enable all mock rules.")] = False,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Enable all rules in a group.")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full rule body in output.")] = False,
):
    """Enable one or more mock rules, a group, or all rules."""
    if all_rules or group:
        data = _run(lambda: _client().post("/api/v1/rules/batch", {"op": "enable", "group": group}))
        out.emit(data, lambda d: f"Enabled {d['enabled']} rules.")
        return
    if not rule_ids:
        out.fail(SpiderError("INVALID_ARGS", "provide rule ID(s), --group, or --all"))
    if len(rule_ids) == 1:
        r = _run(lambda: _client().patch(f"/api/v1/rules/{rule_ids[0]}", {"enabled": True}))
        data = r if verbose else out.compact_rule(r)
        out.emit(data, lambda d: f"Enabled rule {d['id']} ({d['status']}).")
        return
    data = _run(lambda: _client().post("/api/v1/rules/batch", {"op": "enable", "ids": rule_ids}))
    out.emit(data, lambda d: f"Enabled {d['enabled']} rules: {', '.join(d['ids'])}.")


@mock_app.command("disable")
def mock_disable(
    rule_ids: Annotated[list[str] | None, typer.Argument(help="One or more rule IDs to disable.")] = None,
    all_rules: Annotated[bool, typer.Option("--all", help="Disable all mock rules.")] = False,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Disable all rules in a group.")] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Include full rule body in output.")] = False,
):
    """Disable one or more mock rules, a group, or all rules."""
    if all_rules or group:
        data = _run(lambda: _client().post("/api/v1/rules/batch", {"op": "disable", "group": group}))
        out.emit(data, lambda d: f"Disabled {d['disabled']} rules.")
        return
    if not rule_ids:
        out.fail(SpiderError("INVALID_ARGS", "provide rule ID(s), --group, or --all"))
    if len(rule_ids) == 1:
        r = _run(lambda: _client().patch(f"/api/v1/rules/{rule_ids[0]}", {"enabled": False}))
        data = r if verbose else out.compact_rule(r)
        out.emit(data, lambda d: f"Disabled rule {d['id']}.")
        return
    data = _run(lambda: _client().post("/api/v1/rules/batch", {"op": "disable", "ids": rule_ids}))
    out.emit(data, lambda d: f"Disabled {d['disabled']} rules: {', '.join(d['ids'])}.")


@mock_app.command("solo")
def mock_solo(
    rule_id: Annotated[str, typer.Argument(help="Rule ID to enable exclusively.")],
    all_rules: Annotated[
        bool, typer.Option("--all", help="Disable all other rules instead of only same group / same URL.")
    ] = False,
):
    """Enable a single rule and auto-disable competing rules (same group or URL, or --all)."""
    data = _run(lambda: _client().post(f"/api/v1/rules/{rule_id}/solo", {"all": all_rules}))
    out.emit(
        data,
        lambda d: f"Solo {d['rule']['id']} ({d['rule']['status']}); disabled {len(d['disabled'])} rule(s): {', '.join(d['disabled']) or '-'}",
    )


@mock_app.command("wait")
def mock_wait(
    rule_id: Annotated[str, typer.Argument(help="Rule ID to wait for, e.g. m1.")],
    timeout: Annotated[float, typer.Option("--timeout", "-t", help="Timeout in seconds.")] = 30.0,
    since: Annotated[str | None, typer.Option("--since", help="Also match recent flows from last duration.")] = None,
):
    """Block until a rule is hit by a request and return the matched flow (exit code 4 on timeout)."""
    payload = {"rule": rule_id, "timeout": timeout, "since": since}
    data = _run(lambda: _client().post("/api/v1/flows/wait", payload, timeout=timeout + 5))
    out.emit(
        data,
        lambda d: f"Hit {rule_id} -> {d['flow']['id']} {d['flow']['method']} {d['flow']['status']} ({d['flow']['ms']}ms) {d['flow']['url']}",
    )


@mock_app.command("hits")
def mock_hits(rule_id: Annotated[str, typer.Argument()]):
    """Show hit count and matched flow IDs for a rule."""
    data = _run(lambda: _client().get(f"/api/v1/rules/{rule_id}/hits"))
    out.emit(data, lambda d: f"{d['id']}: {d['hits']} hits ({d['status']}), flows: {', '.join(d['flows']) or '-'}")


@mock_app.command("load")
def mock_load(
    file: Annotated[Path, typer.Argument(help="YAML rules file (run `spider mock schema` to see the format).")],
    group: Annotated[str | None, typer.Option("--group", "-g", help="Default group for rules without one.")] = None,
    disabled: Annotated[bool, typer.Option("--disabled", help="Force all loaded rules to start disabled.")] = False,
):
    """Batch-load mock rules from a YAML file in a single API call.

    Run `spider mock schema` to view the YAML schema and working examples.
    """
    def _do():
        try:
            text = file.read_text()
        except OSError as e:
            raise SpiderError("INVALID_ARGS", f"cannot read {file}: {e}") from e
        items = rules_from_yaml(text, file.parent)
        if disabled:
            items = [{**r, "enabled": False} for r in items]
        res = _client().post("/api/v1/rules/batch", {"op": "create", "group": group, "source": "file", "rules": items})
        return {"loaded": res["created"], "items": res["items"]}

    data = _run(_do)
    out.emit(data, lambda d: f"Loaded {d['loaded']} rules from {file}.")


@mock_app.command("dump")
def mock_dump(
    output_file: Annotated[Path | None, typer.Option("-o", "--output", help="Write YAML to file.")] = None,
    group: Annotated[str | None, typer.Option("--group", "-g", help="Only dump rules in this group.")] = None,
):
    """Export current mock rules as YAML."""
    data = _run(lambda: _client().get("/api/v1/rules", params={"group": group}))
    doc = {"rules": [rule_to_yaml_obj(r) for r in data["items"]]}
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    if output_file:
        output_file.write_text(text)
        out.emit(
            {"exported": str(output_file), "count": len(doc["rules"])},
            lambda d: f"Exported {d['count']} rules to {d['exported']}",
        )
    else:
        print(text, end="")


@mock_app.command("schema")
def mock_schema():
    """Print the YAML rules schema/example and Control API batch endpoints."""
    info = {
        "yaml_example": YAML_SCHEMA_EXAMPLE,
        "api": {
            "base_url": "http://127.0.0.1:9999",
            "auth": "Authorization: Bearer <~/.spider/token>",
            "endpoints": [
                "GET  /api/v1/rules?group=&status=&compact=1",
                "POST /api/v1/rules?compact=1",
                "POST /api/v1/rules/batch  (op: create|enable|disable|delete)",
                "POST /api/v1/rules/{id}/solo  ({all: false})",
                "POST /api/v1/flows/wait  ({rule: 'm1', match: 'GET */foo', timeout: 10})",
            ],
        },
    }
    out.emit(info, lambda d: d["yaml_example"])


def _hoist_global_flags(argv: list[str]) -> list[str]:
    """Allow --json / --table anywhere on the command line (before or after subcommands)."""
    hoisted: list[str] = []
    rest: list[str] = []
    after_sep = False
    for tok in argv:
        if tok == "--":
            after_sep = True
            rest.append(tok)
        elif not after_sep and tok in ("--json", "--table"):
            hoisted.append(tok)
        else:
            rest.append(tok)
    return hoisted + rest


def main() -> None:
    if "--help" in sys.argv and "--json" in sys.argv:
        cmd = typer.main.get_command(app)
        print(json.dumps({"version": __version__, "cli": _help_schema(cmd)}, ensure_ascii=False, indent=2))
        return
    sys.argv = [sys.argv[0], *_hoist_global_flags(sys.argv[1:])]
    app()


if __name__ == "__main__":
    main()
