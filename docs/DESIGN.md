# Spider：面向 Agent 的网络拦截与 Mock 代理 — 设计文档

> 状态：v1.0 设计稿 ｜ 日期：2026-12-23

---

## 1. 定位与核心目标

Charles、Proxyman 等传统抓包工具诞生于**人工调试时代**，本质上是“给人看、靠人点”的桌面工具。在 **Agent 时代**，AI Agent 正在直接参与开发联调与接口测试，但传统代理工具无法被 Agent 以程序化方式精准控制，输出的海量原始报文也极易撑爆上下文窗口。

**Spider 的定位：面向 Agent 的可编程网络拦截与 Mock 代理（同时提供可视化 Web 界面）。**

### 第一版（v1）聚焦范围

第一版不追求大而全，只聚焦打通**“拦截请求 → Mock 请求 → Agent 接口测试 → 可视化观测与管理”**的核心闭环：

1. **请求拦截与记录**：作为本地 HTTP/HTTPS MITM 代理，拦截并记录经过代理的请求与响应。
2. **精准 Mock 能力**：支持按条件匹配请求，执行整体替换、在真实响应上打补丁（Patch）、模拟报错或延迟，并支持按次数（`times`）和有效期（`ttl`）自动回收，避免污染测试环境。
3. **Agent 友好的接口测试闭环**：提供面向 Agent 优化的 **CLI**、**HTTP API** 与轻量 **MCP Server**，默认结构化 JSON 输出与响应截断，让 Agent 可以独立完成“查看请求 → 配置 Mock → 触发调用 → 校验命中与结果 → 清理 Mock”的接口测试流程。
4. **内置可视化 Web 页面**：启动后自动提供本地 Web UI，方便开发者实时查看拦截到的流量列表与详情、查看/增删改查 Mock 规则，并直观看到 Agent 创建的 Mock 及其命中状态。

### v1 非目标（留待后续版本）

- 多会话 / 多端口并行隔离（v1 采用单实例单代理端口，保持架构简洁，数据结构预留扩展位）。
- 动作时间窗口（Mark）与空闲基线去噪（Baseline）。
- 声明式断言引擎（Expect）与接口自动归并 / Schema 推断 / OpenAPI 导出。
- 场景包（Scenario）、VCR 录制回放、敏感信息自动脱敏策略。
- SSL Pinning 绕过（需 Frida 等方案，超出范围）、HTTP/3 (QUIC)、跨机器分布式部署。

---

## 2. 设计原则

1. **Agent 优先，人机协同**：所有能力均通过统一的 HTTP API 暴露；CLI 与 MCP 服务于 Agent 自动化调用，Web UI 服务于开发者实时观测与手工介入。
2. **结构化与 Token 意识**：CLI 在非终端环境下默认输出 JSON；列表默认分页，大响应体默认截断并标注完整大小，避免撑爆 Agent 上下文。
3. **意图化 Mock，默认安全回收**：支持直接基于真实响应打补丁（`--patch`），支持 `times`（生效次数）与 `ttl`（自动过期），降低 Agent 测试后遗留脏规则的风险。
4. **单一核心，零额外依赖部署**：代理引擎、控制 API 与 Web UI 静态资源运行在同一个进程内，`spider start` 一键启动即可使用。

---

## 3. 核心概念（v1）

| 概念 | 说明 |
|---|---|
| **Flow（流量记录）** | 一次完整的 HTTP/HTTPS 请求及响应，拥有简短递增 ID（如 `f1`、`f2`），便于 Agent 引用。 |
| **Rule（Mock 规则）** | 由“匹配条件（match）+ 动作（action）+ 生效约束（times/ttl/priority）”组成，用于决定拦截哪些请求以及如何响应。 |

---

## 4. 总体架构

