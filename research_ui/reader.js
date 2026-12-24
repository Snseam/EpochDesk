/* EpochDesk Research Cockpit: Reader view (PDF + paired Markdown note, highlights, arXiv) */

const READER_DIR_KEYS = ["papers", "notes", "ideas"];
function readerDirs() {
  return [
    ["papers", L("论文", "Papers")],
    ["notes", L("笔记", "Notes")],
    ["ideas", L("假设", "Ideas")],
  ];
}
const PDFJS_BASE = "/vendor/pdfjs/";
const READER_MODE_KEY = "epochdesk.reader.mode";
const READER_INVERT_KEY = "epochdesk.reader.invert";
const NOTE_SAVE_DELAY = 1200;
const HIGHLIGHT_COLOR = "#fde047";
const arxivButtonLabel = () => L("下载到 papers/", "Download to papers/");

function noteStatusLabel(kind) {
  const map = {
    loading: L("读取笔记…", "Loading note…"),
    new: L("新笔记，输入后自动保存到", "New note — autosaves to"),
    saved: L("已保存", "Saved"),
    dirty: L("有未保存的修改", "Unsaved changes"),
    saving: L("保存中…", "Saving…"),
  };
  return map[kind] || "";
}

const RD = {
  ws: "",
  lang: "",
  dir: "papers",
  entries: [],
  treeError: "",
  file: "",
  pdf: "",
  pendingPdf: "",
  pendingNote: "",
  pdfToken: null,
  viewer: null,
  link: null,
  task: null,
  doc: null,
  resize: null,
  resizeTimer: null,
  pagesReady: false,
  fitWidth: true,
  pendingPage: 0,
  annotations: [],
  annSave: Promise.resolve(),
  sel: null,
  dragStart: null,
  note: null,
  notePromise: null,
  editor: null,
  dirty: false,
  touched: false,
  conflict: null,
  saveTimer: null,
  saveChain: Promise.resolve(),
};

let pdfjsModules = null;

function readStore(key, fallback) {
  try {
    return localStorage.getItem(key) ?? fallback;
  } catch (_) {
    return fallback;
  }
}

function writeStore(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (_) {
    // Private mode or blocked storage: the setting just won't persist.
  }
}

function readerApi(ws, path, opts = {}) {
  return Utils.api(path, {
    ...opts,
    headers: { "X-EpochDesk-Workspace": ws },
  });
}

const isPdfPath = (p) => /\.pdf$/i.test(p);
const notePathFor = (pdf) => pdf.replace(/\.pdf$/i, ".md");
const pdfPathFor = (md) => md.replace(/\.md$/i, ".pdf");
const baseName = (p) => p.split("/").pop();
const topDir = (p) => p.split("/")[0];
const elementOf = (node) => (node?.nodeType === 1 ? node : node?.parentElement);

function resolveNoteLink(notePath, rel) {
  try {
    const url = new URL(rel, `http://reader.local/${notePath}`);
    return decodeURIComponent(url.pathname.slice(1));
  } catch (_) {
    return "";
  }
}

// ---------------------------------------------------------------------------
// Shell
// ---------------------------------------------------------------------------

function readerBarHtml() {
  const modes = [
    ["pdf", "PDF"],
    ["split", L("分屏", "Split")],
    ["note", L("笔记", "Note")],
  ]
    .map(
      ([v, l]) =>
        `<button type="button" data-action="reader-mode" data-arg="${v}">${l}</button>`,
    )
    .join("");
  return `<span class="reader-title mono" id="readerTitle"></span>
    <div class="seg" role="group" aria-label="${L("布局", "Layout")}" id="readerModeSeg" data-testid="reader-mode">${modes}</div>
    <div class="reader-pdf-tools controls-row">
      <button type="button" class="btn btn-ghost btn-xs" data-action="reader-page" data-arg="-1" aria-label="${L("上一页", "Previous page")}">‹</button>
      <label class="field"><span class="sr-only">${L("页码", "Page")}</span><input type="text" inputmode="numeric" id="readerPageInput" size="3" data-testid="reader-page" /> / <span id="readerPageCount">–</span></label>
      <button type="button" class="btn btn-ghost btn-xs" data-action="reader-page" data-arg="1" aria-label="${L("下一页", "Next page")}">›</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="reader-zoom" data-arg="out" aria-label="${L("缩小", "Zoom out")}">−</button>
      <span class="meta" id="readerZoom">–</span>
      <button type="button" class="btn btn-ghost btn-xs" data-action="reader-zoom" data-arg="in" aria-label="${L("放大", "Zoom in")}">+</button>
      <button type="button" class="btn btn-ghost btn-xs" data-action="reader-zoom" data-arg="fit">${L("适合宽度", "Fit Width")}</button>
      <button type="button" class="btn btn-ghost btn-xs reader-invert" data-action="reader-invert" aria-pressed="false" title="${L("深色模式下反转 PDF 颜色", "Invert PDF colors in dark mode")}" data-testid="reader-invert">${L("反色", "Invert")}</button>
    </div>`;
}

