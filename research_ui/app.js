/* EpochDesk Research Cockpit: routing, live sync and the eight research views */

const $ = (id) => document.getElementById(id);
const esc = Utils.esc;
const enc = encodeURIComponent;
const isNum = (v) => typeof v === "number" && Number.isFinite(v);

const VIEWS = [
  "live",
  "runs",
  "ideas",
  "reader",
  "llm",
  "cv",
  "rl",
  "sys",
  "reports",
];
const DOMAIN_VIEWS = ["llm", "cv", "rl", "sys"];
const DOMAINS = ["general", "llm", "cv", "rl", "sys"];
const SECTION_ORDER = [
  "val",
  "eval",
  "test",
  "reward",
  "train",
  "loss",
  "charts",
  "perf",
  "sys",
];
const OTHER_SECTION = "__other__";
const THEME_KEY = "epochdesk.theme";
function xAxes() {
  return [
    ["step", "step"],
    ["epoch", "epoch"],
    ["env_step", "env_step"],
    ["wall_time", L("墙钟时间（秒）", "wall time (s)")],
    ["cu_spent", L("已用 CU", "CU spent")],
  ];
}
function aggModes() {
  return [
    ["mean_std", L("均值 ± 标准差", "Mean ± Std")],
    ["ci95", L("均值 ± 95% CI", "Mean ± 95% CI")],
    ["iqm", L("IQM ± 标准差", "IQM ± Std")],
  ];
}
function toolPresets() {
  return [
    ["TensorBoard", "http://127.0.0.1:6006", L("SSH 转发 :6006", "SSH forward :6006")],
    ["JupyterLab", "http://127.0.0.1:8888", L("SSH 转发 :8888", "SSH forward :8888")],
    ["Marimo", "http://127.0.0.1:2718", L("响应式 Python Notebook", "Reactive Python Notebook")],
    ["Rerun Viewer", "http://127.0.0.1:9090", L("3D / 多模态时间轴", "3D / multimodal viewer")],
    ["ComfyUI", "http://127.0.0.1:8188", L("按需冷启动的生成画布", "On-demand generative canvas")],
  ];
}
const DATA_SOURCES = [
  ["runs", "/api/runs", (r) => r.runs || []],
  ["ideas", "/api/ideas", (r) => r.ideas || []],
  ["benchmarks", "/api/benchmarks", (r) => r.benchmarks || []],
  ["samples", "/api/samples", (r) => r.samples || []],
  ["reports", "/api/reports", (r) => r.reports || []],
  [
    "telemetry",
    "/api/telemetry?limit=60",
    (r) => ({ ticks: r.ticks || [], diagnosis: r.diagnosis || null }),
  ],
  ["alerts", "/api/alerts", (r) => r.alerts || []],
  ["probe", "/api/probe/status", (r) => r],
];

function freshViewConfigs() {
  return {
    liveConfig: {
      xAxis: "step",
      ema: 0.3,
      logY: false,
      activeRuns: new Set(),
      collapsed: new Set(),
      seeded: false,
    },
    runsConfig: {
      domain: "",
      status: "",
      query: "",
      sort: { key: "created", dir: "desc" },
      groupBy: false,
      metricCols: null,
      expanded: new Set(),
    },
    ideaFilter: "all",
    selectedIdeaId: null,
    readerFile: "",
    llmConfig: {
      baselineId: "",
      sampleKey: "",
      leftId: "",
      rightId: "",
      diffOnly: false,
    },
    cvConfig: {
      metric: "",
      xAxis: "step",
      overlayTrain: true,
      sliderKey: "",
      filterStep: null,
    },
    rlConfig: {
      mode: "mean_std",
      xAxis: "",
      metric: "",
      refGroup: "",
      breakdownGroup: "",
    },
    sysConfig: {
      xKey: "",
      yKey: "",
      scaleKey: "",
      scaleMetric: "",
      scaleLogX: true,
      scaleLogY: false,
      paretoAt: "",
    },
    activeReportUrl: "",
    knownRunIds: null,
  };
}

const State = {
  view: "live",
  workspaces: [],
  activeWorkspace: "",
  wsActivity: new Set(),
  runs: [],
  ideas: [],
  benchmarks: [],
  samples: [],
  reports: [],
  telemetry: { ticks: [], diagnosis: null },
  alerts: [],
  probe: defaultProbeState(),
  benchByRun: {},
  runsById: new Map(),
  runMetricsCache: new WeakMap(),
  metricsCacheEpoch: 0,
  metricsCache: new Map(),
  cvMetricsCache: new Map(),
  rlMetricsCache: new Map(),
  lastLiveMetrics: null,
  liveAbort: null,
  liveEmaRaf: 0,
  runsQueryTimer: null,
  runsRefreshTimer: null,
  ideaDraftTimer: null,
  ideaDraftPending: null,
  telemetryDirty: false,
  runColors: {},
  groupColors: {},
  selectedRunIds: new Set(),
  ideaDrafts: new Map(),
  sse: null,
  sseConnected: false,
  needsReload: false,
  refreshTimer: null,
  refreshDeferred: false,
  staleData: false,
  viewRefresh: null,
  viewCleanup: null,
  renderSeq: 0,
  liveSeq: 0,
  ...freshViewConfigs(),
};

const Modal = { kind: "", arg: "", opener: null };

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

const runById = (id) =>
  State.runsById.get(id) || State.runs.find((r) => r.id === id);
const byCreatedDesc = (a, b) => (b.created_at || 0) - (a.created_at || 0);
const workspaceMeta = () =>
  State.workspaces.find((w) => w.name === State.activeWorkspace) || {};
const hasNativeHost = () => !!window.webkit?.messageHandlers?.epochdeskNative;
const terminalBtn = (text, testid) =>
  hasNativeHost()
    ? `<button type="button" class="btn btn-xs" data-action="send-to-terminal" data-arg="${esc(text)}" data-testid="${testid}" title="${L("粘贴到当前终端会话的输入行，不会自动回车", "Paste into the active terminal input without pressing Enter")}">${L("发送到终端", "Send to Terminal")}</button>`
    : "";
const axisLabel = (axis) =>
  (xAxes().find(([v]) => v === axis) || [axis, axis])[1];
const shortKey = (key) =>
  key.includes("/") ? key.slice(key.indexOf("/") + 1) : key;
const groupColor = (g) => State.groupColors[g] || Charts.PALETTE[0];
const draftKey = (ideaId) => `${State.activeWorkspace}/${ideaId}`;

function opt(value, label, selected) {
  return `<option value="${esc(value)}"${selected ? " selected" : ""}>${esc(label)}</option>`;
}

function emptyCard(html, testid = "") {
  return `<div class="card empty"${testid ? ` data-testid="${testid}"` : ""}>${html}</div>`;
}

function fmtVal(v) {
  if (v === null || v === undefined) return "—";
  return typeof v === "string" ? v : JSON.stringify(v);
}

function groupBy(items, keyFn) {
  const out = new Map();
  for (const item of items) {
    const key = keyFn(item);
    if (!out.has(key)) out.set(key, []);
    out.get(key).push(item);
  }
  return out;
}

function svgButton(name) {
  return `<button type="button" class="btn btn-ghost btn-xs" data-action="export-svg" data-arg="${esc(name)}" aria-label="${L(`导出 ${esc(name)} 为 SVG`, `Export ${esc(name)} as SVG`)}">SVG</button>`;
}

function viewHeader(title, controls = "", summary = "") {
  return `<div class="section-header">
    <div><h1 class="sr-only">${esc(title)}</h1>${summary ? `<div class="meta" data-testid="view-summary">${summary}</div>` : ""}</div>
    <div class="controls-row">${controls}</div>
  </div>`;
}

const IMPORTED_TOKEN = "__import__";

const computeLabel = (run) =>
  run.compute_source === "import"
    ? IMPORTED_TOKEN
    : [run.gpu_type, run.compute_source].filter(Boolean).join(" · ");

function sharedCompute(runs) {
  const labels = new Set(runs.map(computeLabel));
  const anyCost = runs.some((r) => Number(r.cu_cost) > 0);
  return labels.size === 1 && !anyCost ? [...labels][0] : null;
}

function runCountSummary(runs) {
  const running = runs.filter((r) => r.status === "running").length;
  const compute = runs.length > 1 ? sharedCompute(runs) : null;
  const where =
    compute === IMPORTED_TOKEN
      ? L("均为导入日志", "all imported")
      : L(`均在 ${compute}`, `all on ${compute}`);
  return `${L(`${runs.length} 个 run`, `${runs.length} ${runs.length === 1 ? "run" : "runs"}`)}${running ? L(` · ${running} 个运行中`, ` · ${running} running`) : ""}${compute ? ` · ${where}` : ""}`;
}

// ---- Metrics ----

function invalidateMetricCaches() {
  State.metricsCacheEpoch += 1;
  State.metricsCache.clear();
  State.cvMetricsCache.clear();
  State.rlMetricsCache.clear();
}

function rebuildRunIndexes({ clearMetrics = true } = {}) {
  const byId = new Map();
  for (const r of State.runs) byId.set(r.id, r);
  State.runsById = byId;
  State.runMetricsCache = new WeakMap();
  if (clearMetrics) invalidateMetricCaches();
}

function runMetrics(run) {
  if (!run) return {};
  const cached = State.runMetricsCache.get(run);
  if (cached) return cached;
  const out = { ...(run.summary_metrics || {}) };
  for (const b of State.benchByRun[run.id] || [])
    out[`${b.suite}/${b.metric_name}`] = b.score;
  State.runMetricsCache.set(run, out);
  return out;
}

function metricKeysOf(runs) {
  const keys = new Set();
  for (const run of runs) {
    for (const [k, v] of Object.entries(runMetrics(run)))
      if (isNum(v)) keys.add(k);
  }
  return [...keys];
}

// Drop keys whose values repeat an earlier key on every run (e.g. a benchmark
// score that equals the final val metric), so default columns carry new information.
function distinctMetricKeys(keys, runs) {
  const signature = (k) =>
    JSON.stringify(runs.map((r) => runMetrics(r)[k] ?? null));
  const seen = new Set();
  return keys.filter((k) => {
    const sig = signature(k);
    if (seen.has(sig)) return false;
    seen.add(sig);
    return true;
  });
}

function metricRank(key) {
  const k = key.toLowerCase();
  if (/(^|\/|_)(val|eval|test)([/_]|$)|top1|acc|gsm8k|bleu|rouge/.test(k))
    return 0;
  if (/reward|return/.test(k)) return 1;
  if (/^(lr|perf|charts|sys)([/_]|$)/.test(k)) return 4;
  if (/^train|loss/.test(k)) return 2;
  return 3;
}

const byMetricRank = (a, b) =>
  metricRank(a) - metricRank(b) || a.localeCompare(b);

function sectionOf(key) {
  const k = String(key).toLowerCase();
  if (k.includes("/")) return k.split("/")[0];
  const m = k.match(/^(val|eval|test|train|reward|loss|perf|sys)[_.]/);
  return m ? m[1] : OTHER_SECTION;
}

function sectionRank(name) {
  if (name === OTHER_SECTION) return 999;
  const i = SECTION_ORDER.indexOf(name);
  return i >= 0 ? i : 100;
}

function bestValues(items, keys, getVal) {
  const best = {};
  for (const key of keys) {
    const vals = items.map((it) => getVal(it, key)).filter(isNum);
    if (vals.length < 2) continue;
    best[key] = Utils.lowerIsBetter(key)
      ? Math.min(...vals)
      : Math.max(...vals);
  }
  return best;
}

function pickMetric(current, keys, preferred) {
  if (keys.includes(current)) return current;
  return (
    keys.find((k) => preferred.test(k)) || [...keys].sort(byMetricRank)[0] || ""
  );
}

// ---------------------------------------------------------------------------
// Theme & native host hooks
// ---------------------------------------------------------------------------

window.setEpochDeskTheme = function (theme) {
  document.documentElement.setAttribute(
    "data-theme",
    theme === "light" ? "light" : "dark",
  );
  document.dispatchEvent(new CustomEvent("epochdesk-theme"));
};

function initTheme() {
  const btn = $("btnThemeToggle");
  if (hasNativeHost()) {
    btn.hidden = true;
    return;
  }
  const saved = localStorage.getItem(THEME_KEY);
  const prefersLight = window.matchMedia?.(
    "(prefers-color-scheme: light)",
  ).matches;
  window.setEpochDeskTheme(saved || (prefersLight ? "light" : "dark"));
  btn.addEventListener("click", () => {
    const next =
      document.documentElement.getAttribute("data-theme") === "light"
        ? "dark"
        : "light";
    window.setEpochDeskTheme(next);
    localStorage.setItem(THEME_KEY, next);
  });
}

// ---------------------------------------------------------------------------
// Routing: #/<view>?ws=<workspace>&run=<run_id>&idea=<idea_id>&file=<path>
// ---------------------------------------------------------------------------

function parseRoute() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [viewPart, query = ""] = raw.split("?");
  const params = new URLSearchParams(query);
  return {
    view: VIEWS.includes(viewPart) ? viewPart : "live",
    ws: params.get("ws") || "",
    run: params.get("run") || "",
    idea: params.get("idea") || "",
    file: params.get("file") || "",
  };
}

function routeHash(view, extra = {}) {
  const params = new URLSearchParams();
  if (State.activeWorkspace) params.set("ws", State.activeWorkspace);
  if (view === "ideas" && State.selectedIdeaId)
    params.set("idea", State.selectedIdeaId);
  if (view === "reader" && State.readerFile)
    params.set("file", State.readerFile);
  for (const [k, v] of Object.entries(extra)) if (v) params.set(k, v);
  const q = params.toString();
  return `#/${view}${q ? `?${q}` : ""}`;
}

function navigate(view, extra = {}) {
  const hash = routeHash(view, extra);
  if (location.hash === hash) applyRoute();
  else location.hash = hash;
}

function openRun(id) {
  const hash = routeHash(State.view, { run: id });
  if (location.hash === hash) syncRunModal(id);
  else location.hash = hash;
}

async function applyRoute() {
  const route = parseRoute();
  if (route.ws && route.ws !== State.activeWorkspace) {
    if (State.workspaces.some((w) => w.name === route.ws))
      await switchWorkspace(route.ws, { fromRoute: true });
    else
      Utils.toast(
        L(
          `工作区「${route.ws}」不存在，仍显示「${State.activeWorkspace}」`,
          `Workspace "${route.ws}" does not exist; staying on "${State.activeWorkspace}"`,
        ),
      );
  }
  const ideaChanged =
    route.view === "ideas" && route.idea && route.idea !== State.selectedIdeaId;
  if (ideaChanged) State.selectedIdeaId = route.idea;
  const fileChanged =
    route.view === "reader" && route.file && route.file !== State.readerFile;
  if (fileChanged) State.readerFile = route.file;
  setView(route.view, ideaChanged || fileChanged);
  syncRunModal(route.run);
}

function setView(view, force = false) {
  const changed = State.view !== view;
  State.view = view;
  updateNav();
  if (!changed && !force) return;
  renderCurrentView();
  $("viewContainer").focus({ preventScroll: true });
  if (State.staleData) {
    State.staleData = false;
    scheduleRefresh(0);
  }
}

function visibleDomainViews() {
  const domains = new Set(State.runs.map((r) => r.domain));
  const modalities = new Set(State.samples.map((s) => s.modality));
  const visible = new Set();
  if (domains.has("llm") || modalities.has("text")) visible.add("llm");
  if (domains.has("cv") || modalities.has("image")) visible.add("cv");
  if (domains.has("rl")) visible.add("rl");
  if (domains.has("sys")) visible.add("sys");
  return visible;
}

