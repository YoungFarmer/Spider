"""SQLite persistence for flows and rules."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .. import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS flows (
  seq           INTEGER PRIMARY KEY,
  id            TEXT UNIQUE NOT NULL,
  ts_start      REAL NOT NULL,
  ts_end        REAL,
  method        TEXT,
  scheme        TEXT,
  host          TEXT,
  port          INTEGER,
  path          TEXT,
  query         TEXT,
  http_version  TEXT,
  req_headers   TEXT,
  req_body      BLOB,
  req_body_file TEXT,
  req_size      INTEGER DEFAULT 0,
  status        INTEGER,
  resp_headers  TEXT,
  resp_body     BLOB,
  resp_body_file TEXT,
  resp_size     INTEGER DEFAULT 0,
  content_type  TEXT,
  duration_ms   REAL,
  error         TEXT,
  mocked_by     TEXT
);
CREATE INDEX IF NOT EXISTS idx_flows_ts ON flows(ts_start DESC);
CREATE INDEX IF NOT EXISTS idx_flows_host_path ON flows(host, path);
CREATE INDEX IF NOT EXISTS idx_flows_mocked ON flows(mocked_by);

CREATE TABLE IF NOT EXISTS rules (
  seq         INTEGER PRIMARY KEY,
  id          TEXT UNIQUE NOT NULL,
  name        TEXT,
  rule_group  TEXT,
  priority    INTEGER DEFAULT 0,
  match       TEXT NOT NULL,
  action      TEXT NOT NULL,
  times       INTEGER,
  hits        INTEGER DEFAULT 0,
  expires_at  REAL,
  enabled     INTEGER DEFAULT 1,
  source      TEXT DEFAULT 'cli',
  created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""

SUMMARY_COLS = (
    "id, ts_start, ts_end, method, scheme, host, port, path, query, status, "
    "req_size, resp_size, content_type, duration_ms, error, mocked_by"
)


class Store:
    def __init__(self, path: Path | None = None, bodies: Path | None = None):
        self.path = path or config.db_path()
        self.bodies = bodies or config.bodies_dir()
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self._flow_seq = self._load_seq("flow_seq", "flows")
        self._rule_seq = self._load_seq("rule_seq", "rules")

    def _migrate(self) -> None:
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(rules)").fetchall()}
        if "rule_group" not in cols:
            self.conn.execute("ALTER TABLE rules ADD COLUMN rule_group TEXT")

    # ---------- sequences ----------
    def _load_seq(self, key: str, table: str) -> int:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        stored = int(row[0]) if row else 0
        mx = self.conn.execute(f"SELECT COALESCE(MAX(seq), 0) FROM {table}").fetchone()[0]
        return max(stored, mx)

    def _next(self, key: str) -> int:
        attr = "_flow_seq" if key == "flow_seq" else "_rule_seq"
        val = getattr(self, attr) + 1
        setattr(self, attr, val)
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(val)))
        return val

    def next_flow_id(self) -> tuple[int, str]:
        with self.lock:
            n = self._next("flow_seq")
        return n, f"f{n}"

    def next_rule_id(self) -> tuple[int, str]:
        with self.lock:
            n = self._next("rule_seq")
        return n, f"m{n}"

    # ---------- bodies ----------
    def _store_body(self, flow_id: str, side: str, body: bytes | None) -> tuple[bytes | None, str | None]:
        if not body:
            return None, None
        if len(body) <= config.INLINE_BODY_LIMIT:
            return body, None
        p = self.bodies / f"{flow_id}.{side}"
        p.write_bytes(body)
        return None, str(p)

    def read_body(self, row: sqlite3.Row | dict, side: str) -> bytes:
        inline = row[f"{side}_body"]
        if inline is not None:
            return bytes(inline)
        f = row[f"{side}_body_file"]
        if f:
            try:
                return Path(f).read_bytes()
            except OSError:
                return b""
        return b""

    # ---------- flows ----------
    def insert_flow(self, rec: dict[str, Any]) -> None:
        seq = rec.pop("seq")
        req_body, req_file = self._store_body(rec["id"], "req", rec.pop("req_body_bytes", None))
        resp_body, resp_file = self._store_body(rec["id"], "resp", rec.pop("resp_body_bytes", None))
        rec.update(
            seq=seq,
            req_body=req_body,
            req_body_file=req_file,
            resp_body=resp_body,
            resp_body_file=resp_file,
            req_headers=json.dumps(rec.get("req_headers") or []),
            resp_headers=json.dumps(rec.get("resp_headers") or []) if rec.get("resp_headers") is not None else None,
        )
        cols = ", ".join(rec.keys())
        qs = ", ".join("?" for _ in rec)
        with self.lock:
            self.conn.execute(f"INSERT INTO flows ({cols}) VALUES ({qs})", tuple(rec.values()))

    def get_flow(self, flow_id: str) -> sqlite3.Row | None:
        with self.lock:
            return self.conn.execute("SELECT * FROM flows WHERE id=?", (flow_id,)).fetchone()

    def get_flow_summary(self, flow_id: str) -> dict | None:
        with self.lock:
            row = self.conn.execute(f"SELECT {SUMMARY_COLS} FROM flows WHERE id=?", (flow_id,)).fetchone()
        return dict(row) if row else None

    def query_flows(
        self,
        where: list[str],
        params: list[Any],
        limit: int = 20,
        offset: int = 0,
        order: str = "DESC",
    ) -> tuple[int, list[dict]]:
        w = (" WHERE " + " AND ".join(where)) if where else ""
        with self.lock:
            total = self.conn.execute(f"SELECT COUNT(*) FROM flows{w}", params).fetchone()[0]
            rows = self.conn.execute(
                f"SELECT {SUMMARY_COLS} FROM flows{w} ORDER BY seq {order} LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
        return total, [dict(r) for r in rows]

    def clear_flows(self) -> int:
        with self.lock:
            n = self.conn.execute("SELECT COUNT(*) FROM flows").fetchone()[0]
            self.conn.execute("DELETE FROM flows")
        for p in self.bodies.glob("f*.*"):
            try:
                p.unlink()
            except OSError:
                pass
        return n

    def count_flows(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM flows").fetchone()[0]

    def flows_for_rule(self, rule_id: str, limit: int = 50) -> list[str]:
        with self.lock:
            rows = self.conn.execute(
                "SELECT id FROM flows WHERE mocked_by=? ORDER BY seq DESC LIMIT ?", (rule_id, limit)
            ).fetchall()
        return [r[0] for r in rows]

    # ---------- rules ----------
    def load_rules(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT * FROM rules ORDER BY seq").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["group"] = d.pop("rule_group", None)
            d["match"] = json.loads(d["match"])
            d["action"] = json.loads(d["action"])
            d["enabled"] = bool(d["enabled"])
            out.append(d)
        return out

    def save_rule(self, rule: dict) -> None:
        row = dict(rule)
        row["rule_group"] = row.pop("group", None)
        row["match"] = json.dumps(row["match"])
        row["action"] = json.dumps(row["action"])
        row["enabled"] = int(bool(row["enabled"]))
        cols = ", ".join(row.keys())
        qs = ", ".join("?" for _ in row)
        with self.lock:
            self.conn.execute(f"INSERT OR REPLACE INTO rules ({cols}) VALUES ({qs})", tuple(row.values()))

    def update_hits(self, rule_id: str, hits: int) -> None:
        with self.lock:
            self.conn.execute("UPDATE rules SET hits=? WHERE id=?", (hits, rule_id))

    def delete_rule(self, rule_id: str) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM rules WHERE id=?", (rule_id,))

    def delete_all_rules(self) -> None:
        with self.lock:
            self.conn.execute("DELETE FROM rules")

    def close(self) -> None:
        with self.lock:
            self.conn.close()


def now() -> float:
    return time.time()
