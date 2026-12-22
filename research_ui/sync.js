/* EpochDesk Research Cockpit: one-way result sync (Overleaf / Feishu Bitable / Notion) */

const SYNC_PLATFORMS = {
  overleaf: "Overleaf",
  feishu: "飞书多维表格",
  notion: "Notion",
};
const SYNC_FILE_STATUS = {
  create: ["新建", "pill-green"],
  update: ["更新", "pill-blue"],
  unchanged: ["无变化", "pill-muted"],
  conflict: ["冲突，跳过", "pill-red"],
};
const SYNC_APPLIED_LABELS = {
  files_written: "已写入文件",
  committed: "已提交并推送到 Git",
  fields_created: "新建字段",
  records_created: "新建记录",
  records_updated: "更新记录",
  properties_created: "新建属性",
  pages_created: "新建页面",
  pages_updated: "更新页面",
};
const SYNC_PREVIEW_ROWS = 50;
const SYNC_TITLE = "同步结果（Experimental）";

const SY = { preview: null, workspace: "", busy: false, seq: 0 };

function resetSyncState() {
  SY.seq += 1;
  SY.preview = null;
  SY.workspace = "";
  SY.busy = false;
}

function closeSyncModal() {
  resetSyncState();
  if (Modal.kind === "sync" || Modal.kind === "confirm") closeModal();
}

function syncWorkspaceHeaders(ws) {
  return ws ? { "X-EpochDesk-Workspace": ws } : {};
}

function syncValue(v) {
  if (v === null || v === undefined || v === "") return "—";
  return typeof v === "number" ? Utils.fmtNum(v, 4) : String(v);
}

function syncPill(label, cls) {
  return `<span class="pill ${cls}">${Utils.esc(label)}</span>`;
}

function syncBackButton(label = "返回") {
  return `<button type="button" class="btn" data-action="sync-open">${label}</button>`;
}

function extractSyncCommand(error) {
  const text = String(error || "");
  const m = text.match(
    /(security add-generic-password\s+-U\s+-s\s+\S+\s+-a\s+\S+\s+-w|xcode-select\s+--install)/,
  );
  return m ? m[1] : "";
}

function showSyncError(title, error, { repreviewId = "" } = {}) {
  const cmd = extractSyncCommand(error);
  const cmdBlock = cmd
    ? `<p class="meta">可在终端运行以下命令修复：</p>
       <pre class="diff-block" id="syncCmd" style="white-space: pre-wrap; word-break: break-word;">${Utils.esc(cmd)}</pre>`
    : "";
  const copyBtn = cmd
    ? `<button type="button" class="btn btn-xs" data-action="copy-field" data-arg="syncCmd" data-testid="sync-copy-cmd">复制命令</button>`
    : "";
  const repreviewBtn = repreviewId
    ? `<button type="button" class="btn btn-primary" data-action="sync-preview" data-arg="${Utils.esc(repreviewId)}" data-testid="sync-repreview">重新预览</button>`
    : "";
  openModal(
    title,
    `<pre class="diff-block" id="syncError" data-testid="sync-error" style="white-space: pre-wrap; word-break: break-word;">${Utils.esc(error)}</pre>
    ${cmdBlock}
    <div class="modal-actions">
      ${copyBtn}
      ${syncBackButton()}
      ${repreviewBtn}
    </div>`,
    "sync",
  );
}

async function openSyncModal() {
  const seq = ++SY.seq;
  const ws = State.activeWorkspace;
  SY.preview = null;
  SY.workspace = ws;
  openModal(SYNC_TITLE, `<p class="meta">读取同步配置…</p>`, "sync");
  const res = await Utils.api("/api/sync/list", {
    headers: syncWorkspaceHeaders(ws),
  });
  if (seq !== SY.seq || Modal.kind !== "sync" || ws !== State.activeWorkspace)
    return;
  if (!res.ok) {
    showSyncError("读取同步配置失败", res.error);
    return;
  }
  openModal(SYNC_TITLE, syncListHtml(res), "sync");
}