function updateNav() {
  const visible = visibleDomainViews();
  document.querySelectorAll("#mainNav .nav-tab").forEach((a) => {
    const view = a.dataset.view;
    a.href = routeHash(view);
    a.hidden =
      DOMAIN_VIEWS.includes(view) && !visible.has(view) && view !== State.view;
    if (view === State.view) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
  const anyDomain = DOMAIN_VIEWS.some(
    (v) => visible.has(v) || v === State.view,
  );
  const sep = document.querySelector("#mainNav .nav-sep");
  if (sep) sep.hidden = !anyDomain;
}

// ---------------------------------------------------------------------------
// Data loading
// ---------------------------------------------------------------------------

function applyWorkspacesPayload(res) {
  State.workspaces = res.workspaces || [];
  const wanted = State.activeWorkspace;
  if (!wanted || !State.workspaces.some((w) => w.name === wanted)) {
    if (wanted)
      Utils.toast(
        L(
          `工作区「${wanted}」不存在，已切换到「${res.active}」`,
          `Workspace "${wanted}" does not exist; switched to "${res.active}"`,
        ),
      );
    State.activeWorkspace = res.active || "default";
  }
  Utils.setWorkspace(State.activeWorkspace);
  renderWorkspacePicker();
}

async function loadWorkspaces() {
  const res = await Utils.api("/api/workspaces");
  if (!res.ok) return res;
  applyWorkspacesPayload(res);
  return res;
}

function hydrateBootstrapData(boot) {
  State.runs = boot.runs || [];
  State.ideas = boot.ideas || [];
  State.benchmarks = boot.benchmarks || [];
  State.samples = boot.samples || [];
  State.reports = boot.reports || [];
  State.telemetry = boot.telemetry
    ? {
        ticks: boot.telemetry.ticks || [],
        diagnosis: boot.telemetry.diagnosis || null,
      }
    : { ticks: [], diagnosis: null };
  State.alerts = boot.alerts || [];
  State.probe = boot.probe || defaultProbeState();
  State.benchByRun = {};
  for (const b of State.benchmarks) (State.benchByRun[b.run_id] ||= []).push(b);
  rebuildRunIndexes();
  assignColors();
  syncRunSelections();
}

async function loadAllData() {
  const requestedWs = State.activeWorkspace;
  const bootPath = requestedWs
    ? `/api/bootstrap?workspace=${enc(requestedWs)}`
    : "/api/bootstrap";
  let boot = await Utils.api(bootPath, { noWorkspace: true });
  if (requestedWs !== State.activeWorkspace) return { ok: false, stale: true };
  if (boot.ok && Array.isArray(boot.workspaces)) {
    applyWorkspacesPayload(boot);
    if (boot.workspace && boot.workspace !== State.activeWorkspace) {
      const ws = State.activeWorkspace;
      boot = await Utils.api(`/api/bootstrap?workspace=${enc(ws)}`, {
        noWorkspace: true,
      });
      if (ws !== State.activeWorkspace) return { ok: false, stale: true };
      if (!boot.ok) return boot;
    }
    hydrateBootstrapData(boot);
    return { ok: true };
  }
  if (boot.httpStatus && boot.httpStatus !== 404) return boot;
  const wsRes = await loadWorkspaces();
  if (!wsRes.ok) return wsRes;
  const ws = State.activeWorkspace;
  const results = await Promise.all(
    DATA_SOURCES.map(([, path]) => Utils.api(path)),
  );
  if (ws !== State.activeWorkspace) return { ok: false, stale: true };
  if (!results[0].ok) return results[0];
  DATA_SOURCES.forEach(([field, , pick], i) => {
    if (results[i].ok) State[field] = pick(results[i]);
  });
  State.benchByRun = {};
  for (const b of State.benchmarks) (State.benchByRun[b.run_id] ||= []).push(b);
  rebuildRunIndexes();
  assignColors();
  syncRunSelections();
  return { ok: true };
}

function assignColors() {
  const ordered = [...State.runs].sort(
    (a, b) => (a.created_at || 0) - (b.created_at || 0),
  );
  State.runColors = {};
  State.groupColors = {};
  let groupIndex = 0;
  ordered.forEach((r, i) => {
    State.runColors[r.id] = Charts.PALETTE[i % Charts.PALETTE.length];
    const g = r.group_id || r.name;
    if (!(g in State.groupColors))
      State.groupColors[g] =
        Charts.PALETTE[groupIndex++ % Charts.PALETTE.length];
  });
}

function pruneSet(set, validIds) {
  for (const id of [...set]) if (!validIds.has(id)) set.delete(id);
}

function syncRunSelections() {
  const ids = new Set(State.runs.map((r) => r.id));
  const live = State.liveConfig;
  pruneSet(live.activeRuns, ids);
  pruneSet(State.selectedRunIds, ids);
  if (!live.seeded && State.runs.length) {
    const running = State.runs.filter((r) => r.status === "running");
    const pick = running.length
      ? running
      : [...State.runs].sort(byCreatedDesc).slice(0, 6);
    pick.forEach((r) => live.activeRuns.add(r.id));
    live.seeded = true;
  } else if (State.knownRunIds) {
    const fresh = State.runs.filter(
      (r) => !State.knownRunIds.has(r.id) && r.status === "running",
    );
    fresh.forEach((r) => live.activeRuns.add(r.id));
  }
  State.knownRunIds = ids;
}

async function refreshAll() {
  State.staleData = false;
  const res = await loadAllData();
  if (res.stale) return;
  if (!res.ok) {
    renderServerDown(res.error);
    return;
  }
  renderAlertBanner();
  updateNav();
  if (State.viewRefresh) State.viewRefresh();
  else renderCurrentView();
}

function scheduleRefresh(delay = 800) {
  if (State.refreshTimer) return;
  State.refreshTimer = setTimeout(() => {
    State.refreshTimer = null;
    if (document.hidden) {
      State.refreshDeferred = true;
      return;
    }
    refreshAll();
  }, delay);
}

function onVisibilityChange() {
  if (document.hidden) return;
  if (State.refreshDeferred || State.staleData) {
    State.refreshDeferred = false;
    State.staleData = false;
    State.telemetryDirty = false;
    refreshAll();
    return;
  }
  if (State.telemetryDirty) {
    State.telemetryDirty = false;
    if (State.view === "live") {
      const strip = $("telemetryStrip");
      if (!strip || strip.hidden || (hasProbePanelData() && !$("probePanel"))) {
        renderLiveBody();
      } else {
        strip.outerHTML = telemetryStripHtml();
        if (State.telemetry.ticks.length >= 2) {
          if (!$("hwChartsSection")) renderLiveBody();
          else drawHardwareLiveCharts();
        }
      }
    }
  }
}

function renderServerDown(error) {
  runViewCleanup();
  State.viewRefresh = null;
  State.needsReload = true;
  $("viewContainer").innerHTML = emptyCard(
    `<h2 class="card-title">${L("无法连接 Research Server", "Cannot connect to Research Server")}</h2>
     <p>${esc(error || L("未知错误", "Unknown error"))}</p>
     <p class="meta">${L("在仓库目录运行 <code>python research_server.py</code>，或在 EpochDesk App 中打开研究模式；连接恢复后页面会自动刷新。", "Run <code>python research_server.py</code> in the repo directory or open Research Cockpit in EpochDesk; this page refreshes automatically once reconnected.")}</p>
     <button type="button" class="btn btn-primary btn-xs" data-action="retry-load">${L("立即重试", "Retry Now")}</button>`,
    "server-down",
  );
  setConn("retrying", L("未连接", "Offline"));
}

// ---------------------------------------------------------------------------
// Live sync (SSE)
// ---------------------------------------------------------------------------

function setConn(state, text) {
  const el = $("sseIndicator");
  el.dataset.state = state;
  el.textContent = text;
}

function refreshConnLabel() {
  const state = $("sseIndicator")?.dataset.state || "connecting";
  const label =
    state === "live"
      ? L("实时同步", "Live Sync")
      : state === "retrying"
        ? State.needsReload
          ? L("未连接", "Offline")
          : L("重连中", "Reconnecting")
        : L("连接中", "Connecting");
  setConn(state, label);
}

function connectSSE() {
  State.sse?.close();
  const es = new EventSource("/api/events");
  State.sse = es;
  const on = (type, fn) =>
    es.addEventListener(type, (ev) => {
      let data = {};
      try {
        data = JSON.parse(ev.data || "{}");
      } catch (_) {}
      fn(data);
    });
  es.onopen = onSseOpen;
  es.onerror = () => {
    State.sseConnected = false;
    setConn("retrying", L("重连中", "Reconnecting"));
  };
  on("metric", (d) => forActiveWorkspace(d, onMetricEvent));
  on("run_updated", (d) => forActiveWorkspace(d, () => scheduleRefresh(800)));
  on("idea_updated", (d) => forActiveWorkspace(d, onIdeaUpdatedEvent));
  on("telemetry", (d) => forActiveWorkspace(d, () => onTelemetry(d)));
  on("probe_updated", (d) =>
    forActiveWorkspace(d, () => {
      if (document.hidden) {
        State.refreshDeferred = true;
        return;
      }
      refreshProbeOnly();
      if (
        d.reason === "attached" ||
        d.reason === "ingested" ||
        d.reason === "finished"
      )
        scheduleRefresh(600);
    }),
  );
  on("open_report", (d) => forActiveWorkspace(d, () => onReport(d)));
  on("alert", onAlert);
  on("workspace_changed", () => {
    if (document.hidden) State.refreshDeferred = true;
    else loadWorkspaces();
  });
}

function onSseOpen() {
  const reconnected = State.needsReload || State.sseConnected === false;
  State.sseConnected = true;
  setConn("live", L("实时同步", "Live Sync"));
  if (reconnected && State.needsReload) {
    State.needsReload = false;
    refreshAll();
  }
}

function forActiveWorkspace(data, fn) {
  const ws = data.workspace;
  if (!ws || ws === State.activeWorkspace) {
    fn(data);
    return;
  }
  if (!State.wsActivity.has(ws)) {
    State.wsActivity.add(ws);
    renderWorkspacePicker();
  }
}

function scheduleLiveMetricsRefresh(delay = 2000) {
  if (State.liveRefreshTimer || State.refreshTimer) return;
  State.liveRefreshTimer = setTimeout(async () => {
    State.liveRefreshTimer = null;
    if (document.hidden) {
      State.refreshDeferred = true;
      return;
    }
    if (State.view !== "live") {
      State.staleData = true;
      return;
    }
    const ws = State.activeWorkspace;
    const res = await Utils.api("/api/runs");
    if (!res.ok || ws !== State.activeWorkspace) return;
    State.runs = res.runs || [];
    rebuildRunIndexes();
    assignColors();
    syncRunSelections();
    updateNav();
    if (State.view === "live") refreshLiveView();
    else State.staleData = true;
  }, delay);
}

function scheduleRunsMetricsRefresh(delay = 2000) {
  if (State.runsRefreshTimer || State.refreshTimer) return;
  State.runsRefreshTimer = setTimeout(async () => {
    State.runsRefreshTimer = null;
    if (document.hidden) {
      State.refreshDeferred = true;
      return;
    }
    if (State.view !== "runs") {
      State.staleData = true;
      return;
    }
    const ws = State.activeWorkspace;
    const [runsRes, benchRes] = await Promise.all([
      Utils.api("/api/runs"),
      Utils.api("/api/benchmarks"),
    ]);
    if (!runsRes.ok || ws !== State.activeWorkspace) return;
    State.runs = runsRes.runs || [];
    if (benchRes.ok) {
      State.benchmarks = benchRes.benchmarks || [];
      State.benchByRun = {};
      for (const b of State.benchmarks)
        (State.benchByRun[b.run_id] ||= []).push(b);
    }
    rebuildRunIndexes();
    assignColors();
    syncRunSelections();
    updateNav();
    if (State.view === "runs") refreshRunsView();
    else State.staleData = true;
  }, delay);
}

async function onIdeaUpdatedEvent() {
  if (document.hidden) {
    State.refreshDeferred = true;
    return;
  }
  const ws = State.activeWorkspace;
  const res = await Utils.api("/api/ideas");
  if (!res.ok || ws !== State.activeWorkspace) return;
  State.ideas = res.ideas || [];
  if (State.view === "ideas") refreshIdeasView();
}

function onMetricEvent() {
  invalidateMetricCaches();
  if (State.view === "live") scheduleLiveMetricsRefresh(2000);
  else if (State.view === "runs") scheduleRunsMetricsRefresh(2000);
  else State.staleData = true;
}

function onTelemetry(tick) {
  State.telemetry.ticks = [...(State.telemetry.ticks || []).slice(-59), tick];
  if (tick.diagnosis) State.telemetry.diagnosis = tick.diagnosis;
  if (document.hidden) {
    State.telemetryDirty = true;
    return;
  }
  if (State.view !== "live") return;
  const strip = $("telemetryStrip");
  if (
    !strip ||
    strip.hidden ||
    (tick.source === "ssh" && tick.host && !$("probePanel"))
  ) {
    // Transition out of empty guide or mount probe panel once live SSH telemetry arrives
    renderLiveBody();
    return;
  }
  strip.outerHTML = telemetryStripHtml();
  if (State.telemetry.ticks.length >= 2) {
    const hw = $("hwChartsSection");
    if (!hw) renderLiveBody();
    else drawHardwareLiveCharts();
  }
}

async function onReport(rep) {
  Utils.toast(
    L(`新报告：${rep.title || rep.filename}`, `New report: ${rep.title || rep.filename}`),
  );
  if (State.view === "reports") State.activeReportUrl = rep.url;
  if (document.hidden) {
    State.refreshDeferred = true;
    return;
  }
  const ws = State.activeWorkspace;
  const res = await Utils.api("/api/reports");
  if (!res.ok || ws !== State.activeWorkspace) return;
  State.reports = res.reports || [];
  if (State.view === "reports") refreshReportsView();
  else if (State.view === "cv") renderCurrentView();
}

function alertKindLabel(kind) {
  const map = {
    crash: L("运行崩溃", "Run crashed"),
    nan: L("出现 NaN/Inf", "NaN/Inf detected"),
    oom: L("显存不足 (OOM)", "Out of Memory (OOM)"),
  };
  return map[kind];
}

// The server writes English titles for agents; localize the alert kind plus run name for humans.
function alertTitle(alert) {
  const label = alertKindLabel(alert.kind);
  const run = alert.run_id ? runById(alert.run_id) : null;
  return label && run ? `${label}${L("：", ": ")}${run.name}` : alert.title;
}

function onAlert(alert) {
  const ws = alert.workspace || State.activeWorkspace;
  const prefix = ws !== State.activeWorkspace ? `[${ws}] ` : "";
  Utils.toast(`${prefix}${alertTitle(alert)}`, 5000);
  Utils.postNative("notify", {
    title: `${prefix}${alertTitle(alert)}`,
    body: alert.body || "",
  });
  if (ws !== State.activeWorkspace) {
    forActiveWorkspace({ workspace: ws }, () => {});
    return;
  }
  State.alerts = [alert, ...State.alerts.filter((a) => a.id !== alert.id)];
  renderAlertBanner();
}

function tickClock() {
  if (document.hidden) return;
  const strip = $("telemetryStrip");
  if (strip && !strip.hidden) {
    const ticks = State.telemetry.ticks || [];
    const t = ticks[ticks.length - 1];
    const age = t ? Date.now() / 1000 - Number(t.ts || 0) : Infinity;
    const anyRunning = State.runs.some((r) => r.status === "running");
    const ageEl = strip.querySelector?.("[data-telemetry-age]");
    if (!t || (age > 600 && !anyRunning)) {
      strip.outerHTML = telemetryStripHtml();
    } else if (ageEl) {
      const isStale = age > 90;
      ageEl.className = isStale ? "stale" : "meta";
      ageEl.textContent = isStale
        ? L(`遥测停在 ${Utils.fmtAgo(t.ts)}`, `Telemetry stalled ${Utils.fmtAgo(t.ts)}`)
        : Utils.fmtAgo(t.ts);
    } else {
      strip.outerHTML = telemetryStripHtml();
    }
  }
  document.querySelectorAll("[data-duration-run]").forEach((el) => {
    const run = runById(el.dataset.durationRun);
    if (run) el.textContent = Utils.fmtDur(Utils.runDuration(run));
  });
}

// ---------------------------------------------------------------------------
// Workspace picker & alert banner
// ---------------------------------------------------------------------------

function renderWorkspacePicker() {
  const sel = $("workspaceSelect");
  sel.innerHTML = State.workspaces
    .map((w) =>
      opt(
        w.name,
        `${w.name}${State.wsActivity.has(w.name) ? L(" · 有新数据", " · new data") : ""}`,
        w.name === State.activeWorkspace,
      ),
    )
    .join("");
}

function resetWorkspaceState() {
  const { xAxis, ema, logY } = State.liveConfig;
  State.liveAbort?.abort();
  State.liveAbort = null;
  State.lastLiveMetrics = null;
  clearTimeout(State.runsQueryTimer);
  State.runsQueryTimer = null;
  clearTimeout(State.runsRefreshTimer);
  State.runsRefreshTimer = null;
  clearTimeout(State.ideaDraftTimer);
  State.ideaDraftTimer = null;
  State.ideaDraftPending = null;
  Object.assign(State, freshViewConfigs());
  Object.assign(State.liveConfig, { xAxis, ema, logY });
  State.selectedRunIds.clear();
  for (const [field] of DATA_SOURCES)
    State[field] =
      field === "telemetry"
        ? { ticks: [], diagnosis: null }
        : field === "probe"
          ? defaultProbeState()
          : [];
  State.benchByRun = {};
  rebuildRunIndexes();
}

async function switchWorkspace(name, { fromRoute = false } = {}) {
  if (!name || name === State.activeWorkspace) return;
  if (typeof closeSyncModal === "function") closeSyncModal();
  runViewCleanup();
  State.activeWorkspace = name;
  State.wsActivity.delete(name);
  Utils.setWorkspace(name);
  resetWorkspaceState();
  renderWorkspacePicker();
  Utils.api("/api/workspaces/select", {
    method: "POST",
    body: JSON.stringify({ name }),
  });
  if (!fromRoute) history.pushState(null, "", routeHash(State.view));
  State.viewRefresh = null;
  $("viewContainer").innerHTML = "";
  await refreshAll();
}

function openNewWorkspaceModal() {
  const domain = workspaceMeta().default_domain || "general";
  openModal(
    L("新建工作区", "New Workspace"),
    `<form id="wsForm" autocomplete="off">
      <label class="block-label">${L("名称", "Name")}<input type="text" name="name" required pattern="[A-Za-z0-9][A-Za-z0-9._-]*" placeholder="${L("例如 lora-gsm8k", "e.g. lora-gsm8k")}" data-testid="workspace-name" autofocus /></label>
      <label class="block-label">${L("默认领域", "Default Domain")}<select name="default_domain">${DOMAINS.map((d) => opt(d, d, d === domain)).join("")}</select></label>
      <p class="meta">${L('一个研究项目一个工作区。SDK 里用 <code>lab.init(project="名称")</code> 写入同名工作区。', 'One workspace per research project. Pass <code>lab.init(project="name")</code> in the SDK to log here.')}</p>
      <div class="modal-actions">
        <button type="button" class="btn" data-action="close-modal">${L("取消", "Cancel")}</button>
        <button type="submit" class="btn btn-primary" data-testid="workspace-create">${L("创建并切换", "Create & Switch")}</button>
      </div>
    </form>`,
    "workspace",
  );
  $("wsForm").addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const fd = new FormData(ev.target);
    const name = String(fd.get("name") || "").trim();
    const payload = {
      name,
      default_domain: fd.get("default_domain"),
      select: false,
    };
    const res = await Utils.api("/api/workspaces", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      Utils.toast(
        L(
          `创建工作区失败：${res.error}。名称只能包含字母、数字、点、下划线和连字符。`,
          `Failed to create workspace: ${res.error}. Use only letters, digits, dots, underscores, and hyphens.`,
        ),
      );
      return;
    }
    closeModal();
    await loadWorkspaces();
    await switchWorkspace(res.workspace?.name || name);
  });
}

function revealWorkspace() {
  const path = workspaceMeta().path || "";
  if (!path) return;
  if (!Utils.postNative("reveal_in_finder", { path }))
    Utils.copyText(
      path,
      L(`已复制工作区路径：${path}`, `Copied workspace path: ${path}`),
    );
}

function pendingAlerts() {
  return State.alerts.filter(
    (a) => !a.acknowledged && ["error", "warn", "warning"].includes(a.level),
  );
}

function renderAlertBanner() {
  const banner = $("alertBanner");
  const pending = pendingAlerts();
  const top = pending[0];
  banner.classList.toggle("hidden", !top);
  if (!top) {
    banner.innerHTML = "";
    return;
  }
  const more =
    pending.length > 1
      ? `<span>${L(`另有 ${pending.length - 1} 条未读`, `+${pending.length - 1} more unread`)}</span><button type="button" class="btn btn-ghost btn-xs" data-action="ack-all-alerts" data-testid="alert-ack-all">${L("全部已读", "Mark All Read")}</button>`
      : "";
  const runBtn =
    top.run_id && runById(top.run_id)
      ? `<button type="button" class="btn btn-xs" data-action="open-run" data-arg="${esc(top.run_id)}">${L("查看 run", "Inspect Run")}</button>`
      : "";
  const sendBtn = top.run_id
    ? terminalBtn(top.run_id, "alert-send-terminal")
    : "";
  banner.innerHTML = `<span><strong>${esc(alertTitle(top))}</strong>${top.body ? ` · ${esc(top.body)}` : ""}</span>
    <span class="controls-row">${more}${runBtn}${sendBtn}<button type="button" class="btn btn-xs" data-action="ack-alert" data-arg="${esc(top.id)}" data-testid="alert-ack">${L("知道了", "Dismiss")}</button></span>`;
}

async function ackAlerts(ids) {
  ids.forEach((id) => {
    const alert = State.alerts.find((a) => a.id === id);
    if (alert) alert.acknowledged = true;
  });
  renderAlertBanner();
  const results = await Promise.all(
    ids.map((id) =>
      Utils.api(`/api/alerts/${enc(id)}`, { method: "PATCH", body: "{}" }),
    ),
  );
  const failed = results.filter((r) => !r.ok);
  if (failed.length)
    Utils.toast(
      L(
        `${failed.length} 条告警未能标记为已读：${failed[0].error}`,
        `Failed to acknowledge ${failed.length} alert(s): ${failed[0].error}`,
      ),
    );
}

// ---------------------------------------------------------------------------
// Modal (native <dialog>)
// ---------------------------------------------------------------------------

function openModal(title, html, kind = "", arg = "") {
  if (
    Modal.kind === "sync" &&
    kind !== "sync" &&
    kind !== "confirm" &&
    typeof resetSyncState === "function"
  ) {
    resetSyncState();
  }
  const dlg = $("modal");
  $("modalTitle").textContent = title;
  $("modalBody").innerHTML = html;
  Modal.kind = kind;
  Modal.arg = arg;
  if (!dlg.open) {
    Modal.opener = document.activeElement;
    dlg.showModal();
  }
  const auto = dlg.querySelector("[autofocus]");
  if (auto) auto.focus();
}

function closeModal() {
  const dlg = $("modal");
  if (dlg.open) dlg.close();
}

function onModalClosed() {
  const wasRun = Modal.kind === "run";
  const wasSync = Modal.kind === "sync";
  Modal.kind = "";
  Modal.arg = "";
  $("modalBody").innerHTML = "";
  if (wasSync && typeof resetSyncState === "function") resetSyncState();
  if (wasRun && parseRoute().run)
    history.replaceState(null, "", routeHash(State.view));
  if (Modal.opener && document.contains(Modal.opener)) Modal.opener.focus();
  Modal.opener = null;
}

function confirmAction(title, message, confirmLabel) {
  return new Promise((resolve) => {
    let confirmed = false;
    openModal(
      title,
      `<p>${esc(message)}</p>
      <div class="modal-actions">
        <button type="button" class="btn" data-action="close-modal" autofocus>${L("取消", "Cancel")}</button>
        <button type="button" class="btn btn-danger" id="btnConfirmAction" data-testid="confirm-action">${esc(confirmLabel)}</button>
      </div>`,
      "confirm",
    );
    $("btnConfirmAction").addEventListener("click", () => {
      confirmed = true;
      closeModal();
    });
    $("modal").addEventListener("close", () => resolve(confirmed), {
      once: true,
    });
  });
}

function syncRunModal(runId) {
  const dlg = $("modal");
  const showing = dlg.open && Modal.kind === "run";
  if (runId && !(showing && Modal.arg === runId)) openRunDetail(runId);
  else if (!runId && showing) closeModal();
}

function kvTable(rows, numeric = false) {
  if (!rows.length) return `<p class="meta">${L("无", "None")}</p>`;
  const body = rows
    .map(
      ([k, v]) =>
        `<tr><td class="mono">${esc(k)}</td><td class="${numeric ? "num" : "mono wrap"}">${esc(v)}</td></tr>`,
    )
    .join("");
  return `<div class="table-wrap"><table class="data-table"><tbody>${body}</tbody></table></div>`;
}

function runMetaRows(run) {
  const compute = [run.gpu_type, run.compute_source, run.host]
    .filter(Boolean)
    .join(" · ");
  const rows = [
    [
      "ID",
      `<code>${esc(run.id)}</code> <button type="button" class="btn btn-ghost btn-xs" data-action="copy-text" data-arg="${esc(run.id)}">${L("复制", "Copy")}</button>`,
    ],
    ["Group", esc(run.group_id || "—")],
    [
      L("假设", "Idea"),
      run.idea_id
        ? `<button type="button" class="link-btn" data-action="open-idea" data-arg="${esc(run.idea_id)}">${esc(run.idea_id)}</button>`
        : "—",
    ],
    [L("领域", "Domain"), esc(run.domain || "general")],
    [L("算力", "Compute"), esc(compute || "—")],
    [L("时长", "Duration"), Utils.fmtDur(Utils.runDuration(run))],
    [
      L("开始于", "Started"),
      run.created_at
        ? new Date(run.created_at * 1000).toLocaleString(I18n.locale())
        : "—",
    ],
  ];
  if (run.git_commit)
    rows.push([
      "Git",
      `<code>${esc(run.git_commit.slice(0, 10))}</code>${run.git_dirty ? L(" · 有未提交修改", " · dirty") : ""}`,
    ]);
  if (Number(run.cu_cost) > 0)
    rows.push([L("花费", "Cost"), `${Utils.fmtNum(run.cu_cost, 2)} CU`]);
  if (run.tags?.length)
    rows.push([L("标签", "Tags"), run.tags.map(esc).join(", ")]);
  return rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");
}

function runDetailHtml(run) {
  const metrics = Object.entries(runMetrics(run))
    .filter(([, v]) => isNum(v))
    .sort(([a], [b]) => byMetricRank(a, b));
  const config = Object.entries(run.config || {});
  const env = Object.entries(run.env || {});
  return `
    <dl class="kv-grid">${runMetaRows(run)}</dl>
    <form id="runDetailForm" class="run-edit" autocomplete="off">
      <label class="field">${L("状态", "Status")} <select name="status" data-testid="run-status">${Utils.RUN_STATUSES.map((s) => opt(s, s, s === run.status)).join("")}</select></label>
      <label class="field field-grow">${L("结论", "Summary")} <input type="text" name="summary" value="${esc(run.summary || "")}" placeholder="${L("一句话结论，例如：plain-56 训练误差高于 plain-20，复现退化现象", "One-line takeaway, e.g. plain-56 train err > plain-20, confirming degradation")}" data-testid="run-summary" /></label>
      <button type="submit" class="btn btn-primary btn-xs" data-testid="run-save">${L("保存", "Save")}</button>
    </form>
    <div class="grid-2">
      <div><h4>${L(`指标（${metrics.length}）`, `Metrics (${metrics.length})`)}</h4>${kvTable(
        metrics.map(([k, v]) => [k, Utils.fmtNum(v)]),
        true,
      )}</div>
      <div><h4>${L(`配置（${config.length}）`, `Config (${config.length})`)}</h4>${kvTable(config.map(([k, v]) => [k, fmtVal(v)]))}</div>
    </div>
    ${env.length ? `<details><summary class="meta">${L(`运行环境（${env.length} 项）`, `Environment (${env.length})`)}</summary>${kvTable(env.map(([k, v]) => [k, fmtVal(v)]))}</details>` : ""}
    ${run.has_git_diff ? `<details id="runGitDiff"><summary class="meta">${L("未提交的代码改动（git diff）", "Uncommitted code changes (git diff)")}</summary><div id="runGitDiffBody" class="meta">${L("加载中…", "Loading…")}</div></details>` : ""}
    <div class="modal-actions">
      <button type="button" class="btn btn-xs" data-action="live-run" data-arg="${esc(run.id)}">${L("在实况中查看曲线", "View Curves in Live")}</button>
      ${terminalBtn(run.id, "run-send-terminal")}
    </div>`;
}

