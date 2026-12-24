/* EpochDesk Research Cockpit Utilities: API, Native Bridge, Markdown/Math, Diff, Stats */

const Utils = (() => {
  let currentWorkspace = "";

  const esc = (s) =>
    String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function setWorkspace(name) {
    currentWorkspace = name || "";
  }

  async function api(path, opts = {}) {
    const { noWorkspace, ...fetchOpts } = opts;
    const headers = {
      "Content-Type": "application/json",
      ...(fetchOpts.headers || {}),
    };
    if (!noWorkspace && currentWorkspace && !headers["X-EpochDesk-Workspace"])
      headers["X-EpochDesk-Workspace"] = currentWorkspace;
    let res;
    try {
      res = await fetch(path, { ...fetchOpts, headers });
    } catch (err) {
      if (err && err.name === "AbortError") {
        return { ok: false, aborted: true };
      }
      return {
        ok: false,
        error: L(
          `无法连接 Research Server（${err.message}）。请确认 127.0.0.1:8790 正在运行。`,
          `Cannot reach Research Server (${err.message}). Make sure 127.0.0.1:8790 is running.`,
        ),
      };
    }
    const data = await res
      .json()
      .catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
    if (!res.ok && data.ok !== false) data.ok = false;
    if (!res.ok && data.httpStatus === undefined) data.httpStatus = res.status;
    return data;
  }

  function postNative(action, payload = {}) {
    try {
      const handler = window.webkit?.messageHandlers?.epochdeskNative;
      if (handler) {
        handler.postMessage({ action, payload });
        return true;
      }
    } catch (_) {}
    return false;
  }

  function copyText(text, label = L("已复制到剪贴板", "Copied to clipboard")) {
    if (!postNative("copy_text", { text })) {
      if (navigator.clipboard?.writeText) {
        navigator.clipboard.writeText(text).catch(() => {});
      }
    }
    toast(label);
  }

  function toast(msg, ms = 2600) {
    const stack = document.getElementById("toastStack");
    if (!stack) return;
    const el = document.createElement("div");
    el.className = "toast";
    el.textContent = msg;
    stack.appendChild(el);
    setTimeout(() => el.remove(), ms);
  }

  function fmtNum(v, digits = 4) {
    if (v === null || v === undefined || v === "" || Number.isNaN(Number(v)))
      return "—";
    const n = Number(v);
    if (Math.abs(n) >= 1000) return n.toFixed(0);
    if (Math.abs(n) >= 10) return n.toFixed(Math.min(digits, 2));
    if (n !== 0 && Math.abs(n) < 1e-3) return n.toExponential(2);
    return n.toFixed(digits);
  }

  function fmtDur(sec) {
    if (!Number(sec)) return "—";
    const s = Math.max(0, Math.round(Number(sec)));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${s % 60}s`;
    return `${Math.floor(m / 60)}h ${m % 60}m`;
  }

  function fmtAgo(ts) {
    const s = Math.max(0, Date.now() / 1000 - Number(ts || 0));
    if (s < 60) return L(`${Math.round(s)} 秒前`, `${Math.round(s)}s ago`);
    if (s < 3600)
      return L(`${Math.round(s / 60)} 分钟前`, `${Math.round(s / 60)}m ago`);
    return L(`${Math.round(s / 3600)} 小时前`, `${Math.round(s / 3600)}h ago`);
  }

  function runDuration(run) {
    if (run.status === "running" && run.created_at)
      return Date.now() / 1000 - run.created_at;
    return run.duration_sec;
  }

  // ---- Statistics (small-n friendly) ----

  const T_CRIT_95 = [
    [1, 12.706],
    [2, 4.303],
    [3, 3.182],
    [4, 2.776],
    [5, 2.571],
    [6, 2.447],
    [7, 2.365],
    [8, 2.306],
    [9, 2.262],
    [10, 2.228],
    [12, 2.179],
    [15, 2.131],
    [20, 2.086],
    [25, 2.06],
    [30, 2.042],
    [40, 2.021],
    [60, 2.0],
    [120, 1.98],
  ];

  function tCrit95(df) {
    if (!(df >= 1)) return NaN;
    if (df > 120) return 1.96;
    let crit = T_CRIT_95[0][1];
    for (const [d, t] of T_CRIT_95) if (d <= df) crit = t;
    return crit;
  }

  function describe(values) {
    const xs = values.filter((v) => Number.isFinite(v));
    const n = xs.length;
    if (!n) return { n: 0 };
    const mean = xs.reduce((a, b) => a + b, 0) / n;
    const variance =
      n > 1 ? xs.reduce((a, b) => a + (b - mean) ** 2, 0) / (n - 1) : 0;
    const std = Math.sqrt(variance);
    const sorted = [...xs].sort((a, b) => a - b);
    const cut = n >= 4 ? Math.floor(n / 4) : 0;
    const mid = sorted.slice(cut, n - cut);
    const iqm = mid.reduce((a, b) => a + b, 0) / mid.length;
    const iqm_fallback = n < 4;
    const ci = n > 1 ? (tCrit95(n - 1) * std) / Math.sqrt(n) : NaN;
    return {
      n,
      mean,
      std,
      iqm,
      iqm_fallback,
      ci,
      min: sorted[0],
      max: sorted[n - 1],
    };
  }

  // Welch 95% CI for mean(b) - mean(a)
  function welchDiff(a, b) {
    if (a.n < 2 || b.n < 2) return null;
    const va = a.std ** 2 / a.n;
    const vb = b.std ** 2 / b.n;
    const se = Math.sqrt(va + vb);
    const df = se ** 4 / (va ** 2 / (a.n - 1) + vb ** 2 / (b.n - 1) || 1);
    const diff = b.mean - a.mean;
    const half = tCrit95(Math.floor(df)) * se;
    return {
      diff,
      low: diff - half,
      high: diff + half,
      significant: diff - half > 0 || diff + half < 0,
    };
  }

  const LOWER_BETTER =
    /(loss|err|error|latency|ppl|perplexity|fid|wer|cer|mse|mae|rmse|_time|time_|vram|mem|regret)/i;
  const lowerIsBetter = (key) => LOWER_BETTER.test(String(key || ""));

  function renderGitDiff(diffText) {
    if (!diffText || !diffText.trim())
      return `<div class='dim'>${L("无未提交改动（git worktree 干净）", "No uncommitted changes (clean git worktree)")}</div>`;
    const lines = diffText.split("\n").map((line) => {
      if (line.startsWith("+++") || line.startsWith("---"))
        return `<span class="dim">${esc(line)}</span>`;
      if (line.startsWith("@@"))
        return `<span class="diff-hunk">${esc(line)}</span>`;
      if (line.startsWith("+"))
        return `<span class="diff-add">${esc(line)}</span>`;
      if (line.startsWith("-"))
        return `<span class="diff-del">${esc(line)}</span>`;
      return `<span>${esc(line)}</span>`;
    });
    return `<div class="diff-block">${lines.join("\n")}</div>`;
  }

  function renderWordDiff(baseText, newText) {
    const a = String(baseText || "").split(/(\s+)/);
    const b = String(newText || "").split(/(\s+)/);
    const m = Math.min(a.length, 300);
    const n = Math.min(b.length, 300);
    const dp = Array.from({ length: m + 1 }, () => new Int32Array(n + 1));
    for (let i = m - 1; i >= 0; i--) {
      for (let j = n - 1; j >= 0; j--) {
        dp[i][j] =
          a[i] === b[j]
            ? dp[i + 1][j + 1] + 1
            : Math.max(dp[i + 1][j], dp[i][j + 1]);
      }
    }
    const leftHtml = [];
    const rightHtml = [];
    let i = 0,
      j = 0;
    while (i < m && j < n) {
      if (a[i] === b[j]) {
        leftHtml.push(esc(a[i]));
        rightHtml.push(esc(b[j]));
        i++;
        j++;
      } else if (dp[i + 1][j] >= dp[i][j + 1]) {
        leftHtml.push(`<span class="word-del">${esc(a[i])}</span>`);
        i++;
      } else {
        rightHtml.push(`<span class="word-add">${esc(b[j])}</span>`);
        j++;
      }
    }
    while (i < m) leftHtml.push(`<span class="word-del">${esc(a[i++])}</span>`);
    while (j < n)
      rightHtml.push(`<span class="word-add">${esc(b[j++])}</span>`);
    return { left: leftHtml.join(""), right: rightHtml.join("") };
  }

  function applyEma(points, alpha) {
    const n = points.length;
    if (!alpha || alpha <= 0 || n <= 1) return points;
    const out = new Array(n);
    const oneMinus = 1 - alpha;
    let smooth = points[0][1];
    for (let i = 0; i < n; i++) {
      const p = points[i];
      smooth = alpha * smooth + oneMinus * p[1];
      out[i] = [p[0], smooth];
    }
    return out;
  }

  const RUN_STATUSES = [
    "running",
    "done",
    "baseline",
    "keep",
    "discard",
    "crash",
  ];
  const IDEA_STATUSES = ["backlog", "testing", "confirmed", "falsified"];
  const STATUS_CLASS = {
    keep: "pill-green",
    confirmed: "pill-green",
    baseline: "pill-blue",
    running: "pill-purple",
    testing: "pill-amber",
    done: "pill-outline",
    discard: "pill-muted",
    backlog: "pill-muted",
    crash: "pill-red",
    falsified: "pill-red",
  };

  function statusPill(status) {
    return `<span class="pill ${STATUS_CLASS[status] || "pill-muted"}" data-status="${esc(status)}">${esc(status)}</span>`;
  }

  return {
    esc,
    api,
    setWorkspace,
    postNative,
    copyText,
    toast,
    fmtNum,
    fmtDur,
    fmtAgo,
    runDuration,
    tCrit95,
    describe,
    welchDiff,
    lowerIsBetter,
    renderGitDiff,
    renderWordDiff,
    applyEma,
    statusPill,
    RUN_STATUSES,
    IDEA_STATUSES,
  };
})();
