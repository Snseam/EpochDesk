/* EpochDesk Research Cockpit: zero-code active training probe & live hardware charts */

function probeKinds() {
  return [
    ["", L("自动识别", "Auto-detect")],
    ["tfevents", "TensorBoard (tfevents)"],
    ["trainer_state", "HF Trainer (trainer_state.json)"],
    ["trainer_log", "LLaMA-Factory / TRL (trainer_log.jsonl)"],
    ["wandb", "W&B Local (wandb-history.jsonl)"],
    ["csv", "CSV (metrics.csv / results.csv)"],
    ["jsonl", L("JSONL 日志", "JSONL Log")],
    [
      "stdout_log",
      L(
        "纯文本训练日志 (.log / nohup.out)",
        "Plain-text training log (.log / nohup.out)",
      ),
    ],
    [
      "tmux_pane",
      L(
        "tmux 终端输出 (session:win.pane)",
        "tmux pane output (session:win.pane)",
      ),
    ],
  ];
}

const ProbeUI = {
  scanning: false,
  hwOpen: true,
  showIgnored: false,
  attachingKey: "",
};

function defaultProbeState() {
  return {
    auto_track: true,
    poll_interval_sec: 5,
    hosts: [],
    candidates: [],
    watchers: [],
    ignored: [],
  };
}

function probeData() {
  return State.probe && typeof State.probe === "object"
    ? State.probe
    : defaultProbeState();
}

function hasActiveTelemetry() {
  const ticks = State.telemetry?.ticks || [];
  const last = ticks[ticks.length - 1];
  if (!last) return false;
  const age = Date.now() / 1000 - Number(last.ts || 0);
  const anyRunning = State.runs.some((r) => r.status === "running");
  return age <= 600 || anyRunning;
}

function latestSshTelemetryHost() {
  const ticks = State.telemetry?.ticks || [];
  for (let i = ticks.length - 1; i >= 0; i--) {
    if (ticks[i].source === "ssh" && ticks[i].host) return ticks[i].host;
  }
  return "";
}

function hasProbePanelData() {
  const p = probeData();
  return (
    (p.hosts && p.hosts.length > 0) ||
    (p.watchers && p.watchers.length > 0) ||
    (p.candidates && p.candidates.length > 0) ||
    !!latestSshTelemetryHost()
  );
}

// ---------------------------------------------------------------------------
// Live Hardware Sparklines (Layer 0)
// ---------------------------------------------------------------------------

function telemetryLabel(tick) {
  const host = tick.source === "colab" ? "Colab" : tick.host || tick.source;
  return [tick.gpu_name, host].filter(Boolean).join(" · ") || "—";
}

function deviceTicks() {
  const ticks = State.telemetry?.ticks || [];
  const last = ticks[ticks.length - 1];
  return ticks.filter((t) => t.source === last.source && t.host === last.host && t.gpu_name === last.gpu_name);
}

function hasUtil(tick) {
  return isNum(tick.gpu_util) && !(tick.source === "colab" && tick.gpu_util === 0);
}

function utilLabel(tick) {
  return hasUtil(tick) ? `${Math.round(tick.gpu_util)}%` : "—";
}

function hardwareLiveHtml() {
  const ticks = deviceTicks();
  if (!ticks.length || !hasActiveTelemetry()) return "";
  const latest = ticks[ticks.length - 1];
  const gpuLabel = telemetryLabel(latest);
  const sampleMeta = L(`${ticks.length} 个采样`, `${ticks.length} samples`);
  return `<details class="metric-section hw-live-section" id="hwChartsSection" data-testid="hw-live-section"${ProbeUI.hwOpen ? " open" : ""}>
    <summary>${L("硬件实况曲线", "Live Hardware Curves")} <span class="meta" id="hwLiveSummary">${esc(gpuLabel)} · ${sampleMeta}</span></summary>
    <div class="chart-grid hw-chart-grid">
      <div class="card">
        <div class="card-header"><h3 class="card-title">${L("GPU 利用率 (%)", "GPU Utilization (%)")}</h3><span class="meta" id="hwUtilLatest">${utilLabel(latest)}</span></div>
        <div class="chart-box hw-chart-box" id="hwUtilChart" data-testid="hw-util-chart"></div>
      </div>
      <div class="card">
        <div class="card-header"><h3 class="card-title">${L("显存占用 (GB)", "VRAM Usage (GB)")}</h3><span class="meta" id="hwVramLatest">${Utils.fmtNum(latest.vram_used_gb, 1)} / ${Utils.fmtNum(latest.vram_total_gb, 1)} GB</span></div>
        <div class="chart-box hw-chart-box" id="hwVramChart" data-testid="hw-vram-chart"></div>
      </div>
    </div>
  </details>`;
}