async function openRunDetail(id) {
  const res = await Utils.api(`/api/runs/${enc(id)}`);
  if (!res.ok) {
    Utils.toast(
      L(
        `无法打开 run ${id}：${res.error || "未找到"}。它可能已被删除，或属于其他工作区。`,
        `Cannot open run ${id}: ${res.error || "not found"}. It may have been deleted or belong to another workspace.`,
      ),
    );
    if (parseRoute().run) history.replaceState(null, "", routeHash(State.view));
    return;
  }
  showRunDetail(res.run);
}

function translateRunDetail() {
  const form = $("runDetailForm");
  if (!form || Modal.run?.id !== Modal.arg) return;
  showRunDetail({
    ...Modal.run,
    status: form.elements.status.value,
    summary: form.elements.summary.value,
  });
}

function showRunDetail(run) {
  Modal.run = run;
  openModal(run.name || run.id, runDetailHtml(run), "run", run.id);
  $("runDetailForm").addEventListener("submit", (ev) =>
    saveRunDetail(ev, run.id),
  );
  $("runGitDiff")?.addEventListener("toggle", () => loadRunGitDiff(run.id), {
    once: true,
  });
}

async function saveRunDetail(ev, id) {
  ev.preventDefault();
  const fd = new FormData(ev.target);
  const payload = {
    status: fd.get("status"),
    summary: String(fd.get("summary") || ""),
  };
  const res = await Utils.api(`/api/runs/${enc(id)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    Utils.toast(L(`保存失败：${res.error}`, `Save failed: ${res.error}`));
    return;
  }
  Utils.toast(L("已保存状态与结论", "Saved status & summary"));
  refreshAll();
}

async function loadRunGitDiff(id) {
  const host = $("runGitDiffBody");
  const res = await Utils.api(`/api/diff?run_ids=${enc(id)}`);
  if (host)
    host.innerHTML = res.ok
      ? Utils.renderGitDiff(res.git_diffs?.[id])
      : esc(res.error);
}

// ---------------------------------------------------------------------------
// View dispatch
// ---------------------------------------------------------------------------

const VIEW_RENDERERS = {
  live: renderLiveView,
  runs: renderRunsView,
  ideas: renderIdeasView,
  reader: renderReaderView,
  llm: renderLlmView,
  cv: renderCvView,
  rl: renderRlView,
  sys: renderSysView,
  reports: renderReportsView,
};

function runViewCleanup() {
  const cleanup = State.viewCleanup;
  State.viewCleanup = null;
  cleanup?.();
}

function renderCurrentView() {
  const root = $("viewContainer");
  State.viewRefresh = null;
  State.renderSeq += 1;
  if (root.dataset.view !== State.view) {
    runViewCleanup();
    root.innerHTML = "";
    root.scrollTop = 0;
  }
  root.dataset.view = State.view;
  VIEW_RENDERERS[State.view](root);
}

// ---------------------------------------------------------------------------
// 1. Live
// ---------------------------------------------------------------------------

function renderLiveView(root) {
  const cfg = State.liveConfig;
  const controls = State.runs.length
    ? `<label class="field">${L("X 轴", "X Axis")} <select id="liveXAxis" data-testid="live-x-axis">${xAxes().map(([v, l]) => opt(v, l, v === cfg.xAxis)).join("")}</select></label>
       <label class="field">${L("平滑", "Smooth")} <input id="liveEma" type="range" min="0" max="0.95" step="0.05" value="${cfg.ema}" data-testid="live-ema" aria-describedby="liveEmaVal" /><output id="liveEmaVal">${cfg.ema.toFixed(2)}</output></label>
       <label class="field"><input id="liveLogY" type="checkbox" ${cfg.logY ? "checked" : ""} data-testid="live-logy" /> ${L("对数 Y", "Log Y")}</label>`
    : "";
  root.innerHTML = `${viewHeader(L("实况", "Live"), controls, State.runs.length ? runCountSummary(State.runs) : "")}<div id="liveBody"></div>`;
  $("liveXAxis")?.addEventListener("change", (ev) => {
    cfg.xAxis = ev.target.value;
    refreshLiveChartsOnly();
  });
  $("liveEma")?.addEventListener("input", (ev) => {
    cfg.ema = Number(ev.target.value);
    $("liveEmaVal").textContent = cfg.ema.toFixed(2);
    scheduleLocalLiveChartRedraw();
  });
  $("liveLogY")?.addEventListener("change", (ev) => {
    cfg.logY = ev.target.checked;
    redrawLiveChartsLocal();
  });
  State.viewRefresh = refreshLiveView;
  renderLiveBody();
}

function scheduleLocalLiveChartRedraw() {
  if (State.liveEmaRaf) return;
  const run = () => {
    State.liveEmaRaf = 0;
    redrawLiveChartsLocal();
  };
  State.liveEmaRaf =
    typeof requestAnimationFrame === "function"
      ? requestAnimationFrame(run)
      : setTimeout(run, 16);
}

function redrawLiveChartsLocal() {
  if (State.liveAbort) return;
  const chartsHost = $("liveCharts");
  if (!chartsHost) {
    renderLiveBody();
    return;
  }
  renderLiveCharts(chartsHost, State.lastLiveMetrics);
}

async function fetchLiveMetricsCached(ids, xAxis) {
  if (!ids.length) {
    State.liveAbort?.abort();
    State.liveAbort = null;
    return null;
  }
  const ws = State.activeWorkspace;
  const sortedIds = [...ids].sort().join(",");
  const cacheKey = `${ws}|${sortedIds}|${xAxis}`;
  const cached = State.metricsCache.get(cacheKey);
  if (cached) return cached;
  const epoch = State.metricsCacheEpoch;
  State.liveAbort?.abort();
  const ac = typeof AbortController === "function" ? new AbortController() : null;
  State.liveAbort = ac;
  const res = await Utils.api(
    `/api/metrics?run_ids=${enc(ids.join(","))}&x_axis=${enc(xAxis)}&max_points=600`,
    ac ? { signal: ac.signal } : {},
  );
  if (State.liveAbort === ac) State.liveAbort = null;
  if (res.aborted) return { aborted: true };
  if (res.ok && epoch === State.metricsCacheEpoch && ws === State.activeWorkspace) {
    if (State.metricsCache.size >= 24) {
      State.metricsCache.delete(State.metricsCache.keys().next().value);
    }
    State.metricsCache.set(cacheKey, res);
  }
  return res;
}

async function refreshLiveChartsOnly() {
  const chartsHost = $("liveCharts");
  if (!chartsHost) {
    renderLiveBody();
    return;
  }
  const seq = ++State.liveSeq;
  const cfg = State.liveConfig;
  const ids = [...cfg.activeRuns];
  const res = await fetchLiveMetricsCached(ids, cfg.xAxis);
  if (res?.aborted || seq !== State.liveSeq || !$("liveCharts")) return;
  State.lastLiveMetrics = res;
  renderLiveCharts($("liveCharts"), res);
}

function refreshLiveView() {
  const summary = document.querySelector('[data-testid="view-summary"]');
  if (summary) summary.textContent = runCountSummary(State.runs);
  if (State.runs.length && !$("liveXAxis")) renderCurrentView();
  else renderLiveBody();
}

function liveEmptyHtml() {
  const ws = esc(State.activeWorkspace);
  return `<div class="card empty-guide" data-testid="live-empty">
    <h2 class="card-title">${L(`「${ws}」还没有实验`, `No runs in "${ws}" yet`)}</h2>
    <p>${L("在训练脚本里加几行，曲线就会实时出现在这里：", "Add a few lines to your training script and live curves appear here automatically:")}</p>
    <pre class="diff-block" id="sdkSnippet">import research_sdk as lab

run = lab.init(project="${ws}", name="baseline-s0", group="baseline",
               config={"lr": 3e-4, "seed": 0})
for step in range(num_steps):
    run.log({"train/loss": loss, "val/acc": acc}, step=step)
run.finish(summary="${L("一句话结论", "One-line takeaway")}")</pre>
    <div class="controls-row">
      <button type="button" class="btn btn-xs" data-action="copy-snippet">${L("复制代码", "Copy Snippet")}</button>
      <button type="button" class="btn btn-xs" data-action="probe-scan" data-testid="empty-probe-scan">${L("主动探测 SSH 任务", "Scan SSH Jobs")}</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="seed-demo" data-testid="seed-demo">${L("载入演示数据", "Load Demo Data")}</button>
    </div>
  </div>`;
}

async function renderLiveBody() {
  const host = $("liveBody");
  if (!host) return;
  if (!State.runs.length) {
    State.lastLiveMetrics = null;
    if (hasActiveTelemetry() || hasProbePanelData()) {
      host.innerHTML = `${telemetryStripHtml()}${hardwareLiveHtml()}${probePanelHtml()}${liveEmptyCompactHtml()}`;
      drawHardwareLiveCharts();
      return;
    }
    host.innerHTML = liveEmptyHtml();
    return;
  }
  const seq = ++State.liveSeq;
  const cfg = State.liveConfig;
  const ids = [...cfg.activeRuns];
  const res = await fetchLiveMetricsCached(ids, cfg.xAxis);
  if (res?.aborted || seq !== State.liveSeq || !$("liveBody")) return;
  State.lastLiveMetrics = res;
  if ($("liveCharts") && $("liveRunsWrap")) {
    const strip = $("telemetryStrip");
    if (strip) strip.outerHTML = telemetryStripHtml();
    const hw = $("hwChartsSection");
    const wantHw = Boolean(hardwareLiveHtml());
    if (hw && wantHw) drawHardwareLiveCharts();
    else if (Boolean(hw) !== wantHw) {
      host.innerHTML = `${telemetryStripHtml()}${hardwareLiveHtml()}${probePanelHtml()}<div id="liveRunsWrap">${runChipsHtml()}</div><div id="liveCharts" data-testid="live-charts"></div>`;
      drawHardwareLiveCharts();
      renderLiveCharts($("liveCharts"), res);
      return;
    }
    const probe = $("probePanel");
    const wantProbe = hasProbePanelData();
    if (probe && wantProbe) probe.outerHTML = probePanelHtml();
    else if (Boolean(probe) !== wantProbe) {
      host.innerHTML = `${telemetryStripHtml()}${hardwareLiveHtml()}${probePanelHtml()}<div id="liveRunsWrap">${runChipsHtml()}</div><div id="liveCharts" data-testid="live-charts"></div>`;
      drawHardwareLiveCharts();
      renderLiveCharts($("liveCharts"), res);
      return;
    }
    $("liveRunsWrap").innerHTML = runChipsHtml();
    renderLiveCharts($("liveCharts"), res);
    return;
  }
  host.innerHTML = `${telemetryStripHtml()}${hardwareLiveHtml()}${probePanelHtml()}<div id="liveRunsWrap">${runChipsHtml()}</div><div id="liveCharts" data-testid="live-charts"></div>`;
  drawHardwareLiveCharts();
  renderLiveCharts($("liveCharts"), res);
}

function telemetryDiagnosis(diag) {
  if (!diag) return "";
  switch (diag.status) {
    case "io_bottleneck":
      return L(
        `GPU 利用率低（${diag.avg_util}%），显存占用 ${diag.vram_pct}%。请检查数据加载、磁盘 IO 和 CPU 预处理。`,
        `Low GPU utilization (${diag.avg_util}%) with ${diag.vram_pct}% VRAM used. Check data loading, disk I/O and CPU preprocessing.`,
      );
    case "sawtooth":
      return L(
        `GPU 利用率波动较大（均值 ${diag.avg_util}%，σ=${diag.std_util}%）。可尝试增加 num_workers 或开启预取。`,
        `GPU utilization fluctuates (mean ${diag.avg_util}%, σ=${diag.std_util}%). Try more data loader workers or prefetching.`,
      );
    case "vram_high":
      return L(
        `显存占用接近上限（${diag.vram_pct}%）。可尝试梯度检查点以降低内存占用。`,
        `VRAM usage is high (${diag.vram_pct}%). Try gradient checkpointing to reduce memory usage.`,
      );
    default:
      return "";
  }
}

function telemetryStripHtml() {
  const ticks = State.telemetry.ticks || [];
  const t = ticks[ticks.length - 1];
  const age = t ? Date.now() / 1000 - Number(t.ts || 0) : Infinity;
  const anyRunning = State.runs.some((r) => r.status === "running");
  if (!t || (age > 600 && !anyRunning))
    return `<div id="telemetryStrip" hidden></div>`;
  const gpuTarget = telemetryLabel(t);
  const stats = [
    ["GPU", gpuTarget],
    [L("利用率", "Util"), utilLabel(t)],
    [
      L("显存", "VRAM"),
      `${Utils.fmtNum(t.vram_used_gb, 1)} / ${Utils.fmtNum(t.vram_total_gb, 1)} GB`,
    ],
  ];
  if (Number(t.temp_c) > 0)
    stats.push([L("温度", "Temp"), `${Math.round(t.temp_c)}°C`]);
  if (Number(t.power_w) > 0)
    stats.push([L("功耗", "Power"), `${Math.round(t.power_w)}W`]);
  stats.push([
    L("磁盘剩余", "Disk Free"),
    `${Utils.fmtNum(t.disk_free_gb, 1)} GB`,
  ]);
  if (Number(t.cu_rate) > 0)
    stats.push([L("速率", "Burn Rate"), `${Utils.fmtNum(t.cu_rate, 2)} CU/h`]);
  if (Number(t.session_cu) > 0)
    stats.push([L("本次会话", "Session"), `${Utils.fmtNum(t.session_cu, 2)} CU`]);
  if (Number(t.hourly_cost) > 0 && t.source === "ssh") {
    const sym = t.currency === "USD" ? "$" : "¥";
    stats.push([L("费率", "Rate"), `${sym}${Utils.fmtNum(t.hourly_cost, 2)}/h`]);
  }
  const diag = telemetryDiagnosis(State.telemetry.diagnosis);
  const diagHtml = diag
      ? `<span class="pill pill-amber" title="${esc(diag)}">${esc(diag)}</span>`
      : "";
  const ageHtml =
    age > 90
      ? `<span class="stale" data-telemetry-age="1">${L(`遥测停在 ${Utils.fmtAgo(t.ts)}`, `Telemetry stalled ${Utils.fmtAgo(t.ts)}`)}</span>`
      : `<span class="meta" data-telemetry-age="1">${Utils.fmtAgo(t.ts)}</span>`;
  const statHtml = stats
    .map(
      ([k, v]) =>
        `<span class="stat"><span class="meta">${k}</span><b>${esc(v)}</b></span>`,
    )
    .join("");
  return `<div id="telemetryStrip" class="telemetry" role="group" aria-label="${L("GPU 遥测", "GPU Telemetry")}" data-testid="telemetry">${statHtml}${diagHtml}${ageHtml}</div>`;
}

function runChipsHtml() {
  const cfg = State.liveConfig;
  const runs = [...State.runs].sort(
    (a, b) =>
      (b.status === "running") - (a.status === "running") ||
      byCreatedDesc(a, b),
  );
  const chips = runs
    .map((r) => {
      const on = cfg.activeRuns.has(r.id);
      const status =
        r.status === "running"
          ? `<span class="status-dot">${L("运行中", "Running")}</span>`
          : "";
      const probeTag = (r.tags || []).includes("auto-probe")
        ? `<span class="probe-tag">${L("探测", "Probe")}</span>`
        : "";
      return `<button type="button" class="run-chip" aria-pressed="${on}" data-action="toggle-live-run" data-arg="${esc(r.id)}" title="${esc(`${r.name} · ${r.status}`)}"><span class="legend-swatch" style="background:${State.runColors[r.id]}"></span>${esc(r.name)}${probeTag}${status}</button>`;
    })
    .join("");
  const hasRunning = runs.some((r) => r.status === "running");
  const pick = (arg, label) =>
    `<button type="button" class="btn btn-ghost btn-xs" data-action="pick-live-runs" data-arg="${arg}">${label}</button>`;
  return `<div class="card" data-testid="live-runs">
    <div class="card-header">
      <h2 class="card-title">${L("曲线中的 run", "Runs on Chart")} <span class="meta">${cfg.activeRuns.size} / ${runs.length}</span></h2>
      <div class="controls-row">${hasRunning ? pick("running", L("只看运行中", "Running Only")) : ""}${pick("all", L("全选", "All"))}${pick("none", L("清空", "Clear"))}</div>
    </div>
    <div class="run-chips" role="group" aria-label="${L("选择要绘制的 run", "Select runs to plot")}">${chips}</div>
  </div>`;
}

function toggleLiveRun(id) {
  const set = State.liveConfig.activeRuns;
  if (set.has(id)) set.delete(id);
  else set.add(id);
  const wrap = $("liveRunsWrap");
  if (wrap && $("liveCharts")) {
    wrap.innerHTML = runChipsHtml();
    refreshLiveChartsOnly();
  } else {
    renderLiveBody();
  }
}

function pickLiveRuns(mode) {
  const set = State.liveConfig.activeRuns;
  set.clear();
  const pick =
    mode === "all"
      ? State.runs
      : mode === "running"
        ? State.runs.filter((r) => r.status === "running")
        : [];
  pick.forEach((r) => set.add(r.id));
  const wrap = $("liveRunsWrap");
  if (wrap && $("liveCharts")) {
    wrap.innerHTML = runChipsHtml();
    refreshLiveChartsOnly();
  } else {
    renderLiveBody();
  }
}

function groupKeysBySection(keys) {
  const sections = groupBy(keys, sectionOf);
  return [...sections.entries()]
    .sort(([a], [b]) => sectionRank(a) - sectionRank(b) || a.localeCompare(b))
    .map(([name, ks]) => [name, ks.sort()]);
}

function liveSectionHtml(name, keys) {
  const open = !State.liveConfig.collapsed.has(name);
  const displayName = name === OTHER_SECTION ? L("其他", "Other") : name;
  const cards = keys
    .map(
      (key) => `<div class="card" data-testid="chart-${esc(key)}">
        <div class="card-header"><h3 class="card-title" title="${esc(key)}">${esc(name === OTHER_SECTION ? key : shortKey(key))}</h3>${svgButton(key)}</div>
        <div class="chart-box" data-chart-key="${esc(key)}"></div>
      </div>`,
    )
    .join("");
  return `<details class="metric-section" data-section="${esc(name)}"${open ? " open" : ""}>
    <summary>${esc(displayName)} <span class="meta">${L(`${keys.length} 个指标`, `${keys.length} ${keys.length === 1 ? "metric" : "metrics"}`)}</span></summary>
    <div class="chart-grid">${cards}</div>
  </details>`;
}

function renderLiveCharts(host, res) {
  if (!res) {
    host.innerHTML = emptyCard(
      L("在上方选择至少一个 run 以绘制曲线。", "Select at least one run above to plot curves."),
    );
    return;
  }
  if (!res.ok) {
    host.innerHTML = emptyCard(esc(res.error));
    return;
  }
  const bySeries = groupBy(res.series || [], (s) => s.key);
  if (!bySeries.size) {
    host.innerHTML = emptyCard(
      L(
        `所选 run 在「${esc(axisLabel(State.liveConfig.xAxis))}」上还没有数据点。换一个 X 轴，或等待训练脚本调用 <code>run.log()</code>。`,
        `Selected runs have no points along "${esc(axisLabel(State.liveConfig.xAxis))}" yet. Switch X axis or wait for <code>run.log()</code>.`,
      ),
    );
    return;
  }
  const sections = groupKeysBySection([...bySeries.keys()]);
  host.innerHTML = sections
    .map(([name, keys]) => liveSectionHtml(name, keys))
    .join("");
  const draw = (details) => {
    const boxes = details.querySelectorAll(".chart-box[data-chart-key]");
    if (!boxes.length) return;
    const sharedW = Math.round(boxes[0].clientWidth || 0);
    boxes.forEach((box) => {
      if (!box.firstChild)
        drawLiveChart(
          box,
          box.dataset.chartKey,
          bySeries.get(box.dataset.chartKey) || [],
          sharedW,
        );
    });
  };
  host.querySelectorAll("details.metric-section").forEach((details) => {
    if (details.open) draw(details);
    details.addEventListener("toggle", () => {
      const name = details.dataset.section;
      if (details.open) State.liveConfig.collapsed.delete(name);
      else State.liveConfig.collapsed.add(name);
      if (details.open) draw(details);
    });
  });
}

function drawLiveChart(box, key, series, width = 0) {
  const cfg = State.liveConfig;
  const list = series.map((s) => ({
    label: s.run_name || s.run_id,
    color: State.runColors[s.run_id],
    points: s.points,
  }));
  Charts.renderLineChart(box, list, {
    ...(width >= 240 ? { width } : {}),
    legend: false,
    metricKey: key,
    ema: cfg.ema,
    logY: cfg.logY,
    xLabel: axisLabel(cfg.xAxis),
    ariaLabel: L(
      `${key} 随 ${axisLabel(cfg.xAxis)} 变化`,
      `${key} vs ${axisLabel(cfg.xAxis)}`,
    ),
  });
}

async function seedDemo() {
  const res = await Utils.api("/api/demo", { method: "POST", body: "{}" });
  if (!res.ok) {
    Utils.toast(
      L(`载入演示数据失败：${res.error}`, `Failed to load demo data: ${res.error}`),
    );
    return;
  }
  Utils.toast(L("已载入演示数据", "Demo data loaded"));
  refreshAll();
}

// ---------------------------------------------------------------------------
// 2. Runs
// ---------------------------------------------------------------------------

function filteredRuns() {
  const cfg = State.runsConfig;
  const q = cfg.query.trim().toLowerCase();
  const text = (r) =>
    [r.name, r.id, r.group_id, r.idea_id, r.summary, ...(r.tags || [])]
      .join(" ")
      .toLowerCase();
  return State.runs.filter(
    (r) =>
      (!cfg.domain || (r.domain || "general") === cfg.domain) &&
      (!cfg.status || r.status === cfg.status) &&
      (!q || text(r).includes(q)),
  );
}

function runsMetricCols(runs) {
  const all = metricKeysOf(runs).sort(byMetricRank);
  const chosen = State.runsConfig.metricCols;
  if (chosen) return chosen.filter((k) => all.includes(k));
  return distinctMetricKeys(all, runs).slice(0, 5);
}

function hasMultiSeedGroups() {
  return [
    ...groupBy(
      State.runs.filter((r) => r.group_id),
      (r) => r.group_id,
    ).values(),
  ].some((g) => g.length > 1);
}

function statusOptionsHtml() {
  const cfg = State.runsConfig;
  const counts = groupBy(State.runs, (r) => r.status);
  const statuses = Utils.RUN_STATUSES.filter(
    (s) => counts.has(s) || s === cfg.status,
  );
  return [
    opt(
      "",
      L(`全部状态（${State.runs.length}）`, `All Statuses (${State.runs.length})`),
      !cfg.status,
    ),
    ...statuses.map((s) =>
      opt(
        s,
        L(`${s}（${counts.get(s)?.length || 0}）`, `${s} (${counts.get(s)?.length || 0})`),
        s === cfg.status,
      ),
    ),
  ].join("");
}

function runsToolbarHtml() {
  const cfg = State.runsConfig;
  const domains = [...new Set(State.runs.map((r) => r.domain || "general"))];
  const domainSel =
    domains.length > 1
      ? `<label class="field"><span class="sr-only">${L("领域", "Domain")}</span><select id="runsDomain" data-testid="runs-domain">${opt("", L("全部领域", "All Domains"), !cfg.domain)}${domains.map((d) => opt(d, d, d === cfg.domain)).join("")}</select></label>`
      : "";
  const groupToggle = hasMultiSeedGroups()
    ? `<label class="field"><input id="runsGroup" type="checkbox" ${cfg.groupBy ? "checked" : ""} data-testid="runs-group" /> ${L("按 group 合并 seed", "Group by seed")}</label>`
    : "";
  return `<input id="runsQuery" type="search" placeholder="${L("搜索名称、group、标签、结论", "Search name, group, tags, summary")}" value="${esc(cfg.query)}" aria-label="${L("搜索 run", "Search runs")}" data-testid="runs-search" />
    ${domainSel}
    <label class="field"><span class="sr-only">${L("状态", "Status")}</span><select id="runsStatus" data-testid="runs-status">${statusOptionsHtml()}</select></label>
    ${groupToggle}
    <details class="menu"><summary class="btn btn-xs" data-testid="runs-columns">${L("指标列", "Columns")}</summary><div class="menu-panel" id="runsColsPanel"></div></details>
    <details class="menu"><summary class="btn btn-xs" data-testid="runs-export">${L("导出", "Export")}</summary><div class="menu-panel">
      <button type="button" class="btn btn-ghost btn-xs" data-action="export-latex" data-testid="export-latex">${L("LaTeX 表格", "LaTeX Table")}</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="show-tsv" data-testid="export-tsv">results.tsv</button>
    </div></details>`;
}

function renderRunsView(root) {
  if (!State.runs.length) {
    root.innerHTML = `${viewHeader(L("实验", "Runs"))}${emptyCard(L("这个工作区还没有 run。到「实况」查看接入 SDK 的示例代码，或用右上角「导入」载入历史日志。", 'No runs in this workspace yet. Check "Live" for an SDK snippet or click "Import" above to load existing logs.'), "runs-empty")}`;
    return;
  }
  const cfg = State.runsConfig;
  root.innerHTML = `${viewHeader(L("实验", "Runs"), runsToolbarHtml(), runCountSummary(State.runs))}<div id="runsSelection"></div><div id="runsTable"></div>`;
  $("runsQuery").addEventListener("input", (ev) => {
    cfg.query = ev.target.value;
    clearTimeout(State.runsQueryTimer);
    State.runsQueryTimer = setTimeout(() => {
      State.runsQueryTimer = null;
      drawRunsTable();
    }, 120);
  });
  $("runsStatus").addEventListener("change", (ev) => {
    cfg.status = ev.target.value;
    drawRunsTable();
  });
  $("runsDomain")?.addEventListener("change", (ev) => {
    cfg.domain = ev.target.value;
    drawRunsTable();
  });
  $("runsGroup")?.addEventListener("change", (ev) => {
    cfg.groupBy = ev.target.checked;
    drawRunsTable();
  });
  State.viewRefresh = refreshRunsView;
  drawRunsTable();
}

function refreshRunsView() {
  if (!$("runsTable")) {
    renderCurrentView();
    return;
  }
  const summary = document.querySelector('[data-testid="view-summary"]');
  if (summary) summary.textContent = runCountSummary(State.runs);
  const status = $("runsStatus");
  if (status && document.activeElement !== status)
    status.innerHTML = statusOptionsHtml();
  drawRunsTable();
}

function sortValue(run, key) {
  if (key === "created") return run.created_at || 0;
  if (key === "name") return run.name || "";
  if (key === "status") return run.status || "";
  if (key === "duration") return Number(Utils.runDuration(run)) || 0;
  const v = runMetrics(run)[key.slice(2)];
  return isNum(v) ? v : null;
}

function groupRow(gid, members, cols) {
  const stats = {};
  for (const k of cols)
    stats[k] = Utils.describe(
      members.map((m) => runMetrics(m)[k]).filter(isNum),
    );
  const durations = members.map((m) => Number(Utils.runDuration(m)) || 0);
  return {
    kind: "group",
    id: gid,
    runs: members,
    stats,
    created: Math.max(...members.map((m) => m.created_at || 0)),
    meanDuration: durations.reduce((a, b) => a + b, 0) / durations.length,
  };
}

function rowValue(row, key) {
  if (row.kind === "run") return sortValue(row.run, key);
  if (key.startsWith("m:")) {
    const s = row.stats[key.slice(2)];
    return s && s.n ? s.mean : null;
  }
  const map = {
    created: row.created,
    name: row.id,
    status: "",
    duration: row.meanDuration,
  };
  return map[key] ?? null;
}

function compareRows(a, b) {
  const { key, dir } = State.runsConfig.sort;
  const va = rowValue(a, key);
  const vb = rowValue(b, key);
  if (va === null || vb === null) return (va === null) - (vb === null);
  const d = typeof va === "string" ? va.localeCompare(String(vb)) : va - vb;
  return dir === "asc" ? d : -d;
}

function buildRunRows(runs, cols) {
  if (!State.runsConfig.groupBy)
    return runs.map((run) => ({ kind: "run", run }));
  const rows = [];
  for (const [gid, members] of groupBy(runs, (r) => r.group_id || "")) {
    if (gid && members.length > 1) rows.push(groupRow(gid, members, cols));
    else members.forEach((run) => rows.push({ kind: "run", run }));
  }
  return rows;
}

function sortTh(label, key, numeric = false) {
  const s = State.runsConfig.sort;
  const aria =
    s.key === key ? (s.dir === "asc" ? "ascending" : "descending") : "none";
  return `<th class="${numeric ? "num" : ""}" aria-sort="${aria}"><button type="button" class="sort-btn" data-action="sort-runs" data-arg="${esc(key)}" title="${esc(label)}">${esc(label)}</button></th>`;
}

function sortRunsBy(key) {
  const s = State.runsConfig.sort;
  if (s.key === key) s.dir = s.dir === "asc" ? "desc" : "asc";
  else {
    const metric = key.startsWith("m:") ? key.slice(2) : "";
    s.key = key;
    s.dir =
      key === "name" || (metric && Utils.lowerIsBetter(metric))
        ? "asc"
        : "desc";
  }
  drawRunsTable();
}

function computeCell(run) {
  const cost =
    Number(run.cu_cost) > 0 ? ` · ${Utils.fmtNum(run.cu_cost, 2)} CU` : "";
  const sub = `${esc(run.compute_source || "")}${cost}`;
  return `${esc(run.gpu_type || "—")}${sub ? `<span class="cell-sub">${sub}</span>` : ""}`;
}

function metricTd(v, best) {
  const cls = isNum(v) && v === best ? "num best" : "num";
  return `<td class="${cls}">${isNum(v) ? Utils.fmtNum(v) : "—"}</td>`;
}

function runRowHtml(run, cols, best, layout, member = false) {
  const sel = State.selectedRunIds.has(run.id);
  const metrics = runMetrics(run);
  const sub = [run.group_id, run.idea_id].filter(Boolean).map(esc).join(" · ");
  const git = run.git_commit
    ? `${esc(run.git_commit.slice(0, 7))}${run.git_dirty ? " *" : ""}`
    : "—";
  return `<tr data-run-id="${esc(run.id)}" class="${sel ? "selected" : ""}${member ? " member-row" : ""}">
    <td><input type="checkbox" data-action="select-run" data-arg="${esc(run.id)}" ${sel ? "checked" : ""} aria-label="${L(`选择 ${esc(run.name)}`, `Select ${esc(run.name)}`)}" /></td>
    <td><button type="button" class="link-btn" data-action="open-run" data-arg="${esc(run.id)}">${esc(run.name)}</button>${sub ? `<span class="cell-sub">${sub}</span>` : ""}</td>
    <td>${Utils.statusPill(run.status)}</td>
    ${layout.showDomain ? `<td>${esc(run.domain || "general")}</td>` : ""}
    ${cols.map((k) => metricTd(metrics[k], best[k])).join("")}
    <td class="num" data-duration-run="${esc(run.id)}">${Utils.fmtDur(Utils.runDuration(run))}</td>
    ${layout.showCompute ? `<td>${computeCell(run)}</td>` : ""}
    ${layout.showGit ? `<td class="mono" title="${run.git_dirty ? L("有未提交修改", "Uncommitted changes") : ""}">${git}</td>` : ""}
    <td class="wrap">${esc(run.summary || "")}</td>
  </tr>`;
}

function statusSummaryHtml(runs) {
  return [...groupBy(runs, (r) => r.status)]
    .map(
      ([s, list]) =>
        `${Utils.statusPill(s)}${list.length > 1 ? `<span class="meta"> ×${list.length}</span>` : ""}`,
    )
    .join(" ");
}

function groupMetricTd(stats, best, key) {
  if (!stats || !stats.n) return `<td class="num">—</td>`;
  const cls = stats.mean === best?.[key] ? "num best" : "num";
  const spread =
    stats.n > 1
      ? `<span class="cell-sub">± ${Utils.fmtNum(stats.std)}</span>`
      : "";
  return `<td class="${cls}">${Utils.fmtNum(stats.mean)}${spread}</td>`;
}

function groupRowHtml(row, cols, best, layout) {
  const ids = row.runs.map((r) => r.id);
  const selCount = ids.filter((id) => State.selectedRunIds.has(id)).length;
  const expanded = State.runsConfig.expanded.has(row.id);
  const head = `<tr class="group-row">
    <td><input type="checkbox" data-action="select-group" data-arg="${esc(row.id)}" ${selCount === ids.length ? "checked" : ""} data-indeterminate="${selCount > 0 && selCount < ids.length}" aria-label="${L(`选择 ${esc(row.id)} 的全部 seed`, `Select all seeds in ${esc(row.id)}`)}" /></td>
    <td><button type="button" class="link-btn" data-action="toggle-group" data-arg="${esc(row.id)}" aria-expanded="${expanded}">${expanded ? "▾" : "▸"} ${esc(row.id)}</button><span class="cell-sub">${L(`${ids.length} 个 seed · 均值 ± 标准差`, `${ids.length} seeds · Mean ± Std`)}</span></td>
    <td>${statusSummaryHtml(row.runs)}</td>
    ${layout.showDomain ? `<td>${esc(row.runs[0].domain || "general")}</td>` : ""}
    ${cols.map((k) => groupMetricTd(row.stats[k], best, k)).join("")}
    <td class="num">${Utils.fmtDur(row.meanDuration)}</td>
    ${layout.showCompute ? `<td>${esc(row.runs[0].gpu_type || "—")}</td>` : ""}
    ${layout.showGit ? "<td></td>" : ""}
    <td></td>
  </tr>`;
  const members = expanded
    ? [...row.runs]
        .sort(byCreatedDesc)
        .map((r) => runRowHtml(r, cols, {}, layout, true))
        .join("")
    : "";
  return head + members;
}

function drawRunsTable() {
  const host = $("runsTable");
  if (!host) return;
  const runs = filteredRuns();
  const cols = runsMetricCols(runs);
  const layout = {
    showDomain: new Set(State.runs.map((r) => r.domain || "general")).size > 1,
    showGit: runs.some((r) => r.git_commit),
    showCompute: !sharedCompute(State.runs),
  };
  const rows = buildRunRows(runs, cols).sort(compareRows);
  const best = bestValues(rows, cols, (row, k) => rowValue(row, `m:${k}`));
  const allSel =
    runs.length > 0 && runs.every((r) => State.selectedRunIds.has(r.id));
  const someSel = runs.some((r) => State.selectedRunIds.has(r.id));
  const head = `<tr>
    <th><input type="checkbox" data-action="select-all-runs" ${allSel ? "checked" : ""} data-indeterminate="${someSel && !allSel}" aria-label="${L("全选当前筛选结果", "Select all filtered runs")}" /></th>
    ${sortTh(L("名称", "Name"), "name")}${sortTh(L("状态", "Status"), "status")}${layout.showDomain ? `<th>${L("领域", "Domain")}</th>` : ""}
    ${cols.map((k) => sortTh(k, `m:${k}`, true)).join("")}
    ${sortTh(L("时长", "Duration"), "duration", true)}${layout.showCompute ? `<th>${L("算力", "Compute")}</th>` : ""}${layout.showGit ? "<th>Git</th>" : ""}<th>${L("结论", "Summary")}</th>
  </tr>`;
  const body = rows
    .map((row) =>
      row.kind === "group"
        ? groupRowHtml(row, cols, best, layout)
        : runRowHtml(row.run, cols, best, layout),
    )
    .join("");
  host.innerHTML = runs.length
    ? `<div class="table-wrap"><table class="data-table" data-testid="runs-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`
    : emptyCard(L("没有符合筛选条件的 run。", "No runs match the current filters."));
  host.querySelectorAll('[data-indeterminate="true"]').forEach((cb) => {
    cb.indeterminate = true;
  });
  drawSelectionBar();
  drawColsPanel(runs, cols);
}

function drawColsPanel(runs, cols) {
  const panel = $("runsColsPanel");
  if (!panel) return;
  const all = metricKeysOf(runs).sort(byMetricRank);
  panel.innerHTML = all.length
    ? all
        .map(
          (k) =>
            `<label><input type="checkbox" value="${esc(k)}" ${cols.includes(k) ? "checked" : ""} /> <span class="mono">${esc(k)}</span></label>`,
        )
        .join("")
    : `<p class="meta">${L("暂无数值指标", "No numeric metrics")}</p>`;
  panel.onchange = () => {
    State.runsConfig.metricCols = [
      ...panel.querySelectorAll("input:checked"),
    ].map((cb) => cb.value);
    drawRunsTable();
  };
}

function drawSelectionBar() {
  const host = $("runsSelection");
  if (!host) return;
  const n = State.selectedRunIds.size;
  if (!n) {
    host.innerHTML = "";
    return;
  }
  host.innerHTML = `<div class="selection-bar" data-testid="runs-selection">
    <strong>${L(`已选 ${n} 个 run`, `${n} selected`)}</strong>
    <button type="button" class="btn btn-xs" data-action="diff-runs" ${n < 2 ? `disabled title="${L("至少选择 2 个 run", "Select at least 2 runs")}"` : ""}>${L("对比配置与代码", "Compare Config & Code")}</button>
    <button type="button" class="btn btn-xs" data-action="live-selected">${L("在实况中查看", "View in Live")}</button>
    <label class="field">${L("标记为", "Set status")} <select id="bulkStatus" data-testid="runs-bulk-status">${opt("", L("选择状态…", "Select status…"), true)}${Utils.RUN_STATUSES.map((s) => opt(s, s, false)).join("")}</select></label>
    <button type="button" class="btn btn-danger btn-xs" data-action="delete-runs">${L("删除", "Delete")}</button>
    <button type="button" class="btn btn-ghost btn-xs" data-action="clear-selection">${L("取消选择", "Clear")}</button>
  </div>`;
  $("bulkStatus").addEventListener("change", (ev) =>
    bulkSetStatus(ev.target.value),
  );
}

function setRunsSelected(ids, on) {
  ids.forEach((id) =>
    on ? State.selectedRunIds.add(id) : State.selectedRunIds.delete(id),
  );
  const table = $("runsTable")?.querySelector?.('[data-testid="runs-table"]');
  if (table && !State.runsConfig.groupBy) {
    const idSet = new Set(ids);
    table.querySelectorAll("tbody tr[data-run-id]").forEach((tr) => {
      const rid = tr.dataset.runId;
      if (!idSet.has(rid)) return;
      tr.classList.toggle("selected", on);
      const cb = tr.querySelector('input[data-action="select-run"]');
      if (cb) cb.checked = on;
    });
    const visible = filteredRuns();
    const allSel =
      visible.length > 0 && visible.every((r) => State.selectedRunIds.has(r.id));
    const someSel = visible.some((r) => State.selectedRunIds.has(r.id));
    const headerCb = table.querySelector('input[data-action="select-all-runs"]');
    if (headerCb) {
      headerCb.checked = allSel;
      headerCb.indeterminate = someSel && !allSel;
    }
    drawSelectionBar();
    return;
  }
  drawRunsTable();
}

async function bulkSetStatus(status) {
  if (!status) return;
  const ids = [...State.selectedRunIds];
  const body = JSON.stringify({ status });
  const results = await Promise.all(
    ids.map((id) =>
      Utils.api(`/api/runs/${enc(id)}`, { method: "PATCH", body }),
    ),
  );
  const failed = results.filter((r) => !r.ok).length;
  Utils.toast(
    failed
      ? L(
          `${ids.length - failed} 个已更新，${failed} 个失败`,
          `Updated ${ids.length - failed}, failed ${failed}`,
        )
      : L(
          `已将 ${ids.length} 个 run 标记为 ${status}`,
          `Marked ${ids.length} run(s) as ${status}`,
        ),
  );
  refreshAll();
}

async function deleteSelectedRuns() {
  const ids = [...State.selectedRunIds];
  const ok = await confirmAction(
    L("删除 run", "Delete Runs"),
    L(
      `将永久删除 ${ids.length} 个 run 及其指标、样本和报告，无法恢复。`,
      `Permanently delete ${ids.length} run(s) along with their metrics, samples, and reports? This cannot be undone.`,
    ),
    L(`删除 ${ids.length} 个 run`, `Delete ${ids.length} Run(s)`),
  );
  if (!ok) return;
  await Promise.all(
    ids.map((id) => Utils.api(`/api/runs/${enc(id)}`, { method: "DELETE" })),
  );
  State.selectedRunIds.clear();
  Utils.toast(L(`已删除 ${ids.length} 个 run`, `Deleted ${ids.length} run(s)`));
  refreshAll();
}

function diffTableHtml(map, runs, label) {
  const rows = Object.entries(map || {});
  if (!rows.length) return "";
  const head = `<tr><th>${label}</th>${runs.map((r) => `<th>${esc(r.name)}</th>`).join("")}</tr>`;
  const body = rows
    .map(
      ([k, vals]) =>
        `<tr><td class="mono">${esc(k)}</td>${runs.map((r) => `<td class="mono wrap">${esc(fmtVal(vals[r.id]))}</td>`).join("")}</tr>`,
    )
    .join("");
  return `<div class="table-wrap"><table class="data-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
}

function configDiffText(changed, runs) {
  const lines = Object.entries(changed).map(
    ([k, vals]) =>
      `${k}: ${runs.map((r) => `${r.name}=${fmtVal(vals[r.id])}`).join(" | ")}`,
  );
  return [
    `config diff (${runs.map((r) => r.name).join(" vs ")})`,
    ...lines,
  ].join("\n");
}

async function openDiffModal() {
  const ids = [...State.selectedRunIds];
  const res = await Utils.api(`/api/diff?run_ids=${enc(ids.join(","))}`);
  if (!res.ok) {
    Utils.toast(L(`对比失败：${res.error}`, `Diff failed: ${res.error}`));
    return;
  }
  const runs = res.runs || [];
  const changedCount = Object.keys(res.changed_config || {}).length;
  const common = Object.entries(res.common_config || {});
  const commits = runs
    .map(
      (r) =>
        `${esc(r.name)}${L("：", ": ")}<code>${esc((r.git_commit || L("无记录", "none")).slice(0, 10))}</code>`,
    )
    .join(" · ");
  const diffs = runs.filter((r) => res.git_diffs?.[r.id]);
  const sendBtn = changedCount
    ? terminalBtn(
        configDiffText(res.changed_config, runs),
        "diff-send-terminal",
      )
    : "";
  openModal(
    L(`对比 ${runs.length} 个 run`, `Compare ${runs.length} Runs`),
    `<h4>${L(`不同的配置（${changedCount} 项）`, `Changed Config (${changedCount})`)}</h4>
    ${diffTableHtml(res.changed_config, runs, L("参数", "Param")) || `<p class="meta">${L("所选 run 的配置完全一致。", "Selected runs have identical configs.")}</p>`}
    ${sendBtn ? `<div class="modal-actions">${sendBtn}</div>` : ""}
    ${Object.keys(res.changed_env || {}).length ? `<h4>${L("不同的运行环境", "Changed Environment")}</h4>${diffTableHtml(res.changed_env, runs, L("环境", "Env"))}` : ""}
    ${common.length ? `<details><summary class="meta">${L(`相同的配置（${common.length} 项）`, `Shared Config (${common.length})`)}</summary>${kvTable(common.map(([k, v]) => [k, fmtVal(v)]))}</details>` : ""}
    <h4>${L("代码版本", "Git Commits")}</h4><p class="meta">${commits}</p>
    ${diffs.length ? diffs.map((r) => `<h4>${L(`${esc(r.name)} 的未提交改动`, `Uncommitted Diff — ${esc(r.name)}`)}</h4>${Utils.renderGitDiff(res.git_diffs[r.id])}`).join("") : `<p class="meta">${L("这些 run 都没有记录未提交的代码改动。", "No uncommitted git diffs recorded for these runs.")}</p>`}`,
    "diff",
  );
}

async function exportLatex() {
  const cfg = State.runsConfig;
  const runs = State.selectedRunIds.size
    ? State.runs.filter((r) => State.selectedRunIds.has(r.id))
    : filteredRuns();
  const metrics = runsMetricCols(runs);
  const higher = Object.fromEntries(
    metrics.map((k) => [k, !Utils.lowerIsBetter(k)]),
  );
  const payload = {
    run_ids: runs.map((r) => r.id),
    metrics,
    higher_is_better: higher,
    group_by: cfg.groupBy ? "group_id" : "",
  };
  const res = await Utils.api("/api/export/latex", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    Utils.toast(L(`导出失败：${res.error}`, `Export failed: ${res.error}`));
    return;
  }
  const scope = State.selectedRunIds.size
    ? L("所选", "Selected")
    : L("当前筛选的", "Filtered");
  openModal(
    L("LaTeX 表格", "LaTeX Table"),
    `<p class="meta">${L(`${scope} ${runs.length} 个 run × ${metrics.length} 个指标（与表格中的指标列一致）。booktabs 格式，按指标方向自动加粗最优、下划线次优${cfg.groupBy ? "；已按 group 输出均值 ± 标准差" : ""}。`, `${scope} ${runs.length} run(s) × ${metrics.length} metric(s) matching visible columns. booktabs format with bold best & underlined runner-up${cfg.groupBy ? "; aggregated by group (Mean ± Std)" : ""}.`)}</p>
    <textarea id="latexOut" rows="14" readonly data-testid="latex-output">${esc(res.latex)}</textarea>
    <div class="modal-actions"><button type="button" class="btn btn-primary btn-xs" data-action="copy-field" data-arg="latexOut">${L("复制", "Copy")}</button></div>`,
    "latex",
  );
}

async function showResultsTsv() {
  const res = await Utils.api("/api/results_tsv");
  if (!res.ok) {
    Utils.toast(
      L(`读取 results.tsv 失败：${res.error}`, `Failed to load results.tsv: ${res.error}`),
    );
    return;
  }
  openModal(
    "results.tsv",
    `<p class="meta mono">${esc(res.path)}</p>
    <pre class="diff-block" id="tsvOut">${esc(res.content)}</pre>
    <div class="modal-actions"><button type="button" class="btn btn-primary btn-xs" data-action="copy-field" data-arg="tsvOut">${L("复制", "Copy")}</button></div>`,
    "tsv",
  );
}

// ---------------------------------------------------------------------------
// 3. Ideas (hypotheses + kill tests + evidence)
// ---------------------------------------------------------------------------

function evidenceRuns(idea) {
  const ids = new Set((idea.linked_run_details || []).map((d) => d.id));
  State.runs.forEach((r) => {
    if (r.idea_id === idea.id) ids.add(r.id);
  });
  return [...ids].map(runById).filter(Boolean);
}

function ideaFilterSeg() {
  const counts = groupBy(State.ideas, (i) => i.status);
  const items = [
    ["all", L("全部", "All"), State.ideas.length],
    ...Utils.IDEA_STATUSES.map((s) => [s, s, counts.get(s)?.length || 0]),
  ];
  const buttons = items
    .map(
      ([v, l, n]) =>
        `<button type="button" aria-pressed="${State.ideaFilter === v}" data-action="idea-filter" data-arg="${v}">${l}<span class="count">${n}</span></button>`,
    )
    .join("");
  return `<div class="seg" role="group" aria-label="${L("按状态筛选假设", "Filter ideas by status")}" data-testid="idea-filter">${buttons}</div>`;
}

function renderIdeasView(root) {
  destroyIdeaEditor();
  const controls = `${State.ideas.length ? ideaFilterSeg() : ""}<button type="button" class="btn btn-primary btn-xs" data-action="new-idea" data-testid="idea-new">${L("新建假设", "New Idea")}</button>`;
  const header = viewHeader(
    L("假设", "Ideas"),
    controls,
    State.ideas.length
      ? L(`${State.ideas.length} 个假设`, `${State.ideas.length} ${State.ideas.length === 1 ? "idea" : "ideas"}`)
      : "",
  );
  if (!State.ideas.length) {
    root.innerHTML = `${header}${emptyCard(L("还没有假设。每个假设写清楚可被证伪的 kill test，训练时用 <code>idea_id</code> 关联 run，证据会自动汇总到这里。", "No hypotheses yet. Write a falsifiable kill test for each idea and pass <code>idea_id</code> when logging runs to collect evidence here."), "ideas-empty")}`;
    return;
  }
  if (!State.ideas.some((i) => i.id === State.selectedIdeaId))
    State.selectedIdeaId = State.ideas[0].id;
  root.innerHTML = `${header}<div class="split">
    <nav aria-label="${L("假设列表", "Ideas list")}"><ul class="idea-list" id="ideaList"></ul></nav>
    <section id="ideaDetail"></section>
  </div>`;
  drawIdeaList();
  drawIdeaDetail();
  State.viewRefresh = refreshIdeasView;
  State.viewCleanup = destroyIdeaEditor;
}

// Rebuilding the form recreates the Vditor editor, so SSE refreshes only do it
// when the saved idea itself changed and the user is not in the middle of editing.
function refreshIdeasView() {
  const idea = State.ideas.find((i) => i.id === State.selectedIdeaId);
  const editing = $("ideaDetail")?.contains(document.activeElement);
  const keep =
    editing ||
    State.ideaDrafts.has(draftKey(idea?.id)) ||
    IdeaEditor.shown === ideaSignature(idea);
  if (!idea || !$("ideaList") || !keep) {
    renderCurrentView();
    return;
  }
  drawIdeaList();
  drawEvidence(idea);
}

const IdeaEditor = { instance: null, token: 0, shown: "" };

function ideaSignature(idea) {
  if (!idea) return "";
  const { id, title, status, domain, kill_test, body, papers } = idea;
  return JSON.stringify([id, title, status, domain, kill_test, body, papers]);
}

function runHint() {
  return {
    key: "@",
    hint: (query) => {
      const q = query.toLowerCase();
      return State.runs
        .filter((r) => `${r.id} ${r.name || ""}`.toLowerCase().includes(q))
        .slice(0, 8)
        .map((r) => ({
          value: `@${r.id}`,
          html: `<span class="mono">@${esc(r.id)}</span> <span class="meta">${esc(r.name || "")} · ${esc(r.status || "")}</span>`,
        }));
    },
  };
}

async function mountIdeaEditor(idea, body) {
  const host = $("ideaBodyEditor");
  if (!host) return;
  const token = ++IdeaEditor.token;
  let editor;
  try {
    editor = await MdEditor.create(host, {
      value: body,
      minHeight: 360,
      placeholder: L(
        "笔记（Markdown）。输入 @ 可引用 run",
        "Notes (Markdown). Type @ to link a run",
      ),
      hints: [runHint()],
      onInput: () => {
        if (IdeaEditor.instance === editor) onIdeaInput(idea);
      },
    });
  } catch (err) {
    if (token === IdeaEditor.token)
      host.innerHTML = `<p class="meta">${L(`笔记编辑器加载失败：${esc(err.message)}。刷新页面重试；已保存的笔记不受影响。`, `Failed to load note editor: ${esc(err.message)}. Reload to retry; saved notes are intact.`)}</p>`;
    return;
  }
  if (token !== IdeaEditor.token) {
    MdEditor.destroy(editor);
    return;
  }
  IdeaEditor.instance = editor;
}

function flushIdeaDraft() {
  if (!State.ideaDraftTimer) return;
  clearTimeout(State.ideaDraftTimer);
  State.ideaDraftTimer = null;
  const idea = State.ideaDraftPending;
  State.ideaDraftPending = null;
  if (idea && $("ideaForm")) {
    State.ideaDrafts.set(draftKey(idea.id), collectIdeaForm(idea));
  }
}

function destroyIdeaEditor() {
  flushIdeaDraft();
  IdeaEditor.token += 1;
  MdEditor.destroy(IdeaEditor.instance);
  IdeaEditor.instance = null;
  IdeaEditor.shown = "";
}

function ideaBody(idea) {
  if (IdeaEditor.instance) return IdeaEditor.instance.getValue();
  const draft = State.ideaDrafts.get(draftKey(idea.id));
  return draft ? draft.body : idea.body || "";
}

function ideaItemHtml(idea) {
  const current = idea.id === State.selectedIdeaId;
  const draft = State.ideaDrafts.has(draftKey(idea.id))
    ? `<span class="pill pill-amber">${L("未保存", "Unsaved")}</span>`
    : "";
  const rc = evidenceRuns(idea).length;
  return `<li><button type="button" class="idea-item" aria-current="${current}" data-action="select-idea" data-arg="${esc(idea.id)}">
    <div class="title">${esc(idea.title || idea.id)}</div>
    <div class="meta-row"><span class="meta mono">${esc(idea.id)}</span>${Utils.statusPill(idea.status)}<span class="meta">${L(`${rc} 个 run`, `${rc} ${rc === 1 ? "run" : "runs"}`)}</span>${draft}</div>
  </button></li>`;
}

function drawIdeaList() {
  const host = $("ideaList");
  if (!host) return;
  const list = State.ideas.filter(
    (i) => State.ideaFilter === "all" || i.status === State.ideaFilter,
  );
  host.innerHTML = list.length
    ? list.map(ideaItemHtml).join("")
    : `<li class="meta">${L(`没有状态为 ${esc(State.ideaFilter)} 的假设。`, `No ideas with status "${esc(State.ideaFilter)}".`)}</li>`;
}

function papersHtml(papers) {
  if (!papers?.length) return "";
  const links = papers
    .map(
      (p) =>
        `<a href="${esc(p.url || "#")}" target="_blank" rel="noopener">${esc(p.title || p.url)}</a>`,
    )
    .join(L("；", "; "));
  return `<p class="meta">${L("文献：", "Papers: ")}${links}</p>`;
}