function readerShellHtml() {
  const tabs = readerDirs()
    .map(
      ([d, label]) =>
        `<button type="button" aria-pressed="${RD.dir === d}" data-action="reader-dir" data-arg="${d}">${label}</button>`,
    )
    .join("");
  const controls = `<form id="readerArxivForm" class="controls-row" autocomplete="off">
      <input type="text" id="readerArxivInput" placeholder="${L("arXiv 编号或链接，如 2402.03300", "arXiv ID or URL, e.g. 2402.03300")}" aria-label="${L("arXiv 编号或链接", "arXiv ID or URL")}" data-testid="reader-arxiv-input" />
      <button type="submit" class="btn btn-primary btn-xs" id="readerArxivBtn" data-testid="reader-arxiv-download">${arxivButtonLabel()}</button>
    </form>`;
  // lang="" on the PDF scroll box: under <html lang="zh-CN"> WebKit resolves
  // the text layer's generic sans-serif to PingFang, while PDF.js sizes each
  // span by measuring Helvetica on a canvas, so selectable text runs ~6% wider
  // than the glyphs. PDF.js clears lang on its own viewer div on load.
  return `${viewHeader(L("文献", "Papers"), controls)}
  <div class="reader" id="readerShell" data-mode="empty" data-invert="${readStore(READER_INVERT_KEY, "false") === "true"}" data-testid="reader">
    <aside class="reader-side card" aria-label="${L("工作区文件", "Workspace files")}">
      <div class="reader-side-head">
        <div class="seg" role="group" aria-label="${L("目录", "Directory")}" id="readerDirSeg">${tabs}</div>
        <button type="button" class="btn btn-ghost btn-xs" data-action="reader-reload-tree" title="${L("重新扫描目录", "Rescan directory")}" aria-label="${L("重新扫描目录", "Rescan directory")}">↻</button>
      </div>
      <ul class="reader-tree" id="readerTree" data-testid="reader-tree"></ul>
    </aside>
    <section class="reader-main card">
      <div class="reader-bar">${readerBarHtml()}</div>
      <div class="reader-panes">
        <div class="reader-pdf"><div class="reader-pdf-scroll" id="readerPdfScroll" lang="" tabindex="0" aria-label="${L("PDF 页面", "PDF pages")}"><div class="pdfViewer" id="readerPdfViewer"></div></div></div>
        <div class="reader-note">
          <div class="reader-note-status" id="readerNoteStatus" role="status"></div>
          <div class="reader-note-editor" id="readerNoteEditor" data-testid="reader-note"></div>
        </div>
      </div>
      <div class="reader-empty empty">${L("在左侧选择 PDF 或 Markdown。PDF 旁边同名的 .md 就是它的笔记。<br />在 PDF 上选中文字，可以高亮，或引用到笔记；引用带页码，点击页码能跳回原文。", "Select a PDF or Markdown file on the left. A sibling .md file with the same name serves as its linked note.<br />Select text in a PDF to highlight or quote into your note with clickable page anchors.")}</div>
    </section>
    <div class="reader-selbar" id="readerSelBar" hidden></div>
  </div>`;
}

function bindReaderShell() {
  $("readerArxivForm").addEventListener("submit", (ev) => {
    ev.preventDefault();
    downloadArxivPaper();
  });
  $("readerPageInput").addEventListener("change", (ev) =>
    jumpToPage(Number(ev.target.value)),
  );
  const scroll = $("readerPdfScroll");
  scroll.addEventListener("mousedown", (ev) => {
    RD.dragStart = blankPointInLayer(ev);
  });
  scroll.addEventListener("mouseup", (ev) => {
    const start = RD.dragStart;
    const end = blankPointInLayer(ev);
    setTimeout(() => {
      snapSelectionEnds(start, end);
      captureSelection();
    }, 0);
  });
  scroll.addEventListener("click", onPdfClick);
  scroll.addEventListener("scroll", hideSelBar, { passive: true });
  $("readerSelBar").addEventListener("mousedown", (ev) => ev.preventDefault());
  const note = $("readerNoteEditor");
  note.addEventListener("input", () => {
    if (RD.editor) onNoteInput();
  });
  note.addEventListener("keydown", onNoteKeydown);
  note.addEventListener("mousedown", hideSelBar);
  syncInvertButton();
}

function translateReader(root) {
  const template = document.createElement("template");
  template.innerHTML = readerShellHtml();
  for (const selector of [
    ".section-header h1", "#readerDirSeg", "#readerModeSeg", ".reader-empty",
    "[data-arg='fit']", ".reader-invert", ".reader-pdf-tools .sr-only",
  ]) {
    root.querySelector(selector).innerHTML = template.content.querySelector(selector).innerHTML;
  }
  for (const selector of [
    "#readerArxivInput", ".reader-side", "#readerDirSeg", "#readerModeSeg",
    "[data-action='reader-reload-tree']", "#readerPdfScroll", ".reader-invert",
    "[data-arg='-1']", "[data-arg='1']", "[data-arg='out']", "[data-arg='in']",
  ]) {
    const current = root.querySelector(selector);
    const translated = template.content.querySelector(selector);
    for (const attr of ["aria-label", "title", "placeholder"]) {
      if (translated.hasAttribute(attr)) current.setAttribute(attr, translated.getAttribute(attr));
    }
  }
  if (!$("readerArxivBtn").disabled) $("readerArxivBtn").textContent = arxivButtonLabel();
  const status = $("readerNoteStatus").dataset.kind;
  if (status && status !== "error") setNoteStatus(status);
  drawReaderTree();
  applyReaderMode();
  RD.lang = I18n.getLang();
}

function renderReaderView(root) {
  State.viewRefresh = () => {};
  State.viewCleanup = teardownReader;
  const intact = $("readerShell") && RD.ws === State.activeWorkspace;
  if (intact && RD.lang !== I18n.getLang()) translateReader(root);
  if (intact && (!State.readerFile || RD.file === State.readerFile)) return;
  if (intact) {
    openReaderFile(State.readerFile);
    return;
  }
  teardownReader();
  RD.ws = State.activeWorkspace;
  RD.lang = I18n.getLang();
  const dir = topDir(State.readerFile || "");
  RD.dir = READER_DIR_KEYS.includes(dir) ? dir : "papers";
  root.innerHTML = readerShellHtml();
  bindReaderShell();
  applyReaderMode();
  loadReaderTree().then(() => openReaderFile(State.readerFile));
}

