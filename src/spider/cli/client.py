"""HTTP client for the Spider control API (used by CLI and MCP)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from typing import Any

import httpx

from .. import config


class SpiderError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.status = status

    def to_dict(self) -> dict:
        e: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            e["hint"] = self.hint
        return {"error": e}


def base_url() -> str:
    if os.environ.get("SPIDER_API_URL"):
        return os.environ["SPIDER_API_URL"].rstrip("/")
    rt = config.read_runtime() or {}
    port = rt.get("api_port") or int(os.environ.get("SPIDER_API_PORT", config.DEFAULT_API_PORT))
    return f"http://127.0.0.1:{port}"


class Client:
    def __init__(self, url: str | None = None, token: str | None = None, client_name: str = "cli"):
        self.url = url or base_url()
        self.token = token or os.environ.get("SPIDER_TOKEN") or config.read_token() or ""
        self.headers = {"X-Spider-Client": client_name}
        if self.token:
            self.headers["Authorization"] = f"Bearer {self.token}"

    def _raise(self, r: httpx.Response) -> None:
        try:
            data = r.json()
            e = data.get("error") or {}
        except ValueError:
            e = {}
        raise SpiderError(e.get("code") or f"HTTP_{r.status_code}", e.get("message") or r.text[:200], e.get("hint"),
                          r.status_code)

    def request(self, method: str, path: str, *, params: dict | None = None, json_body: Any = None,
                timeout: float = 15) -> Any:
        params = {k: v for k, v in (params or {}).items() if v not in (None, "", False)}
        try:
            with httpx.Client(trust_env=False, timeout=timeout) as http:
                r = http.request(method, self.url + path, params=params, json=json_body, headers=self.headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise SpiderError("DAEMON_NOT_RUNNING", f"cannot connect to spider at {self.url}",
                              "run `spider start`") from e
        if r.status_code >= 400:
            self._raise(r)
        return r.json()

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("POST", path, json_body=body if body is not None else {}, **kw)

    def patch(self, path: str, body: Any, **kw) -> Any:
        return self.request("PATCH", path, json_body=body, **kw)

    def delete(self, path: str, **kw) -> Any:
        return self.request("DELETE", path, **kw)

    def stream(self, path: str, params: dict | None = None) -> Iterator[tuple[str, Any]]:
        params = {k: v for k, v in (params or {}).items() if v not in (None, "", False)}
        try:
            with httpx.Client(trust_env=False, timeout=httpx.Timeout(10, read=None)) as http:
                with http.stream("GET", self.url + path, params=params, headers=self.headers) as r:
                    if r.status_code >= 400:
                        r.read()
                        self._raise(r)
                    event = "message"
                    for line in r.iter_lines():
                        if line.startswith("event:"):
                            event = line[6:].strip()
                        elif line.startswith("data:"):
                            yield event, json.loads(line[5:].strip())
                            event = "message"
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise SpiderError("DAEMON_NOT_RUNNING", f"cannot connect to spider at {self.url}",
                              "run `spider start`") from e
