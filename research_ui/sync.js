/* EpochDesk Research Cockpit: one-way result sync (Overleaf / Feishu Bitable / Notion) */

function syncPlatformLabel(platform) {
  const map = {
    overleaf: "Overleaf",
    feishu: L("飞书多维表格", "Feishu Bitable"),
    notion: "Notion",
  };
  return map[platform] || platform;
}

function syncFileStatusBadge(status) {
  const map = {
    create: [L("新建", "Create"), "pill-green"],
    update: [L("更新", "Update"), "pill-blue"],
    unchanged: [L("无变化", "Unchanged"), "pill-muted"],
    conflict: [L("冲突，跳过", "Conflict (skipped)"), "pill-red"],
  };
  return map[status] || [status, "pill-muted"];
}

function syncAppliedLabel(key) {
  const map = {
    files_written: L("已写入文件", "Files written"),
    committed: L("已提交并推送到 Git", "Committed & pushed to Git"),
    fields_created: L("新建字段", "Fields created"),
    records_created: L("新建记录", "Records created"),
    records_updated: L("更新记录", "Records updated"),
    properties_created: L("新建属性", "Properties created"),
    pages_created: L("新建页面", "Pages created"),
    pages_updated: L("更新页面", "Pages updated"),
  };
  return map[key] || key;
}

const SYNC_PREVIEW_ROWS = 50;
const syncTitle = () =>
  L("同步结果（Experimental）", "Result Sync (Experimental)");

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

function syncBackButton(label = L("返回", "Back")) {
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
    ? `<p class="meta">${L("可在终端运行以下命令修复：", "Run this command in Terminal to fix:")}</p>
       <pre class="diff-block" id="syncCmd" style="white-space: pre-wrap; word-break: break-word;">${Utils.esc(cmd)}</pre>`
    : "";
  const copyBtn = cmd
    ? `<button type="button" class="btn btn-xs" data-action="copy-field" data-arg="syncCmd" data-testid="sync-copy-cmd">${L("复制命令", "Copy Command")}</button>`
    : "";
  const repreviewBtn = repreviewId
    ? `<button type="button" class="btn btn-primary" data-action="sync-preview" data-arg="${Utils.esc(repreviewId)}" data-testid="sync-repreview">${L("重新预览", "Re-preview")}</button>`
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
  openModal(
    syncTitle(),
    `<p class="meta">${L("读取同步配置…", "Loading sync config…")}</p>`,
    "sync",
  );
  const res = await Utils.api("/api/sync/list", {
    headers: syncWorkspaceHeaders(ws),
  });
  if (seq !== SY.seq || Modal.kind !== "sync" || ws !== State.activeWorkspace)
    return;
  if (!res.ok) {
    showSyncError(
      L("读取同步配置失败", "Failed to load sync config"),
      res.error,
    );
    return;
  }
  openModal(syncTitle(), syncListHtml(res), "sync");
}