function teardownReader() {
  flushNote();
  closeNoteEditor();
  closePdf();
  clearTimeout(RD.resizeTimer);
  RD.resize?.disconnect();
  Object.assign(RD, {
    viewer: null,
    link: null,
    resize: null,
    resizeTimer: null,
    entries: [],
    treeError: "",
    file: "",
    pendingPdf: "",
    pendingNote: "",
    note: null,
    notePromise: null,
    sel: null,
    pendingPage: 0,
  });
}

function applyReaderMode() {
  const shell = $("readerShell");
  if (!shell) return;
  const hasPdf = Boolean(RD.pdf || RD.pendingPdf);
  const stored = readStore(READER_MODE_KEY, "split");
  const mode = hasPdf ? stored : "note";
  shell.dataset.mode = RD.file ? mode : "empty";
  shell.querySelectorAll("#readerModeSeg button").forEach((b) => {
    b.setAttribute("aria-pressed", String(b.dataset.arg === mode));
    b.disabled = !hasPdf;
  });
  $("readerTitle").textContent = RD.file;
  if (RD.file) {
    if (mode !== "note" && RD.pendingPdf && !RD.pdfToken) {
      openPdf(RD.pendingPdf);
    }
    if (mode !== "pdf" && RD.pendingNote && RD.note?.path !== RD.pendingNote) {
      openNote(RD.pendingNote);
    }
  }
}

function splitIfMode(mode) {
  if ($("readerShell")?.dataset.mode !== mode) return;
  writeStore(READER_MODE_KEY, "split");
  applyReaderMode();
}

// ---------------------------------------------------------------------------
// File tree
// ---------------------------------------------------------------------------

async function loadReaderTree() {
  const { ws, dir } = RD;
  const res = await readerApi(ws, `/api/files/tree?dir=${enc(dir)}`);
  if (ws !== RD.ws || dir !== RD.dir || !$("readerTree")) return;
  RD.entries = res.ok ? res.entries || [] : [];
  RD.treeError = res.ok ? "" : res.error;
  drawReaderTree();
}

function syncDirTabs() {
  document
    .querySelectorAll('#readerDirSeg [data-action="reader-dir"]')
    .forEach((b) =>
      b.setAttribute("aria-pressed", String(b.dataset.arg === RD.dir)),
    );
}

function treeRowHtml(entry, files) {
  const depth = entry.path.split("/").length - 2;
  const pad = `style="--depth:${Math.max(0, depth)}"`;
  if (entry.type === "dir")
    return `<li class="reader-tree-dir" ${pad}>${esc(entry.name)}/</li>`;
  const pdf = isPdfPath(entry.path);
  const hasNote = pdf && files.has(notePathFor(entry.path));
  const current =
    entry.path === RD.file || (pdf && notePathFor(entry.path) === RD.file);
  const badge = hasNote
    ? `<span class="pill pill-muted">${L("笔记", "Note")}</span>`
    : "";
  return `<li ${pad}><button type="button" class="reader-file" aria-current="${current}" data-action="reader-open" data-arg="${esc(entry.path)}" title="${esc(entry.path)}"><span class="reader-file-kind">${pdf ? "PDF" : "MD"}</span><span class="reader-file-name">${esc(entry.name)}</span>${badge}</button></li>`;
}

function drawReaderTree() {
  const host = $("readerTree");
  if (!host) return;
  if (RD.treeError) {
    host.innerHTML = `<li class="meta">${L(`读取目录失败：${esc(RD.treeError)}。点 ↻ 重试。`, `Failed to scan directory: ${esc(RD.treeError)}. Click ↻ to retry.`)}</li>`;
    return;
  }
  const files = new Set(
    RD.entries.filter((e) => e.type === "file").map((e) => e.path),
  );
  const pairedNote = (e) =>
    e.type === "file" && !isPdfPath(e.path) && files.has(pdfPathFor(e.path));
  const rows = RD.entries
    .filter((e) => !pairedNote(e))
    .map((e) => treeRowHtml(e, files));
  const hint =
    RD.dir === "papers"
      ? L(
          "在上方输入 arXiv 编号下载，或把 PDF 放进工作区的 papers 目录。",
          " Enter an arXiv ID above to download, or drop PDFs into the workspace's papers/ folder.",
        )
      : "";
  host.innerHTML = rows.length
    ? rows.join("")
    : `<li class="meta reader-tree-empty">${L(`${esc(RD.dir)}/ 里还没有 PDF 或 Markdown。`, `No PDFs or Markdown files in ${esc(RD.dir)}/ yet.`)}${hint}</li>`;
}

function siblingPdf(mdPath) {
  const pdf = pdfPathFor(mdPath);
  return RD.entries.some((e) => e.path === pdf) ? pdf : "";
}

async function openReaderFile(path, page = 0) {
  if (!path || !$("readerShell")) return;
  hideSelBar();
  const dir = topDir(path);
  if (dir !== RD.dir && READER_DIR_KEYS.includes(dir)) {
    RD.dir = dir;
    syncDirTabs();
    await loadReaderTree();
  }
  const pdf = isPdfPath(path) ? path : siblingPdf(path);
  const notePath = isPdfPath(path) ? notePathFor(path) : path;
  RD.file = path;
  RD.pendingPdf = pdf;
  RD.pendingNote = notePath;
  State.readerFile = path;
  history.replaceState(null, "", routeHash("reader"));
  drawReaderTree();
  RD.pendingPage = 0;
  let mode = pdf ? readStore(READER_MODE_KEY, "split") : "note";
  if (page > 0 && pdf && mode === "note") {
    mode = "split";
    writeStore(READER_MODE_KEY, "split");
  }
  const jobs = [];
  if (mode === "note") {
    if (RD.pdf && RD.pdf !== pdf) closePdf();
    else if (!pdf) closePdf();
    jobs.push(openNote(notePath));
  } else if (mode === "pdf") {
    if (RD.note && RD.note.path !== notePath) {
      flushNote();
      closeNoteEditor();
      RD.note = null;
    }
    jobs.push(openPdf(pdf));
  } else {
    jobs.push(openPdf(pdf), openNote(notePath));
  }
  if (page) jumpToPage(page);
  applyReaderMode();
  await Promise.all(jobs);
}