```mermaid
flowchart TB
    subgraph Daemon["spider 守护进程（单进程）"]
        Proxy["MITM 代理<br/>mitmproxy 引擎<br/>默认 :8888"]
        Rules["规则引擎<br/>match · replace · patch · error · delay"]
        Recorder["流量记录器"]
        API["控制 API & Web 服务<br/>127.0.0.1:9999<br/>/api/v1/* + 静态 Web UI"]
        Store[("SQLite + body 文件")]
        Proxy --> Rules
        Proxy --> Recorder --> Store
        API --> Rules & Store
    end
    Client["App / 浏览器 / 测试脚本"] -->|HTTP 代理| Proxy
    Proxy --> Upstream["真实服务器"]
    CLI["spider CLI"] --> API
    MCP["spider-mcp"] --> API
    WebUI["Web 可视化页面"] --> API
    Agent["AI Agent"] --> CLI & MCP
    Human["开发者"] --> WebUI
```

### 4.1 请求拦截与 Mock 流程

```mermaid
flowchart LR
    R["请求进入代理"] --> M{"匹配到有效规则？<br/>(按优先级，跳过已禁用/过期/用尽)"}
    M -->|否| F["转发到真实服务器"]
    M -->|是: replace / error| L["直接构造 Mock 响应<br/>(可选延迟)"]
    M -->|是: patch| F2["转发拿真实响应 → 应用 JSON 补丁"]
    M -->|是: delay / timeout| F3["延迟后转发或触发超时"]
    F --> W["记录 Flow 到存储"]
    L --> W
    F2 --> W
    F3 --> W
    W --> P["更新规则命中计数 + SSE 推送给 Web UI / watch"]
```

---

## 5. 技术选型

| 模块 | 选择 | 理由 |
|---|---|---|
| 语言 | Python 3.11+ | 与 mitmproxy 同栈，开发迭代快 |
| 代理引擎 | mitmproxy（以库嵌入 + 自定义 addon） | 证书管理、HTTPS MITM、HTTP/2 均已成熟 |
| 存储 | SQLite（元数据）+ 本地文件（大 body） | 零外部依赖，查询灵活 |
| 控制 API & 静态托管 | Starlette / FastAPI（与 mitmproxy 共用 asyncio 事件循环） | 单进程共享状态，原生支持 SSE 推送与静态文件托管 |
| Web 可视化页面 | 轻量前端（Vite + React/Vue 或原生构建为静态产物内嵌） | 打包进 Python 包内，无需用户单独启前端服务 |
| CLI | Typer | 参数校验清晰，自动生成帮助，易于统一输出 JSON/表格 |
| MCP | 官方 Python MCP SDK | 复用同一套 API Client，快速对接主流 Agent 客户端 |
| 打包与运行 | `uv` / `pipx` | 降低 Python 环境管理门槛 |

---

## 6. 数据模型（SQLite）

v1 数据表聚焦在 `flows` 和 `rules` 两张核心表：

```sql
-- 流量记录
CREATE TABLE flows (
  id            TEXT PRIMARY KEY,          -- f1, f2 ...（递增，便于 Agent 引用）
  ts_start      REAL NOT NULL,
  ts_end        REAL,
  method        TEXT,
  scheme        TEXT,
  host          TEXT,
  port          INTEGER,
  path          TEXT,
  query         TEXT,
  req_headers   TEXT,                      -- JSON
  req_body_ref  TEXT,                      -- <=64KB 直接内联存储，>64KB 存文件路径
  req_size      INTEGER DEFAULT 0,
  status        INTEGER,
  resp_headers  TEXT,                      -- JSON
  resp_body_ref TEXT,
  resp_size     INTEGER DEFAULT 0,
  content_type  TEXT,
  duration_ms   REAL,
  error         TEXT,                      -- 连接失败、超时等错误信息
  mocked_by     TEXT                       -- 命中的规则 ID（如 m1），未命中为 NULL
);
CREATE INDEX idx_flows_ts ON flows(ts_start DESC);
CREATE INDEX idx_flows_host_path ON flows(host, path);

-- Mock 规则
CREATE TABLE rules (
  id          TEXT PRIMARY KEY,            -- m1, m2 ...
  name        TEXT,                        -- 可选，便于在 Web 页面识别
  priority    INTEGER DEFAULT 0,           -- 数值越大越优先
  match       TEXT NOT NULL,               -- JSON，见 7.1
  action      TEXT NOT NULL,               -- JSON，见 7.2
  times       INTEGER,                     -- NULL 表示不限次数
  hits        INTEGER DEFAULT 0,           -- 已命中次数
  expires_at  REAL,                        -- NULL 表示不过期
  enabled     INTEGER DEFAULT 1,
  source      TEXT DEFAULT 'cli',          -- cli / mcp / web / file
  created_at  REAL NOT NULL
);
```