function drawHardwareLiveCharts() {
  const sec = $("hwChartsSection");
  if (!sec) return;
  if (!sec.dataset.bound) {
    sec.dataset.bound = "1";
    sec.addEventListener("toggle", () => {
      ProbeUI.hwOpen = sec.open;
      if (sec.open) drawHardwareLiveCharts();
    });
  }
  if (!sec.open) return;
  const ticks = deviceTicks();
  if (!ticks.length) return;
  const latest = ticks[ticks.length - 1];
  const sumEl = $("hwLiveSummary");
  if (sumEl) {
    const gpuLabel = telemetryLabel(latest);
    sumEl.textContent = `${gpuLabel} · ${L(`${ticks.length} 个采样`, `${ticks.length} samples`)}`;
  }
  const utilLbl = $("hwUtilLatest");
  if (utilLbl) utilLbl.textContent = utilLabel(latest);
  const vramLbl = $("hwVramLatest");
  if (vramLbl)
    vramLbl.textContent = `${Utils.fmtNum(latest.vram_used_gb, 1)} / ${Utils.fmtNum(latest.vram_total_gb, 1)} GB`;
  const t0 = Number(ticks[0].ts || 0);
  const utilPts = ticks.filter(hasUtil).map((t, i) => [
    t.ts ? Math.max(0, Number(t.ts) - t0) : i,
    t.gpu_util,
  ]);
  const vramPts = ticks.map((t, i) => [
    t.ts ? Math.max(0, Number(t.ts) - t0) : i,
    Number(t.vram_used_gb || 0),
  ]);
  const utilBox = $("hwUtilChart");
  const vramBox = $("hwVramChart");
  const measuredW = Math.round(
    utilBox?.clientWidth || vramBox?.clientWidth || 0,
  );
  const wOpt = measuredW >= 240 ? { width: measuredW } : {};
  if (utilBox && !utilPts.length) {
    utilBox.textContent = L("此设备未上报 GPU 利用率", "GPU utilization unavailable for this device");
  } else if (utilBox) {
    Charts.renderLineChart(
      utilBox,
      [{ label: "GPU %", color: "var(--green)", points: utilPts }],
      {
        ...wOpt,
        legend: false,
        height: 150,
        xLabel: L("耗时(秒)", "Elapsed (s)"),
        ariaLabel: L("GPU 利用率实时曲线", "Live GPU utilization curve"),
      },
    );
  }
  if (vramBox) {
    Charts.renderLineChart(
      vramBox,
      [{ label: "VRAM GB", color: "var(--hw-vram)", points: vramPts }],
      {
        ...wOpt,
        legend: false,
        height: 150,
        xLabel: L("耗时(秒)", "Elapsed (s)"),
        ariaLabel: L("显存占用实时曲线", "Live VRAM usage curve"),
      },
    );
  }
}

// ---------------------------------------------------------------------------
// Active Probe Panel (Layer 1 & Layer 2)
// ---------------------------------------------------------------------------

function fmtMemGB(mb) {
  const n = Number(mb || 0);
  if (n >= 1024) return `${(n / 1024).toFixed(1)} GB`;
  return `${Math.round(n)} MB`;
}

function shortPathTail(p) {
  const s = String(p || "");
  if (!s) return "";
  const parts = s.split("/").filter(Boolean);
  if (parts.length <= 2) return s;
  return `…/${parts.slice(-2).join("/")}`;
}