// ---------------------------------------------------------------------------
// PDF (PDF.js legacy build, loaded on first use, range requests)
// ---------------------------------------------------------------------------

function loadPdfCss() {
  const href = `${PDFJS_BASE}pdf_viewer.css`;
  if (document.querySelector(`link[href="${href}"]`)) return Promise.resolve();
  return new Promise((resolve) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = href;
    link.onload = resolve;
    link.onerror = resolve;
    document.head.appendChild(link);
  });
}

function loadPdfjs() {
  pdfjsModules ||= (async () => {
    const [, lib] = await Promise.all([
      loadPdfCss(),
      import(`${PDFJS_BASE}pdf.min.mjs`),
    ]);
    globalThis.pdfjsLib = lib;
    lib.GlobalWorkerOptions.workerSrc = `${PDFJS_BASE}pdf.worker.min.mjs`;
    const viewer = await import(`${PDFJS_BASE}pdf_viewer.mjs`);
    return { lib, viewer };
  })().catch((err) => {
    pdfjsModules = null;
    throw err;
  });
  return pdfjsModules;
}

function pdfSource(path) {
  return {
    url: `/api/files/raw?path=${enc(path)}&workspace=${enc(RD.ws)}`,
    rangeChunkSize: 262144,
    disableAutoFetch: true,
    disableStream: true,
    cMapUrl: `${PDFJS_BASE}cmaps/`,
    cMapPacked: true,
    standardFontDataUrl: `${PDFJS_BASE}standard_fonts/`,
    wasmUrl: `${PDFJS_BASE}wasm/`,
    iccUrl: `${PDFJS_BASE}iccs/`,
    isEvalSupported: false,
  };
}

function ensurePdfViewer({ viewer: V }) {
  if (RD.viewer) return RD.viewer;
  const eventBus = new V.EventBus();
  const link = new V.PDFLinkService({
    eventBus,
    externalLinkTarget: V.LinkTarget.BLANK,
  });
  const scroll = $("readerPdfScroll");
  const viewer = new V.PDFViewer({
    container: scroll,
    viewer: $("readerPdfViewer"),
    eventBus,
    linkService: link,
  });
  link.setViewer(viewer);
  eventBus.on("pagesinit", onPagesInit);
  eventBus.on("pagechanging", ({ pageNumber }) => setPageLabel(pageNumber));
  eventBus.on("scalechanging", ({ scale }) => {
    $("readerZoom").textContent = `${Math.round(scale * 100)}%`;
  });
  eventBus.on("pagerendered", ({ pageNumber }) =>
    drawPageHighlights(pageNumber),
  );
  RD.resize = new ResizeObserver(() => {
    clearTimeout(RD.resizeTimer);
    RD.resizeTimer = setTimeout(() => {
      RD.resizeTimer = null;
      requestAnimationFrame(() => {
        if (RD.fitWidth) fitPdfWidth();
      });
    }, 120);
  });
  RD.resize.observe(scroll);
  Object.assign(RD, { viewer, link });
  return viewer;
}

// A hidden pane (note-only mode) has zero width and would yield a negative
// scale; the ResizeObserver fits again once the pane is shown.
function fitPdfWidth() {
  if (RD.pagesReady && $("readerPdfScroll")?.clientWidth > 80)
    RD.viewer.currentScaleValue = "page-width";
}

function onPagesInit() {
  RD.pagesReady = true;
  RD.fitWidth = true;
  fitPdfWidth();
  $("readerPageCount").textContent = String(RD.viewer.pagesCount);
  setPageLabel(1);
  if (RD.pendingPage) jumpToPage(RD.pendingPage);
  RD.pendingPage = 0;
}

function showPdfError(message) {
  const host = $("readerPdfViewer");
  if (host) host.innerHTML = `<div class="empty">${esc(message)}</div>`;
}

async function openPdf(path) {
  if (path === RD.pdf && RD.pdfToken) return;
  closePdf();
  RD.pdf = path;
  if (!path) return;
  const token = {};
  RD.pdfToken = token;
  let mods;
  try {
    mods = await loadPdfjs();
  } catch (err) {
    if (RD.pdfToken === token)
      showPdfError(
        L(
          `PDF 组件加载失败：${err.message}。刷新页面重试。`,
          `Failed to load PDF.js: ${err.message}. Reload to retry.`,
        ),
      );
    return;
  }
  if (RD.pdfToken !== token) return;
  const viewer = ensurePdfViewer(mods);
  RD.task = mods.lib.getDocument(pdfSource(path));
  try {
    const doc = await RD.task.promise;
    if (RD.pdfToken !== token) return;
    RD.doc = doc;
    viewer.setDocument(doc);
    RD.link.setDocument(doc, null);
    loadAnnotations(path, token);
  } catch (err) {
    if (RD.pdfToken === token)
      showPdfError(
        L(
          `无法打开 ${path}：${err.message}。确认它是完整的 PDF；刚下载的文件可点 ↻ 后重试。`,
          `Cannot open ${path}: ${err.message}. Ensure it is a valid PDF; click ↻ to retry newly downloaded files.`,
        ),
      );
  }
}

