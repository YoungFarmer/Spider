# Spider

**English** | [简体中文](README.zh-CN.md)

**Agent-first programmable network interception & mock proxy with a built-in Web UI and Tauri 2 desktop app.**

Built as a single-process stack on `mitmproxy` + `Starlette` + `SQLite`, Spider lets AI Agents intercept and mock specific HTTP/HTTPS endpoints via **CLI / HTTP API / MCP** for automated API testing, while giving developers an out-of-the-box visual console to inspect live traffic, connect mobile devices, and manage mock rules.

---

## Key Features

- **HTTP / HTTPS Traffic Interception**: Local MITM proxy (default `:8888`), recording request/response metadata in SQLite with large bodies (>64KB) offloaded to disk.
- **Intent-Driven Mock Engine**:
  - 4 actions: `replace` (full response override), `patch` (jq-style JSON field updates / `del()` / RFC 7386 Merge Patch on live upstream responses), `error` (simulated HTTP/business errors), and `fault` (`delay` / `timeout` / `reset`).
  - Safe by default: `times` (max hit limit), `ttl` (auto-expiry, default `30m`), `priority`, and `--disabled` (create inactive).
  - Built for multi-case automated testing: `--group` rule grouping, `spider mock solo <id>` (exclusively enable one rule and disable competing rules in the same group/URL), `spider mock wait <id>` (block until hit instead of `sleep()`), and single-call YAML batch import/export.
- **Agent-First Ergonomics**:
  - Automatic JSON output when piped/invoked by agents; `--json` / `--table` work before or after any subcommand.
  - Compact summaries by default (never echoes 20KB+ mock payloads unless `--verbose` is passed) and 4KB default body truncation to protect context budgets.
  - Machine-readable discovery via `spider --help --json` and `spider mock schema`.
- **Built-in Web Console (`http://127.0.0.1:9999`) & Tauri 2 Desktop App (`Spider.app`)**:
  - **Flows**: Switch between **Structure** (Charles / IDE-style hierarchical host → path tree) and **Sequence** (chronological list); live green flash along the entire `host → folder → request` chain when new traffic arrives; multi-dimensional filtering, formatted JSON/Headers inspector, mock hit badges, and one-click **Mock This Request**.
  - **Mock Rules**: Origin badges (`cli` / `mcp` / `web` / `file`), group filtering, hit progress & remaining TTL, **Solo** button, multi-select bulk `Enable` / `Disable` / `Delete Selected`, and group-aware `Clear`.
  - **📱 Connect Phone Wizard**: Topbar toggles for **SysProxy** (macOS) and **LAN** (`127.0.0.1` ↔ `0.0.0.0` hot switch); isolated read-only LAN CA cert portal (`:9998`) with scannable QR code; automatic USB Android (ADB) detection with one-click cert push & USB reverse proxy.
  - **Desktop Shell (`desktop/`)**: Lightweight Tauri 2 app (~11MB) with menu bar tray icon; auto-starts the local daemon on launch, hides to tray on window close, and cleanly stops the daemon & disables system proxy on quit—sharing the exact same daemon with CLI and MCP.
- **Lightweight MCP Server (`spider-mcp`)**: stdio transport exposing flow inspection and mock management tools directly to MCP-compatible agents.

---

## Quick Start

### Option A: Download Desktop Installer (Zero Dependencies — Recommended)