function probeHostPillsHtml(p) {
  const hosts = p.hosts || [];
  if (hosts.length) {
    return hosts
      .map((h) => {
        const cls = h.connected ? "pill-green" : "pill-muted";
        const suffix = h.error
          ? L(" · 探测异常", " · probe error")
          : h.probed_at
            ? ` · ${Utils.fmtAgo(h.probed_at)}`
            : "";
        return `<span class="pill ${cls}" title="${esc(h.error || h.hostname || h.host)}">${esc(h.host)}${esc(suffix)}</span>`;
      })
      .join("");
  }
  const sshHost = latestSshTelemetryHost();
  if (sshHost) {
    return `<span class="pill pill-green">${esc(sshHost)}${L(" · 待扫描", " · ready to scan")}</span>`;
  }
  return "";
}

function probeWatcherRowHtml(w) {
  const color = State.runColors[w.run_id] || "#10b981";
  const statusPill =
    w.pid > 0 && w.pid_alive === false
      ? `<span class="pill pill-muted">${L("进程已退出", "Process exited")}</span>`
      : w.last_error
        ? `<span class="pill pill-amber" title="${esc(w.last_error)}">${L("同步异常", "Sync error")}</span>`
        : `<span class="pill pill-green">${L("采集中", "Collecting")}</span>`;
  const pidInfo = w.pid > 0 ? `PID ${w.pid}` : L("手动路径", "Manual path");
  const ptsText =
    w.points_ingested > 0
      ? L(`已采 ${w.points_ingested} 点`, `${w.points_ingested} pts`)
      : L("等待新日志写入…", "Waiting for new log entries…");
  const tailLines = Array.isArray(w.tail_lines) ? w.tail_lines : [];
  const tailHtml = tailLines.length
    ? `<details class="probe-tail">
        <summary class="meta" title="${esc(tailLines[tailLines.length - 1])}">${L("最新输出：", "Latest output: ")}<code>${esc(tailLines[tailLines.length - 1])}</code></summary>
        <pre class="probe-tail-pre">${esc(tailLines.join("\n"))}</pre>
      </details>`
    : "";
  return `<div class="probe-row" data-testid="probe-watcher-${esc(w.id)}">
    <div class="probe-row-main">
      <div class="probe-row-title">
        <span class="legend-swatch" style="background:${color}"></span>
        <button type="button" class="link-btn" data-action="live-run" data-arg="${esc(w.run_id)}"><b>${esc(w.run_name)}</b></button>
        <span class="pill pill-blue">${esc(w.artifact_label || w.artifact_kind)}</span>
        ${statusPill}
      </div>
      <div class="probe-row-sub meta">
        <span>${esc(w.host)} · ${esc(pidInfo)}</span>
        <span title="${esc(w.remote_path)}">${esc(shortPathTail(w.remote_path))}</span>
        <span>${esc(ptsText)}</span>
        ${w.last_data_at ? `<span>${L(`更新于 ${Utils.fmtAgo(w.last_data_at)}`, `Updated ${Utils.fmtAgo(w.last_data_at)}`)}</span>` : ""}
      </div>
      ${tailHtml}
    </div>
    <div class="controls-row">
      <button type="button" class="btn btn-ghost btn-xs" data-action="probe-poll" data-arg="${esc(w.id)}" title="${L("立即拉取增量日志", "Poll incremental log now")}">${L("同步", "Sync")}</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="probe-detach" data-arg="${esc(w.id)}">${L("停止", "Stop")}</button>
    </div>
  </div>`;
}