function closePdf() {
  RD.pdfToken = null;
  RD.task?.destroy();
  RD.viewer?.setDocument(null);
  RD.link?.setDocument(null, null);
  Object.assign(RD, {
    task: null,
    doc: null,
    pdf: "",
    pagesReady: false,
    annotations: [],
  });
  const count = $("readerPageCount");
  if (count) count.textContent = "–";
}

function setPageLabel(n) {
  const input = $("readerPageInput");
  if (input) input.value = String(n);
}

function jumpToPage(n) {
  if (!Number.isFinite(n) || n < 1) return;
  if (!RD.pagesReady) {
    RD.pendingPage = n;
    return;
  }
  RD.viewer.currentPageNumber = Math.min(Math.round(n), RD.viewer.pagesCount);
}

function stepPage(delta) {
  if (RD.pagesReady) jumpToPage(RD.viewer.currentPageNumber + Number(delta));
}

function zoomPdf(arg) {
  const v = RD.viewer;
  if (!v || !RD.pagesReady) return;
  RD.fitWidth = arg === "fit";
  if (RD.fitWidth) {
    fitPdfWidth();
    return;
  }
  const factor = arg === "in" ? 1.15 : 1 / 1.15;
  v.currentScale = Math.min(4, Math.max(0.3, v.currentScale * factor));
}

function syncInvertButton() {
  const on = $("readerShell")?.dataset.invert === "true";
  document
    .querySelector(".reader-invert")
    ?.setAttribute("aria-pressed", String(on));
}

function toggleInvert() {
  const shell = $("readerShell");
  if (!shell) return;
  const on = shell.dataset.invert !== "true";
  shell.dataset.invert = String(on);
  writeStore(READER_INVERT_KEY, String(on));
  syncInvertButton();
}

// ---------------------------------------------------------------------------
// Selection, highlights (stored beside the PDF, never written into it)
// ---------------------------------------------------------------------------

function mergeLineRects(rects) {
  const out = [];
  for (const r of rects.sort((a, b) => a[1] - b[1] || a[0] - b[0])) {
    const last = out[out.length - 1];
    const sameLine =
      last &&
      Math.abs(last[1] - r[1]) < 0.004 &&
      r[0] <= last[0] + last[2] + 0.01;
    if (!sameLine) {
      out.push([...r]);
      continue;
    }
    const right = Math.max(last[0] + last[2], r[0] + r[2]);
    const bottom = Math.max(last[1] + last[3], r[1] + r[3]);
    last[1] = Math.min(last[1], r[1]);
    last[2] = right - last[0];
    last[3] = bottom - last[1];
  }
  return out.map((r) =>
    r.map((v) => Math.min(1, Math.max(0, Number(v.toFixed(5))))),
  );
}

// The page div has a transparent border; rects are relative to its padding
// box, which is what the canvas, the text layer and .ec-hl-layer cover.
function pageBox(pageEl) {
  const r = pageEl.getBoundingClientRect();
  const left = r.left + pageEl.clientLeft;
  const top = r.top + pageEl.clientTop;
  const width = pageEl.clientWidth;
  const height = pageEl.clientHeight;
  return {
    left,
    top,
    width,
    height,
    right: left + width,
    bottom: top + height,
  };
}

function selectionRects(range, pageEl) {
  const box = pageBox(pageEl);
  const rects = [];
  for (const r of range.getClientRects()) {
    const left = Math.max(r.left, box.left);
    const right = Math.min(r.right, box.right);
    const top = Math.max(r.top, box.top);
    const bottom = Math.min(r.bottom, box.bottom);
    const h = bottom - top;
    if (right - left < 1 || h < 1 || h > box.height * 0.08) continue;
    rects.push([
      (left - box.left) / box.width,
      (top - box.top) / box.height,
      (right - left) / box.width,
      h / box.height,
    ]);
  }
  return mergeLineRects(rects);
}

const textLeaf = (span) =>
  !span.children.length && span.firstChild?.nodeType === Node.TEXT_NODE
    ? span.firstChild
    : null;

// WebKit maps a press or release in the blank space beside a text line to a
// point a few characters inside the line, so a drag that starts left of a
// line or ends right of it drops the first or last word. Such ends are
// snapped to the edge of the nearest text on the same line.
function blankPointInLayer(ev) {
  const el = ev.target;
  if (el?.closest?.(".textLayer") && el.tagName === "SPAN" && textLeaf(el))
    return null;
  const layer = el?.closest?.(".page")?.querySelector(".textLayer");
  return layer ? { x: ev.clientX, y: ev.clientY, layer } : null;
}

// Rotated text (the arXiv stamp, axis labels) is taller than wide; skip it.
function lineRectAt(span, y) {
  const r = span.getBoundingClientRect();
  return r.width > r.height && y >= r.top && y <= r.bottom ? r : null;
}

function lineEdgeNear(pt) {
  let best = null;
  for (const span of pt.layer.querySelectorAll("span")) {
    const node = textLeaf(span);
    const r = node && lineRectAt(span, pt.y);
    if (!r) continue;
    if (pt.x >= r.left && pt.x <= r.right) return null;
    const before = pt.x < r.left;
    const dx = before ? r.left - pt.x : pt.x - r.right;
    if (!best || dx < best.dx)
      best = { dx, node, offset: before ? 0 : node.length };
  }
  return best;
}

function snapSelectionEnds(start, end) {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed) return;
  const a = start && lineEdgeNear(start);
  const f = end && lineEdgeNear(end);
  if (!a && !f) return;
  const pick = (edge, node, offset) =>
    edge ? [edge.node, edge.offset] : [node, offset];
  sel.setBaseAndExtent(
    ...pick(a, sel.anchorNode, sel.anchorOffset),
    ...pick(f, sel.focusNode, sel.focusOffset),
  );
}