function syncBindingRow(b) {
  const id = Utils.esc(b.id || "（无 id）");
  if (!b.valid)
    return `<tr><td class="mono">${id}</td><td colspan="4" class="wrap">${syncPill("配置有误", "pill-red")} ${Utils.esc(b.error)}</td><td></td></tr>`;
  const pushed = b.last_pushed_at
    ? Utils.esc(b.last_pushed_at)
    : `<span class="meta">从未推送</span>`;
  return `<tr>
    <td class="mono">${id}</td>
    <td>${Utils.esc(SYNC_PLATFORMS[b.platform] || b.platform)}</td>
    <td class="mono wrap">${Utils.esc(b.target_summary)}</td>
    <td class="mono wrap">${Utils.esc(b.metrics.join(", "))}</td>
    <td>${pushed}</td>
    <td><button type="button" class="btn btn-xs" data-action="sync-preview" data-arg="${id}" data-testid="sync-preview">预览</button></td>
  </tr>`;
}

function syncCredentialHints(bindings) {
  const commands = [
    ...new Set(
      bindings
        .filter((b) => b.valid && b.credential.needed)
        .map((b) => b.credential.command),
    ),
  ];
  if (!commands.length) return "";
  const items = commands
    .map((c) => `<li><code>${Utils.esc(c)}</code></li>`)
    .join("");
  return `<p class="meta">令牌只存放在 macOS 钥匙串里。缺少令牌时，在终端运行下面的命令并按提示粘贴：</p><ul class="meta">${items}</ul>`;
}

function syncListHtml(res) {
  const bindings = res.bindings || [];
  const intro = `<p class="meta">${syncPill("Experimental", "pill-muted")} 当前外部同步仅通过离线单测与本地 bare-repo 验证，尚未在真实 Overleaf / 飞书 / Notion API 端到端联调；推送前请务必核对预览差异。</p>
    <p class="meta">单向同步：本地实验结果 → Overleaf / 飞书多维表格 / Notion。只写入 EpochDesk 生成的列、属性和文件，不会改动你自己维护的内容。推送前会先显示差异。</p>
    <p class="meta">配置文件：<span class="mono">${Utils.esc(res.path)}</span></p>`;
  if (!bindings.length)
    return `${intro}
      <p>还没有同步绑定。按下面的示例在配置文件中添加；令牌不要写进文件，放在钥匙串（service <code>${Utils.esc(res.keychain_service)}</code>）中。</p>
      <pre class="diff-block" id="syncExample">${Utils.esc(JSON.stringify(res.example, null, 2))}</pre>
      <div class="modal-actions">
        <button type="button" class="btn btn-xs" data-action="copy-field" data-arg="syncExample">复制示例</button>
        <button type="button" class="btn" data-action="close-modal">关闭</button>
      </div>`;
  return `${intro}
    <div class="table-wrap"><table class="data-table" data-testid="sync-bindings">
      <thead><tr><th>ID</th><th>平台</th><th>目标</th><th>指标</th><th>上次推送</th><th></th></tr></thead>
      <tbody>${bindings.map(syncBindingRow).join("")}</tbody>
    </table></div>
    ${syncCredentialHints(bindings)}
    <div class="modal-actions"><button type="button" class="btn" data-action="close-modal">关闭</button></div>`;
}

async function previewSyncBinding(id) {
  const seq = ++SY.seq;
  const ws = State.activeWorkspace;
  SY.preview = null;
  SY.workspace = ws;
  openModal(
    `同步预览：${id}`,
    `<p class="meta">正在计算差异…（只读取目标端，不会写入）</p>`,
    "sync",
  );
  const res = await Utils.api("/api/sync/preview", {
    method: "POST",
    headers: syncWorkspaceHeaders(ws),
    body: JSON.stringify({ binding_id: id }),
  });
  if (seq !== SY.seq || Modal.kind !== "sync" || ws !== State.activeWorkspace)
    return;
  if (!res.ok) {
    showSyncError(`预览失败：${id}`, res.error);
    return;
  }
  SY.preview = res;
  SY.workspace = ws;
  openModal(`同步预览：${id}`, syncPreviewHtml(res), "sync");
}

function syncPreviewState(p) {
  const s = p.summary || {};
  const hasChanges =
    p.has_changes ??
    Boolean(s.create || s.update || s.schema_create || s.files);
  const drifted = Boolean(p.remote_drifted || (p.up_to_date && hasChanges));
  const upToDate = Boolean(p.up_to_date) && !hasChanges;
  return { hasChanges, drifted, upToDate };
}