function probeCandidateRowHtml(c) {
  const isTraining = c.category !== "service";
  const catPill = isTraining
    ? `<span class="pill pill-blue">${L("训练", "Training")}</span>`
    : `<span class="pill pill-muted">${L("服务", "Service")}</span>`;
  const gpus = (c.gpu_indices || []).length
    ? `GPU ${c.gpu_indices.join(",")}`
    : "GPU";
  const best = c.best_artifact;
  const artInfo = best
    ? `<span class="pill pill-outline" title="${esc(best.path)}">${esc(best.kind)} · ${esc(shortPathTail(best.path))}</span>`
    : `<span class="meta">${L("未发现日志文件（可手动指定目录/文件）", "No log file found (specify a file/dir manually)")}</span>`;
  const key = `${c.host}:${c.pid}`;
  const busy = ProbeUI.attachingKey === key;
  const attachBtn = best && !c.ambiguous
    ? `<button type="button" class="btn btn-primary btn-xs" data-action="probe-attach-pid" data-arg="${esc(key)}" ${busy ? "disabled" : ""}>${busy ? L("接入中…", "Attaching…") : L("开始追踪", "Track")}</button>`
    : "";
  const dur =
    c.elapsed_sec > 0
      ? L(
          ` · 已跑 ${Utils.fmtDur(c.elapsed_sec)}`,
          ` · up ${Utils.fmtDur(c.elapsed_sec)}`,
        )
      : "";
  return `<div class="probe-row" data-testid="probe-candidate-${esc(c.host)}-${c.pid}">
    <div class="probe-row-main">
      <div class="probe-row-title">
        <b>${esc(c.short_name || `PID ${c.pid}`)}</b>
        ${catPill}
        <span class="meta">${esc(c.host)} · PID ${c.pid} · ${esc(gpus)} · ${fmtMemGB(c.mem_mb)}${esc(dur)}</span>
      </div>
      <div class="probe-row-sub">
        ${artInfo}
        ${c.ambiguous ? `<span class="meta">${L("日志归属不明确，请指定路径", "Choose a path to confirm which log belongs to this job")}</span>` : ""}
        ${c.cwd ? `<span class="meta" title="${esc(c.cwd)}">${esc(shortPathTail(c.cwd))}</span>` : ""}
      </div>
    </div>
    <div class="controls-row">
      ${attachBtn}
      <button type="button" class="btn btn-xs" data-action="probe-open-attach" data-arg="${esc(key)}">${L("指定路径", "Set Path")}</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="probe-ignore" data-arg="${esc(key)}">${L("忽略", "Ignore")}</button>
    </div>
  </div>`;
}