function syncBindingRow(b) {
  const id = Utils.esc(b.id || L("（无 id）", "(no id)"));
  if (!b.valid)
    return `<tr><td class="mono">${id}</td><td colspan="4" class="wrap">${syncPill(L("配置有误", "Invalid"), "pill-red")} ${Utils.esc(b.error)}</td><td></td></tr>`;
  const pushed = b.last_pushed_at
    ? Utils.esc(b.last_pushed_at)
    : `<span class="meta">${L("从未推送", "Never")}</span>`;
  return `<tr>
    <td class="mono">${id}</td>
    <td>${Utils.esc(syncPlatformLabel(b.platform))}</td>
    <td class="mono wrap">${Utils.esc(b.target_summary)}</td>
    <td class="mono wrap">${Utils.esc(b.metrics.join(", "))}</td>
    <td>${pushed}</td>
    <td><button type="button" class="btn btn-xs" data-action="sync-preview" data-arg="${id}" data-testid="sync-preview">${L("预览", "Preview")}</button></td>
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
  return `<p class="meta">${L("令牌只存放在 macOS 钥匙串里。缺少令牌时，在终端运行下面的命令并按提示粘贴：", "Tokens are stored only in macOS Keychain. If missing, run the command(s) below in Terminal:")}</p><ul class="meta">${items}</ul>`;
}

function syncListHtml(res) {
  const bindings = res.bindings || [];
  const intro = `<p class="meta">${syncPill("Experimental", "pill-muted")} ${L("当前外部同步仅通过离线单测与本地 bare-repo 验证，尚未在真实 Overleaf / 飞书 / Notion API 端到端联调；推送前请务必核对预览差异。", "External sync is currently offline unit/bare-repo tested only and has not yet been live-verified against real Overleaf / Feishu / Notion APIs. Always inspect the preview diff before pushing.")}</p>
    <p class="meta">${L("单向同步：本地实验结果 → Overleaf / 飞书多维表格 / Notion。只写入 EpochDesk 生成的列、属性和文件，不会改动你自己维护的内容。推送前会先显示差异。", "One-way sync: local runs → Overleaf / Feishu Bitable / Notion. Writes only EpochDesk-managed columns, properties, and files without touching your own content.")}</p>
    <p class="meta">${L("配置文件：", "Config file: ")}<span class="mono">${Utils.esc(res.path)}</span></p>`;
  if (!bindings.length)
    return `${intro}
      <p>${L(`还没有同步绑定。按下面的示例在配置文件中添加；令牌不要写进文件，放在钥匙串（service <code>${Utils.esc(res.keychain_service)}</code>）中。`, `No sync bindings configured yet. Add bindings using the template below; keep tokens in macOS Keychain (service <code>${Utils.esc(res.keychain_service)}</code>), never in the file.`)}</p>
      <pre class="diff-block" id="syncExample">${Utils.esc(JSON.stringify(res.example, null, 2))}</pre>
      <div class="modal-actions">
        <button type="button" class="btn btn-xs" data-action="copy-field" data-arg="syncExample">${L("复制示例", "Copy Example")}</button>
        <button type="button" class="btn" data-action="close-modal">${L("关闭", "Close")}</button>
      </div>`;
  return `${intro}
    <div class="table-wrap"><table class="data-table" data-testid="sync-bindings">
      <thead><tr><th>ID</th><th>${L("平台", "Platform")}</th><th>${L("目标", "Target")}</th><th>${L("指标", "Metrics")}</th><th>${L("上次推送", "Last Push")}</th><th></th></tr></thead>
      <tbody>${bindings.map(syncBindingRow).join("")}</tbody>
    </table></div>
    ${syncCredentialHints(bindings)}
    <div class="modal-actions"><button type="button" class="btn" data-action="close-modal">${L("关闭", "Close")}</button></div>`;
}

async function previewSyncBinding(id) {
  const seq = ++SY.seq;
  const ws = State.activeWorkspace;
  SY.preview = null;
  SY.workspace = ws;
  openModal(
    L(`同步预览：${id}`, `Sync Preview: ${id}`),
    `<p class="meta">${L("正在计算差异…（只读取目标端，不会写入）", "Computing diff… (read-only against target)")}</p>`,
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
    showSyncError(L(`预览失败：${id}`, `Preview failed: ${id}`), res.error);
    return;
  }
  SY.preview = res;
  SY.workspace = ws;
  openModal(L(`同步预览：${id}`, `Sync Preview: ${id}`), syncPreviewHtml(res), "sync");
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
      ? [
          L(`写入 ${s.files} 个文件`, `Write ${s.files} file(s)`),
          L(`冲突 ${s.conflicts} 个`, `${s.conflicts} conflict(s)`),
        ]
      : [
          L(`新建 ${s.create} 行`, `Create ${s.create} row(s)`),
          L(
            `更新 ${s.update} 行（${s.cells} 个单元格）`,
            `Update ${s.update} row(s) (${s.cells} cells)`,
          ),
          L(`无变化 ${s.unchanged} 行`, `${s.unchanged} unchanged`),
          L(
            `目标端独有 ${s.remote_only} 行（不会改动）`,
            `${s.remote_only} remote-only (untouched)`,
          ),
        ];
  const state = upToDate
    ? syncPill(L("与上次推送一致", "Up to date"), "pill-muted")
    : drifted
      ? syncPill(L("目标端与上次推送不一致", "Remote drifted"), "pill-amber")
      : syncPill(L("有待推送的变化", "Pending changes"), "pill-amber");
  return `<p class="meta">${Utils.esc(syncPlatformLabel(p.platform))} · <span class="mono">${Utils.esc(p.target_summary)}</span> · ${L(`${p.row_count} 行本地结果`, `${p.row_count} local rows`)} · hash <span class="mono">${Utils.esc(p.hash.slice(0, 12))}</span></p>
    <p>${state} ${Utils.esc(parts.join(L("，", ", ")))}</p>`;
}

function syncSchemaHtml(schema) {
  const lines = [];
  const names = (items) => items.map((c) => c.name).join(", ");
  if (schema.create.length)
    lines.push(
      `${L("将新建列：", "Will create columns: ")}<span class="mono">${Utils.esc(names(schema.create))}</span>`,
    );
  if (schema.missing.length)
    lines.push(
      `${L("缺少列（本次不写入）：", "Missing columns (skipped): ")}<span class="mono">${Utils.esc(names(schema.missing))}</span>`,
    );
  if (schema.conflicts.length)
    lines.push(
      `${L("类型不符、保持不动的列：", "Type-mismatched columns (untouched): ")}<span class="mono">${Utils.esc(names(schema.conflicts))}</span>`,
    );
  return lines.map((l) => `<p class="meta">${l}</p>`).join("");
}

function syncFilesHtml(p) {
  const rows = p.files
    .map((f) => {
      const [label, cls] = syncFileStatusBadge(f.status);
      return `<tr><td class="mono wrap">${Utils.esc(f.path)}</td><td>${syncPill(label, cls)}</td><td class="wrap">${Utils.esc(f.reason || "")}</td></tr>`;
    })
    .join("");
  return `<p class="meta">${L("写入位置：", "Output root: ")}<span class="mono">${Utils.esc(p.root)}</span></p>
    <div class="table-wrap"><table class="data-table"><thead><tr><th>${L("文件", "File")}</th><th>${L("状态", "Status")}</th><th>${L("说明", "Details")}</th></tr></thead><tbody>${rows}</tbody></table></div>`;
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
      `<p class="block-label">${L("新建", "Create")}</p><div class="table-wrap"><table class="data-table"><thead><tr><th>Run / Group</th><th>${L("名称", "Name")}</th></tr></thead><tbody>${body}</tbody></table></div>`,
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
      `<p class="block-label">${L("更新", "Update")}</p><div class="table-wrap"><table class="data-table"><thead><tr><th>Run / Group</th><th>${L("列", "Column")}</th><th>${L("目标端当前值", "Current Remote")}</th><th>${L("新值", "New Value")}</th></tr></thead><tbody>${body}</tbody></table></div>`,
    );
  }
  if (
    rows.create.length > SYNC_PREVIEW_ROWS ||
    cells.length > SYNC_PREVIEW_ROWS
  )
    blocks.push(
      `<p class="meta">${L(`只显示前 ${SYNC_PREVIEW_ROWS} 条。`, `Showing first ${SYNC_PREVIEW_ROWS} entries.`)}</p>`,
    );
  return blocks.join("");
}

function syncWarningsHtml(warnings) {
  if (!warnings.length) return "";
  const items = warnings.map((w) => `<li>${Utils.esc(w)}</li>`).join("");
  return `<p class="block-label">${L("提示", "Warnings")}</p><ul class="meta" data-testid="sync-warnings">${items}</ul>`;
}

function syncPreviewHtml(p) {
  const state = syncPreviewState(p);
  const body =
    p.platform === "overleaf"
      ? syncFilesHtml(p)
      : syncSchemaHtml(p.schema) + syncRowsHtml(p.rows);
  const pushAction = state.drifted ? "sync-force-push" : "sync-push";
  const pushLabel = state.upToDate
    ? L("无需推送", "Up to Date")
    : state.drifted
      ? L("强制推送", "Force Push")
      : L("推送", "Push");
  return `${syncSummaryHtml(p, state)}
    ${body}
    ${syncWarningsHtml(p.warnings || [])}
    <div class="modal-actions">
      ${syncBackButton()}
      <button type="button" class="btn btn-primary" data-action="${pushAction}" data-testid="sync-push" ${state.upToDate ? "disabled" : ""}>${pushLabel}</button>
    </div>`;
}

function formatSyncAppliedValue(v) {
  if (typeof v === "boolean") return v ? L("是", "Yes") : L("否", "No");
  if (Array.isArray(v)) return v.join(", ") || "—";
  return String(v);
}

function syncResultHtml(res) {
  const applied = Object.entries(res.applied || {}).map(([k, v]) => [
    syncAppliedLabel(k),
    formatSyncAppliedValue(v),
  ]);
  const state =
    res.status === "pushed"
      ? syncPill(L("已推送", "Pushed"), "pill-green")
      : syncPill(
          L("已推送，有部分内容跳过", "Pushed (some items skipped)"),
          "pill-amber",
        );
  return `<p>${state} <span class="meta">${Utils.esc(res.pushed_at || "")}</span></p>
    ${kvTable(applied)}
    ${syncWarningsHtml(res.warnings || [])}
    <div class="modal-actions">${syncBackButton(L("返回列表", "Back to List"))}</div>`;
}

async function pushSyncBinding({ force = false } = {}) {
  const p = SY.preview;
  const ws = SY.workspace || State.activeWorkspace;
  if (!p || SY.busy) return;
  const seq = ++SY.seq;
  const where = `${syncPlatformLabel(p.platform)} (${p.target_summary})`;
  const ok = await confirmAction(
    force
      ? L("确认强制推送", "Confirm Force Push")
      : L("确认推送", "Confirm Push"),
    L(
      `把「${p.binding_id}」的 ${p.row_count} 行结果推送到 ${where}？只写入预览中列出的内容。`,
      `Push ${p.row_count} row(s) from "${p.binding_id}" to ${where}? Only items listed in the preview will be written.`,
    ),
    force ? L("强制推送", "Force Push") : L("推送", "Push"),
  );
  if (seq !== SY.seq) return;
  if (!ok) {
    if (ws === State.activeWorkspace) {
      SY.preview = p;
      SY.workspace = ws;
      openModal(
        L(`同步预览：${p.binding_id}`, `Sync Preview: ${p.binding_id}`),
        syncPreviewHtml(p),
        "sync",
      );
    }
    return;
  }
  SY.busy = true;
  openModal(
    L(`推送中：${p.binding_id}`, `Pushing: ${p.binding_id}`),
    `<p class="meta">${L("推送中…请勿关闭应用。", "Pushing… please keep the app open.")}</p>`,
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
    showSyncError(
      L(`推送失败：${p.binding_id}`, `Push failed: ${p.binding_id}`),
      res.error,
      {
        repreviewId: res.httpStatus === 409 ? p.binding_id : "",
      },
    );
    return;
  }
  if (res.status === "unchanged") {
    Utils.toast(L("没有变化，已跳过推送", "No changes; push skipped"));
    openSyncModal();
    return;
  }
  Utils.toast(
    res.status === "pushed"
      ? L("已推送", "Pushed")
      : L("已推送，部分内容被跳过", "Pushed (some items skipped)"),
  );
  openModal(
    L(`推送结果：${p.binding_id}`, `Push Result: ${p.binding_id}`),
    syncResultHtml(res),
    "sync",
  );
}

const SYNC_ACTIONS = {
  "sync-open": () => openSyncModal(),
  "sync-preview": (id) => previewSyncBinding(id),
  "sync-push": () => pushSyncBinding({ force: false }),
  "sync-force-push": () => pushSyncBinding({ force: true }),
};
