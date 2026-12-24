(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => [...document.querySelectorAll(s)];

  const state = {
    status: null,
    setup: null,
    flows: [],
    rules: [],
    selectedRuleIds: new Set(),
    selectedFlowId: null,
    selectedFlow: null,
    detailTab: "resp",
    viewMode: "tree", // "tree" (Structure) | "list" (Sequence)
    expanded: new Set(),
    flashFlows: new Map(), // flowId -> expireTs
    flashNodes: new Map(), // nodeKey -> expireTs
    flashTimer: null,
    paused: false,
    es: null,
  };

  const FLASH_MS = 2600;

  function markFlowIncoming(f) {
    const exp = Date.now() + FLASH_MS;
    state.flashFlows.set(f.id, exp);
    const origin = hostOrigin(f);
    state.flashNodes.set(origin, exp);
    const rawPath = (f.path || "/").replace(/^\/+|\/+$/g, "");
    const segs = rawPath ? rawPath.split("/") : [];
    let cur = origin;
    for (const seg of segs) {
      cur += "/" + seg;
      state.flashNodes.set(cur, exp);
    }
    scheduleFlashCleanup();
  }

  function scheduleFlashCleanup() {
    if (state.flashTimer) return;
    state.flashTimer = setTimeout(() => {
      state.flashTimer = null;
      const now = Date.now();
      let changed = false;
      for (const [k, exp] of state.flashFlows) {
        if (exp <= now) {
          state.flashFlows.delete(k);
          changed = true;
        }
      }
      for (const [k, exp] of state.flashNodes) {
        if (exp <= now) {
          state.flashNodes.delete(k);
          changed = true;
        }
      }
      if (changed) renderFlows();
      if (state.flashFlows.size || state.flashNodes.size) scheduleFlashCleanup();
    }, 450);
  }

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function toast(msg) {
    const el = $("#toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => el.classList.add("hidden"), 2400);
  }

  async function api(path, opts = {}) {
    const headers = { "X-Spider-Client": "web", ...(opts.headers || {}) };
    if (opts.body && typeof opts.body !== "string") {
      headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(opts.body);
    }
    const r = await fetch(path, { ...opts, headers });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      throw new Error(data?.error?.message || `HTTP ${r.status}`);
    }
    return data;
  }

  function fmtSize(n) {
    n = n || 0;
    if (n < 1024) return `${n}B`;
    if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)}K`;
    return `${(n / (1024 * 1024)).toFixed(1)}M`;
  }

  function statusClass(s, err) {
    if (err || s == null) return "st-err";
    if (s < 300) return "st-2xx";
    if (s < 400) return "st-3xx";
    if (s < 500) return "st-4xx";
    return "st-5xx";
  }

  function methodClass(m) {
    return ["GET", "POST", "PUT", "PATCH", "DELETE"].includes(m) ? `m-${m}` : "m-OTHER";
  }

  function prettyBody(b) {
    if (!b) return "";
    if (b.binary) return `[Binary content, ${fmtSize(b.size)}]`;
    const txt = b.text || "";
    try {
      return JSON.stringify(JSON.parse(txt), null, 2);
    } catch {
      return txt;
    }
  }

  // -------------------- Data loading --------------------
  async function loadSetup() {
    state.setup = await api("/api/v1/setup");
    const s = state.setup;
    const spOn = Boolean(s.sysproxy?.enabled);
    $("#sysproxy-label").textContent = spOn ? "ON" : "OFF";
    $("#btn-sysproxy").classList.toggle("chip-on", spOn);
    $("#btn-sysproxy").classList.toggle("hidden", !s.sysproxy?.supported);

    const lanOn = Boolean(s.lan_enabled);
    $("#lan-label").textContent = lanOn ? "ON" : "OFF";
    $("#btn-lan").classList.toggle("chip-on", lanOn);
    $("#btn-setup-lan-toggle").textContent = lanOn ? "关闭局域网监听" : "开启局域网监听";

    const displayAddr = lanOn ? `${s.lan_ip}:${s.proxy_port}` : `${s.proxy_host}:${s.proxy_port}`;
    $("#proxy-addr").textContent = displayAddr;
    $("#empty-proxy").textContent = displayAddr;
    $("#setup-lan-proxy").textContent = `${s.lan_ip}:${s.proxy_port}`;
    $("#setup-cert-url").textContent = s.cert_url || "http://spider.cert";
    $("#setup-qr-img").src = `/api/v1/setup/qr?t=${Date.now()}`;

    const adbEl = $("#adb-list");
    if (!s.adb_devices || !s.adb_devices.length) {
      adbEl.innerHTML = `<span class="muted">未检测到 USB Android 设备（插上数据线并开启 USB 调试即可一键推送证书）</span>`;
    } else {
      adbEl.innerHTML = s.adb_devices
        .map(
          (d) => `<div class="adb-item" data-serial="${esc(d.serial)}">
            <div>
              <strong>${esc(d.model)}</strong>
              <span class="muted mono">Android ${esc(d.android_version || "?")} · ${esc(d.serial)}</span>
            </div>
            <div class="row-gap">
              <button class="btn btn-ghost btn-sm" data-adb="push">推送证书</button>
              <button class="btn btn-primary btn-sm" data-adb="rev-on">USB 代理 ON</button>
              <button class="btn btn-ghost btn-sm" data-adb="rev-off">OFF</button>
            </div>
          </div>`
        )
        .join("");
    }
  }

  async function loadStatus() {
    state.status = await api("/api/v1/status");
    $("#proxy-addr").textContent = state.status.proxy;
    $("#empty-proxy").textContent = state.status.proxy;
    $("#tab-rules-count").textContent = state.status.rules.active;
    $("#setup-cmds").textContent = [
      `# Test via curl`,
      `curl -x http://127.0.0.1:${state.status.proxy_port} --cacert ${state.status.cert} https://httpbin.org/get`,
      ``,
      `# Environment variables for test scripts / Node / Python`,
      `export HTTP_PROXY=http://127.0.0.1:${state.status.proxy_port}`,
      `export HTTPS_PROXY=http://127.0.0.1:${state.status.proxy_port}`,
    ].join("\n");
  }

  function flowQueryParams() {
    const p = new URLSearchParams({ limit: "200" });
    const q = $("#f-q").value.trim();
    const m = $("#f-method").value;
    const s = $("#f-status").value;
    if (q) p.set("q", q);
    if (m) p.set("method", m);
    if (s) p.set("status", s);
    if ($("#f-mocked").checked) p.set("mocked", "1");
    return p;
  }

  async function loadFlows() {
    const data = await api(`/api/v1/flows?${flowQueryParams()}`);
    state.flows = data.items || [];
    $("#tab-flows-count").textContent = data.total ?? state.flows.length;
    renderFlows();
  }

  async function loadRules() {
    const p = new URLSearchParams();
    const st = $("#r-status").value;
    const grp = $("#r-group").value.trim();
    if (st) p.set("status", st);
    if (grp) p.set("group", grp);
    const qs = p.toString();
    const data = await api(`/api/v1/rules${qs ? `?${qs}` : ""}`);
    state.rules = data.items || [];
    const active = state.rules.filter((r) => r.status === "active").length;
    if (!st && !grp) $("#tab-rules-count").textContent = active;
    renderRules();
  }

  async function selectFlow(id, maxBytes = 65536) {
    state.selectedFlowId = id;
    renderFlows();
    const detail = await api(`/api/v1/flows/${id}?view=full&max_bytes=${maxBytes}`);
    state.selectedFlow = detail;
    renderFlowDetail();
  }

  // -------------------- Tree Building (Structure View) --------------------
  function hostOrigin(f) {
    try {
      const u = new URL(f.url);
      return u.origin;
    } catch {
      return f.host || "(unknown)";
    }
  }

  function buildFlowTree(flows) {
    const root = { key: "", name: "", kind: "root", children: new Map(), flows: [], total: 0, mocked: 0 };
    for (const f of flows) {
      const origin = hostOrigin(f);
      let node = root.children.get(origin);
      if (!node) {
        node = { key: origin, name: origin, kind: "host", children: new Map(), flows: [], total: 0, mocked: 0 };
        root.children.set(origin, node);
      }
      node.total += 1;
      if (f.mocked_by) node.mocked += 1;

      const rawPath = (f.path || "/").replace(/^\/+|\/+$/g, "");
      const segs = rawPath ? rawPath.split("/") : [];
      let curKey = origin;
      for (const seg of segs) {
        curKey += "/" + seg;
        let child = node.children.get(seg);
        if (!child) {
          child = { key: curKey, name: seg, kind: "dir", children: new Map(), flows: [], total: 0, mocked: 0 };
          node.children.set(seg, child);
        }
        child.total += 1;
        if (f.mocked_by) child.mocked += 1;
        node = child;
      }
      node.flows.push(f);
    }
    return root;
  }

  function hasActiveFilter() {
    return Boolean(
      $("#f-q").value.trim() || $("#f-method").value || $("#f-status").value || $("#f-mocked").checked
    );
  }

  function collectAllKeys(node, out = []) {
    for (const child of node.children.values()) {
      out.push(child.key);
      collectAllKeys(child, out);
    }
    return out;
  }

  function renderTreeNodes(node, depth, forceOpen) {
    let html = "";
    const dirs = [...node.children.values()].sort((a, b) => a.name.localeCompare(b.name));
    for (const d of dirs) {
      const isOpen = forceOpen || state.expanded.has(d.key);
      const isNew = (state.flashNodes.get(d.key) || 0) > Date.now();
      const pad = 8 + depth * 16;
      const icon = d.kind === "host" ? "🌐" : isOpen ? "📂" : "📁";
      const cls = d.kind === "host" ? "tree-host" : "tree-dir";
      html += `<div class="tree-row ${cls} ${isNew ? "is-new" : ""}" data-node="${esc(d.key)}" style="padding-left:${pad}px">
        <span class="tree-caret ${isOpen ? "open" : ""}">▶</span>
        <span class="tree-icon">${icon}</span>
        <span class="tree-label" title="${esc(d.key)}">${esc(d.name)}</span>
        <span class="tree-meta">
          ${isNew ? `<span class="tree-new-dot" title="New request"></span>` : ""}
          ${d.mocked ? `<span class="tree-mock-dot">MOCK ${d.mocked}</span>` : ""}
          <span class="tree-count">${d.total}</span>
        </span>
      </div>`;
      if (isOpen) {
        html += renderTreeNodes(d, depth + 1, forceOpen);
      }
    }
    for (const f of node.flows) {
      const pad = 8 + depth * 16 + 14;
      const sel = f.id === state.selectedFlowId ? "selected" : "";
      const mk = f.mocked_by ? "mocked-row" : "";
      const isNew = (state.flashFlows.get(f.id) || 0) > Date.now() ? "is-new" : "";
      const st = f.status != null ? f.status : f.error ? "ERR" : "-";
      const qIdx = f.url.indexOf("?");
      const leafLabel = qIdx >= 0 ? f.url.slice(qIdx) : f.path || "/";
      html += `<div class="tree-row tree-leaf ${sel} ${mk} ${isNew}" data-fid="${esc(f.id)}" style="padding-left:${pad}px" title="${esc(f.url)}">
        <span class="tree-leaf-id">${esc(f.id)}</span>
        <span class="badge ${methodClass(f.method)}">${esc(f.method)}</span>
        <span class="tree-label">${esc(leafLabel)}</span>
        ${f.mocked_by ? `<span class="badge b-mock">${esc(f.mocked_by)}</span>` : ""}
        <span class="tree-leaf-status ${statusClass(f.status, f.error)}">${esc(st)}</span>
        <span class="tree-leaf-ms">${f.ms != null ? `${f.ms}ms` : "-"}</span>
        <span class="tree-leaf-size">${fmtSize(f.size)}</span>
      </div>`;
    }
    return html;
  }

  // -------------------- Rendering --------------------
  function renderFlows() {
    const tbody = $("#flows-tbody");
    const treeEl = $("#flows-tree");
    const tableEl = $("#flows-table");
    const empty = $("#flows-empty");
    const isTree = state.viewMode === "tree";

    treeEl.classList.toggle("hidden", !isTree);
    tableEl.classList.toggle("hidden", isTree);
    $("#tree-controls").classList.toggle("hidden", !isTree);

    if (!state.flows.length) {
      tbody.innerHTML = "";
      treeEl.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");

    if (isTree) {
      const tree = buildFlowTree(state.flows);
      treeEl.innerHTML = renderTreeNodes(tree, 0, hasActiveFilter());
      return;
    }

    tbody.innerHTML = state.flows
      .map((f) => {
        const sel = f.id === state.selectedFlowId ? "selected" : "";
        const mk = f.mocked_by ? "mocked-row" : "";
        const isNew = (state.flashFlows.get(f.id) || 0) > Date.now() ? "is-new" : "";
        const st = f.status != null ? f.status : f.error ? "ERR" : "-";
        return `<tr class="${sel} ${mk} ${isNew}" data-fid="${esc(f.id)}">
          <td class="mono muted">${esc(f.id)}</td>
          <td><span class="badge ${methodClass(f.method)}">${esc(f.method)}</span></td>
          <td class="mono ${statusClass(f.status, f.error)}">${esc(st)}</td>
          <td class="mono" title="${esc(f.url)}">${esc(f.host)}${esc(f.path)}</td>
          <td>${f.mocked_by ? `<span class="badge b-mock">${esc(f.mocked_by)}</span>` : ""}</td>
          <td class="num mono muted">${f.ms != null ? `${f.ms}ms` : "-"}</td>
          <td class="num mono muted">${fmtSize(f.size)}</td>
        </tr>`;
      })
      .join("");
  }

  function renderHeadersTable(headers) {
    if (!headers || !headers.length) return `<div class="muted">No headers</div>`;
    return `<table class="kv-table">${headers
      .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`)
      .join("")}</table>`;
  }

  function renderFlowDetail() {
    const el = $("#flow-detail");
    const f = state.selectedFlow;
    if (!f) {
      el.innerHTML = `<div class="empty-state">Select a flow to inspect request, response, or create a mock rule.</div>`;
      return;
    }
    const st = f.status != null ? f.status : f.error ? "ERROR" : "-";
    let bodyHtml = "";
    if (state.detailTab === "overview") {
      const rows = [
        ["ID", f.id],
        ["Method", f.method],
        ["URL", f.url],
        ["Status", st],
        ["Duration", f.ms != null ? `${f.ms} ms` : "-"],
        ["Request Size", fmtSize(f.req_size)],
        ["Response Size", fmtSize(f.size)],
        ["Content-Type", f.type || "-"],
        ["Mocked By", f.mocked_by || "None (real upstream)"],
      ];
      if (f.error) rows.push(["Error", f.error]);
      bodyHtml = `<table class="kv-table">${rows
        .map(([k, v]) => `<tr><td>${esc(k)}</td><td>${esc(v)}</td></tr>`)
        .join("")}</table>`;
    } else {
      const isReq = state.detailTab === "req";
      const sideObj = isReq ? f.request : f.response;
      const sideName = isReq ? "req" : "resp";
      const b = sideObj?.body;
      const truncNote = b?.truncated
        ? ` <button class="link-btn" id="btn-load-full">Truncated (${fmtSize(b.full_size)} total) — Load Full</button>`
        : "";
      bodyHtml = `
        <div class="section-title">Headers</div>
        ${renderHeadersTable(sideObj?.headers)}
        <div class="section-title">
          <span>Body (${fmtSize(b?.size)})${truncNote}</span>
          <span>
            <button class="link-btn" id="btn-copy-body">Copy</button>
            &nbsp;·&nbsp;
            <a class="link-btn" href="/api/v1/flows/${esc(f.id)}/body?side=${sideName}&download=1">Download</a>
          </span>
        </div>
        <pre class="code-block" id="detail-body-pre">${esc(prettyBody(b))}</pre>`;
    }

    el.innerHTML = `
      <div class="detail-head">
        <div class="detail-actions">
          <span class="badge ${methodClass(f.method)}">${esc(f.method)}</span>
          <strong class="mono ${statusClass(f.status, f.error)}">${esc(st)}</strong>
          <span class="muted mono">${f.ms != null ? `${f.ms}ms` : ""}</span>
          ${f.mocked_by ? `<span class="badge b-mock">MOCK ${esc(f.mocked_by)}</span>` : ""}
          <div class="spacer"></div>
          <button id="btn-mock-this" class="btn btn-primary btn-sm">Mock This Request</button>
        </div>
        <div class="detail-url">${esc(f.url)}</div>
      </div>
      <div class="detail-tabs">
        <button class="dtab ${state.detailTab === "resp" ? "active" : ""}" data-dtab="resp">Response</button>
        <button class="dtab ${state.detailTab === "req" ? "active" : ""}" data-dtab="req">Request</button>
        <button class="dtab ${state.detailTab === "overview" ? "active" : ""}" data-dtab="overview">Overview</button>
      </div>
      <div class="detail-body">${bodyHtml}</div>`;

    el.querySelectorAll(".dtab").forEach((b) =>
      b.addEventListener("click", () => {
        state.detailTab = b.dataset.dtab;
        renderFlowDetail();
      })
    );
    $("#btn-mock-this")?.addEventListener("click", () => openRuleModalFromFlow(f));
    $("#btn-copy-body")?.addEventListener("click", () => {
      navigator.clipboard.writeText($("#detail-body-pre").textContent);
      toast("Body copied");
    });
    $("#btn-load-full")?.addEventListener("click", () => selectFlow(f.id, 0));
  }

  function syncRuleSelectionUI() {
    const visibleIds = new Set(state.rules.map((r) => r.id));
    for (const id of [...state.selectedRuleIds]) {
      if (!visibleIds.has(id)) state.selectedRuleIds.delete(id);
    }
    const n = state.selectedRuleIds.size;
    $("#r-bulk-bar").classList.toggle("hidden", n === 0);
    $("#r-sel-count").textContent = `${n} selected`;
    const allBox = $("#r-select-all");
    allBox.checked = state.rules.length > 0 && n === state.rules.length;
    allBox.indeterminate = n > 0 && n < state.rules.length;
  }

  function renderRules() {
    const tbody = $("#rules-tbody");
    const empty = $("#rules-empty");
    if (!state.rules.length) {
      tbody.innerHTML = "";
      empty.classList.remove("hidden");
      syncRuleSelectionUI();
      return;
    }
    empty.classList.add("hidden");
    tbody.innerHTML = state.rules
      .map((r) => {
        const hits = r.times ? `${r.hits} / ${r.times}` : `${r.hits} / ∞`;
        const ttl = r.ttl_remaining != null ? `${r.ttl_remaining}s` : "∞";
        const checked = state.selectedRuleIds.has(r.id) ? "checked" : "";
        return `<tr data-rid="${esc(r.id)}" class="${checked ? "selected" : ""}">
          <td><input type="checkbox" class="r-check" data-rid="${esc(r.id)}" ${checked} /></td>
          <td class="mono muted">${esc(r.id)}</td>
          <td class="mono muted" title="${esc(r.group || "")}">${r.group ? `<span class="badge b-src">${esc(r.group)}</span>` : "-"}</td>
          <td><span class="badge b-${esc(r.status)}">${esc(r.status)}</span></td>
          <td><span class="badge b-src">${esc(r.source || "api")}</span></td>
          <td class="mono muted">${esc(r.priority)}</td>
          <td class="mono" title="${esc(r.match_spec)}">${r.name ? `<strong>${esc(r.name)}</strong> ` : ""}${esc(r.match_spec)}</td>
          <td class="mono" title="${esc(r.summary)}">${esc(r.summary)}</td>
          <td class="mono">${esc(hits)}</td>
          <td class="mono muted">${esc(ttl)}</td>
          <td class="cell-actions">
            <button class="btn btn-ghost btn-sm" data-act="solo" title="Enable only this rule in its group/URL">Solo</button>
            <button class="btn btn-ghost btn-sm" data-act="toggle">${r.enabled ? "Disable" : "Enable"}</button>
            <button class="btn btn-ghost btn-sm" data-act="edit">Edit</button>
            <button class="btn btn-danger-ghost btn-sm" data-act="del">Del</button>
          </td>
        </tr>`;
      })
      .join("");
    syncRuleSelectionUI();
  }

  // -------------------- Rule Modal --------------------
  function syncActionFields() {
    const t = $("#rf-type").value;
    $("#pane-replace").style.display = t === "replace" || t === "error" ? "block" : "none";
    $("#pane-patch").style.display = t === "patch" ? "block" : "none";
    $("#wrap-status").style.display = t === "fault" ? "none" : "flex";
    $("#wrap-fault").style.display = t === "fault" ? "flex" : "none";
    if (t === "error" && $("#rf-status").value === "200") $("#rf-status").value = "500";
    if (t === "replace" && $("#rf-status").value === "500") $("#rf-status").value = "200";
  }

  function openRuleModal(rule = null) {
    $("#rf-error").classList.add("hidden");
    $("#rf-id").value = rule?.id || "";
    $("#rule-modal-title").textContent = rule?.id ? `Edit Mock Rule ${rule.id}` : "New Mock Rule";
    $("#rf-name").value = rule?.name || "";
    $("#rf-group").value = rule?.group || "";
    $("#rf-priority").value = rule?.priority ?? 0;
    $("#rf-times").value = rule?.times ?? "";
    $("#rf-ttl").value = rule?.id ? "" : "30m";
    $("#rf-method").value = rule?.match?.method || "*";
    $("#rf-url").value = rule?.match?.url || "";
    $("#rf-mquery").value = rule?.match?.query ? JSON.stringify(rule.match.query) : "";
    $("#rf-mheader").value = rule?.match?.header ? JSON.stringify(rule.match.header) : "";

    const act = rule?.action || { type: "replace", status: 200 };
    $("#rf-type").value = act.type || "replace";
    $("#rf-status").value = act.status ?? (act.type === "error" ? 500 : 200);
    $("#rf-delay").value = act.delay_ms ?? "";
    $("#rf-fault").value = act.kind || "delay";
    $("#rf-headers").value = act.headers && Object.keys(act.headers).length ? JSON.stringify(act.headers) : "";
    $("#rf-body").value =
      act.body_json !== undefined ? JSON.stringify(act.body_json, null, 2) : act.body || "";
    $("#rf-ops").value = (act.ops || []).join("\n");
    $("#rf-merge").value = act.merge !== undefined ? JSON.stringify(act.merge, null, 2) : "";
    syncActionFields();
    $("#rule-modal").classList.remove("hidden");
  }

  function openRuleModalFromFlow(f) {
    const bodyText = prettyBody(f.response?.body);
    const url = f.url.split("?")[0];
    openRuleModal({
      name: `mock ${f.path}`,
      match: { method: f.method, url },
      action: {
        type: "replace",
        status: f.status || 200,
        headers: f.type ? { "Content-Type": f.type } : {},
        body: bodyText,
      },
    });
  }

  async function saveRuleForm(e) {
    e.preventDefault();
    const errEl = $("#rf-error");
    errEl.classList.add("hidden");
    try {
      const match = { method: $("#rf-method").value, url: $("#rf-url").value.trim() };
      if ($("#rf-mquery").value.trim()) match.query = JSON.parse($("#rf-mquery").value);
      if ($("#rf-mheader").value.trim()) match.header = JSON.parse($("#rf-mheader").value);

      const type = $("#rf-type").value;
      const action = { type };
      const delay = $("#rf-delay").value.trim();
      if (delay) action.delay_ms = Number(delay);

      if (type === "replace" || type === "error") {
        action.status = Number($("#rf-status").value || (type === "error" ? 500 : 200));
        if ($("#rf-headers").value.trim()) action.headers = JSON.parse($("#rf-headers").value);
        const bodyRaw = $("#rf-body").value;
        if (bodyRaw.trim()) {
          try {
            action.body_json = JSON.parse(bodyRaw);
          } catch {
            action.body = bodyRaw;
          }
        }
      } else if (type === "patch") {
        const ops = $("#rf-ops").value.split("\n").map((s) => s.trim()).filter(Boolean);
        action.ops = ops;
        if ($("#rf-merge").value.trim()) action.merge = JSON.parse($("#rf-merge").value);
        const st = $("#rf-status").value.trim();
        if (st && st !== "200") action.status = Number(st);
      } else if (type === "fault") {
        action.kind = $("#rf-fault").value;
      }

      const payload = {
        name: $("#rf-name").value.trim() || null,
        group: $("#rf-group").value.trim() || null,
        priority: Number($("#rf-priority").value || 0),
        times: $("#rf-times").value.trim() ? Number($("#rf-times").value) : null,
        match,
        action,
      };
      const ttl = $("#rf-ttl").value.trim();
      if (ttl !== "") payload.ttl = ttl;

      const id = $("#rf-id").value;
      if (id) {
        await api(`/api/v1/rules/${id}`, { method: "PATCH", body: payload });
        toast(`Updated rule ${id}`);
      } else {
        const created = await api("/api/v1/rules", { method: "POST", body: payload });
        toast(`Created rule ${created.id}`);
      }
      $("#rule-modal").classList.add("hidden");
      await loadRules();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.classList.remove("hidden");
    }
  }

  // -------------------- SSE --------------------
  function connectSSE() {
    if (state.es) state.es.close();
    const es = new EventSource("/api/v1/flows/stream");
    state.es = es;
    const dot = $("#sse-dot");
    es.onopen = () => {
      dot.className = "dot ok";
    };
    es.onerror = () => {
      dot.className = "dot err";
    };
    es.addEventListener("flow", (ev) => {
      if (state.paused) return;
      const flow = JSON.parse(ev.data);
      const q = $("#f-q").value.trim().toLowerCase();
      const m = $("#f-method").value;
      const mocked = $("#f-mocked").checked;
      if (m && flow.method !== m) return;
      if (mocked && !flow.mocked_by) return;
      if (q && !flow.url.toLowerCase().includes(q)) return;
      state.flows.unshift(flow);
      if (state.flows.length > 500) state.flows.pop();
      markFlowIncoming(flow);
      $("#tab-flows-count").textContent = Number($("#tab-flows-count").textContent || 0) + 1;
      renderFlows();
    });
    es.addEventListener("clear", () => {
      state.flows = [];
      state.selectedFlowId = null;
      state.selectedFlow = null;
      $("#tab-flows-count").textContent = "0";
      renderFlows();
      renderFlowDetail();
    });
    es.addEventListener("rule", () => {
      loadRules();
    });
  }

  // -------------------- Events --------------------
  $$(".tab").forEach((btn) =>
    btn.addEventListener("click", () => {
      $$(".tab").forEach((b) => b.classList.toggle("active", b === btn));
      $$(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${btn.dataset.tab}`));
      if (btn.dataset.tab === "rules") loadRules();
    })
  );

  let filterTimer;
  ["#f-q", "#f-method", "#f-status", "#f-mocked"].forEach((sel) =>
    $(sel).addEventListener("input", () => {
      clearTimeout(filterTimer);
      filterTimer = setTimeout(loadFlows, 180);
    })
  );
  $("#r-status").addEventListener("change", loadRules);
  $("#r-group").addEventListener("input", () => {
    clearTimeout(filterTimer);
    filterTimer = setTimeout(loadRules, 180);
  });

  $("#flows-tbody").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-fid]");
    if (tr) selectFlow(tr.dataset.fid);
  });

  $("#flows-tree").addEventListener("click", (e) => {
    const leaf = e.target.closest("[data-fid]");
    if (leaf) {
      selectFlow(leaf.dataset.fid);
      return;
    }
    const dir = e.target.closest("[data-node]");
    if (dir) {
      const k = dir.dataset.node;
      if (state.expanded.has(k)) state.expanded.delete(k);
      else state.expanded.add(k);
      renderFlows();
    }
  });

  function setViewMode(mode) {
    state.viewMode = mode;
    $("#btn-mode-tree").classList.toggle("active", mode === "tree");
    $("#btn-mode-list").classList.toggle("active", mode === "list");
    renderFlows();
  }
  $("#btn-mode-tree").addEventListener("click", () => setViewMode("tree"));
  $("#btn-mode-list").addEventListener("click", () => setViewMode("list"));

  $("#btn-expand-all").addEventListener("click", () => {
    const tree = buildFlowTree(state.flows);
    collectAllKeys(tree).forEach((k) => state.expanded.add(k));
    renderFlows();
  });
  $("#btn-collapse-all").addEventListener("click", () => {
    state.expanded.clear();
    renderFlows();
  });

  $("#rules-tbody").addEventListener("change", (e) => {
    const cb = e.target.closest("input.r-check");
    if (!cb) return;
    if (cb.checked) state.selectedRuleIds.add(cb.dataset.rid);
    else state.selectedRuleIds.delete(cb.dataset.rid);
    renderRules();
  });

  $("#r-select-all").addEventListener("change", (e) => {
    if (e.target.checked) state.rules.forEach((r) => state.selectedRuleIds.add(r.id));
    else state.selectedRuleIds.clear();
    renderRules();
  });

  async function runBulkRules(op) {
    const ids = [...state.selectedRuleIds];
    if (!ids.length) return;
    try {
      const r = await api("/api/v1/rules/batch", { method: "POST", body: { op, ids } });
      if (op === "delete") {
        state.selectedRuleIds.clear();
        toast(`Deleted ${r.deleted} rules`);
      } else if (op === "enable") {
        toast(`Enabled ${r.enabled} rules`);
      } else if (op === "disable") {
        toast(`Disabled ${r.disabled} rules`);
      }
      await loadRules();
    } catch (err) {
      toast(err.message);
    }
  }
  $("#btn-bulk-enable").addEventListener("click", () => runBulkRules("enable"));
  $("#btn-bulk-disable").addEventListener("click", () => runBulkRules("disable"));
  $("#btn-bulk-del").addEventListener("click", () => runBulkRules("delete"));

  $("#rules-tbody").addEventListener("click", async (e) => {
    if (e.target.closest("input.r-check")) return;
    const btn = e.target.closest("button[data-act]");
    const tr = e.target.closest("tr[data-rid]");
    if (!btn || !tr) return;
    const rid = tr.dataset.rid;
    const rule = state.rules.find((r) => r.id === rid);
    const act = btn.dataset.act;
    try {
      if (act === "solo") {
        const res = await api(`/api/v1/rules/${rid}/solo`, { method: "POST", body: {} });
        toast(`Solo ${rid} (disabled ${res.disabled.length})`);
        loadRules();
      } else if (act === "toggle") {
        await api(`/api/v1/rules/${rid}`, { method: "PATCH", body: { enabled: !rule.enabled } });
        toast(`${rid} ${rule.enabled ? "disabled" : "enabled"}`);
        loadRules();
      } else if (act === "edit") {
        openRuleModal(rule);
      } else if (act === "del") {
        await api(`/api/v1/rules/${rid}`, { method: "DELETE" });
        state.selectedRuleIds.delete(rid);
        toast(`Deleted ${rid}`);
        loadRules();
      }
    } catch (err) {
      toast(err.message);
    }
  });

  $("#btn-pause").addEventListener("click", () => {
    state.paused = !state.paused;
    $("#btn-pause").textContent = state.paused ? "Resume" : "Pause";
    if (!state.paused) loadFlows();
  });

  $("#btn-clear-flows").addEventListener("click", async () => {
    await api("/api/v1/flows", { method: "DELETE" });
    toast("Cleared all flows");
  });

  $("#btn-new-rule").addEventListener("click", () => openRuleModal());
  $("#rf-type").addEventListener("change", syncActionFields);
  $("#rule-form").addEventListener("submit", saveRuleForm);
  $("#btn-fmt-json").addEventListener("click", () => {
    try {
      $("#rf-body").value = JSON.stringify(JSON.parse($("#rf-body").value), null, 2);
    } catch {
      toast("Not valid JSON");
    }
  });

  $("#btn-disable-all").addEventListener("click", async () => {
    const r = await api("/api/v1/rules?disable_only=1", { method: "DELETE" });
    toast(`Disabled ${r.disabled} rules`);
    loadRules();
  });

  $("#btn-clear-rules").addEventListener("click", async () => {
    try {
      const grp = $("#r-group").value.trim();
      const r = await api(`/api/v1/rules${grp ? `?group=${encodeURIComponent(grp)}` : ""}`, { method: "DELETE" });
      state.selectedRuleIds.clear();
      toast(grp ? `Cleared ${r.deleted} rules in group "${grp}"` : `Cleared ${r.deleted} rules`);
      await loadRules();
    } catch (err) {
      toast(err.message);
    }
  });

  async function toggleLan() {
    try {
      const next = !state.setup?.lan_enabled;
      await api("/api/v1/setup/lan", { method: "POST", body: { enabled: next } });
      toast(next ? "已开启局域网监听 (0.0.0.0)" : "已切换为仅本机监听 (127.0.0.1)");
      await loadSetup();
    } catch (err) {
      toast(err.message);
    }
  }

  $("#btn-sysproxy").addEventListener("click", async () => {
    try {
      const next = !state.setup?.sysproxy?.enabled;
      await api("/api/v1/setup/sysproxy", { method: "POST", body: { enabled: next } });
      toast(next ? "macOS 系统代理已开启" : "macOS 系统代理已关闭");
      await loadSetup();
    } catch (err) {
      toast(err.message);
    }
  });
  $("#btn-lan").addEventListener("click", toggleLan);
  $("#btn-setup-lan-toggle").addEventListener("click", toggleLan);

  $("#btn-install-macos-cert").addEventListener("click", async () => {
    try {
      await api("/api/v1/setup/cert-install", { method: "POST", body: {} });
      toast("CA 证书已安装并信任到 macOS 钥匙串");
    } catch (err) {
      toast(err.message);
    }
  });

  $("#btn-refresh-adb").addEventListener("click", () => loadSetup().then(() => toast("已刷新 ADB 设备")));
  $("#adb-list").addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-adb]");
    const item = e.target.closest("[data-serial]");
    if (!btn || !item) return;
    const serial = item.dataset.serial;
    const act = btn.dataset.adb;
    try {
      if (act === "push") {
        const r = await api("/api/v1/setup/adb/push-cert", { method: "POST", body: { serial } });
        toast(`已推送到 ${r.remote_path}`);
      } else if (act === "rev-on") {
        await api("/api/v1/setup/adb/reverse", { method: "POST", body: { serial, enabled: true } });
        toast("Android USB 反向代理已开启 (127.0.0.1:8888)");
      } else if (act === "rev-off") {
        await api("/api/v1/setup/adb/reverse", { method: "POST", body: { serial, enabled: false } });
        toast("Android USB 反向代理已关闭");
      }
    } catch (err) {
      toast(err.message);
    }
  });

  $("#btn-copy-proxy").addEventListener("click", () => {
    navigator.clipboard.writeText(`http://${$("#proxy-addr").textContent}`);
    toast("Copied proxy URL");
  });
  $("#btn-cert-guide").addEventListener("click", () => {
    loadSetup();
    $("#cert-modal").classList.remove("hidden");
  });
  $$("[data-close]").forEach((el) =>
    el.addEventListener("click", () => $(`#${el.dataset.close}`).classList.add("hidden"))
  );

  // Keyboard refresh inside Tauri WKWebView (Cmd+R / Ctrl+R / F5)
  window.addEventListener("keydown", (e) => {
    if (((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "r") || e.key === "F5") {
      e.preventDefault();
      location.reload();
    }
  });

  // -------------------- Init --------------------
  Promise.all([loadStatus(), loadSetup(), loadFlows(), loadRules()])
    .then(connectSSE)
    .catch((err) => toast(err.message));
})();