function probePanelHtml() {
  if (!hasProbePanelData()) return "";
  const p = probeData();
  const activeWatchers = (p.watchers || []).filter((w) => w.active);
  const candidates = (p.candidates || [])
    .filter((c) => !c.tracked && !c.ignored)
    .sort(
      (a, b) =>
        (a.category === "service") - (b.category === "service") ||
        (b.mem_mb || 0) - (a.mem_mb || 0),
    );
  const ignored = p.ignored || [];
  const hosts = p.hosts || [];

  const bodyParts = [];
  if (activeWatchers.length) {
    bodyParts.push(
      `<div class="probe-group"><div class="probe-group-label meta">${L(`正在自动采集（${activeWatchers.length}）`, `Actively Tracking (${activeWatchers.length})`)}</div>${activeWatchers.map(probeWatcherRowHtml).join("")}</div>`,
    );
  }
  if (candidates.length) {
    bodyParts.push(
      `<div class="probe-group"><div class="probe-group-label meta">${L(`探测到的活跃 GPU 进程（${candidates.length}）`, `Discovered Active GPU Jobs (${candidates.length})`)}</div>${candidates.map(probeCandidateRowHtml).join("")}</div>`,
    );
  }
  if (!activeWatchers.length && !candidates.length) {
    const hostErr = hosts.find((h) => h.error)?.error;
    const msg = hostErr
      ? L(`探测失败：${esc(hostErr)}`, `Probe failed: ${esc(hostErr)}`)
      : hosts.some((h) => h.probed_at > 0)
        ? L(
            "当前远端主机未发现未追踪的 GPU 训练进程，可点击「指定远端日志」手动挂载已有日志目录或文件。",
            'No untracked GPU training jobs found on connected hosts. Click "Attach Remote Log" to watch an existing log file or directory.',
          )
        : L(
            "已检测到 SSH 在线，点击「立即扫描」或等待自动探测远端正在运行的 GPU 任务与日志产物（TensorBoard / HF Trainer / W&B / CSV / .log）。",
            'SSH host online. Click "Scan Now" or wait for automatic discovery of running GPU jobs and log artifacts (TensorBoard / HF Trainer / W&B / CSV / .log).',
          );
    bodyParts.push(`<p class="meta probe-empty-msg">${msg}</p>`);
  }

  let ignoredHtml = "";
  if (ignored.length) {
    const listHtml = ProbeUI.showIgnored
      ? `<div class="probe-ignored-list">${ignored
          .map((ig) => {
            const label = ig.pid
              ? `${ig.host} · PID ${ig.pid}`
              : `${ig.host} · ${shortPathTail(ig.remote_path)}`;
            const arg = JSON.stringify({
              host: ig.host,
              pid: ig.pid || 0,
              remote_path: ig.remote_path || "",
            });
            return `<span class="pill pill-muted">${esc(label)} <button type="button" class="link-btn" data-action="probe-unignore" data-arg="${esc(arg)}">${L("恢复", "Restore")}</button></span>`;
          })
          .join("")}</div>`
      : "";
    const toggleLabel = ProbeUI.showIgnored
      ? L(`收起已忽略（${ignored.length}）`, `Hide ignored (${ignored.length})`)
      : L(`查看已忽略（${ignored.length}）`, `Show ignored (${ignored.length})`);
    ignoredHtml = `<div class="probe-footer"><button type="button" class="link-btn meta" data-action="probe-toggle-ignored">${toggleLabel}</button>${listHtml}</div>`;
  }

  return `<div class="card probe-card" id="probePanel" data-testid="probe-panel">
    <div class="card-header">
      <div class="controls-row">
        <h2 class="card-title">${L("主动探测 · 零代码监控", "Active Probe · Zero-Code Tracking")}</h2>
        ${probeHostPillsHtml(p)}
      </div>
      <div class="controls-row">
        <label class="field" title="${L("探测到带日志产物的训练进程时自动接入并绘制曲线（忽略推理服务）", "Automatically attach and plot training jobs with discovered logs (skips inference servers)")}">
          <input type="checkbox" id="probeAutoTrackToggle" data-action="probe-toggle-auto" ${p.auto_track ? "checked" : ""} />
          ${L("自动追踪训练", "Auto-track training")}
        </label>
        <button type="button" class="btn btn-xs" data-action="probe-scan" data-testid="probe-scan" ${ProbeUI.scanning ? "disabled" : ""}>${ProbeUI.scanning ? L("扫描中…", "Scanning…") : L("立即扫描", "Scan Now")}</button>
        <button type="button" class="btn btn-ghost btn-xs" data-action="probe-open-attach" data-arg="" data-testid="probe-manual-open">${L("指定远端日志", "Attach Remote Log")}</button>
      </div>
    </div>
    ${bodyParts.join("")}
    ${ignoredHtml}
  </div>`;
}

function liveEmptyCompactHtml() {
  const ws = esc(State.activeWorkspace);
  return `<details class="card empty-guide-compact" data-testid="live-empty-compact">
    <summary>${L("或者在训练脚本里接入 SDK / 载入演示数据", "Or integrate the SDK / load demo data")}</summary>
    <p class="meta">${L(`若脚本没有输出 TensorBoard / HF / W&amp;B / CSV / .log 文件，也可在代码中加几行直接上报到「${ws}」：`, `If your script does not write TensorBoard / HF / W&amp;B / CSV / .log files, log directly to "${ws}" with a few lines:`)}</p>
    <pre class="diff-block" id="sdkSnippet">import research_sdk as lab

run = lab.init(project="${ws}", name="baseline-s0", group="baseline",
               config={"lr": 3e-4, "seed": 0})
for step in range(num_steps):
    run.log({"train/loss": loss, "val/acc": acc}, step=step)
run.finish(summary="${L("一句话结论", "One-line takeaway")}")</pre>
    <div class="controls-row">
      <button type="button" class="btn btn-xs" data-action="copy-snippet">${L("复制代码", "Copy Snippet")}</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="seed-demo" data-testid="seed-demo">${L("载入演示数据", "Load Demo Data")}</button>
    </div>
  </details>`;
}

// ---------------------------------------------------------------------------
// Actions & Modal
// ---------------------------------------------------------------------------