本地数据目录：`~/.spider/`
```
~/.spider/
  spider.db
  bodies/<flow_id>.req|.resp
  certs/              # 根 CA（复用 mitmproxy 证书机制）
  token               # 控制 API 访问令牌（Web UI 同源访问或通过 URL/Cookie 认证）
  daemon.pid / daemon.log
```

---

## 7. Mock 规则规范

### 7.1 匹配条件（match）

```yaml
match:
  method: GET                      # 可选，默认 *（支持 GET/POST/PUT/DELETE 等）
  url: "*://api.example.com/v1/user/*"   # 支持 glob 通配符或路径前缀
  query: { page: "1" }             # 可选，部分键值匹配
  header: { X-Env: "test" }        # 可选，部分键值匹配（大小写不敏感）
```

### 7.2 动作（action）

支持以下四种常用接口测试动作：

```yaml
# 1) 整体替换响应
action:
  type: replace
  status: 200
  headers: { Content-Type: "application/json" }
  body_json: { code: 0, data: { vip: true } }   # 支持 body_json / body / body_file

# 2) 在真实响应上打补丁（适合只改个别字段的接口测试）
action:
  type: patch
  ops:
    - ".data.vip = true"
    - ".data.items = []"
    - "del(.data.ads)"
  # 也支持 merge: { data: { vip: true } }（RFC 7386 JSON Merge Patch）

# 3) 返回业务/服务端错误
action:
  type: error
  status: 500
  body_json: { code: 50001, msg: "mock server error" }

# 4) 网络延迟或故障
action:
  type: fault
  kind: delay | timeout | reset
  delay_ms: 3000
```

### 7.3 通用控制字段

- `delay_ms`：附加响应延迟（毫秒），可与 `replace` / `patch` / `error` 组合使用。
- `times`：生效次数上限，命中达到次数后自动失效（仍保留记录以便查看命中状态）。
- `ttl`：规则存活时间（如 `10m`、`30m`），过期后自动失效。
- `priority`：匹配优先级，数值越大越先匹配；同优先级按创建时间倒序（后加的优先）。

### 7.4 Patch 表达式

内置轻量 JSON 路径解析器（不依赖外部 `jq`），支持常用子集：
- 赋值：`.a.b = <JSON 值>`、`.a[0].b = <JSON 值>`、`.items[*].vip = true`
- 删除：`del(.a.b)`
- 合并：`--merge @patch.json`（JSON Merge Patch）

当真实响应不是合法 JSON 时，`patch` 动作记录错误并提示改用 `replace`。

---

## 8. CLI 与 MCP 规范（面向 Agent）

### 8.1 输出与错误处理约定

- **自动检测输出格式**：stdout 非终端（被 Agent 或管道调用）时默认输出 JSON；终端交互时输出紧凑表格。支持 `--json` / `--table` 强制指定。
- **防爆上下文**：列表默认 `--limit 20`，返回 `total` 与 `truncated`；body 默认截断为 4KB，超出时返回 `"truncated": true, "full_size": <bytes>`。
- **统一错误格式（stderr）**：
  ```json
  {"error": {"code": "FLOW_NOT_FOUND", "message": "flow f99 not found", "hint": "run `spider flows list`"}}
  ```
- **退出码**：`0` 成功、`1` 一般错误、`2` 参数错误、`3` 资源未找到、`4` 等待超时、`10` 守护进程未运行。
- **能力自发现**：`spider --help --json` 输出全部命令与参数的机器可读定义，方便 Agent 直接阅读调用。

### 8.2 v1 命令总览

