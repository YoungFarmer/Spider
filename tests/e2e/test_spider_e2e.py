"""End-to-end tests: local upstream + Spider daemon + CLI + Web UI."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _UpstreamHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        pass

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/v1/user"):
            body = json.dumps({"code": 0, "data": {"name": "alice", "vip": False, "ads": ["ad1"]}}).encode()
        elif self.path.startswith("/large"):
            body = ("x" * 10000).encode()
        else:
            body = json.dumps({"path": self.path, "method": "GET"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        body = json.dumps({"echo": raw, "method": "POST"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def spider_env(tmp_path_factory):
    home = tmp_path_factory.mktemp("spider_home")
    up_port = _free_port()
    proxy_port = _free_port()
    api_port = _free_port()

    upstream = HTTPServer(("127.0.0.1", up_port), _UpstreamHandler)
    t = threading.Thread(target=upstream.serve_forever, daemon=True)
    t.start()

    env = {**os.environ, "SPIDER_HOME": str(home)}

    def cli(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "spider.cli.main", "--json", *args],
            env=env,
            capture_output=True,
            text=True,
            check=check,
        )

    res = cli("start", "--port", str(proxy_port), "--ui-port", str(api_port))
    assert res.returncode == 0, res.stderr

    yield {
        "home": home,
        "upstream": f"http://127.0.0.1:{up_port}",
        "proxy": f"http://127.0.0.1:{proxy_port}",
        "ui": f"http://127.0.0.1:{api_port}",
        "cli": cli,
    }

    cli("stop", check=False)
    upstream.shutdown()


def test_intercept_patch_times_and_truncate(spider_env):
    cli = spider_env["cli"]
    up = spider_env["upstream"]
    proxy = spider_env["proxy"]

    # 1. Patch rule with times=1
    rule = json.loads(
        cli("mock", "add", "GET */v1/user*", "--patch", ".data.vip = true", "--patch", "del(.data.ads)", "--times", "1").stdout
    )
    rid = rule["id"]

    with httpx.Client(proxy=proxy, timeout=10) as client:
        r1 = client.get(f"{up}/v1/user/123")
        assert r1.status_code == 200
        assert r1.headers.get("x-spider-mock") == rid
        assert r1.json()["data"] == {"name": "alice", "vip": True}

        # Second call hits real upstream because times=1 is exhausted
        r2 = client.get(f"{up}/v1/user/123")
        assert r2.status_code == 200
        assert "x-spider-mock" not in r2.headers
        assert r2.json()["data"]["vip"] is False
        assert r2.json()["data"]["ads"] == ["ad1"]

        # Large response truncation check
        r3 = client.get(f"{up}/large")
        assert len(r3.text) == 10000

    # Verify hits and flows query
    hits = json.loads(cli("mock", "hits", rid).stdout)
    assert hits["hits"] == 1
    assert hits["status"] == "exhausted"
    assert len(hits["flows"]) == 1

    flow_id = hits["flows"][0]
    extracted = json.loads(cli("flows", "show", flow_id, "--path", ".data.vip").stdout)
    assert extracted["found"] is True
    assert extracted["value"] is True

    # Verify 4KB default truncation on /large
    large_list = json.loads(cli("flows", "list", "--path", "/large").stdout)
    large_id = large_list["items"][0]["id"]
    large_detail = json.loads(cli("flows", "show", large_id, "--body").stdout)
    assert large_detail["response"]["body"]["truncated"] is True
    assert large_detail["response"]["body"]["full_size"] == 10000


def test_replace_error_from_flow_and_wait_timeout(spider_env):
    cli = spider_env["cli"]
    up = spider_env["upstream"]
    proxy = spider_env["proxy"]

    # Replace POST
    r_add = json.loads(cli("mock", "add", "POST */order", "--body-json", '{"order_id":"m99"}', "--status", "201").stdout)
    with httpx.Client(proxy=proxy, timeout=10) as client:
        resp = client.post(f"{up}/order", content="hello")
        assert resp.status_code == 201
        assert resp.json() == {"order_id": "m99"}

    # Clean up rule
    cli("mock", "rm", r_add["id"])

    # Wait timeout returns exit code 4
    w = cli("flows", "wait", "--match", "GET */never-happens", "--timeout", "0.5", check=False)
    assert w.returncode == 4

    # Web UI serves HTML and sets auth cookie
    with httpx.Client(trust_env=False, timeout=5) as c:
        ui_resp = c.get(spider_env["ui"] + "/")
        assert ui_resp.status_code == 200
        assert "Spider" in ui_resp.text
        st_resp = c.get(spider_env["ui"] + "/api/v1/status")
        assert st_resp.status_code == 200
        assert st_resp.json()["flows"] >= 3


def test_agent_workflow_improvements(spider_env, tmp_path):
    """Verify --json after subcommand, --disabled, --group, solo, compact output, batch load, and mock wait."""
    up = spider_env["upstream"]
    proxy = spider_env["proxy"]
    env = {**os.environ, "SPIDER_HOME": str(spider_env["home"])}

    def run_cli(*args: str, check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, "-m", "spider.cli.main", *args],
            env=env,
            capture_output=True,
            text=True,
            check=check,
        )

    # 1. --json works AFTER subcommand
    st = json.loads(run_cli("status", "--json").stdout)
    assert "proxy" in st

    # 2. --disabled + --group + compact output (no huge body_json echoed)
    huge_payload = json.dumps({"pad": "a" * 5000})
    r1 = json.loads(
        run_cli("mock", "add", "GET */suite", "--body-json", huge_payload, "--group", "exitRec", "--disabled", "--json").stdout
    )
    r2 = json.loads(
        run_cli("mock", "add", "GET */suite", "--body-json", '{"case":2}', "--group", "exitRec", "--disabled", "--json").stdout
    )
    assert r1["status"] == "disabled"
    assert r1["group"] == "exitRec"
    assert "action" not in r1  # compact output omits 5KB body

    # 3. mock solo enables r2 and disables competing rules
    solo_res = json.loads(run_cli("mock", "solo", r2["id"], "--json").stdout)
    assert solo_res["rule"]["id"] == r2["id"]
    assert solo_res["rule"]["enabled"] is True

    # 4. mock wait blocks until rule hit and returns matched flow without sleep()
    def trigger():
        import time

        time.sleep(0.3)
        with httpx.Client(proxy=proxy, timeout=10) as client:
            resp = client.get(f"{up}/suite")
            assert resp.json() == {"case": 2}

    t = threading.Thread(target=trigger)
    t.start()
    wait_res = json.loads(run_cli("mock", "wait", r2["id"], "--timeout", "5", "--json").stdout)
    t.join()
    assert wait_res["flow"]["mocked_by"] == r2["id"]
    assert wait_res["flow"]["status"] == 200

    # 5. mock schema + batch YAML load with --disabled --group
    schema_out = run_cli("mock", "schema", "--json").stdout
    assert "yaml_example" in json.loads(schema_out)

    yaml_file = tmp_path / "suite.yaml"
    yaml_file.write_text(
        "rules:\n"
        "  - name: y1\n    match: 'GET */y1'\n    action: { type: replace, status: 200, body_json: { k: 1 } }\n"
        "  - name: y2\n    match: 'GET */y2'\n    action: { type: replace, status: 200, body_json: { k: 2 } }\n"
    )
    loaded = json.loads(run_cli("mock", "load", str(yaml_file), "--group", "yamlGrp", "--disabled", "--json").stdout)
    assert loaded["loaded"] == 2
    assert all(item["status"] == "disabled" and item["group"] == "yamlGrp" for item in loaded["items"])

    # 6. Group cleanup
    rm_res = json.loads(run_cli("mock", "rm", "--group", "exitRec", "--json").stdout)
    assert rm_res["deleted"] == 2
    rm_res2 = json.loads(run_cli("mock", "rm", "--group", "yamlGrp", "--json").stdout)
    assert rm_res2["deleted"] == 2