function syncSummaryHtml(p, { upToDate, drifted }) {
  const s = p.summary;
  const parts =
    p.platform === "overleaf"
      ? [`写入 ${s.files} 个文件`, `冲突 ${s.conflicts} 个`]
      : [
          `新建 ${s.create} 行`,
          `更新 ${s.update} 行（${s.cells} 个单元格）`,
          `无变化 ${s.unchanged} 行`,
          `目标端独有 ${s.remote_only} 行（不会改动）`,
        ];
  const state = upToDate
    ? syncPill("与上次推送一致", "pill-muted")
    : drifted
      ? syncPill("目标端与上次推送不一致", "pill-amber")
      : syncPill("有待推送的变化", "pill-amber");
  return `<p class="meta">${Utils.esc(SYNC_PLATFORMS[p.platform] || p.platform)} · <span class="mono">${Utils.esc(p.target_summary)}</span> · ${p.row_count} 行本地结果 · hash <span class="mono">${Utils.esc(p.hash.slice(0, 12))}</span></p>
    <p>${state} ${Utils.esc(parts.join("，"))}</p>`;
}

function syncSchemaHtml(schema) {
  const lines = [];
  const names = (items) => items.map((c) => c.name).join(", ");
  if (schema.create.length)
    lines.push(
      `将新建列：<span class="mono">${Utils.esc(names(schema.create))}</span>`,
    );
  if (schema.missing.length)
    lines.push(
      `缺少列（本次不写入）：<span class="mono">${Utils.esc(names(schema.missing))}</span>`,
    );
  if (schema.conflicts.length)
    lines.push(
      `类型不符、保持不动的列：<span class="mono">${Utils.esc(names(schema.conflicts))}</span>`,
    );
  return lines.map((l) => `<p class="meta">${l}</p>`).join("");
}