function ideaFormHtml(idea, d) {
  const dirty = State.ideaDrafts.has(draftKey(idea.id));
  return `<form id="ideaForm" class="card" data-testid="idea-form" autocomplete="off">
    <div class="idea-fields">
      <label><span class="sr-only">${L("标题", "Title")}</span><input type="text" name="title" value="${esc(d.title || "")}" placeholder="${L("一句话陈述一个可被证伪的假设", "State a falsifiable hypothesis in one sentence")}" data-testid="idea-title" /></label>
      <label class="field">${L("状态", "Status")} <select name="status" data-testid="idea-status">${Utils.IDEA_STATUSES.map((s) => opt(s, s, s === d.status)).join("")}</select></label>
      <label class="field">${L("领域", "Domain")} <select name="domain">${DOMAINS.map((x) => opt(x, x, x === d.domain)).join("")}</select></label>
    </div>
    <label class="block-label">${L("Kill test（满足即判定假设不成立）", "Kill test (falsification criterion)")}<input class="kill-test" type="text" name="kill_test" value="${esc(d.kill_test || "")}" placeholder="${L("例如：3 个 seed 下 plain-56 的训练误差不高于 plain-20", "e.g. Across 3 seeds, plain-56 train error is not higher than plain-20")}" data-testid="idea-kill-test" /></label>
    ${papersHtml(d.papers || idea.papers)}
    <div class="card-header"><h2 class="card-title">${L("证据", "Evidence")}</h2><span class="meta">${L(`关联到 ${esc(idea.id)} 的 run`, `Runs linked to ${esc(idea.id)}`)}</span></div>
    <div id="ideaEvidence" data-testid="idea-evidence"></div>
    <div class="card-header">
      <h2 class="card-title">${L("笔记", "Notes")}</h2>
      <div class="controls-row">
        <input type="text" id="arxivInput" placeholder="${L("arXiv 编号或链接", "arXiv ID or URL")}" aria-label="${L("arXiv 编号或链接", "arXiv ID or URL")}" />
        <button type="button" class="btn btn-xs" data-action="insert-arxiv">${L("插入引用", "Insert Citation")}</button>
      </div>
    </div>
    <div class="idea-body-editor" id="ideaBodyEditor" role="group" aria-label="${L("笔记（Markdown，输入 @ 可引用 run）", "Notes (Markdown, type @ to link runs)")}" data-testid="idea-body"></div>
    <div class="modal-actions">
      <span class="meta" id="ideaDirtyNote" role="status">${dirty ? L("有未保存的修改", "Unsaved changes") : ""}</span>
      <button type="button" class="btn btn-danger btn-xs" data-action="delete-idea" data-arg="${esc(idea.id)}">${L("删除", "Delete")}</button>
      <button type="submit" class="btn btn-primary btn-xs" data-testid="idea-save">${L("保存", "Save")}</button>
    </div>
  </form>`;
}

