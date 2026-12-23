const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function cockpit() {
  const nodes = {};
  const series = [];
  const document = {
    getElementById: (id) => nodes[id],
    createElement: () => ({
      content: { querySelector: () => ({ hasAttribute: () => false }) },
    }),
  };
  const context = vm.createContext({
    document,
    window: {},
    L: (_, en) => en,
    I18n: { getLang: () => "en" },
    Utils: { esc: String, fmtAgo: String, fmtNum: String },
    Charts: { renderLineChart: (_, rows) => series.push(rows[0]) },
    SYNC_ACTIONS: {},
    clearTimeout,
  });
  for (const name of ["probe.js", "reader.js", "app.js"]) {
    const source = fs.readFileSync(
      path.join(__dirname, "../research_ui", name),
      "utf8",
    );
    vm.runInContext(source.replace(/\ninit\(\);\s*$/, ""), context, {
      filename: name,
    });
  }
  const state = vm.runInContext("({State, RD, Modal})", context);
  return { ...state, context, nodes, series };
}

test("hardware charts only include the latest source, host and GPU", () => {
  const { context, State, nodes, series } = cockpit();
  const ts = Date.now() / 1000;
  const sample = {
    source: "ssh",
    host: "lab",
    gpu_name: "A",
    ts,
    gpu_util: 98,
    vram_used_gb: 40,
  };
  State.telemetry.ticks = [
    { ...sample, ts: ts - 4 },
    { ...sample, source: "colab", gpu_util: 0 },
    { ...sample, host: "other", gpu_util: 45 },
    { ...sample, gpu_name: "B", gpu_util: 75 },
    { ...sample, gpu_util: 0 },
  ];
  nodes.hwChartsSection = { dataset: { bound: "1" }, open: true };
  nodes.hwUtilChart = {};
  nodes.hwVramChart = {};
  context.drawHardwareLiveCharts();
  assert.deepEqual(
    Array.from(series[0].points, (p) => p[1]),
    [98, 0],
  );
  assert.deepEqual(
    Array.from(series[1].points, (p) => p[1]),
    [40, 40],
  );
});

test("historical Colab ticks hide email and unknown utilization in both headers", () => {
  const { context, State, nodes, series } = cockpit();
  const tick = {
    source: "colab",
    host: "demo@example.invalid",
    ts: Date.now() / 1000,
    gpu_util: 0,
  };
  State.telemetry.ticks = [tick, { ...tick, gpu_util: null }];
  nodes.hwChartsSection = { dataset: { bound: "1" }, open: true };
  nodes.hwUtilChart = {};
  nodes.hwLiveSummary = {};
  context.drawHardwareLiveCharts();
  assert.equal(series.length, 0);
  assert.match(nodes.hwUtilChart.textContent, /unavailable/);
  for (const text of [
    context.hardwareLiveHtml(),
    context.telemetryStripHtml(),
    nodes.hwLiveSummary.textContent,
  ]) {
    assert.doesNotMatch(text, /example\.invalid|>0%</);
    assert.match(text, /Colab/);
  }
});

test("diagnosis text follows the selected language", () => {
  const { context } = cockpit();
  for (const status of ["io_bottleneck", "sawtooth", "vram_high"]) {
    const diag = { status, avg_util: 12, std_util: 30, vram_pct: 93 };
    context.L = (_, en) => en;
    assert.match(context.telemetryDiagnosis(diag), /GPU|VRAM/);
    assert.doesNotMatch(
      context.telemetryDiagnosis(diag),
      /[\u4e00-\u9fff]|undefined/,
    );
    context.L = (zh) => zh;
    assert.match(context.telemetryDiagnosis(diag), /[\u4e00-\u9fff]/);
  }
});

test("changing language preserves the editor and pending disk conflict", () => {
  const { context, RD, State, nodes } = cockpit();
  const editor = { getValue: () => "unsaved" };
  State.readerFile = "notes/demo.md";
  Object.assign(RD, {
    lang: "zh",
    file: State.readerFile,
    dirty: true,
    editor,
    conflict: 123,
  });
  nodes.readerShell = { dataset: {}, querySelectorAll: () => [] };
  nodes.readerNoteStatus = { dataset: { kind: "conflict" } };
  nodes.readerArxivBtn = {};
  nodes.readerTitle = {};
  context.renderReaderView({ querySelector: () => ({}) });
  assert.equal(RD.editor, editor);
  assert.equal(RD.conflict, 123);
  assert.equal(RD.dirty, true);
  assert.equal(RD.lang, "en");
  assert.match(nodes.readerNoteStatus.innerHTML, /Overwrite with Mine/);
});

test("run translation uses the current form values without a network reload", () => {
  const { context, Modal, nodes } = cockpit();
  Modal.arg = "r1";
  Modal.run = { id: "r1", status: "running", summary: "old" };
  nodes.runDetailForm = {
    elements: { status: { value: "keep" }, summary: { value: "draft" } },
  };
  let updated;
  context.showRunDetail = (run) => {
    updated = run;
  };
  context.translateRunDetail();
  assert.equal(updated.summary, "draft");
  assert.equal(updated.status, "keep");
});


test("ambiguous candidates require a path choice", () => {
  const { context } = cockpit();
  const row = context.probeCandidateRowHtml({
    host: "lab", pid: 12, ambiguous: true,
    best_artifact: { kind: "csv", path: "/workspace/metrics.csv" },
  });
  assert.match(row, /Choose a path/);
  assert.match(row, /probe-open-attach/);
  assert.doesNotMatch(row, /probe-attach-pid/);
});