```bash
# —— 生命周期与代理配置
spider start [--port 8888] [--ui-port 9999] [--open]   # 启动守护进程，可选自动打开 Web UI
spider stop
spider status                                          # 查看运行状态、代理端口、Web UI 地址、生效规则数
spider cert path | install | export                    # 根证书管理（macOS 钥匙串安装）
spider sysproxy on | off                               # 开关 macOS 系统代理

# —— 请求拦截与查询
spider flows list [--host H] [--method M] [--path GLOB] [--status 2xx|500]
                  [--since 5m] [--mocked] [--limit N]
spider flows show <id> [--headers] [--body] [--path '.data.items[0]'] [--side req|resp]
spider flows watch [filters...]                        # 实时流式输出 NDJSON
spider flows wait --match 'POST */order' [--timeout 30] # 阻塞等待目标请求出现
spider flows clear                                     # 清空已记录流量

# —— Mock 管理
spider mock add '<METHOD> <url-pattern>'
                (--body @file | --body-json '{...}' | --patch EXPR... | --merge @file | --status N)
                [--name NAME] [--header K:V] [--delay MS] [--times N] [--ttl 30m] [--priority N]
spider mock from-flow <id> [--patch EXPR...] [--times N] [--ttl 30m]   # 基于已抓到的真实请求快速生成 Mock
spider mock list | show <id> | rm <id>|--all | enable <id> | disable <id>
spider mock hits <id>                                  # 查看规则命中次数及关联的 flow ID
spider mock load rules.yaml | dump [-o rules.yaml]     # 导入/导出 YAML 规则集
```

### 8.3 Agent 接口测试典型工作流示例

```bash
# 1. Agent 为特定接口添加 Mock（只生效 1 次，10 分钟后自动过期）
spider mock add 'GET */api/v1/user/profile' \
  --patch '.data.vip = true' \
  --times 1 --ttl 10m --json
# => {"id": "m1", "enabled": true, "times": 1, ...}

# 2. Agent 触发被测程序 / 测试脚本发起请求（走 127.0.0.1:8888 代理）

# 3. Agent 验证该请求已被拦截并命中 Mock
spider flows list --path '*/user/profile' --mocked --limit 5 --json
spider flows show f12 --path '.data.vip' --json
# => {"id": "f12", "value": true}

# 4. 清理规则（如未设 times）
spider mock rm m1
```

### 8.4 轻量 MCP Server（`spider-mcp`）

基于 stdio 传输，直接复用控制 API，暴露精简的核心工具集供 Agent 调用：
- `flows_list` / `flows_show` / `flows_wait` / `flows_clear`
- `mock_add` / `mock_from_flow` / `mock_list` / `mock_remove` / `mock_toggle`

---

## 9. 控制 API

默认监听 `127.0.0.1:9999`，同时提供 REST API（`/api/v1/*`）与 Web UI 静态页面（`/`）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/status` | 守护进程状态、代理端口、流量数、活跃规则数 |
| GET | `/api/v1/flows` | 列表查询（支持 `host`、`method`、`path`、`status`、`mocked`、`limit`、`offset`） |
| GET | `/api/v1/flows/{id}` | 单条流量详情（支持 `path` JSON 取值、`include_body`） |
| GET | `/api/v1/flows/stream` | SSE 实时推送新捕获的 Flow 与规则命中事件 |
| POST | `/api/v1/flows/wait` | 长轮询等待匹配请求出现 |
| DELETE | `/api/v1/flows` | 清空流量记录 |
| GET | `/api/v1/rules` | 获取全部 Mock 规则（含命中次数与状态） |
| POST | `/api/v1/rules` | 创建 Mock 规则 |
| PATCH | `/api/v1/rules/{id}` | 更新或启停规则 |
| DELETE | `/api/v1/rules/{id}` | 删除单条规则（`DELETE /api/v1/rules` 清空全部） |
| POST | `/api/v1/rules/from-flow/{id}` | 从已有 Flow 一键生成 Mock 规则 |

---

## 10. 可视化 Web 页面（v1 核心功能）

运行 `spider start` 后，访问 `http://127.0.0.1:9999` 即可打开 Spider 可视化界面，无需额外配置。页面聚焦两个核心视图：

### 10.1 流量监控视图（Flows）
- **实时列表**：通过 SSE 自动刷新，展示 ID、Method、Host + Path、Status、耗时、响应大小、以及 **Mock 标记**（命中规则时高亮显示规则 ID，如 `MOCK m1`）。
- **快捷筛选**：按关键词（URL/Host）、Method、状态码（`2xx`/`4xx`/`5xx`）、“仅看已 Mock”快速过滤，支持一键清空。
- **请求/响应详情面板**：
  - 概览信息（URL、耗时、状态码、命中规则详情）。
  - Headers 表格视图。
  - Request / Response Body 视图（JSON 自动格式化高亮、支持搜索与复制；二进制/超大响应展示元信息并提供下载）。