function captureSelection() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || !sel.rangeCount || !RD.doc) return;
  const range = sel.getRangeAt(0);
  const pageEl = elementOf(range.startContainer)?.closest(".page");
  if (!pageEl || !$("readerPdfScroll")?.contains(pageEl)) return;
  const text = sel
    .toString()
    .replace(/[\uFB00-\uFB06]/g, (c) => c.normalize("NFKC"))
    .replace(/\s+/g, " ")
    .trim();
  if (!text) return;
  RD.sel = {
    page: Number(pageEl.dataset.pageNumber),
    text,
    rects: selectionRects(range, pageEl),
  };
  const box = range.getBoundingClientRect();
  showSelBar(
    `<button type="button" class="btn btn-xs" data-action="reader-highlight" data-testid="reader-highlight">${L("高亮", "Highlight")}</button>
     <button type="button" class="btn btn-primary btn-xs" data-action="reader-quote" data-testid="reader-quote">${L("引用到笔记", "Quote to Note")}</button>`,
    box.left + box.width / 2,
    box.top,
  );
}

function annotationAt(ev) {
  const pageEl = ev.target.closest?.(".page");
  if (!pageEl || !RD.annotations.length) return null;
  const box = pageBox(pageEl);
  const x = (ev.clientX - box.left) / box.width;
  const y = (ev.clientY - box.top) / box.height;
  const page = Number(pageEl.dataset.pageNumber);
  const hit = ([rx, ry, rw, rh]) =>
    x >= rx && x <= rx + rw && y >= ry && y <= ry + rh;
  return (
    RD.annotations.find((a) => a.page === page && a.rects.some(hit)) || null
  );
}

function onPdfClick(ev) {
  const sel = window.getSelection();
  if (sel && !sel.isCollapsed) return;
  const ann = annotationAt(ev);
  if (!ann) {
    hideSelBar();
    return;
  }
  showSelBar(
    `<button type="button" class="btn btn-primary btn-xs" data-action="reader-quote-ann" data-arg="${esc(ann.id)}">${L("引用到笔记", "Quote to Note")}</button>
     <button type="button" class="btn btn-danger btn-xs" data-action="reader-unhighlight" data-arg="${esc(ann.id)}" data-testid="reader-unhighlight">${L("删除高亮", "Remove Highlight")}</button>`,
    ev.clientX,
    ev.clientY,
  );
}

function showSelBar(html, x, y) {
  const bar = $("readerSelBar");
  if (!bar) return;
  bar.innerHTML = html;
  bar.hidden = false;
  const w = bar.offsetWidth;
  const h = bar.offsetHeight;
  bar.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, x - w / 2))}px`;
  bar.style.top = `${y - h - 8 < 8 ? y + 22 : y - h - 8}px`;
}

function hideSelBar() {
  const bar = $("readerSelBar");
  if (!bar || bar.hidden) return;
  bar.hidden = true;
}

function clearPdfSelection() {
  hideSelBar();
  window.getSelection()?.removeAllRanges();
  RD.sel = null;
}

const safeColor = (c) =>
  /^#[0-9a-f]{3,8}$/i.test(c || "") ? c : HIGHLIGHT_COLOR;

function drawPageHighlights(n) {
  const div = RD.viewer?.getPageView(n - 1)?.div;
  if (!div) return;
  let layer = div.querySelector(":scope > .ec-hl-layer");
  const items = RD.annotations.filter((a) => a.page === n);
  if (!items.length) {
    layer?.remove();
    return;
  }
  if (!layer) {
    layer = document.createElement("div");
    layer.className = "ec-hl-layer";
    div.appendChild(layer);
  }
  const pct = (v) => `${(v * 100).toFixed(3)}%`;
  layer.innerHTML = items
    .flatMap((a) =>
      a.rects.map(
        ([x, y, w, h]) =>
          `<div class="ec-hl" data-ann="${esc(a.id)}" style="left:${pct(x)};top:${pct(y)};width:${pct(w)};height:${pct(h)};background:${safeColor(a.color)}"></div>`,
      ),
    )
    .join("");
}

async function loadAnnotations(pdf, token) {
  const res = await readerApi(
    RD.ws,
    `/api/papers/annotations?path=${enc(pdf)}`,
  );
  if (RD.pdfToken !== token) return;
  if (!res.ok)
    Utils.toast(L(`读取高亮失败：${res.error}`, `Failed to load highlights: ${res.error}`));
  RD.annotations = res.ok ? res.items || [] : [];
  if (!RD.annotations.length) return;
  const pages = new Set(RD.annotations.map((a) => a.page));
  for (const n of pages) {
    if (RD.viewer?.getPageView(n - 1)?.div) drawPageHighlights(n);
  }
}

function saveAnnotations() {
  const { ws, pdf } = RD;
  const items = RD.annotations.slice();
  RD.annSave = RD.annSave.then(async () => {
    const res = await readerApi(
      ws,
      `/api/papers/annotations?path=${enc(pdf)}`,
      { method: "PUT", body: JSON.stringify({ items }) },
    );
    if (!res.ok)
      Utils.toast(
        L(
          `高亮保存失败：${res.error}。再操作一次会重新保存。`,
          `Failed to save highlights: ${res.error}. Try again to retry.`,
        ),
      );
  });
}

function addHighlight(sel) {
  if (!sel?.rects?.length || !RD.pdf) {
    Utils.toast(
      L("没有取到选区位置，请重新选中文字", "Could not capture selection bounds; please reselect text"),
    );
    return;
  }
  RD.annotations.push({
    id: `ann_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
    page: sel.page,
    kind: "highlight",
    rects: sel.rects,
    text: sel.text,
    note: "",
    color: HIGHLIGHT_COLOR,
    created_at: new Date().toISOString(),
  });
  drawPageHighlights(sel.page);
  clearPdfSelection();
  saveAnnotations();
}