function drawIdeaDetail() {
  const host = $("ideaDetail");
  if (!host) return;
  destroyIdeaEditor();
  const idea = State.ideas.find((i) => i.id === State.selectedIdeaId);
  if (!idea) {
    host.innerHTML = emptyCard(L("在左侧选择一个假设。", "Select an idea on the left."));
    return;
  }
  const draft = State.ideaDrafts.get(draftKey(idea.id));
  host.innerHTML = ideaFormHtml(idea, draft || idea);
  const form = $("ideaForm");
  form.addEventListener("input", (ev) => {
    if (ev.target.id !== "arxivInput") onIdeaInput(idea);
  });
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    // Vditor's toolbar and hint buttons have no type="button", so they submit too.
    if (!ev.submitter?.closest(".vditor")) saveIdea(idea);
  });
  form.addEventListener("keydown", (ev) => onIdeaKeydown(ev, idea));
  IdeaEditor.shown = ideaSignature(idea);
  mountIdeaEditor(idea, (draft || idea).body || "");
  drawEvidence(idea);
}

function onIdeaKeydown(ev, idea) {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") {
    ev.preventDefault();
    saveIdea(idea);
  } else if (ev.key === "Enter" && ev.target.id === "arxivInput") {
    ev.preventDefault();
    insertArxiv();
  }
}

function collectIdeaForm(idea) {
  const fd = new FormData($("ideaForm"));
  const prev = State.ideaDrafts.get(draftKey(idea.id));
  return {
    title: String(fd.get("title") || ""),
    status: String(fd.get("status") || "backlog"),
    domain: String(fd.get("domain") || "general"),
    kill_test: String(fd.get("kill_test") || ""),
    body: ideaBody(idea),
    papers: prev?.papers || idea.papers || [],
  };
}

function onIdeaInput(idea) {
  const key = draftKey(idea.id);
  const wasDirty = State.ideaDrafts.has(key);
  const note = $("ideaDirtyNote");
  const dirtyText = L("有未保存的修改", "Unsaved changes");
  if (note && note.textContent !== dirtyText) note.textContent = dirtyText;
  if (!wasDirty) {
    State.ideaDrafts.set(key, collectIdeaForm(idea));
    drawIdeaList();
    return;
  }
  State.ideaDraftPending = idea;
  clearTimeout(State.ideaDraftTimer);
  State.ideaDraftTimer = setTimeout(flushIdeaDraft, 150);
}

