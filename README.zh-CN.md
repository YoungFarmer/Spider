# Spider

[English](README.md) | **简体中文**

**面向 AI Agent 的可编程网络拦截与 Mock 代理（内置可视化 Web 控制台与 Tauri 2 桌面客户端）。**

Spider 基于 `mitmproxy` + `Starlette` + `SQLite` 单进程构建，让 AI Agent 能够通过 **CLI / HTTP API / MCP** 精准拦截并 Mock 指定接口以完成自动化联调与测试，同时为开发者提供开箱即用的本地可视化控制台，实时观测流量、一键连手机与管理 Mock 规则。

---

## 核心特性

- **HTTP / HTTPS 请求拦截**：本地 MITM 代理（默认 `:8888`），自动记录请求/响应元数据至 SQLite，大响应体（>64KB）自动落盘。
- **意图化 Mock 引擎**：
  - 4 种动作：`replace`（整体替换）、`patch`（在真实 JSON 响应上打补丁/删除字段/Merge Patch）、`error`（模拟业务或服务端报错）、`fault`（延迟 / 超时 / 断连）。
  - 安全可控：支持 `times`（命中次数上限）、`ttl`（自动过期，默认 `30m`）、`priority`（优先级）与 `--disabled`（创建即禁用）。
  - 面向多场景自动化联调：支持 `--group` 分组管理、`spider mock solo <id>` 独占切换同组/同接口规则、`spider mock wait <id>` 阻塞等待命中（替代 `sleep`）、YAML 批量导入导出。
- **Agent 优先设计**：
  - 非终端环境默认 JSON 输出，`--json` / `--table` 放在子命令前后均可。
  - 默认精简返回（不回显大 `body_json`），响应体默认 4KB 截断并标注完整大小，避免撑爆上下文。
  - 支持 `spider --help --json` 能力自发现与 `spider mock schema` 查看 YAML/API 契约。
- **内置可视化 Web 页面（`http://127.0.0.1:9999`）与 Tauri 2 桌面客户端（`Spider.app`）**：
  - **Flows**：支持 **Structure（树形分层归类，类 Charles / IDE 文件树）** 与 **Sequence（时间线）** 双视图切换；新请求到达时沿「域名 → 目录 → 请求行」整条链路实时高亮提示；支持多维筛选、Headers/JSON 详情、Mock 命中高亮与一键 **Mock This Request**。
  - **Mock Rules**：来源标识（`cli`/`mcp`/`web`/`file`）、分组筛选、命中进度与剩余 TTL、**Solo** 独占切换、多选批量启停/删除、按组或全量 **Clear**。
  - **📱 Connect Phone 开箱即用向导**：顶栏一键开关 **SysProxy** 与 **LAN 局域网监听（热切换 `0.0.0.0`）**；内置只读局域网证书下载页（`:9998`）与实时二维码扫码下证书；自动检测 USB Android（ADB）设备并支持一键推送证书与开启/关闭 USB 反向代理。
  - **桌面客户端（`desktop/`）**：基于 Tauri 2（~11MB 轻量外壳），双击打开自动拉起代理、常驻菜单栏托盘、退出自动清理进程并恢复系统代理，同时与 CLI / MCP 共用同一个守护进程。
- **轻量 MCP Server（`spider-mcp`）**：基于 stdio，直接对接支持 MCP 的 Agent 客户端。

---

## 快速开始

### 方式 A：直接下载桌面安装包（零依赖，开箱即用，推荐）