function deleteHighlight(id) {
  const ann = RD.annotations.find((a) => a.id === id);
  if (!ann) return;
  RD.annotations = RD.annotations.filter((a) => a !== ann);
  drawPageHighlights(ann.page);
  hideSelBar();
  saveAnnotations();
}

// ---------------------------------------------------------------------------
// Paired Markdown note (Vditor, autosave with mtime conflict check)
// ---------------------------------------------------------------------------

function setNoteStatus(kind, detail = "") {
  const host = $("readerNoteStatus");
  if (!host) return;
  host.dataset.kind = kind;
  if (kind === "conflict") {
    host.innerHTML = `<span>${L("磁盘上的这份笔记被其他程序改过了。", "This note was modified on disk by another process.")}</span>
      <button type="button" class="btn btn-xs" data-action="reader-note-reload">${L("载入磁盘版本", "Reload Disk Version")}</button>
      <button type="button" class="btn btn-danger btn-xs" data-action="reader-note-overwrite">${L("用我的版本覆盖", "Overwrite with Mine")}</button>`;
    return;
  }
  const text =
    kind === "error"
      ? detail
      : `${noteStatusLabel(kind)} ${RD.note?.path || ""}`;
  host.innerHTML = `<span>${esc(text)}</span>`;
}

function closeNoteEditor() {
  clearTimeout(RD.saveTimer);
  if (RD.dirty && RD.conflict !== null)
    Utils.toast(
      L(
        `${RD.note?.path} 与磁盘版本冲突，这次未保存的修改已放弃。需要保留时先点「用我的版本覆盖」。`,
        `${RD.note?.path} conflicted with disk; unsaved edits were discarded. Click "Overwrite with Mine" to keep them next time.`,
      ),
    );
  MdEditor.destroy(RD.editor);
  Object.assign(RD, {
    editor: null,
    notePromise: null,
    saveTimer: null,
    dirty: false,
    touched: false,
    conflict: null,
  });
}

function openNote(path) {
  if (RD.note?.path === path) return RD.notePromise || Promise.resolve();
  flushNote();
  closeNoteEditor();
  const note = { ws: RD.ws, path, exists: false, mtime: null };
  RD.note = note;
  setNoteStatus("loading");
  const p = (async () => {
    const res = await readerApi(note.ws, `/api/files/md?path=${enc(path)}`);
    if (RD.note !== note) return;
    if (!res.ok && !/not found/i.test(res.error || "")) {
      setNoteStatus(
        "error",
        L(
          `读取笔记失败：${res.error}。切换文件后再打开可重试。`,
          `Failed to load note: ${res.error}. Switch files and reopen to retry.`,
        ),
      );
      return;
    }
    note.exists = !!res.ok;
    note.mtime = res.ok ? res.mtime : null;
    await mountNoteEditor(note, res.ok ? res.content : "");
  })();
  RD.notePromise = p;
  p.finally(() => {
    if (RD.notePromise === p) RD.notePromise = null;
  });
  return p;
}

async function mountNoteEditor(note, content) {
  const host = document.createElement("div");
  $("readerNoteEditor")?.replaceChildren(host);
  let editor;
  try {
    editor = await MdEditor.create(host, {
      value: content,
      height: "100%",
      minHeight: 0,
      placeholder: L(
        `在这里记笔记，自动保存到 ${note.path}`,
        `Write notes here — autosaves to ${note.path}`,
      ),
      onInput: () => {
        if (RD.editor === editor) onNoteInput();
      },
      onLink: onNoteLink,
      onFocus: () => {
        RD.touched = true;
      },
      onBlur: () => flushNote(),
    });
  } catch (err) {
    if (RD.note === note)
      setNoteStatus(
        "error",
        L(`编辑器加载失败：${err.message}`, `Failed to load editor: ${err.message}`),
      );
    return;
  }
  if (RD.note !== note) {
    MdEditor.destroy(editor);
    return;
  }
  RD.editor = editor;
  setNoteStatus(note.exists ? "saved" : "new");
}

function onNoteInput() {
  RD.dirty = true;
  if (RD.conflict === null && $("readerNoteStatus")?.dataset.kind !== "dirty")
    setNoteStatus("dirty");
  clearTimeout(RD.saveTimer);
  RD.saveTimer = setTimeout(flushNote, NOTE_SAVE_DELAY);
}

function onNoteKeydown(ev) {
  if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "s") {
    ev.preventDefault();
    flushNote();
  }
}

function flushNote() {
  clearTimeout(RD.saveTimer);
  RD.saveTimer = null;
  const note = RD.note;
  if (!RD.dirty || !RD.editor || !note || RD.conflict !== null)
    return RD.saveChain;
  const content = RD.editor.getValue();
  RD.dirty = false;
  setNoteStatus("saving");
  RD.saveChain = RD.saveChain.then(() => putNote(note, content));
  return RD.saveChain;
}

async function putNote(note, content) {
  const created = !note.exists;
  const body = note.exists ? { content, base_mtime: note.mtime } : { content };
  const res = await readerApi(note.ws, `/api/files/md?path=${enc(note.path)}`, {
    method: "PUT",
    body: JSON.stringify(body),
  });
  if (res.ok) Object.assign(note, { exists: true, mtime: res.mtime });
  if (note === RD.note) afterNoteSave(res, created);
  else if (!res.ok)
    Utils.toast(
      L(
        `笔记 ${note.path} 保存失败：${res.error}`,
        `Failed to save ${note.path}: ${res.error}`,
      ),
    );
}

