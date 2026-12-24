# Spider

**面向 AI Agent 的可编程网络拦截与 Mock 代理（内置可视化 Web 控制台）。**

Spider 基于 `mitmproxy` + `Starlette` + `SQLite` 单进程构建，让 AI Agent 能够通过 **CLI / HTTP API / MCP** 精准拦截并 Mock 指定接口以完成自动化联调与测试，同时为开发者提供开箱即用的本地 Web UI，实时观测流量、一键 Mock 与急停清理规则。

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
- **内置可视化 Web 页面（`http://127.0.0.1:9999`）**：
  - **Flows**：SSE 实时流量列表、多维筛选、Headers/JSON 详情、Mock 命中高亮、一键 **Mock This Request**。
  - **Mock Rules**：来源标识（`cli`/`mcp`/`web`/`file`）、分组筛选、命中进度与剩余 TTL、**Solo** 快捷切换、表单化增删改查、一键急停清空全部规则。
- **轻量 MCP Server（`spider-mcp`）**：基于 stdio，直接对接支持 MCP 的 Agent 客户端。

---

## 快速开始

### 1. 安装依赖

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

### 2. 启动 Spider

```bash
# 默认代理端口 8888，Web UI & 控制 API 端口 9999
uv run spider start --open
```

启动后：
- HTTP/HTTPS 代理：`http://127.0.0.1:8888`
- Web 可视化页面：`http://127.0.0.1:9999`

### 3. 信任 HTTPS 根证书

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
1. 以局域网模式启动代理并查看本机 IP：
   ```bash
   uv run spider stop
   uv run spider start --listen-host 0.0.0.0 --port 8888
   ipconfig getifaddr en0
   ```
   *(若 Android 手机已通过 USB 连接 `adb`，也可用 `adb reverse tcp:8888 tcp:8888` 走 USB 隧道，手机代理填 `127.0.0.1:8888`，无需暴露 `0.0.0.0`。)*
2. 导出证书传至手机并安装信任：
   ```bash
   uv run spider cert export -o spider-ca-cert.crt
   ```
   - **iOS**：隔空投送安装描述文件 → `设置 → 通用 → 关于本机 → 证书信任设置` 开启完全信任。
   - **Android**：传至手机后在 `设置 → 安全 → 加密与凭据 → 安装证书 → CA 证书` 安装。*(注：Android 7.0+ 普通第三方 App 默认不信任用户 CA，需在自有 Debug 包的 `network_security_config.xml` 中允许 `<certificates src="user" />`。)*
3. 手机 Wi-Fi 代理设为手动，填入电脑局域网 IP 和端口 `8888`。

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
  src/spider/
    daemon/               # mitmproxy addon、规则引擎、JSON Patch、SQLite、Control API
    cli/                  # Typer CLI 与 API Client
    mcp/                  # stdio MCP Server
    sysproxy/             # macOS 系统代理开关
    static/               # 内置 Web 可视化页面（HTML/CSS/JS）
  tests/
    unit/                 # 规则引擎与 Patch 单元测试
    e2e/                  # 本地 upstream + 守护进程 + CLI + Web UI 端到端测试
```

运行测试与代码检查：

```bash
uv run pytest -v
uv run ruff check src tests
```