async function refreshProbeOnly() {
  if (typeof document !== "undefined" && document.hidden) {
    State.refreshDeferred = true;
    return;
  }
  const res = await Utils.api("/api/probe/status");
  if (!res.ok) return;
  State.probe = res;
  if (State.view === "live") {
    const panel = $("probePanel");
    if (panel) panel.outerHTML = probePanelHtml();
    else renderLiveBody();
  }
}

async function runProbeScan(host = "") {
  if (ProbeUI.scanning) return;
  ProbeUI.scanning = true;
  const panel = $("probePanel");
  if (panel) panel.outerHTML = probePanelHtml();
  try {
    const res = await Utils.api("/api/probe/scan", {
      method: "POST",
      body: JSON.stringify(host ? { host } : {}),
    });
    if (!res.ok) {
      Utils.toast(L(`扫描失败：${res.error}`, `Scan failed: ${res.error}`));
      return;
    }
    State.probe = res;
    const scanned = (res.scanned_hosts || []).length;
    const found = (res.candidates || []).length;
    const attached = (res.results || []).reduce(
      (acc, r) => acc + ((r.auto_attached || []).length || 0),
      0,
    );
    if (!scanned) {
      Utils.toast(
        L(
          "未检测到已连接的 SSH 主机，请先在左侧连接 SSH",
          "No connected SSH hosts found. Connect an SSH host in the sidebar first.",
        ),
      );
    } else if (attached > 0) {
      Utils.toast(
        L(
          `扫描完成：已自动接入 ${attached} 个训练任务`,
          `Scan complete: auto-attached ${attached} training job(s)`,
        ),
      );
    } else {
      Utils.toast(
        L(
          `扫描完成：发现 ${found} 个活跃 GPU 进程`,
          `Scan complete: found ${found} active GPU job(s)`,
        ),
      );
    }
    await refreshAll();
  } finally {
    ProbeUI.scanning = false;
    const p = $("probePanel");
    if (p) p.outerHTML = probePanelHtml();
  }
}

function findProbeCandidate(key) {
  const [host, pidStr] = String(key || "").split(":");
  const pid = Number(pidStr || 0);
  return (probeData().candidates || []).find(
    (c) => c.host === host && Number(c.pid) === pid,
  );
}

async function attachProbeCandidate(key) {
  const cand = findProbeCandidate(key);
  if (!cand || !cand.best_artifact) {
    openProbeAttachModal(key);
    return;
  }
  ProbeUI.attachingKey = key;
  const panel = $("probePanel");
  if (panel) panel.outerHTML = probePanelHtml();
  try {
    const res = await Utils.api("/api/probe/attach", {
      method: "POST",
      body: JSON.stringify({
        host: cand.host,
        pid: cand.pid,
        remote_path: cand.best_artifact.path,
        artifact_kind: cand.best_artifact.kind,
      }),
    });
    if (!res.ok) {
      Utils.toast(L(`接入失败：${res.error}`, `Attach failed: ${res.error}`));
      return;
    }
    const pts = res.poll?.ingested || 0;
    const runName = res.watcher?.run_name || "";
    Utils.toast(
      pts > 0
        ? L(
            `已开始追踪 ${runName}（已采集 ${pts} 点）`,
            `Tracking ${runName} (${pts} pts ingested)`,
          )
        : L(
            `已开始追踪 ${runName}，等待新指标写入`,
            `Tracking ${runName}; waiting for new metrics`,
          ),
    );
    await refreshAll();
  } finally {
    ProbeUI.attachingKey = "";
  }
}

async function pollProbeWatcher(id) {
  const res = await Utils.api("/api/probe/poll", {
    method: "POST",
    body: JSON.stringify({ watcher_id: id }),
  });
  if (!res.ok) {
    Utils.toast(L(`同步失败：${res.error}`, `Sync failed: ${res.error}`));
    return;
  }
  const n = res.ingested || 0;
  Utils.toast(
    n > 0
      ? L(`已拉取 ${n} 个新数据点`, `Ingested ${n} new point(s)`)
      : L("暂无新增指标点", "No new metric points yet"),
  );
  await refreshAll();
}