- **一键创建 Mock**：在任意一条 Flow 详情中点击 **“Mock 此请求”**，自动预填 URL、Method 与当前响应体，快速生成替换或 Patch 规则。

### 10.2 Mock 规则管理视图（Rules）
- **规则列表**：展示规则 ID、名称、来源标识（`CLI` / `MCP` / `Web`）、匹配条件、动作摘要、命中进度（如 `1 / 3`）、剩余 TTL、启用状态开关。
- **新建 / 编辑规则弹窗**：表单化配置匹配条件（Method、URL 模式、Query/Header）和动作（Replace JSON 编辑器、Patch 表达式列表、Error 状态码、Delay 毫秒数），支持设置 `times`、`ttl` 与 `priority`。
- **一键急停**：顶部提供 **“禁用/清空全部 Mock”** 按钮，当 Agent 遗留规则影响本地调试时，开发者可一键恢复真实网络。

### 10.3 顶部状态栏
- 显示代理地址（如 `127.0.0.1:8888`）、运行状态、当前生效 Mock 数量，以及快捷的证书下载/配置指引入口。

---

## 11. 项目结构

```
/Volumes/MySSD/charles/
  docs/DESIGN.md
  pyproject.toml
  web/                     # Web 可视化页面前端源码
    package.json
    src/
      App.tsx
      components/
        FlowList.tsx
        FlowDetail.tsx
        RuleList.tsx
        RuleEditor.tsx
  src/spider/
    __init__.py
    daemon/
      main.py              # 启动 mitmproxy + Starlette API，生命周期管理
      addon.py             # mitmproxy addon：拦截、匹配规则、执行 Mock、记录 Flow
      rules.py             # 规则匹配、优先级、times/ttl 校验
      patch.py             # JSON 路径取值与 Patch 表达式执行
      store.py             # SQLite 与 body 文件读写
      api.py               # REST API + SSE + 静态 Web UI 托管
    cli/
      main.py              # Typer CLI 入口
      output.py            # JSON/表格输出、截断、统一错误格式
      client.py            # 控制 API 客户端
    mcp/
      server.py            # 轻量 MCP Server
    sysproxy/
      macos.py             # macOS 系统代理开关
    static/                # 前端构建产物（打包随 Python 分发）
  tests/
    unit/                  # rules 匹配、patch 表达式、store 单测
    e2e/                   # 本地 upstream + spider daemon 端到端测试
  examples/
    rules.yaml
```

---

## 12. 第一版（v1）实施计划

按以下 4 个阶段推进，每个阶段以验收标准闭环：

### 阶段 0：项目骨架与代理打通（约 1~2 天）
- [ ] 初始化仓库：`pyproject.toml`、`uv` 环境、目录结构、`pytest`、`ruff`。
- [ ] 嵌入 mitmproxy 并挂接自定义 addon，验证 HTTP/HTTPS 流量拦截。
- [ ] 在同一事件循环中启动 Starlette 服务（`GET /api/v1/status`）。
- [ ] 实现守护进程管理：`spider start / stop / status`，以及 `cert path|install|export`、`sysproxy on|off`。

**验收标准**：`spider start` 后，`curl -x http://127.0.0.1:8888 https://httpbin.org/get` 正常返回；`spider status --json` 返回端口与状态；`spider stop` 正常释放端口。

### 阶段 1：请求拦截、存储与查询（约 2~3 天）
- [ ] addon 捕获请求与响应写入 SQLite；大于 64KB 的 body 落盘到 `~/.spider/bodies/`。
- [ ] 正确处理 gzip/br 解压、文本编码与二进制内容识别，生成递增 ID（`f1`, `f2`...）。
- [ ] 实现控制 API 流量接口（列表过滤、详情、`path` 取值、SSE 推送、wait、清空）。
- [ ] 实现 CLI `flows list / show / watch / wait / clear`，完善 JSON/表格输出、4KB 截断与统一退出码。