function syncFilesHtml(p) {
  const rows = p.files
    .map((f) => {
      const [label, cls] = SYNC_FILE_STATUS[f.status] || [
        f.status,
        "pill-muted",
      ];
      return `<tr><td class="mono wrap">${Utils.esc(f.path)}</td><td>${syncPill(label, cls)}</td><td class="wrap">${Utils.esc(f.reason || "")}</td></tr>`;
    })
    .join("");
  return `<p class="meta">写入位置：<span class="mono">${Utils.esc(p.root)}</span></p>
    <div class="table-wrap"><table class="data-table"><thead><tr><th>文件</th><th>状态</th><th>说明</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

function syncRowsHtml(rows) {
  const blocks = [];
  if (rows.create.length) {
    const body = rows.create
      .slice(0, SYNC_PREVIEW_ROWS)
      .map(
        (r) =>
          `<tr><td class="mono">${Utils.esc(r.key)}</td><td>${Utils.esc(r.name)}</td></tr>`,
      )
      .join("");
    blocks.push(
      `<p class="block-label">新建</p><div class="table-wrap"><table class="data-table"><thead><tr><th>Run / Group</th><th>名称</th></tr></thead><tbody>${body}</tbody></table></div>`,
    );
  }
  const cells = rows.update.flatMap((u) =>
    u.changes.map((c) => ({ key: u.key, ...c })),
  );
  if (cells.length) {
    const body = cells
      .slice(0, SYNC_PREVIEW_ROWS)
      .map(
        (c) =>
          `<tr><td class="mono">${Utils.esc(c.key)}</td><td class="mono">${Utils.esc(c.column)}</td><td class="num">${Utils.esc(syncValue(c.old))}</td><td class="num">${Utils.esc(syncValue(c.new))}</td></tr>`,
      )
      .join("");
    blocks.push(
      `<p class="block-label">更新</p><div class="table-wrap"><table class="data-table"><thead><tr><th>Run / Group</th><th>列</th><th>目标端当前值</th><th>新值</th></tr></thead><tbody>${body}</tbody></table></div>`,
    );
  }
  if (
    rows.create.length > SYNC_PREVIEW_ROWS ||
    cells.length > SYNC_PREVIEW_ROWS
  )
    blocks.push(`<p class="meta">只显示前 ${SYNC_PREVIEW_ROWS} 条。</p>`);
  return blocks.join("");
}

function syncWarningsHtml(warnings) {
  if (!warnings.length) return "";
  const items = warnings.map((w) => `<li>${Utils.esc(w)}</li>`).join("");
  return `<p class="block-label">提示</p><ul class="meta" data-testid="sync-warnings">${items}</ul>`;
}

function syncPreviewHtml(p) {
  const state = syncPreviewState(p);
  const body =
    p.platform === "overleaf"
      ? syncFilesHtml(p)
      : syncSchemaHtml(p.schema) + syncRowsHtml(p.rows);
  const pushAction = state.drifted ? "sync-force-push" : "sync-push";
  const pushLabel = state.upToDate
    ? "无需推送"
    : state.drifted
      ? "强制推送"
      : "推送";
  return `${syncSummaryHtml(p, state)}
    ${body}
    ${syncWarningsHtml(p.warnings || [])}
    <div class="modal-actions">
      ${syncBackButton()}
      <button type="button" class="btn btn-primary" data-action="${pushAction}" data-testid="sync-push" ${state.upToDate ? "disabled" : ""}>${pushLabel}</button>
    </div>`;
}

function formatSyncAppliedValue(v) {
  if (typeof v === "boolean") return v ? "是" : "否";
  if (Array.isArray(v)) return v.join(", ") || "—";
  return String(v);
}

function syncResultHtml(res) {
  const applied = Object.entries(res.applied || {}).map(([k, v]) => [
    SYNC_APPLIED_LABELS[k] || k,
    formatSyncAppliedValue(v),
  ]);
  const state =
    res.status === "pushed"
      ? syncPill("已推送", "pill-green")
      : syncPill("已推送，有部分内容跳过", "pill-amber");
  return `<p>${state} <span class="meta">${Utils.esc(res.pushed_at || "")}</span></p>
    ${kvTable(applied)}
    ${syncWarningsHtml(res.warnings || [])}
    <div class="modal-actions">${syncBackButton("返回列表")}</div>`;
}

async function pushSyncBinding({ force = false } = {}) {
  const p = SY.preview;
  const ws = SY.workspace || State.activeWorkspace;
  if (!p || SY.busy) return;
  const seq = ++SY.seq;
  const where = `${SYNC_PLATFORMS[p.platform] || p.platform}（${p.target_summary}）`;
  const ok = await confirmAction(
    force ? "确认强制推送" : "确认推送",
    `把「${p.binding_id}」的 ${p.row_count} 行结果推送到 ${where}？只写入预览中列出的内容。`,
    force ? "强制推送" : "推送",
  );
  if (seq !== SY.seq) return;
  if (!ok) {
    if (ws === State.activeWorkspace) {
      SY.preview = p;
      SY.workspace = ws;
      openModal(`同步预览：${p.binding_id}`, syncPreviewHtml(p), "sync");
    }
    return;
  }
  SY.busy = true;
  openModal(
    `推送中：${p.binding_id}`,
    `<p class="meta">推送中…请勿关闭应用。</p>`,
    "sync",
  );
  const res = await Utils.api("/api/sync/push", {
    method: "POST",
    headers: syncWorkspaceHeaders(ws),
    body: JSON.stringify({
      binding_id: p.binding_id,
      expected_hash: p.hash,
      ...(force ? { force: true } : {}),
    }),
  });
  if (seq === SY.seq) {
    SY.busy = false;
    SY.preview = null;
  }
  if (seq !== SY.seq || Modal.kind !== "sync") return;
  if (!res.ok) {
    showSyncError(`推送失败：${p.binding_id}`, res.error, {
      repreviewId: res.httpStatus === 409 ? p.binding_id : "",
    });
    return;
  }
  if (res.status === "unchanged") {
    Utils.toast("没有变化，已跳过推送");
    openSyncModal();
    return;
  }
  Utils.toast(res.status === "pushed" ? "已推送" : "已推送，部分内容被跳过");
  openModal(`推送结果：${p.binding_id}`, syncResultHtml(res), "sync");
}

const SYNC_ACTIONS = {
  "sync-open": () => openSyncModal(),
  "sync-preview": (id) => previewSyncBinding(id),
  "sync-push": () => pushSyncBinding({ force: false }),
  "sync-force-push": () => pushSyncBinding({ force: true }),
};