async function detachProbeWatcher(id) {
  const res = await Utils.api("/api/probe/detach", {
    method: "POST",
    body: JSON.stringify({ watcher_id: id }),
  });
  if (!res.ok) {
    Utils.toast(L(`停止失败：${res.error}`, `Detach failed: ${res.error}`));
    return;
  }
  Utils.toast(L("已停止自动采集", "Stopped auto-collection"));
  await refreshAll();
}

async function ignoreProbeCandidate(key) {
  const cand = findProbeCandidate(key);
  if (!cand) return;
  const res = await Utils.api("/api/probe/ignore", {
    method: "POST",
    body: JSON.stringify({
      host: cand.host,
      pid: cand.pid,
      remote_path: cand.best_artifact?.path || "",
    }),
  });
  if (!res.ok) {
    Utils.toast(L(`操作失败：${res.error}`, `Action failed: ${res.error}`));
    return;
  }
  Utils.toast(L(`已忽略 PID ${cand.pid}`, `Ignored PID ${cand.pid}`));
  await refreshProbeOnly();
}

async function unignoreProbeItem(arg) {
  let payload = {};
  try {
    payload = JSON.parse(arg || "{}");
  } catch (_) {}
  const res = await Utils.api("/api/probe/ignore", {
    method: "POST",
    body: JSON.stringify({ ...payload, unignore: true }),
  });
  if (!res.ok) {
    Utils.toast(L(`恢复失败：${res.error}`, `Restore failed: ${res.error}`));
    return;
  }
  await refreshProbeOnly();
}

async function toggleProbeAutoTrack(el) {
  const enabled = !!el.checked;
  const res = await Utils.api("/api/probe/config", {
    method: "POST",
    body: JSON.stringify({ auto_track: enabled }),
  });
  if (!res.ok) {
    Utils.toast(L(`设置失败：${res.error}`, `Update failed: ${res.error}`));
    el.checked = !enabled;
    return;
  }
  if (State.probe) State.probe.auto_track = enabled;
  Utils.toast(
    enabled
      ? L(
          "已开启自动追踪新发现的训练任务",
          "Enabled auto-tracking for discovered training jobs",
        )
      : L("已关闭自动追踪", "Disabled auto-tracking"),
  );
}

function openProbeAttachModal(candidateKey = "") {
  const p = probeData();
  const cand = candidateKey ? findProbeCandidate(candidateKey) : null;
  const knownHosts = [
    ...new Set([
      ...(p.hosts || []).map((h) => h.host),
      latestSshTelemetryHost(),
      cand?.host || "",
    ]),
  ].filter(Boolean);
  const defaultHost = cand?.host || knownHosts[0] || "";
  const defaultPath = cand?.ambiguous ? "" : cand?.best_artifact?.path || cand?.cwd || "";
  const defaultKind = cand?.ambiguous ? "" : cand?.best_artifact?.kind || "";
  const artPicks =
    cand && (cand.artifacts || []).length
      ? `<div class="probe-art-picks">
          <span class="meta">${L("探测到的候选来源（点击填入）：", "Discovered log sources (click to fill):")}</span>
          <div class="controls-row">${cand.artifacts
            .map(
              (a) =>
                `<button type="button" class="btn btn-xs" data-action="probe-pick-art" data-path="${esc(a.path)}" data-kind="${esc(a.kind)}" title="${esc(a.path)}">${esc(a.kind)} · ${esc(shortPathTail(a.path))}</button>`,
            )
            .join("")}</div>
        </div>`
      : "";
  const hostInput = knownHosts.length
    ? `<select name="host" required>${knownHosts.map((h) => opt(h, h, h === defaultHost)).join("")}</select>`
    : `<input type="text" name="host" value="${esc(defaultHost)}" placeholder="${L("SSH 别名（如 gpu-lab）", "SSH alias (e.g. gpu-lab)")}" required />`;

  openModal(
    L("追踪远端训练日志", "Attach Remote Training Log"),
    `<form id="probeAttachForm" autocomplete="off">
      <input type="hidden" name="pid" value="${cand ? cand.pid : 0}" />
      <label class="block-label">${L("SSH 主机", "SSH Host")}${hostInput}</label>
      ${artPicks}
      <label class="block-label">${L("远端日志文件、日志目录或 tmux 目标", "Remote log file, directory, or tmux target")}
        <input type="text" name="remote_path" id="probePathInput" value="${esc(defaultPath)}" placeholder="${L("/workspace/runs/exp1 或 train.log", "/workspace/runs/exp1 or train.log")}" required data-testid="probe-path-input" />
      </label>
      <div class="controls-row">
        <label class="field field-grow">${L("格式", "Format")}
          <select name="artifact_kind" id="probeKindSelect">${probeKinds().map(([v, l]) => opt(v, l, v === defaultKind)).join("")}</select>
        </label>
        <label class="field field-grow">${L("Run 名称（可选）", "Run Name (optional)")}
          <input type="text" name="run_name" placeholder="${L("留空自动命名", "Auto-named if blank")}" />
        </label>
      </div>
      <p class="meta">${L("支持直接填目录（自动选最新的 tfevents / trainer_state.json / wandb / csv / .log）或单个文件路径；纯只读拉取，不改动远端代码。", "Accepts a directory (auto-picks the newest tfevents / trainer_state.json / wandb / csv / .log) or a single file path. Strictly read-only — remote code is never modified.")}</p>
      <div class="modal-actions">
        <button type="button" class="btn" data-action="close-modal">${L("取消", "Cancel")}</button>
        <button type="submit" class="btn btn-primary" data-testid="probe-attach-submit">${L("开始追踪", "Start Tracking")}</button>
      </div>
    </form>`,
    "probe",
  );
  $("probeAttachForm").addEventListener("submit", submitProbeAttach);
}