function afterNoteSave(res, created) {
  if (res.ok) {
    setNoteStatus(RD.dirty ? "dirty" : "saved");
    if (created) loadReaderTree();
    return;
  }
  RD.dirty = true;
  if (res.current_mtime !== undefined) {
    RD.conflict = res.current_mtime;
    setNoteStatus("conflict");
    return;
  }
  setNoteStatus(
    "error",
    L(
      `保存失败：${res.error}。修改还在编辑器里，按 ⌘S 重试。`,
      `Save failed: ${res.error}. Edits remain in the editor; press ⌘S to retry.`,
    ),
  );
}

async function reloadNoteFromDisk() {
  const note = RD.note;
  if (!note || !RD.editor) return;
  const res = await readerApi(note.ws, `/api/files/md?path=${enc(note.path)}`);
  if (note !== RD.note) return;
  if (!res.ok) {
    Utils.toast(L(`读取笔记失败：${res.error}`, `Failed to load note: ${res.error}`));
    return;
  }
  Object.assign(note, { exists: true, mtime: res.mtime });
  RD.conflict = null;
  RD.editor.setValue(res.content);
  RD.dirty = false;
  setNoteStatus("saved");
}

function overwriteNote() {
  if (!RD.note || RD.conflict === null) return;
  Object.assign(RD.note, { exists: true, mtime: RD.conflict });
  RD.conflict = null;
  RD.dirty = true;
  flushNote();
}

function onNoteLink(href) {
  const m = /^([^#]*)#page=(\d+)$/i.exec(href || "");
  if (!m) {
    if (/^https?:\/\//i.test(href)) window.open(href, "_blank", "noopener");
    return;
  }
  const page = Number(m[2]);
  const activePdf = RD.pdf || RD.pendingPdf;
  const target = m[1] ? resolveNoteLink(RD.note?.path || "", m[1]) : activePdf;
  if (target && target !== activePdf) {
    splitIfMode("note");
    openReaderFile(target, page);
    return;
  }
  if (!RD.pagesReady) RD.pendingPage = page;
  splitIfMode("note");
  jumpToPage(page);
}

function quoteMarkdown(sel) {
  const file = encodeURI(baseName(RD.pdf))
    .replace(/\(/g, "%28")
    .replace(/\)/g, "%29");
  const text = sel.text.replace(/([\\`*_[\]<>$])/g, "\\$1");
  return `> ${text}\n>\n> — [p. ${sel.page}](${file}#page=${sel.page})\n\n`;
}

async function quoteSelection(sel) {
  if (!sel || !RD.pdf) return;
  const pdf = RD.pdf;
  splitIfMode("pdf");
  const pending =
    RD.notePromise || (!RD.editor && RD.pendingNote ? openNote(RD.pendingNote) : null);
  if (pending) await pending;
  if (RD.pdf !== pdf) return;
  if (!RD.editor) {
    Utils.toast(
      L("笔记编辑器还没准备好，稍后再试", "Note editor is still loading; try again in a moment"),
    );
    return;
  }
  const md = quoteMarkdown(sel);
  if (RD.touched) {
    RD.editor.focus();
    RD.editor.insertValue(`\n${md}`);
  } else {
    const current = RD.editor.getValue().replace(/\s+$/, "");
    RD.editor.setValue(current ? `${current}\n\n${md}` : md);
  }
  clearPdfSelection();
  onNoteInput();
  Utils.toast(
    L(`已把第 ${sel.page} 页的引用加入笔记`, `Quoted p. ${sel.page} into note`),
  );
}

// ---------------------------------------------------------------------------
// arXiv download
// ---------------------------------------------------------------------------

async function downloadArxivPaper() {
  const input = $("readerArxivInput");
  const btn = $("readerArxivBtn");
  const value = input.value.trim();
  if (!value) {
    input.focus();
    Utils.toast(
      L(
        "先输入 arXiv 编号（如 2402.03300）或 arxiv.org 链接",
        "Enter an arXiv ID (e.g. 2402.03300) or arxiv.org URL first",
      ),
    );
    return;
  }
  const ws = RD.ws;
  btn.disabled = true;
  btn.textContent = L("下载中…", "Downloading…");
  const body = /^https?:\/\//i.test(value) ? { url: value } : { id: value };
  const res = await readerApi(ws, "/api/papers/download_arxiv", {
    method: "POST",
    body: JSON.stringify(body),
  });
  if (ws !== RD.ws || !$("readerShell")) return;
  btn.disabled = false;
  btn.textContent = arxivButtonLabel();
  if (!res.ok) {
    Utils.toast(L(`下载失败：${res.error}`, `Download failed: ${res.error}`));
    return;
  }
  input.value = "";
  RD.dir = "papers";
  syncDirTabs();
  await loadReaderTree();
  openReaderFile(res.path);
  Utils.toast(L(`已下载：${res.title || res.path}`, `Downloaded: ${res.title || res.path}`));
}

const READER_ACTIONS = {
  "reader-dir": (dir) => {
    RD.dir = dir;
    syncDirTabs();
    loadReaderTree();
  },
  "reader-reload-tree": () => loadReaderTree(),
  "reader-open": (path) => openReaderFile(path),
  "reader-mode": (mode) => {
    writeStore(READER_MODE_KEY, mode);
    applyReaderMode();
  },
  "reader-page": (delta) => stepPage(delta),
  "reader-zoom": (arg) => zoomPdf(arg),
  "reader-invert": () => toggleInvert(),
  "reader-highlight": () => addHighlight(RD.sel),
  "reader-quote": () => quoteSelection(RD.sel),
  "reader-quote-ann": (id) =>
    quoteSelection(RD.annotations.find((a) => a.id === id)),
  "reader-unhighlight": (id) => deleteHighlight(id),
  "reader-note-reload": () => reloadNoteFromDisk(),
  "reader-note-overwrite": () => overwriteNote(),
};