async function saveIdea(idea) {
  flushIdeaDraft();
  const form = collectIdeaForm(idea);
  const payload = {
    ...form,
    priority: idea.priority,
    linked_runs: idea.linked_runs || [],
  };
  const res = await Utils.api(`/api/ideas/${enc(idea.id)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    Utils.toast(
      L(
        `保存失败：${res.error}。修改仍保留在页面里，可稍后重试。`,
        `Save failed: ${res.error}. Your edits remain on the page; retry shortly.`,
      ),
    );
    return;
  }
  State.ideaDrafts.delete(draftKey(idea.id));
  const note = $("ideaDirtyNote");
  if (note) note.textContent = L("已保存", "Saved");
  Utils.toast(L(`已保存 ${idea.id}`, `Saved ${idea.id}`));
  refreshAll();
}

async function createIdea() {
  const payload = {
    title: L("未命名假设", "Untitled Hypothesis"),
    status: "backlog",
    domain: workspaceMeta().default_domain || "general",
    kill_test: "",
    body: L(
      "## 动机\n\n## 方法\n\n## 预期结果\n\n## 实验记录\n- 引用 run：@run_id\n",
      "## Motivation\n\n## Method\n\n## Expected Outcome\n\n## Experiment Log\n- Link run: @run_id\n",
    ),
  };
  const res = await Utils.api("/api/ideas", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  if (!res.ok || !res.idea) {
    Utils.toast(
      L(
        `新建失败：${res.error || "服务器未返回假设"}`,
        `Create failed: ${res.error || "server returned no idea"}`,
      ),
    );
    return;
  }
  State.selectedIdeaId = res.idea.id;
  State.ideaFilter = "all";
  history.replaceState(null, "", routeHash("ideas"));
  await refreshAll();
  const title = $("ideaForm")?.elements.title;
  if (title) {
    title.focus();
    title.select();
  }
}

async function deleteIdea(id) {
  const ok = await confirmAction(
    L("删除假设", "Delete Idea"),
    L(
      `将删除 ${id}.md，关联 run 不受影响。`,
      `Delete ${id}.md? Linked runs will not be affected.`,
    ),
    L("删除", "Delete"),
  );
  if (!ok) return;
  const res = await Utils.api(`/api/ideas/${enc(id)}`, { method: "DELETE" });
  if (!res.ok) {
    Utils.toast(L(`删除失败：${res.error}`, `Delete failed: ${res.error}`));
    return;
  }
  if (State.ideaDraftPending?.id === id) {
    clearTimeout(State.ideaDraftTimer);
    State.ideaDraftTimer = null;
    State.ideaDraftPending = null;
  }
  State.ideaDrafts.delete(draftKey(id));
  State.selectedIdeaId = null;
  history.replaceState(null, "", routeHash("ideas"));
  refreshAll();
}

async function insertArxiv() {
  const input = $("arxivInput");
  const idea = State.ideas.find((i) => i.id === State.selectedIdeaId);
  const value = input?.value.trim();
  if (!value || !idea) return;
  const res = await Utils.api("/api/ideas/fetch_arxiv", {
    method: "POST",
    body: JSON.stringify({ url: value }),
  });
  if (!res.ok) {
    Utils.toast(
      L(`获取文献失败：${res.error}`, `Failed to fetch arXiv paper: ${res.error}`),
    );
    return;
  }
  const authors = res.authors || [];
  const who = `${authors.slice(0, 3).join(", ")}${authors.length > 3 ? L(" 等", " et al.") : ""}`;
  const quote = `\n\n> **${res.title}** (${res.published}) — ${who}\n> ${res.url}\n`;
  flushIdeaDraft();
  const draft = collectIdeaForm(idea);
  draft.body += quote;
  IdeaEditor.instance?.setValue(draft.body);
  draft.papers = [...draft.papers, { title: res.title, url: res.url }];
  State.ideaDrafts.set(draftKey(idea.id), draft);
  input.value = "";
  onIdeaInput(idea);
  State.ideaDrafts.set(draftKey(idea.id), {
    ...collectIdeaForm(idea),
    papers: draft.papers,
  });
  Utils.toast(
    L(`已插入 ${res.arxiv_id}，保存后生效`, `Inserted ${res.arxiv_id} — save to persist`),
  );
}

function selectIdea(id) {
  State.selectedIdeaId = id;
  history.replaceState(null, "", routeHash("ideas"));
  drawIdeaList();
  drawIdeaDetail();
}

function evidenceRunTable(runs, cols) {
  const best = bestValues(runs, cols, (r, k) => runMetrics(r)[k]);
  const head = `<tr><th>Run</th><th>${L("状态", "Status")}</th>${cols.map((k) => `<th class="num">${esc(k)}</th>`).join("")}<th>${L("结论", "Summary")}</th></tr>`;
  const body = runs
    .map((r) => {
      const m = runMetrics(r);
      return `<tr><td><button type="button" class="link-btn" data-action="open-run" data-arg="${esc(r.id)}">${esc(r.name)}</button></td><td>${Utils.statusPill(r.status)}</td>${cols.map((k) => metricTd(m[k], best[k])).join("")}<td class="wrap">${esc(r.summary || "")}</td></tr>`;
    })
    .join("");
  return `<div class="table-wrap"><table class="data-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
}

function evidenceGroupTable(groups, cols) {
  const rows = [...groups].map(([gid, runs]) => ({
    gid,
    runs,
    stats: Object.fromEntries(
      cols.map((k) => [
        k,
        Utils.describe(runs.map((r) => runMetrics(r)[k]).filter(isNum)),
      ]),
    ),
  }));
  const best = bestValues(rows, cols, (row, k) =>
    row.stats[k].n ? row.stats[k].mean : null,
  );
  const cell = (s, k) => {
    if (!s.n) return `<td class="num">—</td>`;
    const ci =
      s.n > 1
        ? `<span class="cell-sub">[${Utils.fmtNum(s.mean - s.ci)}, ${Utils.fmtNum(s.mean + s.ci)}]</span>`
        : `<span class="cell-sub">n=1</span>`;
    return `<td class="num${s.mean === best[k] ? " best" : ""}">${Utils.fmtNum(s.mean)}${ci}</td>`;
  };
  const head = `<tr><th>Group</th><th class="num">n</th><th>${L("状态", "Status")}</th>${cols.map((k) => `<th class="num">${esc(k)}</th>`).join("")}</tr>`;
  const body = rows
    .map(
      (row) =>
        `<tr><td>${esc(row.gid)}</td><td class="num">${row.runs.length}</td><td>${statusSummaryHtml(row.runs)}</td>${cols.map((k) => cell(row.stats[k], k)).join("")}</tr>`,
    )
    .join("");
  return `<div class="table-wrap"><table class="data-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>
    <p class="meta">${L("每格为均值，下方为 95% 置信区间（t 分布，按 seed 数计算）。", "Each cell shows mean with 95% confidence interval (t-distribution across seeds) below.")}</p>`;
}

function drawEvidence(idea) {
  const host = $("ideaEvidence");
  if (!host) return;
  const runs = evidenceRuns(idea);
  if (!runs.length) {
    host.innerHTML = `<p class="meta">${L(`还没有关联的 run。训练时传入 <code>lab.init(..., idea_id="${esc(idea.id)}")</code>，run 会自动出现在这里。`, `No linked runs yet. Pass <code>lab.init(..., idea_id="${esc(idea.id)}")</code> in training to link runs here.`)}</p>`;
    return;
  }
  const cols = distinctMetricKeys(
    metricKeysOf(runs).sort(byMetricRank),
    runs,
  ).slice(0, 4);
  const groups = groupBy(runs, (r) => r.group_id || r.name);
  const aggregate = [...groups.values()].some((g) => g.length > 1);
  host.innerHTML = aggregate
    ? evidenceGroupTable(groups, cols)
    : evidenceRunTable(runs, cols);
}

// ---------------------------------------------------------------------------
// 4. LLM (benchmark matrix + sample comparison)
// ---------------------------------------------------------------------------

function renderLlmView(root) {
  const textSamples = State.samples.filter((s) => s.modality === "text");
  const sampleRuns = new Set(textSamples.map((s) => s.run_id));
  const runs = State.runs.filter(
    (r) => r.domain === "llm" || sampleRuns.has(r.id),
  );
  if (!runs.length) {
    root.innerHTML = `${viewHeader("LLM")}${emptyCard(L('这个工作区没有 LLM run。用 <code>lab.init(domain="llm")</code> 记录微调或评测实验。', 'No LLM runs in this workspace. Log fine-tuning or eval runs with <code>lab.init(domain="llm")</code>.'))}`;
    return;
  }
  root.innerHTML = `${viewHeader("LLM", "", runCountSummary(runs))}
    <div class="card" id="llmMatrix" data-testid="llm-matrix"></div>
    <div class="card" id="llmSamples" data-testid="llm-samples"></div>`;
  drawBenchMatrix(runs);
  drawSampleCompare(textSamples);
}

function ensureBaseline(runs) {
  const cfg = State.llmConfig;
  if (runs.some((r) => r.id === cfg.baselineId)) return cfg.baselineId;
  const base =
    runs.find((r) => r.status === "baseline") ||
    [...runs].sort((a, b) => (a.created_at || 0) - (b.created_at || 0))[0];
  cfg.baselineId = base.id;
  return base.id;
}

function deltaHtml(v, base, key) {
  if (!isNum(v) || !isNum(base)) return "";
  const d = v - base;
  if (Math.abs(d) < 1e-12) return `<span class="cell-sub">±0</span>`;
  const good = Utils.lowerIsBetter(key) ? d < 0 : d > 0;
  return `<span class="cell-sub delta ${good ? "pos" : "neg"}">${d > 0 ? "+" : ""}${Utils.fmtNum(d, 3)}</span>`;
}

function drawBenchMatrix(runs) {
  const host = $("llmMatrix");
  const cols = [
    ...new Set(
      runs.flatMap((r) =>
        (State.benchByRun[r.id] || []).map(
          (b) => `${b.suite}/${b.metric_name}`,
        ),
      ),
    ),
  ].sort();
  if (!cols.length) {
    host.innerHTML = `<h2 class="card-title">${L("评测榜单", "Benchmark Matrix")}</h2><p class="meta">${L('还没有评测结果。用 <code>run.log_benchmark("gsm8k", {"acc": 0.42})</code> 上报后会形成对比矩阵。', 'No benchmark scores yet. Log results via <code>run.log_benchmark("gsm8k", {"acc": 0.42})</code> to build the comparison matrix.')}</p>`;
    return;
  }
  const baseId = ensureBaseline(runs);
  const baseMetrics = runMetrics(runById(baseId));
  const best = bestValues(runs, cols, (r, k) => runMetrics(r)[k]);
  const body = runs
    .map((r) => {
      const m = runMetrics(r);
      const tag =
        r.id === baseId
          ? ` <span class="pill pill-outline">${L("基线", "Baseline")}</span>`
          : "";
      const cells = cols
        .map((k) => {
          const v = m[k];
          const cls = isNum(v) && v === best[k] ? "num best" : "num";
          return `<td class="${cls}">${isNum(v) ? Utils.fmtNum(v) : "—"}${r.id === baseId ? "" : deltaHtml(v, baseMetrics[k], k)}</td>`;
        })
        .join("");
      return `<tr><td><button type="button" class="link-btn" data-action="open-run" data-arg="${esc(r.id)}">${esc(r.name)}</button>${tag}</td><td>${Utils.statusPill(r.status)}</td>${cells}</tr>`;
    })
    .join("");
  host.innerHTML = `<div class="card-header">
      <h2 class="card-title">${L("评测榜单", "Benchmark Matrix")}</h2>
      <label class="field">${L("基线", "Baseline")} <select id="llmBaseline" data-testid="llm-baseline">${runs.map((r) => opt(r.id, r.name, r.id === baseId)).join("")}</select></label>
    </div>
    <div class="table-wrap"><table class="data-table"><thead><tr><th>Run</th><th>${L("状态", "Status")}</th>${cols.map((k) => `<th class="num">${esc(k)}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>
    <p class="meta">${L("小字为相对基线的差值，绿色表示更好（按指标方向判断）。", "Subscript shows delta vs. baseline; green indicates improvement according to metric direction.")}</p>`;
  $("llmBaseline").addEventListener("change", (ev) => {
    State.llmConfig.baselineId = ev.target.value;
    drawBenchMatrix(runs);
  });
}

function latestSamples(samples) {
  const index = new Map();
  for (const s of samples) {
    const key = `${s.run_id}|${s.sample_key}`;
    const prev = index.get(key);
    if (!prev || Number(s.step || 0) >= Number(prev.step || 0))
      index.set(key, s);
  }
  return index;
}

function ensureSamplePair(runIds) {
  const cfg = State.llmConfig;
  const ordered = runIds.map(runById).filter(Boolean).sort(byCreatedDesc);
  if (!runIds.includes(cfg.leftId))
    cfg.leftId = runIds.includes(cfg.baselineId)
      ? cfg.baselineId
      : ordered[ordered.length - 1]?.id || runIds[0];
  if (!runIds.includes(cfg.rightId) || cfg.rightId === cfg.leftId)
    cfg.rightId =
      (ordered.find((r) => r.id !== cfg.leftId) || ordered[0])?.id || runIds[0];
}

function scorePill(sample) {
  if (!sample || !isNum(sample.score)) return "";
  if (sample.score === 1)
    return `<span class="pill pill-green">${L("正确", "Pass")}</span>`;
  if (sample.score === 0)
    return `<span class="pill pill-red">${L("错误", "Fail")}</span>`;
  return `<span class="pill pill-outline">score ${Utils.fmtNum(sample.score, 3)}</span>`;
}

function sampleSideHtml(side, run, sample, diffText) {
  if (!sample)
    return `<div class="card"><div class="card-header"><strong>${esc(run?.name || "—")}</strong></div><p class="meta">${L("这个 run 没有该样本。", "No output logged for this sample.")}</p></div>`;
  const tags = (sample.tags || []).length
    ? `<div class="meta">${L("标签：", "Tags: ")}${sample.tags.map(esc).join(", ")}</div>`
    : "";
  return `<div class="card" data-testid="sample-${side}">
    <div class="card-header"><strong>${esc(run?.name || sample.run_id)}</strong><span class="controls-row"><span class="meta">step ${esc(sample.step)}</span>${scorePill(sample)}</span></div>
    <div class="sample-output">${diffText}</div>
    ${tags}
    <div class="controls-row sample-note">
      <input type="text" id="sampleNote-${side}" value="${esc(sample.note || "")}" placeholder="${L("标注（例如：算术错误）", "Annotation (e.g. arithmetic slip)")}" aria-label="${L(`${esc(run?.name || "")} 的样本标注`, `Note for ${esc(run?.name || "")}`)}" />
      <button type="button" class="btn btn-xs" data-action="save-sample-note" data-arg="${esc(sample.id)}|${side}">${L("保存标注", "Save Note")}</button>
    </div>
  </div>`;
}

function sampleKeysFor(samples, index) {
  const cfg = State.llmConfig;
  const keys = [...new Set(samples.map((s) => s.sample_key))].sort();
  const differs = (k) =>
    index.get(`${cfg.leftId}|${k}`)?.score !==
    index.get(`${cfg.rightId}|${k}`)?.score;
  const diffKeys = keys.filter(differs);
  return { keys: cfg.diffOnly ? diffKeys : keys, diffCount: diffKeys.length };
}

function drawSampleCompare(samples) {
  const host = $("llmSamples");
  if (!samples.length) {
    host.innerHTML = `<h2 class="card-title">${L("生成样本对比", "Generation Diff")}</h2><p class="meta">${L('还没有文本样本。用 <code>run.log_sample(sample_key="q_001", modality="text", prompt=..., output=..., score=1)</code> 记录逐题生成结果。', 'No text samples yet. Log per-item generations with <code>run.log_sample(sample_key="q_001", modality="text", prompt=..., output=..., score=1)</code>.')}</p>`;
    return;
  }
  const cfg = State.llmConfig;
  const runIds = [...new Set(samples.map((s) => s.run_id))];
  ensureSamplePair(runIds);
  const index = latestSamples(samples);
  const { keys, diffCount } = sampleKeysFor(samples, index);
  if (!keys.includes(cfg.sampleKey)) cfg.sampleKey = keys[0] || "";
  const runOpts = (selected) =>
    runIds
      .map((id) => opt(id, runById(id)?.name || id, id === selected))
      .join("");
  host.innerHTML = `<div class="card-header">
      <h2 class="card-title">${L("生成样本对比", "Generation Diff")}</h2>
      <div class="controls-row">
        <label class="field">${L("左", "Left")} <select id="llmLeft" data-testid="llm-left">${runOpts(cfg.leftId)}</select></label>
        <label class="field">${L("右", "Right")} <select id="llmRight" data-testid="llm-right">${runOpts(cfg.rightId)}</select></label>
        <label class="field"><input type="checkbox" id="llmDiffOnly" ${cfg.diffOnly ? "checked" : ""} /> ${L(`只看得分不同（${diffCount}）`, `Score diffs only (${diffCount})`)}</label>
      </div>
    </div>
    <div id="llmSampleBody"></div>`;
  const rerender = () => drawSampleCompare(samples);
  $("llmLeft").addEventListener("change", (ev) => {
    cfg.leftId = ev.target.value;
    rerender();
  });
  $("llmRight").addEventListener("change", (ev) => {
    cfg.rightId = ev.target.value;
    rerender();
  });
  $("llmDiffOnly").addEventListener("change", (ev) => {
    cfg.diffOnly = ev.target.checked;
    rerender();
  });
  drawSampleBody(keys, index, rerender);
}

function drawSampleBody(keys, index, rerender) {
  const host = $("llmSampleBody");
  const cfg = State.llmConfig;
  if (!keys.length) {
    host.innerHTML = `<p class="meta">${L("两个 run 在所有样本上得分相同。", "Both runs scored identically across all samples.")}</p>`;
    return;
  }
  const i = keys.indexOf(cfg.sampleKey);
  const left = index.get(`${cfg.leftId}|${cfg.sampleKey}`);
  const right = index.get(`${cfg.rightId}|${cfg.sampleKey}`);
  const diff =
    left && right
      ? Utils.renderWordDiff(left.output_text || "", right.output_text || "")
      : {
          left: esc(left?.output_text || ""),
          right: esc(right?.output_text || ""),
        };
  const prompt = (left || right)?.prompt || "";
  host.innerHTML = `<div class="controls-row sample-nav">
      <button type="button" class="btn btn-xs" data-action="sample-step" data-arg="-1" ${i <= 0 ? "disabled" : ""}>${L("上一个", "Prev")}</button>
      <select id="llmSampleKey" aria-label="${L("样本", "Sample")}" data-testid="llm-sample-key">${keys.map((k) => opt(k, k, k === cfg.sampleKey)).join("")}</select>
      <span class="meta">${i + 1} / ${keys.length}</span>
      <button type="button" class="btn btn-xs" data-action="sample-step" data-arg="1" ${i >= keys.length - 1 ? "disabled" : ""}>${L("下一个", "Next")}</button>
    </div>
    ${prompt ? `<div class="prompt-block"><div class="meta">Prompt</div>${esc(prompt)}</div>` : ""}
    <div class="grid-2">
      ${sampleSideHtml("left", runById(cfg.leftId), left, diff.left)}
      ${sampleSideHtml("right", runById(cfg.rightId), right, diff.right)}
    </div>`;
  $("llmSampleKey").addEventListener("change", (ev) => {
    cfg.sampleKey = ev.target.value;
    drawSampleBody(keys, index, rerender);
  });
  State.llmStep = (delta) => {
    const next = keys[Math.min(keys.length - 1, Math.max(0, i + delta))];
    if (next && next !== cfg.sampleKey) {
      cfg.sampleKey = next;
      drawSampleBody(keys, index, rerender);
    }
  };
}

async function saveSampleNote(arg) {
  const [id, side] = arg.split("|");
  const note = $(`sampleNote-${side}`)?.value || "";
  const res = await Utils.api(`/api/samples/${enc(id)}`, {
    method: "PATCH",
    body: JSON.stringify({ note }),
  });
  Utils.toast(
    res.ok
      ? L("已保存标注", "Saved note")
      : L(
          `保存失败：${res.error || "样本不存在"}`,
          `Save failed: ${res.error || "sample not found"}`,
        ),
  );
  if (res.ok) {
    const sample = State.samples.find((s) => s.id === id);
    if (sample) sample.note = note;
  }
}

// ---------------------------------------------------------------------------
// 5. CV (metric curve + reports + image samples)
// ---------------------------------------------------------------------------

async function renderCvView(root) {
  const runs = State.runs.filter((r) => r.domain === "cv");
  const images = State.samples.filter(
    (s) => s.modality === "image" && s.file_url,
  );
  if (!runs.length && !images.length) {
    root.innerHTML = `${viewHeader("CV")}${emptyCard(L('这个工作区没有 CV run。用 <code>lab.init(domain="cv")</code> 记录视觉实验。', 'No CV runs in this workspace. Log vision runs with <code>lab.init(domain="cv")</code>.'))}`;
    return;
  }
  const cfg = State.cvConfig;
  const seq = State.renderSeq;
  const ws = State.activeWorkspace;
  const epoch = State.metricsCacheEpoch;
  const runIdsStr = runs.map((r) => r.id).join(",");
  const cvCacheKey = `${ws}|${runIdsStr}|${cfg.xAxis}`;
  let res = State.cvMetricsCache.get(cvCacheKey);
  if (!res) {
    res = runs.length
      ? await Utils.api(
          `/api/metrics?run_ids=${enc(runIdsStr)}&x_axis=${enc(cfg.xAxis)}`,
        )
      : { ok: true, series: [], available_keys: [] };
    if (res.ok && epoch === State.metricsCacheEpoch && ws === State.activeWorkspace) {
      State.cvMetricsCache.set(cvCacheKey, res);
    }
  }
  if (seq !== State.renderSeq) return;
  const keys = res.available_keys || [];
  cfg.metric = pickMetric(cfg.metric, keys, /^val|top1|err|acc|fid|clip/i);
  const trainKey = pairedTrainKey(cfg.metric, keys);
  const overlay = trainKey && cfg.overlayTrain;
  const controls = keys.length
    ? `<label class="field">${L("指标", "Metric")} <select id="cvMetric" data-testid="cv-metric">${[
        ...keys,
      ]
        .sort(byMetricRank)
        .map((k) => opt(k, k, k === cfg.metric))
        .join("")}</select></label>
       <label class="field">${L("X 轴", "X Axis")} <select id="cvXAxis">${xAxes()
         .slice(0, 4)
         .map(([v, l]) => opt(v, l, v === cfg.xAxis))
         .join("")}</select></label>
       ${trainKey ? `<label class="field"><input id="cvOverlayTrain" type="checkbox" ${cfg.overlayTrain ? "checked" : ""} data-testid="cv-overlay-train" /> ${L(`叠加 ${esc(trainKey)}`, `Overlay ${esc(trainKey)}`)}</label>` : ""}`
    : "";
  const legendNote = overlay
    ? `<span class="meta">${L("实线 val · 虚线 train", "solid: val · dashed: train")}</span>`
    : "";
  root.innerHTML = `${viewHeader("CV", controls, runCountSummary(runs))}
    ${keys.length ? `<div class="card"><div class="card-header"><h2 class="card-title">${esc(cfg.metric)} ${legendNote}</h2>${svgButton(`cv_${cfg.metric}`)}</div><div class="chart-box" id="cvChart"></div>${images.length ? `<p class="meta">${L("点击曲线可按 step 筛选下方图像样本。", "Click the curve to filter image samples below by step.")}</p>` : ""}</div>` : ""}
    ${cvReportsHtml(runs)}
    <div id="cvImages"></div>`;
  $("cvMetric")?.addEventListener("change", (ev) => {
    cfg.metric = ev.target.value;
    renderCurrentView();
  });
  $("cvXAxis")?.addEventListener("change", (ev) => {
    cfg.xAxis = ev.target.value;
    renderCurrentView();
  });
  $("cvOverlayTrain")?.addEventListener("change", (ev) => {
    cfg.overlayTrain = ev.target.checked;
    renderCurrentView();
  });
  if (keys.length) drawCvChart(res, images, overlay ? trainKey : "");
  drawCvImages(images);
}

// Val metrics pair with their train/ twin so train-vs-val gaps (e.g. the ResNet
// degradation problem) are visible in one chart.
function pairedTrainKey(metric, keys) {
  const m = /^(val|valid|eval|test)\/(.+)$/.exec(metric || "");
  if (!m) return "";
  const candidate = `train/${m[2]}`;
  return keys.includes(candidate) ? candidate : "";
}

function drawCvChart(res, images, trainKey) {
  const cfg = State.cvConfig;
  const all = res.series || [];
  const series = all
    .filter((s) => s.key === cfg.metric)
    .map((s) => ({
      label: s.run_name || s.run_id,
      color: State.runColors[s.run_id],
      points: s.points,
    }));
  const trainSeries = all
    .filter((s) => trainKey && s.key === trainKey)
    .map((s) => ({
      label: `${s.run_name || s.run_id} · train`,
      color: State.runColors[s.run_id],
      points: s.points,
      dashed: true,
      inLegend: false,
    }));
  const onPointClick = images.length
    ? (xVal) => {
        const steps = [...new Set(images.map((s) => Number(s.step)))].sort(
          (a, b) => Math.abs(a - xVal) - Math.abs(b - xVal),
        );
        cfg.filterStep = steps[0] ?? null;
        drawCvImages(images);
      }
    : null;
  Charts.renderLineChart($("cvChart"), [...series, ...trainSeries], {
    metricKey: cfg.metric,
    xLabel: axisLabel(cfg.xAxis),
    ariaLabel: L(
      `${cfg.metric} 随 ${axisLabel(cfg.xAxis)} 变化`,
      `${cfg.metric} vs ${axisLabel(cfg.xAxis)}`,
    ),
    onPointClick,
  });
}

function cvReportsHtml(runs) {
  const ids = new Set(runs.map((r) => r.id));
  const reps = State.reports.filter((rep) => ids.has(rep.run_id));
  if (!reps.length) return "";
  const items = reps
    .map(
      (rep) =>
        `<button type="button" class="btn btn-xs" data-action="open-report" data-arg="${esc(rep.url)}">${esc(rep.title || rep.filename)}</button>`,
    )
    .join("");
  return `<div class="card"><div class="card-header"><h2 class="card-title">${L("报告", "Reports")}</h2><span class="meta">${L("在「报告」中打开", 'Opens in "Reports"')}</span></div><div class="controls-row">${items}</div></div>`;
}

function drawCvImages(images) {
  const host = $("cvImages");
  if (!host || !images.length) return;
  const cfg = State.cvConfig;
  const keys = [...new Set(images.map((s) => s.sample_key))].sort();
  if (!keys.includes(cfg.sliderKey)) cfg.sliderKey = keys[0];
  const shown =
    cfg.filterStep === null
      ? images
      : images.filter((s) => Number(s.step) === cfg.filterStep);
  const tiles = shown
    .map(
      (
        s,
      ) => `<figure class="sample-tile"><img src="${esc(s.file_url)}" alt="${esc(s.sample_key)} · step ${esc(s.step)}" loading="lazy" />
        <figcaption class="sample-tile-meta"><strong>${esc(s.sample_key)}</strong><div class="meta">${esc(runById(s.run_id)?.name || s.run_id)} · step ${esc(s.step)}${isNum(s.score) ? ` · ${Utils.fmtNum(s.score, 3)}` : ""}</div></figcaption></figure>`,
    )
    .join("");
  const filter =
    cfg.filterStep === null
      ? ""
      : `<button type="button" class="btn btn-ghost btn-xs" data-action="cv-clear-step">${L(`清除 step ${esc(cfg.filterStep)} 筛选`, `Clear step ${esc(cfg.filterStep)} filter`)}</button>`;
  host.innerHTML = `<div class="grid-2">
      <div class="card"><div class="card-header"><h2 class="card-title">${L("前后对比", "Before / After")}</h2><select id="cvSliderKey" aria-label="${L("样本", "Sample")}">${keys.map((k) => opt(k, k, k === cfg.sliderKey)).join("")}</select></div><div id="cvSlider"></div></div>
      <div class="card"><div class="card-header"><h2 class="card-title">${L(`图像样本（${shown.length}）`, `Image Samples (${shown.length})`)}</h2>${filter}</div><div class="sample-grid">${tiles}</div></div>
    </div>`;
  $("cvSliderKey").addEventListener("change", (ev) => {
    cfg.sliderKey = ev.target.value;
    drawCvSlider(images);
  });
  drawCvSlider(images);
}

function drawCvSlider(images) {
  const host = $("cvSlider");
  const list = images
    .filter((s) => s.sample_key === State.cvConfig.sliderKey)
    .sort((a, b) => Number(a.step) - Number(b.step));
  if (list.length < 2) {
    host.innerHTML = `<p class="meta">${L("同一个样本至少需要两个不同 step 的图像才能对比。", "At least two steps of the same sample are needed for before/after comparison.")}</p>`;
    return;
  }
  const first = list[0];
  const last = list[list.length - 1];
  host.innerHTML = `<div class="slider-wrap" id="sliderBox">
      <img src="${esc(last.file_url)}" alt="step ${esc(last.step)}" />
      <div class="slider-overlay" id="sliderOverlay" style="width:50%"><img src="${esc(first.file_url)}" alt="step ${esc(first.step)}" /></div>
      <div class="slider-divider" id="sliderDivider" style="left:50%"></div>
    </div>
    <div class="controls-row"><span class="meta">step ${esc(first.step)}</span><input type="range" id="sliderRange" min="0" max="100" value="50" aria-label="${L("对比分隔位置", "Comparison split position")}" /><span class="meta">step ${esc(last.step)}</span></div>`;
  const box = $("sliderBox");
  const overlayImg = $("sliderOverlay").querySelector("img");
  overlayImg.style.width = `${box.clientWidth || 520}px`;
  overlayImg.style.maxWidth = "none";
  $("sliderRange").addEventListener("input", (ev) => {
    $("sliderOverlay").style.width = `${ev.target.value}%`;
    $("sliderDivider").style.left = `${ev.target.value}%`;
  });
}

// ---------------------------------------------------------------------------
// 6. RL (multi-seed bands + final performance statistics)
// ---------------------------------------------------------------------------

async function fetchRlMetrics(runs, xAxis) {
  const cfg = State.rlConfig;
  const ws = State.activeWorkspace;
  const epoch = State.metricsCacheEpoch;
  const rawIds = runs.map((r) => r.id).join(",");
  const cacheKey = `${ws}|${rawIds}|${xAxis}|${cfg.mode}`;
  const cached = State.rlMetricsCache.get(cacheKey);
  if (cached) return cached;
  const res = await Utils.api(
    `/api/metrics?run_ids=${enc(rawIds)}&x_axis=${enc(xAxis)}&group_by=group_id&agg=${enc(cfg.mode)}`,
  );
  if (res.ok && epoch === State.metricsCacheEpoch && ws === State.activeWorkspace) {
    State.rlMetricsCache.set(cacheKey, res);
  }
  return res;
}

async function loadRlData(runs) {
  const cfg = State.rlConfig;
  if (cfg.xAxis) return fetchRlMetrics(runs, cfg.xAxis);
  let res = await fetchRlMetrics(runs, "env_step");
  cfg.xAxis = "env_step";
  if (res.ok && !(res.series || []).some((s) => s.points.length)) {
    res = await fetchRlMetrics(runs, "step");
    cfg.xAxis = "step";
  }
  return res;
}

function finalValue(points) {
  if (!points.length) return NaN;
  const k = Math.max(1, Math.ceil(points.length * 0.1));
  const tail = points.slice(-k);
  return tail.reduce((a, p) => a + p[1], 0) / tail.length;
}

function finalByGroup(series) {
  const groups = groupBy(series, (s) => s.group_id || s.run_name || s.run_id);
  return new Map(
    [...groups].map(([g, list]) => [
      g,
      Utils.describe(list.map((s) => finalValue(s.points))),
    ]),
  );
}

function ensureRefGroup(finals) {
  const cfg = State.rlConfig;
  if (finals.has(cfg.refGroup)) return cfg.refGroup;
  const baseline = State.runs.find(
    (r) =>
      r.domain === "rl" && r.status === "baseline" && finals.has(r.group_id),
  );
  cfg.refGroup = baseline
    ? baseline.group_id
    : [...finals.keys()].sort()[0] || "";
  return cfg.refGroup;
}

function diffCell(diff, lower) {
  if (!diff)
    return `<span class="meta">${L("需每组 ≥2 个 seed", "Needs ≥2 seeds/group")}</span>`;
  const good = lower ? diff.diff < 0 : diff.diff > 0;
  const cls = diff.significant ? `delta ${good ? "pos" : "neg"}` : "";
  const sign = diff.diff > 0 ? "+" : "";
  return `<span class="${cls}">${sign}${Utils.fmtNum(diff.diff, 2)}</span><span class="cell-sub">[${Utils.fmtNum(diff.low, 2)}, ${Utils.fmtNum(diff.high, 2)}] · ${diff.significant ? L("显著", "sig.") : L("不显著", "n.s.")}</span>`;
}

function finalTableHtml(finals, refGroup, metric) {
  const ref = finals.get(refGroup);
  const lower = Utils.lowerIsBetter(metric);
  const rows = [...finals]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([g, d]) => {
      const isRef = g === refGroup;
      const ci =
        d.n > 1
          ? `[${Utils.fmtNum(d.mean - d.ci, 2)}, ${Utils.fmtNum(d.mean + d.ci, 2)}]`
          : "—";
      const iqmCell = d.iqm_fallback
        ? `${Utils.fmtNum(d.iqm, 2)}<span class="cell-sub" title="${L("样本数 < 4 时无法去尾，IQM 退回均值", "IQM requires ≥4 samples to trim quartiles; falling back to mean")}">${L("均值 (n&lt;4)", "Mean (n&lt;4)")}</span>`
        : Utils.fmtNum(d.iqm, 2);
      return `<tr>
        <td><span class="legend-swatch" style="background:${groupColor(g)}"></span> ${esc(g)}${isRef ? ` <span class="pill pill-outline">${L("对照", "Ref")}</span>` : ""}</td>
        <td class="num">${d.n}</td>
        <td class="num">${Utils.fmtNum(d.mean, 2)}<span class="cell-sub">± ${Utils.fmtNum(d.std, 2)}</span></td>
        <td class="num">${ci}</td>
        <td class="num">${iqmCell}</td>
        <td class="num">${isRef ? "—" : diffCell(ref ? Utils.welchDiff(ref, d) : null, lower)}</td>
      </tr>`;
    })
    .join("");
  return `<div class="table-wrap"><table class="data-table" data-testid="rl-final-table">
    <thead><tr><th>Group</th><th class="num">${L("seed 数", "Seeds")}</th><th class="num">${L("均值 ± 标准差", "Mean ± Std")}</th><th class="num">95% CI</th><th class="num">IQM</th><th class="num">${L("相对对照 Δ", "Δ vs Ref")}</th></tr></thead>
    <tbody>${rows}</tbody></table></div>
    <p class="meta">${L("最终值 = 每个 seed 最后 10% 数据点的均值。95% CI 基于 t 分布；Δ 为相对对照组的差值及 Welch 95% CI，区间不含 0 记为显著。seed 数少时结论仅供参考。", "Final score = mean over the last 10% points per seed. 95% CI uses t-distribution; Δ shows Welch 95% CI vs. reference (sig. if 0 is excluded). Interpret small-n results cautiously.")}</p>`;
}

function rlControlsHtml(keys) {
  const cfg = State.rlConfig;
  return `<label class="field">${L("指标", "Metric")} <select id="rlMetric" data-testid="rl-metric">${[
    ...keys,
  ]
    .sort(byMetricRank)
    .map((k) => opt(k, k, k === cfg.metric))
    .join("")}</select></label>
    <label class="field">${L("聚合", "Aggregate")} <select id="rlMode" data-testid="rl-mode">${aggModes().map(([v, l]) => opt(v, l, v === cfg.mode)).join("")}</select></label>
    <label class="field">${L("X 轴", "X Axis")} <select id="rlXAxis">${xAxes().map(([v, l]) => opt(v, l, v === cfg.xAxis)).join("")}</select></label>`;
}

async function renderRlView(root) {
  const runs = State.runs.filter((r) => r.domain === "rl");
  if (!runs.length) {
    root.innerHTML = `${viewHeader("RL")}${emptyCard(L('这个工作区没有 RL run。用 <code>lab.init(domain="rl", group="ppo-clip0.2")</code> 记录，并为每个 seed 单独开一个 run。', 'No RL runs in this workspace. Log each seed as a separate run with <code>lab.init(domain="rl", group="ppo-clip0.2")</code>.'))}`;
    return;
  }
  const cfg = State.rlConfig;
  const seq = State.renderSeq;
  const res = await loadRlData(runs);
  if (seq !== State.renderSeq) return;
  if (!res.ok) {
    root.innerHTML = `${viewHeader("RL")}${emptyCard(esc(res.error))}`;
    return;
  }
  const keys = res.available_keys || [];
  cfg.metric = pickMetric(cfg.metric, keys, /reward|return/i);
  const grouped = (res.grouped || []).filter((g) => g.key === cfg.metric);
  const finals = finalByGroup(
    (res.series || []).filter((s) => s.key === cfg.metric),
  );
  const refGroup = ensureRefGroup(finals);
  const modeLabel = aggModes().find(([v]) => v === cfg.mode)?.[1] || cfg.mode;
  const iqmFallbackNote =
    cfg.mode === "iqm" &&
    grouped.some((g) => (g.points || []).some((pt) => pt.iqm_fallback))
      ? L("（n < 4 区间已退回均值）", " (n < 4 bins fall back to mean)")
      : "";
  root.innerHTML = `${viewHeader("RL", rlControlsHtml(keys), `${runCountSummary(runs)} · ${L(`${finals.size} 个 group`, `${finals.size} ${finals.size === 1 ? "group" : "groups"}`)}`)}
    <div class="card"><div class="card-header"><h2 class="card-title">${esc(cfg.metric)} <span class="meta">${L(`实线 + 阴影：${esc(modeLabel)}${iqmFallbackNote}`, `Line + band: ${esc(modeLabel)}${iqmFallbackNote}`)}</span></h2>${svgButton(`rl_${cfg.metric}`)}</div><div class="chart-box" id="rlBand"></div></div>
    <div class="card"><div class="card-header"><h2 class="card-title">${L("最终性能", "Final Performance")}</h2><label class="field">${L("对照组", "Reference")} <select id="rlRef" data-testid="rl-ref">${[
      ...finals.keys(),
    ]
      .sort()
      .map((g) => opt(g, g, g === refGroup))
      .join(
        "",
      )}</select></label></div>${finalTableHtml(finals, refGroup, cfg.metric)}</div>
    <div id="rlBreakdown"></div>`;
  bindRlControls();
  Charts.renderBandChart(
    $("rlBand"),
    grouped.map((g) => ({ ...g, color: groupColor(g.group_id) })),
    {
      xLabel: axisLabel(cfg.xAxis),
      ariaLabel: L(
        `${cfg.metric} 多 seed 聚合曲线`,
        `${cfg.metric} multi-seed aggregated curve`,
      ),
    },
  );
  drawRlBreakdown(res, keys);
}

function bindRlControls() {
  const cfg = State.rlConfig;
  const bind = (id, field) =>
    $(id)?.addEventListener("change", (ev) => {
      cfg[field] = ev.target.value;
      renderCurrentView();
    });
  bind("rlMetric", "metric");
  bind("rlMode", "mode");
  bind("rlXAxis", "xAxis");
  bind("rlRef", "refGroup");
}

function drawRlBreakdown(res, keys) {
  const cfg = State.rlConfig;
  const parts = keys.filter((k) => k.startsWith("reward/") && k !== cfg.metric);
  const host = $("rlBreakdown");
  if (!parts.length || !host) return;
  const groups = [
    ...new Set((res.grouped || []).map((g) => g.group_id)),
  ].sort();
  if (!groups.includes(cfg.breakdownGroup))
    cfg.breakdownGroup = groups[0] || "";
  const series = (res.grouped || [])
    .filter((g) => g.group_id === cfg.breakdownGroup && parts.includes(g.key))
    .map((g, i) => ({
      label: g.key,
      color: Charts.PALETTE[i % Charts.PALETTE.length],
      points: g.band.map((b) => [b.x, b.center]),
    }));
  host.innerHTML = `<div class="card"><div class="card-header"><h2 class="card-title">${L("奖励分解", "Reward Breakdown")}</h2>
    <label class="field">Group <select id="rlBreakdownGroup">${groups.map((g) => opt(g, g, g === cfg.breakdownGroup)).join("")}</select></label></div>
    <div class="chart-box" id="rlBreakdownChart"></div></div>`;
  $("rlBreakdownGroup").addEventListener("change", (ev) => {
    cfg.breakdownGroup = ev.target.value;
    drawRlBreakdown(res, keys);
  });
  Charts.renderLineChart($("rlBreakdownChart"), series, {
    xLabel: axisLabel(cfg.xAxis),
    ariaLabel: L("奖励分项曲线", "Reward component curves"),
  });
}

// ---------------------------------------------------------------------------
// 7. Systems (Pareto + scaling curves)
// ---------------------------------------------------------------------------

function numericConfigKeys(runs) {
  const values = new Map();
  for (const r of runs) {
    for (const [k, v] of Object.entries(r.config || {})) {
      if (!isNum(v) || /seed/i.test(k)) continue;
      if (!values.has(k)) values.set(k, new Set());
      values.get(k).add(v);
    }
  }
  return [...values]
    .filter(([, set]) => set.size > 1)
    .map(([k]) => k)
    .sort();
}

function varyingConfigKeys(runs) {
  const values = new Map();
  for (const r of runs) {
    for (const [k, v] of Object.entries(r.config || {})) {
      if (/seed/i.test(k)) continue;
      if (!values.has(k)) values.set(k, new Set());
      values.get(k).add(JSON.stringify(v));
    }
  }
  return [...values]
    .filter(([, set]) => set.size > 1)
    .map(([k]) => k)
    .slice(0, 3);
}

function directionLabel(key) {
  return Utils.lowerIsBetter(key)
    ? L("越低越好", "lower is better")
    : L("越高越好", "higher is better");
}

function ensureSysKeys(keys, scaleKeys) {
  const cfg = State.sysConfig;
  cfg.xKey = pickMetric(cfg.xKey, keys, /latency|time|vram|mem/i);
  if (!keys.includes(cfg.yKey) || cfg.yKey === cfg.xKey)
    cfg.yKey =
      keys.find(
        (k) => k !== cfg.xKey && /throughput|tok|qps|sps|acc/i.test(k),
      ) ||
      keys.find((k) => k !== cfg.xKey) ||
      cfg.xKey;
  if (!scaleKeys.includes(cfg.scaleKey))
    cfg.scaleKey =
      scaleKeys.find((k) => /seq|len|batch|size|token/i.test(k)) ||
      scaleKeys[0] ||
      "";
  if (!keys.includes(cfg.scaleMetric)) cfg.scaleMetric = cfg.xKey;
}

// Pareto points are only comparable under the same workload, so by default the
// front is drawn at one value of the scaling key (the largest one with >=2 points).
function ensureParetoAt(runs) {
  const cfg = State.sysConfig;
  if (!cfg.scaleKey) {
    cfg.paretoAt = "all";
    return [];
  }
  const values = [
    ...new Set(runs.map((r) => r.config?.[cfg.scaleKey]).filter(isNum)),
  ].sort((a, b) => a - b);
  if (cfg.paretoAt === "all" || values.map(String).includes(cfg.paretoAt))
    return values;
  const complete = (v) =>
    runs.filter((r) => {
      const m = runMetrics(r);
      return (
        r.config?.[cfg.scaleKey] === v &&
        isNum(m[cfg.xKey]) &&
        isNum(m[cfg.yKey])
      );
    }).length;
  const usable = values.filter((v) => complete(v) >= 2);
  cfg.paretoAt = usable.length ? String(usable[usable.length - 1]) : "all";
  return values;
}

function paretoAtSelect(values) {
  const cfg = State.sysConfig;
  if (!values.length) return "";
  const options = [
    opt("all", L("全部", "All"), cfg.paretoAt === "all"),
    ...values.map((v) => opt(String(v), String(v), String(v) === cfg.paretoAt)),
  ].join("");
  return `<label class="field">${esc(cfg.scaleKey)} = <select id="sysParetoAt" data-testid="sys-pareto-at">${options}</select></label>`;
}

function drawParetoChart(runs) {
  const cfg = State.sysConfig;
  const shown =
    cfg.paretoAt === "all"
      ? runs
      : runs.filter((r) => String(r.config?.[cfg.scaleKey]) === cfg.paretoAt);
  Charts.renderParetoChart(
    $("sysPareto"),
    shown.map((r) => ({
      x: runMetrics(r)[cfg.xKey],
      y: runMetrics(r)[cfg.yKey],
      label: r.name,
    })),
    {
      xLabel: L(
        `${cfg.xKey}（${directionLabel(cfg.xKey)}）`,
        `${cfg.xKey} (${directionLabel(cfg.xKey)})`,
      ),
      yLabel: L(
        `${cfg.yKey}（${directionLabel(cfg.yKey)}）`,
        `${cfg.yKey} (${directionLabel(cfg.yKey)})`,
      ),
      xLowerBetter: Utils.lowerIsBetter(cfg.xKey),
      yHigherBetter: !Utils.lowerIsBetter(cfg.yKey),
      ariaLabel: L(
        `${cfg.xKey} 与 ${cfg.yKey} 的 Pareto 前沿`,
        `Pareto frontier for ${cfg.xKey} vs ${cfg.yKey}`,
      ),
    },
  );
}

function renderSysView(root) {
  const runs = State.runs.filter((r) => r.domain === "sys");
  if (!runs.length) {
    root.innerHTML = `${viewHeader(L("系统", "Systems"))}${emptyCard(L('这个工作区没有系统性能 run。用 <code>lab.init(domain="sys")</code> 记录延迟、吞吐和显存。', 'No Systems runs in this workspace. Log latency, throughput, and VRAM with <code>lab.init(domain="sys")</code>.'))}`;
    return;
  }
  const keys = metricKeysOf(runs).sort(byMetricRank);
  const scaleKeys = numericConfigKeys(runs);
  ensureSysKeys(keys, scaleKeys);
  const paretoValues = ensureParetoAt(runs);
  const cfg = State.sysConfig;
  const keySelect = (id, value) =>
    `<select id="${id}">${keys.map((k) => opt(k, k, k === value)).join("")}</select>`;
  root.innerHTML = `${viewHeader(L("系统", "Systems"), "", runCountSummary(runs))}
    <div class="grid-2">
      <div class="card"><div class="card-header"><h2 class="card-title">${L("Pareto 前沿", "Pareto Frontier")}</h2>
        <div class="controls-row">${paretoAtSelect(paretoValues)}<label class="field">X ${keySelect("sysX", cfg.xKey)}</label><label class="field">Y ${keySelect("sysY", cfg.yKey)}</label>${svgButton("pareto")}</div></div>
        <div class="chart-box" id="sysPareto"></div></div>
      ${scaleKeys.length ? sysScalingCardHtml(scaleKeys, keySelect) : ""}
    </div>
    <div class="card"><div class="card-header"><h2 class="card-title">${L("全部结果", "All Results")}</h2></div>${sysTableHtml(runs, keys)}</div>`;
  bindSysControls();
  drawParetoChart(runs);
  if (scaleKeys.length) drawScalingChart(runs);
}

function sysScalingCardHtml(scaleKeys, keySelect) {
  const cfg = State.sysConfig;
  return `<div class="card"><div class="card-header"><h2 class="card-title">${L("扩展曲线", "Scaling Curves")}</h2>
    <div class="controls-row">
      <label class="field">X <select id="sysScaleKey">${scaleKeys.map((k) => opt(k, k, k === cfg.scaleKey)).join("")}</select></label>
      <label class="field">Y ${keySelect("sysScaleMetric", cfg.scaleMetric)}</label>
      <label class="field"><input type="checkbox" id="sysLogX" ${cfg.scaleLogX ? "checked" : ""} /> log₂ X</label>
      <label class="field"><input type="checkbox" id="sysLogY" ${cfg.scaleLogY ? "checked" : ""} /> ${L("对数 Y", "Log Y")}</label>
      ${svgButton("scaling")}
    </div></div>
    <div class="chart-box" id="sysScaling"></div>
    <p class="meta">${L("每条线是一个 group；缺失的点通常表示该配置 OOM 或未完成。", "Each line is a group; missing points typically indicate OOM or incomplete runs.")}</p></div>`;
}

function bindSysControls() {
  const cfg = State.sysConfig;
  const bindSelect = (id, field) =>
    $(id)?.addEventListener("change", (ev) => {
      cfg[field] = ev.target.value;
      renderCurrentView();
    });
  const bindCheck = (id, field) =>
    $(id)?.addEventListener("change", (ev) => {
      cfg[field] = ev.target.checked;
      renderCurrentView();
    });
  bindSelect("sysParetoAt", "paretoAt");
  bindSelect("sysX", "xKey");
  bindSelect("sysY", "yKey");
  bindSelect("sysScaleKey", "scaleKey");
  bindSelect("sysScaleMetric", "scaleMetric");
  bindCheck("sysLogX", "scaleLogX");
  bindCheck("sysLogY", "scaleLogY");
}

function drawScalingChart(runs) {
  const cfg = State.sysConfig;
  const toX = (v) => (cfg.scaleLogX && v > 0 ? Math.log2(v) : v);
  const groups = groupBy(
    runs,
    (r) => r.group_id || String(r.config?.impl ?? r.name),
  );
  const series = [...groups].map(([g, list]) => ({
    label: g,
    color: groupColor(g),
    points: list
      .map((r) => [
        Number(r.config?.[cfg.scaleKey]),
        runMetrics(r)[cfg.scaleMetric],
      ])
      .filter(([x, y]) => Number.isFinite(x) && isNum(y))
      .map(([x, y]) => [toX(x), y])
      .sort((a, b) => a[0] - b[0]),
  }));
  Charts.renderLineChart($("sysScaling"), series, {
    metricKey: cfg.scaleMetric,
    logY: cfg.scaleLogY,
    xLabel: cfg.scaleLogX ? `log₂(${cfg.scaleKey})` : cfg.scaleKey,
    ariaLabel: L(
      `${cfg.scaleMetric} 随 ${cfg.scaleKey} 的扩展曲线`,
      `${cfg.scaleMetric} scaling over ${cfg.scaleKey}`,
    ),
  });
}

function sysTableHtml(runs, keys) {
  const cols = keys.slice(0, 8);
  const cfgCols = varyingConfigKeys(runs);
  const best = bestValues(runs, cols, (r, k) => runMetrics(r)[k]);
  const showGpu = !sharedCompute(runs);
  const head = `<tr><th>Run</th><th>${L("状态", "Status")}</th>${cfgCols.map((k) => `<th>${esc(k)}</th>`).join("")}${cols.map((k) => `<th class="num">${esc(k)}</th>`).join("")}${showGpu ? "<th>GPU</th>" : ""}<th>${L("结论", "Summary")}</th></tr>`;
  const body = [...runs]
    .sort(byCreatedDesc)
    .map((r) => {
      const m = runMetrics(r);
      return `<tr><td><button type="button" class="link-btn" data-action="open-run" data-arg="${esc(r.id)}">${esc(r.name)}</button></td><td>${Utils.statusPill(r.status)}</td>${cfgCols.map((k) => `<td class="mono">${esc(fmtVal(r.config?.[k]))}</td>`).join("")}${cols.map((k) => metricTd(m[k], best[k])).join("")}${showGpu ? `<td>${esc(r.gpu_type || "—")}</td>` : ""}<td class="wrap">${esc(r.summary || "")}</td></tr>`;
    })
    .join("");
  return `<div class="table-wrap"><table class="data-table" data-testid="sys-table"><thead>${head}</thead><tbody>${body}</tbody></table></div>`;
}

// ---------------------------------------------------------------------------
// 8. Reports & external tools
// ---------------------------------------------------------------------------

function openExternal(title, url) {
  if (!url) return;
  if (!Utils.postNative("open_tab", { title, url }))
    window.open(url, "_blank", "noopener");
}

function toolsMenuHtml() {
  const presets = toolPresets()
    .map(
      ([name, url, desc]) =>
        `<button type="button" class="btn btn-ghost btn-xs" data-action="open-tool" data-arg="${esc(url)}" data-title="${esc(name)}" title="${esc(desc)}">${esc(name)} <span class="meta">${esc(url.replace("http://127.0.0.1", ""))}</span></button>`,
    )
    .join("");
  return `<details class="menu"><summary class="btn btn-xs" data-testid="tools-menu">${L("打开外部工具", "External Tools")}</summary><div class="menu-panel">
    ${presets}
    <form id="customToolForm" class="controls-row"><input type="url" name="url" placeholder="${L("http://127.0.0.1:端口", "http://127.0.0.1:port")}" aria-label="${L("自定义工具地址", "Custom tool URL")}" required /><button type="submit" class="btn btn-xs">${L("打开", "Open")}</button></form>
  </div></details>`;
}

function reportItemHtml(rep) {
  const current = rep.url === State.activeReportUrl;
  const run = runById(rep.run_id);
  return `<li><button type="button" class="idea-item" aria-current="${current}" data-action="select-report" data-arg="${esc(rep.url)}">
    <div class="title">${esc(rep.title || rep.filename)}</div>
    <div class="meta-row"><span class="meta">${esc(run?.name || rep.run_id || L("全局", "Global"))} · ${Utils.fmtAgo(rep.created_at)}</span></div>
  </button></li>`;
}

function renderReportsView(root) {
  const reps = [...State.reports].sort(byCreatedDesc);
  if (!reps.some((r) => r.url === State.activeReportUrl))
    State.activeReportUrl = reps[0]?.url || "";
  const active = reps.find((r) => r.url === State.activeReportUrl);
  const body = active
    ? `<div class="split">
        <nav aria-label="${L("报告列表", "Reports list")}"><ul class="report-list" id="reportList">${reps.map(reportItemHtml).join("")}</ul></nav>
        <section class="card">
          <div class="card-header"><h2 class="card-title">${esc(active.title || active.filename)}</h2><button type="button" class="btn btn-xs" data-action="pop-report">${L("在新窗口打开", "Open in New Tab")}</button></div>
          <iframe class="report-frame" src="${esc(active.url)}" title="${esc(active.title || active.filename)}" data-testid="report-frame"></iframe>
        </section>
      </div>`
    : emptyCard(
        L(
          '还没有 HTML 报告。用 <code>run.log_html("confusion.html", html)</code> 或 MCP 工具 <code>research_publish_html</code> 推送。',
          'No HTML reports yet. Publish interactive plots with <code>run.log_html("confusion.html", html)</code> or MCP tool <code>research_publish_html</code>.',
        ),
        "reports-empty",
      );
  root.innerHTML = `${viewHeader(L("报告", "Reports"), toolsMenuHtml(), reps.length ? L(`${reps.length} 份报告`, `${reps.length} ${reps.length === 1 ? "report" : "reports"}`) : "")}${body}`;
  $("customToolForm").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const url = new FormData(ev.target).get("url");
    openExternal(
      String(url)
        .replace(/^https?:\/\//, "")
        .slice(0, 24),
      String(url),
    );
  });
  State.viewRefresh = refreshReportsView;
}

function syncReportFrame(rep) {
  const frame = document.querySelector?.('[data-testid="report-frame"]');
  const list = $("reportList");
  if (!frame || !list || !rep) return false;
  const title = rep.title || rep.filename;
  if (frame.getAttribute("src") !== rep.url) {
    const next = document.createElement("iframe");
    next.className = "report-frame";
    next.src = rep.url;
    next.title = title;
    next.setAttribute("data-testid", "report-frame");
    frame.replaceWith(next);
  } else {
    frame.title = title;
  }
  const heading = list.closest?.(".split")?.querySelector?.("section .card-title");
  if (heading) heading.textContent = title;
  const summary = document.querySelector?.('[data-testid="view-summary"]');
  if (summary) {
    const n = State.reports.length;
    summary.textContent = n
      ? L(`${n} 份报告`, `${n} ${n === 1 ? "report" : "reports"}`)
      : "";
  }
  list.querySelectorAll('[data-action="select-report"]').forEach((btn) => {
    btn.setAttribute("aria-current", String(btn.dataset.arg === rep.url));
  });
  return true;
}

function refreshReportsView() {
  const list = $("reportList");
  const active = State.reports.find((r) => r.url === State.activeReportUrl);
  if (!list || !active) {
    renderCurrentView();
    return;
  }
  list.innerHTML = [...State.reports]
    .sort(byCreatedDesc)
    .map(reportItemHtml)
    .join("");
  syncReportFrame(active);
}

// ---------------------------------------------------------------------------
// Import
// ---------------------------------------------------------------------------

function detectFormat(name, text) {
  if (/tfevents/i.test(name)) return "tfevents";
  if (/\.tsv$/i.test(name)) return "tsv";
  if (/\.(jsonl|ndjson|json)$/i.test(name)) return "jsonl";
  if (name) return "csv";
  const first = text.trimStart().split("\n")[0] || "";
  if (first.startsWith("{")) return "jsonl";
  return first.includes("\t") ? "tsv" : "csv";
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
}

function openImportModal() {
  const domain = workspaceMeta().default_domain || "general";
  openModal(
    L("导入实验日志", "Import Experiment Logs"),
    `<form id="importForm" autocomplete="off">
      ${filePickField({ label: L("文件", "File"), button: L("选择文件", "Choose File"), attrs: `name="file" aria-label="${L("选择日志文件", "Choose log file")}" data-testid="import-file"` })}
      ${filePickField({ label: L("或 TensorBoard 日志目录（每个子目录导入为一个 run，目录名即 run 名称）", "Or TensorBoard logdir (each subdirectory becomes one run)"), button: L("选择目录", "Choose Folder"), attrs: `name="logdir" webkitdirectory multiple aria-label="${L("选择 TensorBoard 日志目录", "Choose TensorBoard logdir")}" data-testid="import-logdir"` })}
      <label class="block-label">${L("或粘贴文本", "Or paste text")}<textarea name="content" rows="5" placeholder="${L("CSV / TSV / JSONL 内容", "CSV / TSV / JSONL content")}"></textarea></label>
      <div class="controls-row">
        <label class="field">${L("格式", "Format")} <select name="format">${opt("auto", L("自动识别", "Auto-detect"), true)}${["csv", "tsv", "jsonl", "tfevents"].map((f) => opt(f, f, false)).join("")}</select></label>
        <label class="field">${L("领域", "Domain")} <select name="domain">${DOMAINS.map((d) => opt(d, d, d === domain)).join("")}</select></label>
      </div>
      <div class="controls-row">
        <label class="field field-grow">${L("Run 名称", "Run Name")} <input type="text" name="run_name" placeholder="${L("默认使用文件名", "Defaults to filename")}" data-testid="import-run-name" /></label>
        <label class="field field-grow">Group <input type="text" name="group_id" placeholder="${L("留空时从 _s1 / _seed1 后缀推断", "Auto-inferred from _s1 / _seed1 suffix if blank")}" data-testid="import-group" /></label>
      </div>
      <p class="meta">${L(`导入到工作区「${esc(State.activeWorkspace)}」。已用 SDK 记录过的 run 不要再导入，否则多 seed 聚合会重复计数。`, `Imports into workspace "${esc(State.activeWorkspace)}". Avoid re-importing runs already logged via SDK to prevent duplicate seed counts.`)}</p>
      <div class="modal-actions">
        <button type="button" class="btn" data-action="close-modal">${L("取消", "Cancel")}</button>
        <button type="submit" class="btn btn-primary" data-testid="import-submit">${L("导入", "Import")}</button>
      </div>
    </form>`,
    "import",
  );
  $("importForm").addEventListener("submit", submitImport);
  $("importForm").addEventListener("change", showPickedFiles);
}

// The app's WKWebView draws native file buttons in English ("Choose File"), so the visible button is ours.
function filePickField({ label, button, attrs }) {
  return `<div class="block-label"><span>${label}</span>
    <label class="file-pick"><input type="file" class="sr-only" ${attrs} /><span class="btn" aria-hidden="true">${button}</span><span class="file-pick-name">${L("未选择", "No file chosen")}</span></label>
  </div>`;
}

function showPickedFiles(ev) {
  const input = ev.target;
  if (input.type !== "file") return;
  const files = [...input.files];
  const out = input.parentElement.querySelector(".file-pick-name");
  if (!files.length) out.textContent = L("未选择", "No file chosen");
  else if (input.webkitdirectory)
    out.textContent = L(
      `${files[0].webkitRelativePath.split("/")[0]} · ${files.length} 个文件`,
      `${files[0].webkitRelativePath.split("/")[0]} · ${files.length} files`,
    );
  else out.textContent = files.map((f) => f.name).join(", ");
}

// "ppo-clip0.2_s3" / "run-seed3" -> "ppo-clip0.2" / "run"; names without a seed suffix get no group.
function seedGroup(name) {
  const m = /^(.+?)[_-](?:s|seed)\d+$/i.exec(name || "");
  return m ? m[1] : "";
}

async function buildImportPayload(form) {
  const fd = new FormData(form);
  const file = fd.get("file");
  const hasFile = file && file.size > 0;
  const text = String(fd.get("content") || "");
  if (!hasFile && !text.trim())
    return {
      error: L(
        "请选择文件或 TensorBoard 目录，或粘贴日志内容",
        "Choose a file or TensorBoard folder, or paste log text",
      ),
    };
  const format =
    fd.get("format") === "auto"
      ? detectFormat(hasFile ? file.name : "", text)
      : fd.get("format");
  const runName = String(fd.get("run_name") || "").trim();
  if (format === "tfevents" && !runName)
    return {
      error: L(
        "TensorBoard 事件文件名里没有 run 名称：请填写 Run 名称（通常是文件所在目录名），或改选整个日志目录",
        "TensorBoard event filenames do not include a run name: enter a Run Name or select the logdir folder instead",
      ),
    };
  const payload = {
    format,
    run_name: runName || (hasFile ? file.name : ""),
    domain: fd.get("domain"),
    group_id: String(fd.get("group_id") || "").trim() || seedGroup(runName),
  };
  if (hasFile) payload.content_base64 = await fileToBase64(file);
  else payload.content = text;
  return { payload };
}

function setImportBusy(form, label) {
  const submit = form.querySelector('[type="submit"]');
  submit.disabled = Boolean(label);
  submit.textContent = label || L("导入", "Import");
}

async function submitImport(ev) {
  ev.preventDefault();
  const form = ev.target;
  const dirFiles = form.elements.logdir.files;
  if (dirFiles.length) return submitDirImport(form, tbRunsFromDir(dirFiles));
  const built = await buildImportPayload(form);
  if (built.error) {
    Utils.toast(built.error);
    return;
  }
  setImportBusy(form, L("导入中…", "Importing…"));
  const res = await Utils.api("/api/import", {
    method: "POST",
    body: JSON.stringify(built.payload),
  });
  if (!res.ok) {
    setImportBusy(form, "");
    Utils.toast(
      L(
        `导入失败：${res.error}。请确认格式选择正确。`,
        `Import failed: ${res.error}. Check the selected format.`,
      ),
    );
    return;
  }
  closeModal();
  Utils.toast(
    L(
      `已导入 ${res.ingested_points ?? 0} 个指标点`,
      `Imported ${res.ingested_points ?? 0} metric points`,
    ),
  );
  await refreshAll();
  if (res.run?.id) openRun(res.run.id);
}

// TensorBoard keeps the run name in the directory: <logdir>/<run>/events.out.tfevents.*
function tbRunsFromDir(files) {
  return [...files]
    .filter((f) => /tfevents/i.test(f.name))
    .map((f) => {
      const parts = (f.webkitRelativePath || f.name).split("/");
      return {
        file: f,
        name: parts.length >= 2 ? parts[parts.length - 2] : f.name,
      };
    });
}

async function importTbEntries(form, entries) {
  const domain = form.elements.domain.value;
  const group = form.elements.group_id.value.trim();
  const failed = [];
  for (const { file, name } of entries) {
    const res = await Utils.api("/api/import", {
      method: "POST",
      body: JSON.stringify({
        format: "tfevents",
        run_name: name,
        domain,
        group_id: group || seedGroup(name),
        content_base64: await fileToBase64(file),
      }),
    });
    if (!res.ok) failed.push(`${name}: ${res.error}`);
  }
  return { imported: entries.length - failed.length, failed };
}

async function submitDirImport(form, entries) {
  if (!entries.length) {
    Utils.toast(
      L(
        "所选目录里没有 events.out.tfevents.* 文件。请选择 TensorBoard 的 logdir，或其中某个 run 目录。",
        "No events.out.tfevents.* files found in the selected folder. Pick a TensorBoard logdir or run directory.",
      ),
    );
    return;
  }
  setImportBusy(
    form,
    L(`导入中…（${entries.length} 个 run）`, `Importing… (${entries.length} runs)`),
  );
  const { imported, failed } = await importTbEntries(form, entries);
  if (!imported) {
    setImportBusy(form, "");
    Utils.toast(L(`导入失败：${failed[0]}`, `Import failed: ${failed[0]}`));
    return;
  }
  closeModal();
  Utils.toast(
    failed.length
      ? L(
          `已导入 ${imported} 个 run，${failed.length} 个失败（${failed[0]}）`,
          `Imported ${imported} run(s), ${failed.length} failed (${failed[0]})`,
        )
      : L(`已导入 ${imported} 个 run`, `Imported ${imported} run(s)`),
  );
  await refreshAll();
  navigate("runs");
}

// ---------------------------------------------------------------------------
// Actions (event delegation: every interactive element carries data-action)
// ---------------------------------------------------------------------------

const ACTIONS = {
  "retry-load": () => refreshAll(),
  "close-modal": () => closeModal(),
  "ack-alert": (id) => ackAlerts([id]),
  "ack-all-alerts": () => ackAlerts(pendingAlerts().map((a) => a.id)),
  "open-run": (id) => openRun(id),
  "open-idea": (id) => {
    closeModal();
    State.selectedIdeaId = id;
    navigate("ideas");
  },
  "live-run": (id) => {
    closeModal();
    State.liveConfig.activeRuns = new Set([id]);
    State.liveConfig.seeded = true;
    navigate("live");
  },
  "copy-text": (text) => Utils.copyText(text),
  "send-to-terminal": (text) => Utils.postNative("send_to_terminal", { text }),
  "copy-field": (id) =>
    Utils.copyText($(id)?.value || $(id)?.textContent || ""),
  "copy-snippet": () =>
    Utils.copyText(
      $("sdkSnippet")?.textContent || "",
      L("已复制示例代码", "Copied snippet"),
    ),
  "seed-demo": () => seedDemo(),
  "export-svg": (name, el) =>
    Charts.exportSvg(el.closest(".card")?.querySelector(".chart-box"), name),
  "toggle-live-run": (id) => toggleLiveRun(id),
  "pick-live-runs": (mode) => pickLiveRuns(mode),
  "sort-runs": (key) => sortRunsBy(key),
  "select-run": (id, el) => setRunsSelected([id], el.checked),
  "select-group": (gid, el) =>
    setRunsSelected(
      filteredRuns()
        .filter((r) => r.group_id === gid)
        .map((r) => r.id),
      el.checked,
    ),
  "select-all-runs": (_, el) =>
    setRunsSelected(
      filteredRuns().map((r) => r.id),
      el.checked,
    ),
  "toggle-group": (gid) => {
    const set = State.runsConfig.expanded;
    if (set.has(gid)) set.delete(gid);
    else set.add(gid);
    drawRunsTable();
  },
  "clear-selection": () => setRunsSelected([...State.selectedRunIds], false),
  "live-selected": () => {
    State.liveConfig.activeRuns = new Set(State.selectedRunIds);
    State.liveConfig.seeded = true;
    navigate("live");
  },
  "diff-runs": () => openDiffModal(),
  "delete-runs": () => deleteSelectedRuns(),
  "export-latex": (_, el) => {
    el.closest("details")?.removeAttribute("open");
    exportLatex();
  },
  "show-tsv": (_, el) => {
    el.closest("details")?.removeAttribute("open");
    showResultsTsv();
  },
  "idea-filter": (value) => {
    State.ideaFilter = value;
    document
      .querySelectorAll('[data-action="idea-filter"]')
      .forEach((b) =>
        b.setAttribute("aria-pressed", String(b.dataset.arg === value)),
      );
    drawIdeaList();
  },
  "select-idea": (id) => selectIdea(id),
  "new-idea": () => createIdea(),
  "delete-idea": (id) => deleteIdea(id),
  "insert-arxiv": () => insertArxiv(),
  "sample-step": (delta) => State.llmStep?.(Number(delta)),
  "save-sample-note": (arg) => saveSampleNote(arg),
  "cv-clear-step": () => {
    State.cvConfig.filterStep = null;
    drawCvImages(
      State.samples.filter((s) => s.modality === "image" && s.file_url),
    );
  },
  "open-report": (url) => {
    State.activeReportUrl = url;
    navigate("reports");
  },
  "select-report": (url) => {
    State.activeReportUrl = url;
    const rep = State.reports.find((r) => r.url === url);
    if (syncReportFrame(rep)) return;
    renderCurrentView();
  },
  "pop-report": () => {
    const rep = State.reports.find((r) => r.url === State.activeReportUrl);
    openExternal(rep?.title || L("HTML 报告", "HTML Report"), State.activeReportUrl);
  },
  "open-tool": (url, el) => openExternal(el.dataset.title, url),
  ...READER_ACTIONS,
  ...SYNC_ACTIONS,
  ...PROBE_ACTIONS,
};

function onDocumentClick(ev) {
  const el = ev.target.closest("[data-action]");
  if (!el || el.disabled) return;
  const fn = ACTIONS[el.dataset.action];
  if (fn) fn(el.dataset.arg || "", el, ev);
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------

function syncRevealButtonLabel() {
  const btn = $("btnRevealWs");
  if (!btn) return;
  if (!hasNativeHost()) {
    btn.textContent = L("复制路径", "Copy Path");
    btn.title = L("复制工作区目录路径", "Copy workspace folder path");
  } else {
    btn.textContent = L("打开目录", "Reveal");
    btn.title = L("在 Finder 中打开工作区目录", "Reveal workspace folder in Finder");
  }
}

function initLanguage() {
  const btn = $("btnLangToggle");
  if (btn) {
    if (hasNativeHost()) {
      btn.hidden = true;
    } else {
      btn.addEventListener("click", () => I18n.toggle());
    }
  }
  I18n.applyDom();
  syncRevealButtonLabel();
  document.addEventListener("epochdesk-lang", () => {
    syncRevealButtonLabel();
    refreshConnLabel();
    renderWorkspacePicker();
    renderAlertBanner();
    if (!State.needsReload) renderCurrentView();
    if ($("modal")?.open) {
      if (Modal.kind === "run" && Modal.arg) translateRunDetail();
      else if (Modal.kind === "sync") openSyncModal();
    }
  });
}

function initEvents() {
  document.addEventListener("click", onDocumentClick);
  document.addEventListener("visibilitychange", onVisibilityChange);
  window.addEventListener("hashchange", applyRoute);
  $("workspaceSelect").addEventListener("change", (ev) =>
    switchWorkspace(ev.target.value),
  );
  $("btnNewWorkspace").addEventListener("click", openNewWorkspaceModal);
  $("btnRevealWs").addEventListener("click", revealWorkspace);
  $("btnImport").addEventListener("click", openImportModal);
  $("btnSync").addEventListener("click", openSyncModal);
  $("modalClose").addEventListener("click", closeModal);
  $("modal").addEventListener("click", (ev) => {
    if (ev.target === $("modal")) closeModal();
  });
  $("modal").addEventListener("close", onModalClosed);
  setInterval(tickClock, 15000);
}

async function init() {
  initTheme();
  initLanguage();
  initEvents();
  const route = parseRoute();
  State.activeWorkspace = route.ws;
  State.view = route.view;
  if (route.idea) State.selectedIdeaId = route.idea;
  if (route.file) State.readerFile = route.file;
  connectSSE();
  let res = await loadAllData();
  if (res.stale) res = await loadAllData();
  if (res.stale) return;
  if (!res.ok) {
    renderServerDown(res.error);
    return;
  }
  history.replaceState(null, "", routeHash(State.view, { run: route.run }));
  renderAlertBanner();
  updateNav();
  renderCurrentView();
  if (route.run) openRunDetail(route.run);
}

init();