前往 [**GitHub Releases**](https://github.com/YoungFarmer/Spider/releases/latest) 直接下载对应平台安装包，**无需安装 Python / `uv` / Rust**：

- **macOS (Apple Silicon)**：`Spider_1.0.0_aarch64.dmg`
- **Windows (x64)**：`Spider_1.0.0_x64-setup.exe`

> **macOS 首次打开提示**：由于当前开源版本尚未使用 Apple Developer 证书公证，如系统提示“无法验证开发者”或“文件已损坏”，在终端执行一次即可：
> ```bash
> xattr -cr /Applications/Spider.app
> ```
> 打开 `Spider.app` 后会自动拉起本地代理（`0.0.0.0:8888`）与控制面板（`:9999`）；关闭窗口会最小化到右上角托盘，点托盘菜单 **Quit Spider** 退出时会自动停止代理并恢复 macOS 系统代理。窗口内支持 `Cmd + R` / `F5` 刷新。

### 方式 B：从源码运行（CLI / MCP / 开发调试）

需要 Python `3.11 ~ 3.13` 与 [`uv`](https://docs.astral.sh/uv/)：

```bash
git clone https://github.com/YoungFarmer/Spider.git
cd Spider
uv sync
```

如需全局直接使用 `spider` 与 `spider-mcp` 命令（推荐，方便 Agent 在任意目录调用）：

```bash
uv tool install -e .
```

启动代理与 Web 控制台：

```bash
# 默认代理端口 8888，Web UI & 控制 API 端口 9999
uv run spider start --open
```

如需在本地自行构建完整独立版桌面客户端（需 Rust 与 Node.js）：

```bash
uv run python scripts/build_sidecar.py
cd desktop && npm install && npx tauri build --bundles app
open src-tauri/target/release/bundle/macos/Spider.app
```

### 信任 HTTPS 根证书

拦截 HTTPS 流量需要信任 Spider 生成的根 CA 证书：

```bash
# 查看证书路径
uv run spider cert path

# macOS 一键安装并信任到登录钥匙串
uv run spider cert install

# 或在 curl 中直接指定证书验证
curl -x http://127.0.0.1:8888 --cacert ~/.spider/certs/mitmproxy-ca-cert.pem https://httpbin.org/get
```

---

## 配置代理（本机与手机真机）

### 本机命令行 / 测试脚本
```bash
export HTTP_PROXY=http://127.0.0.1:8888
export HTTPS_PROXY=http://127.0.0.1:8888
```

### macOS 系统代理（浏览器 / iOS 模拟器）
```bash
uv run spider sysproxy on
uv run spider sysproxy off
```

### 手机真机代理（Android / iOS）
最简单的方式是在 Web UI / `Spider.app` 顶栏打开 **LAN** 开关并点击 **📱 Connect Phone**：
- **无线 Wi-Fi 方式**：手机直接扫描弹窗里的二维码访问 `http://<电脑局域网IP>:9998/` 下载 `.crt` 证书（或配好代理后访问 `http://spider.cert`），然后在手机 Wi-Fi 详情将代理设为手动并填入 `<电脑局域网IP>:8888`。
- **Android USB 方式（无需暴露局域网）**：插上 USB 并开启调试，在 **📱 Connect Phone** 弹窗的 ADB 设备栏直接点 **推送证书** 与 **USB 代理 ON**（自动执行 `adb push` 与 `adb reverse`）。
- *(注：iOS 装完描述文件后需在「设置 → 通用 → 关于本机 → 证书信任设置」开启完全信任；Android 7.0+ 普通第三方 App 默认不信任用户 CA，需在自有 Debug 包的 `network_security_config.xml` 中允许 `<certificates src="user" />`。)*

---

## CLI 常用命令

> `--json` / `--table` 可放在子命令前或后（例如 `spider status --json` 与 `spider --json status` 等效）。

```bash
# ── 生命周期
spider start [--port 8888] [--ui-port 9999] [--listen-host 127.0.0.1] [--open]
spider stop
spider status --json

# ── 流量查询与等待
spider flows list [--host H] [--method M] [--path GLOB] [--status 2xx|500] [--mocked] [--limit 20] --json
spider flows show <flow_id> [--headers] [--body] [--path '.data.vip'] [--side req|resp|both] --json
spider flows watch [filters...]
spider flows wait --match 'POST */api/order' --timeout 15 --json
spider flows wait --rule m1 --timeout 15 --json
spider flows clear

# ── Mock 规则管理
# 1. 整体替换响应（支持 --group 分组、--disabled 创建即禁用）
spider mock add 'POST */api/v1/order' --body-json '{"code":0,"order_id":"ord_123"}' \
  --group orderSuite --disabled --ttl 30m --json

# 2. 在真实 JSON 响应上打补丁（不破坏其它真实字段）
spider mock add 'GET */api/v1/user/*' --patch '.data.vip = true' --patch 'del(.data.ads)' --times 1 --json

# 3. 模拟错误或网络故障
spider mock add 'POST */api/v1/pay' --status 500 --body-json '{"msg":"mock error"}' --delay 500 --json
spider mock add 'GET */api/v1/slow' --fault delay --delay 2000 --json

# 4. 独占切换同组/同接口规则 & 阻塞等待命中（告别盲等 sleep）
spider mock solo m1 --json
spider mock wait m1 --timeout 10 --json

# 5. 从已有流量一键生成 Mock
spider mock from-flow f1 --patch '.data.balance = 999' --json

# 6. 批量启停、查询、清理（默认精简输出，加 --verbose 返回完整 body）
spider mock list [--group orderSuite] [--status active] --json
spider mock show m1 --json
spider mock hits m1 --json
spider mock enable m1 m2
spider mock disable --all
spider mock rm --group orderSuite

# 7. YAML 批量导入导出 & 查看格式模板
spider mock schema
spider mock load examples/rules.yaml --group demo --disabled --json
spider mock dump -o my-rules.yaml [--group demo]
```

---

## 让 AI Agent 使用 Spider

### 方式 1：MCP Server 接入（推荐）
在支持 MCP 的 Agent 客户端中添加：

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

暴露工具：`spider_status`、`flows_list`、`flows_show`、`flows_wait`、`flows_clear`、`mock_add`、`mock_from_flow`、`mock_list`、`mock_solo`、`mock_wait`、`mock_hits`、`mock_toggle`、`mock_remove`。

### 方式 2：CLI 自发现
在对话中告知 Agent 先运行：
- `spider --help --json`（获取完整命令与参数定义）
- `spider mock schema --json`（获取 YAML 规则模板与 REST 批量接口契约）

---

## 控制 HTTP API 速查

默认监听 `http://127.0.0.1:9999`，请求头携带 `Authorization: Bearer <~/.spider/token>`：

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/v1/status` | 守护进程状态、端口、流量与规则统计 |
| `GET` | `/api/v1/flows` | 列表过滤查询（`host`/`method`/`path`/`status`/`mocked`/`q`/`limit`） |
| `GET` | `/api/v1/flows/{id}` | 单条流量详情（支持 `path` JSON 取值、`max_bytes` 截断） |
| `GET` | `/api/v1/flows/stream` | SSE 实时流量与规则事件流 |
| `POST` | `/api/v1/flows/wait` | 阻塞等待匹配流量或指定 `rule` 命中 |
| `DELETE` | `/api/v1/flows` | 清空全部流量记录 |
| `GET` | `/api/v1/rules` | 获取规则列表（支持 `group`/`status`/`compact=1`） |
| `POST` | `/api/v1/rules` | 创建单条规则（支持 `?compact=1`） |
| `POST` | `/api/v1/rules/batch` | 单次请求批量 `create` / `enable` / `disable` / `delete` |
| `POST` | `/api/v1/rules/{id}/solo` | 独占启用单条规则并禁用同组/同 URL 规则 |
| `PATCH` | `/api/v1/rules/{id}` | 更新或启停单条规则 |
| `DELETE` | `/api/v1/rules/{id}` | 删除单条规则（`DELETE /api/v1/rules` 支持按 `group` 或全量清空） |
| `GET` | `/api/v1/setup` | 本机局域网 IP、系统代理状态、证书下载页地址与 USB ADB 设备列表 |
| `GET` | `/api/v1/setup/qr` | 生成手机扫码下载证书的 SVG 二维码 |
| `POST` | `/api/v1/setup/sysproxy` | 开关 macOS 系统代理（`{enabled: true\|false}`） |
| `POST` | `/api/v1/setup/lan` | 热切换代理监听模式（`127.0.0.1` ↔ `0.0.0.0`） |
| `POST` | `/api/v1/setup/adb/push-cert` | 通过 ADB 向指定 Android 设备推送 CA 证书 |
| `POST` | `/api/v1/setup/adb/reverse` | 通过 ADB 开启/关闭 Android USB 反向代理 |

---

## 数据存储与规则生命周期

本地运行数据默认保存在 `~/.spider/`（可通过 `SPIDER_HOME` 环境变量修改）：

```text
~/.spider/
  spider.db          # SQLite 数据库（flows 与 rules 表，重启不丢失）
  bodies/            # >64KB 的请求/响应体文件
  certs/             # mitmproxy 根 CA 证书
  token              # 控制 API 访问令牌
  daemon.pid / .log  # 守护进程 PID 与日志
```

- 规则记录持久化在 `spider.db`，但默认带有 `30m` TTL（`--ttl 0` 为永久）；过期（`expired`）或命中耗尽（`exhausted`）后不再拦截流量，仅保留历史记录供复盘。

---

## 项目结构与开发测试

```text
Spider/
  docs/DESIGN.md          # 设计文档
  examples/rules.yaml     # YAML 规则示例
  desktop/                # Tauri 2 桌面客户端（Rust 托盘与守护进程托管）
  src/spider/
    daemon/               # mitmproxy addon、规则引擎、JSON Patch、SQLite、Control API、手机配置服务
    cli/                  # Typer CLI 与 API Client
    mcp/                  # stdio MCP Server
    sysproxy/             # macOS 系统代理开关
    static/               # 内置 Web 可视化页面（Structure 树、Mock 规则多选、手机向导）
  tests/
    unit/                 # 规则引擎与 Patch 单元测试
    e2e/                  # 本地 upstream + 守护进程 + CLI + Web UI 端到端测试
```

运行测试与代码检查：

```bash
uv run pytest -v
uv run ruff check src tests
```
