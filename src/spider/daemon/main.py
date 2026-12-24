"""Daemon entry: mitmproxy + control API in one asyncio loop."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys

import uvicorn
from mitmproxy.options import Options
from mitmproxy.tools.dump import DumpMaster

from .. import config
from .addon import SpiderAddon
from .api import AppState, create_app
from .common import EventBus
from .rules import RuleEngine
from .setup import create_cert_portal_app
from .store import Store

log = logging.getLogger("spider")


async def run(args: argparse.Namespace) -> None:
    loop = asyncio.get_running_loop()
    bus = EventBus()
    bus.bind(loop)
    store = Store()
    engine = RuleEngine(store, on_change=lambda kind, rule: bus.publish("rule", {"kind": kind, "rule": rule}))
    token = config.get_or_create_token()

    opts = Options(
        listen_host=args.listen_host,
        listen_port=args.port,
        confdir=str(config.certs_dir()),
    )
    master = DumpMaster(opts, loop=loop, with_termlog=False, with_dumper=False)
    master.options.update(ssl_insecure=args.ssl_insecure, connection_strategy="lazy")
    master.addons.add(SpiderAddon(store, engine, bus))

    cert_port = args.cert_port
    if cert_port is None:
        cert_port = config.DEFAULT_CERT_PORT if args.api_port == config.DEFAULT_API_PORT else 0

    def switch_lan(enabled: bool) -> str:
        host = "0.0.0.0" if enabled else "127.0.0.1"
        master.options.update(listen_host=host)
        state.proxy_host = host
        return host

    state = AppState(
        store=store,
        engine=engine,
        bus=bus,
        token=token,
        proxy_host=args.listen_host,
        proxy_port=args.port,
        api_host=config.DEFAULT_HOST,
        api_port=args.api_port,
        cert_port=cert_port,
        set_lan_enabled=switch_lan,
    )
    app = create_app(state)
    server = uvicorn.Server(
        uvicorn.Config(app, host=config.DEFAULT_HOST, port=args.api_port, log_level="warning", lifespan="off")
    )

    cert_server = None
    cert_task = None
    if cert_port:
        cert_app = create_cert_portal_app(args.port)
        cert_server = uvicorn.Server(
            uvicorn.Config(cert_app, host="0.0.0.0", port=cert_port, log_level="warning", lifespan="off")
        )

    stopping = False

    def stop(*_):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        server.should_exit = True
        if cert_server is not None:
            cert_server.should_exit = True
        loop.call_soon_threadsafe(master.shutdown)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    master_task = asyncio.create_task(master.run())
    await asyncio.sleep(0.3)
    if master_task.done():
        exc = master_task.exception()
        raise SystemExit(f"proxy failed to start on {args.listen_host}:{args.port}: {exc}")

    if cert_server is not None:
        async def _serve_cert():
            try:
                await cert_server.serve()
            except BaseException as exc:  # noqa: BLE001
                log.warning("phone cert portal on :%s unavailable: %s", cert_port, exc)

        cert_task = asyncio.create_task(_serve_cert())

    config.pid_path().write_text(str(os.getpid()))
    config.runtime_path().write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "proxy_host": args.listen_host,
                "proxy_port": args.port,
                "api_port": args.api_port,
            }
        )
    )
    log.info("spider proxy on %s:%s, ui/api on http://127.0.0.1:%s", args.listen_host, args.port, args.api_port)
    if args.listen_host not in ("127.0.0.1", "localhost", "::1"):
        log.warning("proxy port is exposed on %s; anyone on the network can use it", args.listen_host)
    try:
        await server.serve()
        if not server.started:
            raise SystemExit(f"control API failed to start on 127.0.0.1:{args.api_port}")
    finally:
        stop()
        if cert_task is not None:
            try:
                await asyncio.wait_for(cert_task, timeout=2)
            except (TimeoutError, Exception):
                pass
        try:
            await asyncio.wait_for(master_task, timeout=5)
        except (TimeoutError, Exception):
            pass
        store.close()
        for p in (config.pid_path(), config.runtime_path()):
            try:
                if p.exists() and (p != config.pid_path() or p.read_text().strip() == str(os.getpid())):
                    p.unlink()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="spider-daemon")
    ap.add_argument("--port", type=int, default=config.DEFAULT_PROXY_PORT)
    ap.add_argument("--api-port", type=int, default=config.DEFAULT_API_PORT)
    ap.add_argument("--cert-port", type=int, default=None)
    ap.add_argument("--listen-host", default=config.DEFAULT_HOST)
    ap.add_argument("--ssl-insecure", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    logging.getLogger("mitmproxy.proxy.server").setLevel(logging.WARNING)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