async function submitProbeAttach(ev) {
  ev.preventDefault();
  const fd = new FormData(ev.currentTarget);
  const btn = ev.currentTarget.querySelector('[type="submit"]');
  if (btn) {
    btn.disabled = true;
    btn.textContent = L("连接中…", "Connecting…");
  }
  const res = await Utils.api("/api/probe/attach", {
    method: "POST",
    body: JSON.stringify({
      host: String(fd.get("host") || "").trim(),
      pid: Number(fd.get("pid") || 0),
      remote_path: String(fd.get("remote_path") || "").trim(),
      artifact_kind: String(fd.get("artifact_kind") || "").trim(),
      run_name: String(fd.get("run_name") || "").trim(),
    }),
  });
  if (!res.ok) {
    if (btn) {
      btn.disabled = false;
      btn.textContent = L("开始追踪", "Start Tracking");
    }
    Utils.toast(L(`追踪失败：${res.error}`, `Attach failed: ${res.error}`));
    return;
  }
  closeModal();
  const pts = res.poll?.ingested || 0;
  Utils.toast(
    pts > 0
      ? L(`已接入并采集 ${pts} 个数据点`, `Attached and ingested ${pts} point(s)`)
      : L(
          "已开始追踪，等待新日志写入",
          "Tracking started; waiting for new log entries",
        ),
  );
  await refreshAll();
}

const PROBE_ACTIONS = {
  "probe-scan": (host) => runProbeScan(host),
  "probe-attach-pid": (key) => attachProbeCandidate(key),
  "probe-open-attach": (key) => openProbeAttachModal(key),
  "probe-poll": (id) => pollProbeWatcher(id),
  "probe-detach": (id) => detachProbeWatcher(id),
  "probe-ignore": (key) => ignoreProbeCandidate(key),
  "probe-unignore": (arg) => unignoreProbeItem(arg),
  "probe-toggle-auto": (_, el) => toggleProbeAutoTrack(el),
  "probe-toggle-ignored": () => {
    ProbeUI.showIgnored = !ProbeUI.showIgnored;
    const p = $("probePanel");
    if (p) p.outerHTML = probePanelHtml();
  },
  "probe-pick-art": (_, el) => {
    const inp = $("probePathInput");
    const sel = $("probeKindSelect");
    if (inp) inp.value = el.dataset.path || "";
    if (sel && el.dataset.kind) sel.value = el.dataset.kind;
  },
};