Download the prebuilt installer from [**GitHub Releases**](https://github.com/YoungFarmer/Spider/releases/latest) — no Python, `uv`, or Rust required:

- **macOS (Apple Silicon)**: `Spider_1.0.0_aarch64.dmg`
- **Windows (x64)**: `Spider_1.0.0_x64-setup.exe`

> **macOS First Launch**: Since this open-source build is not yet notarized with an Apple Developer certificate, if macOS warns about an unidentified developer, run once:
> ```bash
> xattr -cr /Applications/Spider.app
> ```
> Then open `Spider.app`. It automatically launches the local proxy (`0.0.0.0:8888`) and control server (`:9999`), hides to the menu bar tray when closed, and cleans up the proxy + system proxy on **Quit Spider**. Press `Cmd + R` / `F5` inside the window to reload.

### Option B: Run from Source (CLI / MCP / Development)

Requires Python `3.11 – 3.13` and [`uv`](https://docs.astral.sh/uv/):

```bash
git clone https://github.com/YoungFarmer/Spider.git
cd Spider
uv sync
```

Optionally install `spider` and `spider-mcp` globally so agents can invoke them from any directory:

```bash
uv tool install -e .
```

Start the proxy and Web console:

```bash
# Proxy on 127.0.0.1:8888, Web UI & Control API on http://127.0.0.1:9999
uv run spider start --open
```

To build the standalone desktop app locally (requires Rust & Node.js):

```bash
uv run python scripts/build_sidecar.py
cd desktop && npm install && npx tauri build --bundles app
open src-tauri/target/release/bundle/macos/Spider.app
```

### Trust the Root CA Certificate (for HTTPS)

```bash
# Print CA cert path
uv run spider cert path

# Install and trust in macOS login keychain
uv run spider cert install

# Or test directly with curl
curl -x http://127.0.0.1:8888 --cacert ~/.spider/certs/mitmproxy-ca-cert.pem https://httpbin.org/get
```

---

## Proxy Configuration (Desktop & Mobile)

### Shell / Test Scripts
```bash
export HTTP_PROXY=http://127.0.0.1:8888
export HTTPS_PROXY=http://127.0.0.1:8888
```

### macOS System Proxy (Browsers / iOS Simulator)
```bash
uv run spider sysproxy on
uv run spider sysproxy off
```

### Physical Mobile Devices (iOS / Android)
Toggle **LAN** ON in the Web UI / `Spider.app` topbar and click **📱 Connect Phone**:
- **Over Wi-Fi**: Scan the QR code to open `http://<LAN_IP>:9998/` and download `spider-ca-cert.crt` (or visit `http://spider.cert` once proxied), then configure manual Wi-Fi proxy to `<LAN_IP>:8888`.
- **Android over USB (no LAN exposure)**: Connect via USB with debugging enabled and use the ADB section in **📱 Connect Phone** to click **Push Cert** and **USB Proxy ON** (`adb push` + `adb reverse`).
- *(Note: On iOS, also enable full trust under Settings → General → About → Certificate Trust Settings. On Android 7+, third-party apps ignore user CAs unless your debug build includes `<certificates src="user" />` in `network_security_config.xml`.)*

---

## CLI Cheat Sheet

> `--json` and `--table` can be placed either before or after subcommands (e.g. `spider status --json`).

```bash
# ── Lifecycle
spider start [--port 8888] [--ui-port 9999] [--listen-host 127.0.0.1] [--open]
spider stop
spider status --json

# ── Flow Inspection & Waiting
spider flows list [--host H] [--method M] [--path GLOB] [--status 2xx|500] [--mocked] [--limit 20] --json
spider flows show <flow_id> [--headers] [--body] [--path '.data.vip'] [--side req|resp|both] --json
spider flows watch [filters...]
spider flows wait --match 'POST */api/order' --timeout 15 --json
spider flows wait --rule m1 --timeout 15 --json
spider flows clear

# ── Mock Management
# 1. Replace response (with --group and --disabled for multi-case suites)
spider mock add 'POST */api/v1/order' --body-json '{"code":0,"order_id":"ord_123"}' \
  --group orderSuite --disabled --ttl 30m --json

# 2. Patch live JSON response without replacing untouched fields
spider mock add 'GET */api/v1/user/*' --patch '.data.vip = true' --patch 'del(.data.ads)' --times 1 --json

# 3. Simulate HTTP errors or network faults
spider mock add 'POST */api/v1/pay' --status 500 --body-json '{"msg":"mock error"}' --delay 500 --json
spider mock add 'GET */api/v1/slow' --fault delay --delay 2000 --json

# 4. Exclusively activate one rule & block until hit (no blind sleep)
spider mock solo m1 --json
spider mock wait m1 --timeout 10 --json

# 5. Generate a mock directly from a captured flow
spider mock from-flow f1 --patch '.data.balance = 999' --json

# 6. Bulk toggle, inspect, and clean up (compact output by default; pass --verbose for full body)
spider mock list [--group orderSuite] [--status active] --json
spider mock show m1 --json
spider mock hits m1 --json
spider mock enable m1 m2
spider mock disable --all
spider mock rm --group orderSuite

# 7. YAML batch import/export & schema reference
spider mock schema
spider mock load examples/rules.yaml --group demo --disabled --json
spider mock dump -o my-rules.yaml [--group demo]
```

---

## Using Spider with AI Agents

### Option 1: MCP Server (Recommended)
Add `spider-mcp` to your MCP client configuration:

```json
{
  "mcpServers": {
    "spider": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/Spider", "spider-mcp"]
    }
  }
}
```

Exposed tools: `spider_status`, `flows_list`, `flows_show`, `flows_wait`, `flows_clear`, `mock_add`, `mock_from_flow`, `mock_list`, `mock_solo`, `mock_wait`, `mock_hits`, `mock_toggle`, `mock_remove`.

### Option 2: CLI Self-Discovery
Point your agent to run:
- `spider --help --json` — full command & parameter schema
- `spider mock schema --json` — YAML rule template & REST batch endpoints

---

## Control HTTP API

Listens on `http://127.0.0.1:9999` with header `Authorization: Bearer <~/.spider/token>`:

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/v1/status` | Daemon status, ports, flow & active rule counts |
| `GET` | `/api/v1/flows` | Filtered flow list (`host`/`method`/`path`/`status`/`mocked`/`q`/`limit`) |
| `GET` | `/api/v1/flows/{id}` | Flow detail (`path` JSON extraction, `max_bytes` truncation) |
| `GET` | `/api/v1/flows/stream` | SSE stream for live flows and rule updates |
| `POST` | `/api/v1/flows/wait` | Block until a matching flow or specific `rule` hits |
| `DELETE` | `/api/v1/flows` | Clear all captured flows |
| `GET` | `/api/v1/rules` | List rules (`group`/`status`/`compact=1`) |
| `POST` | `/api/v1/rules` | Create a rule (`?compact=1`) |
| `POST` | `/api/v1/rules/batch` | Single-call bulk `create` / `enable` / `disable` / `delete` |
| `POST` | `/api/v1/rules/{id}/solo` | Enable one rule exclusively and disable competing rules |
| `PATCH` | `/api/v1/rules/{id}` | Update or toggle a rule |
| `DELETE` | `/api/v1/rules/{id}` | Delete a rule (`DELETE /api/v1/rules` clears by `group` or all) |
| `GET` | `/api/v1/setup` | LAN IP, sysproxy state, cert portal URL, and USB ADB devices |
| `GET` | `/api/v1/setup/qr` | SVG QR code for the mobile cert download portal |
| `POST` | `/api/v1/setup/sysproxy` | Toggle macOS system proxy (`{enabled: true\|false}`) |
| `POST` | `/api/v1/setup/lan` | Hot-switch proxy listen host (`127.0.0.1` ↔ `0.0.0.0`) |
| `POST` | `/api/v1/setup/adb/push-cert` | Push CA cert to a connected Android device via ADB |
| `POST` | `/api/v1/setup/adb/reverse` | Toggle Android USB reverse proxy via ADB |

---

## Storage & Rule Lifecycle

Runtime data is stored under `~/.spider/` (override with `SPIDER_HOME`):

```text
~/.spider/
  spider.db          # SQLite database (flows & rules tables, persists across restarts)
  bodies/            # Offloaded request/response bodies > 64KB
  certs/             # mitmproxy root CA certificate
  token              # Control API bearer token
  daemon.pid / .log  # Daemon PID and logs
```

Rules persist in `spider.db` across restarts, but default to a `30m` TTL (`--ttl 0` for permanent). Expired (`expired`) or hit-exhausted (`exhausted`) rules stop intercepting traffic while remaining inspectable for debugging.

---

## Project Structure & Development

```text
Spider/
  docs/DESIGN.md          # Design document
  examples/rules.yaml     # Sample YAML mock rules
  desktop/                # Tauri 2 desktop shell (Rust tray + daemon lifecycle)
  src/spider/
    daemon/               # mitmproxy addon, rule engine, JSON patch, SQLite, Control API, setup helpers
    cli/                  # Typer CLI & HTTP API client
    mcp/                  # stdio MCP server
    sysproxy/             # macOS system proxy helper
    static/               # Built-in Web UI (Structure tree, rule multi-select, phone wizard)
  tests/
    unit/                 # Patch & rule engine unit tests
    e2e/                  # Local upstream + daemon + CLI + Web UI end-to-end tests
```

Run tests and linter:

```bash
uv run pytest -v
uv run ruff check src tests
```