**验收标准**：通过代理发起 HTTPS 请求后，`spider flows list --json` 能查到记录，`spider flows show f1 --path '.url'` 能准确提取字段，`spider flows wait` 能正确阻塞并返回或超时退出（退出码 4）。

### 阶段 2：Mock 引擎与 Agent 接口测试闭环（约 3~4 天）
- [ ] 实现规则匹配引擎：Method + URL glob + Query + Header、优先级排序、`times` 计数与 `ttl` 过期检查。
- [ ] 实现 4 种动作：`replace`、`patch`、`error`、`fault(delay/timeout/reset)`。
- [ ] 实现 `patch.py`（赋值、`[*]`、`del()`、JSON Merge Patch）及完整单元测试。
- [ ] 实现控制 API 规则接口与 CLI `mock add / from-flow / list / show / rm / enable / disable / hits / load / dump`。
- [ ] 实现轻量 `spider-mcp`（stdio），暴露流量查询与 Mock 管理工具。

**验收标准**：
1. `spider mock add 'GET */get' --patch '.args.mocked="yes"' --times 1`：第 1 次请求返回打补丁后的 JSON 且 `mocked_by=m1`，第 2 次恢复真实响应，`mock hits m1` 显示 1。
2. Agent 仅通过 `spider --help --json` 或 MCP 工具，即可独立完成“配置 Mock → 发请求测试 → 校验响应 → 清理 Mock”的完整流程。

### 阶段 3：可视化 Web 页面与端到端收尾（约 3~4 天）
- [ ] 搭建 `web/` 前端工程并构建为静态资源内嵌到 `src/spider/static/`。
- [ ] 实现流量监控视图：SSE 实时流、多维筛选、Headers/JSON Body 详情查看、Mock 高亮标签、一键“Mock 此请求”。
- [ ] 实现 Mock 规则管理视图：规则列表（展示来源 CLI/MCP/Web 与命中进度）、表单化新建/编辑、启停开关、一键清空全部规则。
- [ ] 补充完整 E2E 测试套件与 README（含安装、证书信任、浏览器/测试脚本/模拟器代理配置指南）。

**验收标准**：启动 `spider start` 后访问 `http://127.0.0.1:9999`，能实时看到经过代理的请求；Agent 通过 CLI 添加的 Mock 规则立即出现在页面中，请求命中后流量列表带 Mock 标识；在页面中可直接新建、启停或删除规则。

---

## 13. 后续规划（v2+）

在 v1 跑通核心闭环并经过实际使用反馈后，按需演进以下能力：

- **v2（复杂联调与多 Agent 并发）**：多会话/多端口隔离（Session）、动作时间窗口（Mark）与基线去噪（Baseline）、声明式断言（`spider expect`）、操作审计日志。
- **v3（语义理解与回归测试）**：接口自动归并（`/user/{id}`）、JSON 结构/Schema 推断（`--shape`）、两次操作流量 Diff、场景包（弱网/空状态等）、VCR 录制与回放。
- **v4（扩展协议与安全增强）**：敏感字段默认脱敏与域名保护策略、透明代理模式、WebSocket / gRPC 支持、Android/iOS 模拟器一键配置、单文件分发评估。

---

## 14. 风险与待确认事项

### 主要风险
| 风险 | 应对策略 |
|---|---|
| Agent 测试后忘记清理 Mock 规则 | 规则支持默认 TTL（建议默认 30 分钟，`--ttl 0` 为永久），同时在 Web UI 顶部提供“一键清空 Mock”急停按钮 |
| 大流量下 SQLite 写入阻塞代理 | 开启 SQLite WAL 模式，大 body 异步写文件 |
| HTTPS 证书信任配置门槛 | 提供 `spider cert install`（macOS）并在 Web UI 顶部提供清晰的证书下载与配置指引 |

### 待确认事项
1. **默认 TTL**：通过 CLI / MCP 创建的 Mock 规则，是否默认设置 `30m` 自动过期（可用 `--ttl 0` 显式设为永久）？
2. **Web UI 鉴权方式**：仅监听 `127.0.0.1:9999` 时，Web UI 是否默认免密直开（API 仍可按需校验本地 token 或 Origin），以降低本地使用摩擦？
