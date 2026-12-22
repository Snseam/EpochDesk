<a id="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg" />
  <img src="docs/assets/banner-dark.svg" alt="EpochDesk — Local-first native macOS research workbench for ML & CS" width="100%" />
</picture>

<p>
  <strong>One native macOS window for GPU clusters, local-first experiment tracking, paper reading, and AI coding agents.</strong><br />
  Zero SaaS lock-in. Zero remote server agents. Plain SQLite, Markdown, TSV, and Git diffs on your disk.
</p>

<p>
  <a href="https://github.com/Snseam/EpochDesk/releases/tag/v0.1.0"><img src="https://img.shields.io/badge/release-v0.1.0-10b981?style=flat-square&labelColor=0f1216" alt="Release v0.1.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-334155?style=flat-square&labelColor=0f1216" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/macOS-13%2B%20SwiftUI%20%2B%20Metal-1f2937?style=flat-square&labelColor=0f1216" alt="macOS 13+ SwiftUI + Metal" />
  <img src="https://img.shields.io/badge/python-3.11%2B-059669?style=flat-square&labelColor=0f1216" alt="Python 3.11+" />
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#workbench-overview">Workbench</a> ·
  <a href="#why-epochdesk">Comparison</a> ·
  <a href="#core-capabilities">Features</a> ·
  <a href="#mcp-and-agents">MCP &amp; Agents</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="GETTING_STARTED.md">30-Min Guide</a> ·
  <a href="README_CN.md">简体中文</a>
</p>

</div>

---

## Quick Start

Requires **macOS 13.0+** (Apple Silicon recommended), **Xcode Command Line Tools** (Swift 6.2+), and **Python 3.11+**.

### 1. Build & Launch the Native macOS App

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --dev --install --run
```

### 2. Track Any Training Run (Zero Code Changes or Drop-in SDK)

```bash
pip install -e .

# Zero-code-change CLI wrapper (captures git diff + stdout loss/metrics automatically)
epochdesk-sdk wrap --domain llm --idea IDEA-001 -- python train.py
```

```python
# Or drop-in wandb-style Python SDK
import research_sdk as lab

run = lab.init(project="qwen-grpo", domain="rl", group="grpo_cosine", config={"lr": 5e-6})
lab.log({"loss": 0.42, "reward/total": 1.35}, step=100, env_step=12800)
lab.finish(status="keep", summary="Stable KL, +4.6% GSM8K")
```

<details>
<summary><strong>Local dev tip: avoid macOS Keychain prompts on rebuilds + CLI entrypoints</strong></summary>

- **Smooth macOS Keychain access on rebuilds**: Open *Keychain Access → Certificate Assistant → Create a Certificate*, name it `EpochDesk Dev`, set type to **Code Signing**, and mark **Always Trust**. `build_macos_app.sh` detects `EpochDesk Dev` automatically so incremental builds keep Keychain access without re-prompting.
- **Installed Python CLI commands** (`pip install -e .`):
  - `epochdesk-server` — local HTTP + SSE Research Cockpit server (`127.0.0.1:8790`)
  - `epochdesk-sdk` — experiment wrapper & `tfevents` / CSV / TSV / JSONL importer
  - `epochdesk-ssh` — agentless SSH GPU & tunnel inspector
  - `epochdesk-mcp` — stdio JSON-RPC 2.0 MCP server for coding agents
  - `epochdesk-gateway` — local OpenAI / Anthropic / ComfyUI zero-GPU-idle proxy

</details>

---

## Workbench Overview

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workbench-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/workbench-light.svg" />
    <img src="docs/assets/workbench-dark.svg" alt="EpochDesk three-pane macOS workbench: Compute sidebar, Research Cockpit with PDF.js + Vditor reader, and embedded Metal Ghostty terminal" width="100%" />
  </picture>
</div>

| Left Pane · Dual Compute | Center Pane · Research Cockpit | Right Pane · Agent & Logs |
| :--- | :--- | :--- |
| Switch between **Agentless SSH** (`~/.ssh/config` + `ControlMaster`) and **Google Colab** (multi-account CU + Cost Guard) | **Live** curves (LTTB 60fps), **Runs** ablation diff & LaTeX export, **Ideas** Kanban, **PDF.js + Vditor** reader, **4 CS domain views** | Native **`libghostty`** Metal terminal with 1-click **Claude Code / Codex / SSH** presets, pop-out tabs, and live logs |

---

## Why EpochDesk?

ML and CS researchers typically split one experiment across five disconnected apps: SSH terminals for lab servers, browser tabs for Google Colab, SaaS trackers for loss curves, PDF readers + Obsidian for papers, and another terminal for Claude Code or Codex.

**EpochDesk brings compute, telemetry, papers, and AI coding agents into one native SwiftUI + Metal workspace**, while storing every byte in plain local files (`SQLite + Markdown + TSV + Git diffs`) that both humans and agents can inspect directly.

| Capability | **EpochDesk** | Weights & Biases | Trackio / Aim | Termius | VS Code |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **100% Local-First (`SQLite + Markdown + TSV`)** | ✅ | ❌ SaaS | ✅ | ❌ | Partial |
| **Agentless SSH Multi-GPU + `CUDA_VISIBLE_DEVICES` + `tmux`/SLURM** | ✅ | ❌ | ❌ | Basic SSH | Extensions |
| **Google Colab GPU Fallback + Remote Cost Guard + Multi-Account** | ✅ | ❌ | ❌ | ❌ | Official ext |
| **4 Domain Views (LLM Diff, CV Slider, RL Multi-Seed Band, Sys Pareto)** | ✅ | Partial | Partial | ❌ | ❌ |
| **Changed-Only Hyperparam Diff + `git.diff` + `booktabs` LaTeX Export** | ✅ | Partial | Partial | ❌ | ❌ |
| **Offline PDF.js Highlighter + Linked Vditor Notes + arXiv Fetch** | ✅ | ❌ | ❌ | ❌ | Extensions |
| **Embedded Metal `libghostty` Terminal for Claude Code & Codex** | ✅ | ❌ | ❌ | Custom/JS | xterm.js |
| **Unified MCP Server (Compute + Experiments + Paper Notes)** | ✅ | ❌ | CLI only | ❌ | Separate |

---

## Core Capabilities

### 1. Dual Compute Backend (`Agentless SSH` + `Google Colab`)
- **Agentless SSH (`ssh_bridge.py`)**: Reads `~/.ssh/config` (`Include`, `ProxyJump`, `IdentityFile`) and multiplexes via OpenSSH `ControlMaster` (~30ms polling, MFA-friendly, zero daemon installed on remote servers). Inspects per-GPU VRAM, utilization, temperature, power, and active users; click free GPUs to set `CUDA_VISIBLE_DEVICES`; lists `tmux`, `SLURM`, and `conda` environments; runs bidirectional tunnels (`-L` for TensorBoard/Jupyter/Marimo/Rerun, `-R 8790` to stream metrics out of air-gapped clusters).
- **Google Colab (`colab_bridge.py`)**: Multi-account CU overview, stockout fallback queue (`G4 → A100 → L4`), dual local + remote Cost Guard (session CU cap, remaining balance floor, idle auto-sleep), and an on-demand OpenAI/Anthropic/ComfyUI gateway (`local_gateway.py`).

### 2. Local-First Research Cockpit (`research_server.py` + `research_ui/`)
- **Live Telemetry & Curves**: LTTB downsampling (50k+ steps at 60fps), EMA smoothing, Log-Y scale, switchable X-axis (`step` / `epoch` / `env_step` / `wall_time` / `cu_spent`), OOM/NaN/crash alerts, and GPU/DataLoader bottleneck hints.
- **Ablation Ledger & Publication Export**: Auto-synced Git-friendly `results.tsv`, automatic `git commit` + `git.diff` snapshots, `baseline / keep / discard / crash` status tracking (preserving negative results), **Changed-Only Hyperparameter Diff**, and **1-click `booktabs` LaTeX table export** (`\textbf` best, `\underline` second-best).
- **4 Built-in CS Domain Views**:
  - **LLM** — benchmark eval matrix with `+Δ / -Δ` vs baseline + side-by-side word-level generation diff.
  - **CV / Multimodal** — cross-step sample grid, interactive Before/After image slider, and curve-to-sample linkage.
  - **RL** — automatic multi-seed aggregation (**Mean ± Std / IQM / 95% CI shaded bands**) and reward component breakdown.
  - **Systems** — automatic **Pareto Frontier** scatter plot, P50/P95/P99 latency comparison, env fingerprint diff, and embedded HTML Flamegraphs.
- **Zero-Dependency Importer**: Import existing TensorBoard `tfevents` (pure Python, no TensorFlow needed), CSV, TSV, or JSONL logs straight into SQLite.

### 3. Offline PDF & Markdown Paper Reader (`PDF.js` + `Vditor`)
- Split-view **File Tree | PDF.js | Vditor** with instant Typora-style Markdown rendering, KaTeX math, and Mermaid diagrams.
- Streams large PDFs via HTTP `206 Partial Content`, stores **non-destructive sidecar annotations** (`papers/<id>.pdf.annotations.json`), supports text-selection highlights, page-anchored Markdown citations (`[p. 7](paper.pdf#page=7)`), optimistic-locking conflict protection (`409`), and 1-click arXiv PDF + note skeleton import.
- Built-in **Ideas** Kanban & research notebook with `@run_id` cross-links back to experiments.

### 4. Native Metal Terminal (`libghostty`) & Unified MCP
- Embedded **`libghostty` (`GhosttyKit`)** via SwiftPM delivers Metal GPU acceleration, full Kitty keyboard protocol (`Shift+Enter`, true color), and zero stutter under heavy streaming agent diffs.
- Dock in the right pane or pop out into full-width center tabs; 1-click presets for **Claude Code**, **Codex**, **Local Shell**, and **Active SSH Host**.

<details>
<summary><strong>Inspect Local-First Workspace File Layout (<code>~/EpochDeskWorkspaces/&lt;project&gt;/</code>)</strong></summary>

```text
~/EpochDeskWorkspaces/<project>/
├── lab.sqlite                        # Runs, metrics, evals, samples, alerts, hardware ticks
├── results.tsv                       # Git-friendly flat ablation table (auto-synced)
├── ideas/
│   └── IDEA-001.md                   # Plain Markdown + YAML front-matter (Obsidian compatible)
├── papers/
│   ├── 2402.03300.pdf                # Local / arXiv PDF (served with HTTP 206 Range)
│   ├── 2402.03300.pdf.annotations.json  # Non-destructive highlights & notes sidecar
│   └── 2402.03300.md                 # Linked Vditor Markdown note with [p. N] deep links
├── reports/
│   └── flamegraph.html               # Interactive HTML reports published by scripts or agents
└── runs/
    └── <run_id>/
        ├── git.diff                  # Exact uncommitted code diff captured at launch
        └── artifacts/                # Media samples, images, and checkpoints metadata
```

Override the default root directory with `EPOCHDESK_RESEARCH_ROOT`.

</details>

---

<a id="mcp-and-agents"></a>

## MCP & AI Coding Agents

EpochDesk ships a zero-SDK stdio JSON-RPC 2.0 MCP server (`epochdesk_mcp.py`, 24 tools) so **Claude Code**, **Codex**, **Cursor**, and **T3 Code** can check GPUs, subscribe to machine alerts, run remote jobs, query past ablations, read your paper highlights, publish HTML plots, export LaTeX tables, and sync results directly.

```json
{
  "mcpServers": {
    "epochdesk": {
      "command": "python3",
      "args": ["/path/to/EpochDesk/epochdesk_mcp.py"],
      "env": {
        "EPOCHDESK_RESEARCH_URL": "http://127.0.0.1:8790"
      }
    }
  }
}
```

<details>
<summary><strong>Full Reference: All 24 Built-in MCP Tools</strong></summary>

| Group | Tools | What Agents Can Do |
| :--- | :--- | :--- |
| **Compute & SSH** (10) | `colab_status`, `ssh_hosts`, `colab_accounts`, `colab_wake`, `colab_exec`, `colab_upload`, `colab_download`, `colab_stop_all`, `colab_gateway_info`, `colab_list_models` | Inspect Colab or `ssh:<alias>` GPUs, wake VMs with Cost Guard, run remote Shell/Python with `cuda_devices` / `conda_env` / `tmux`, sync files, and stop billing cleanly. |
| **Machine Monitor** (3) | `monitor_status`, `monitor_subscribe`, `monitor_alerts` | Inspect subscribed Colab GPUs/runtimes and multi-host SSH snapshots, subscribe/unsubscribe GPUs, SSH hosts, or GPU processes, and list or acknowledge monitoring alerts. |
| **Research Cockpit** (6) | `research_overview`, `research_log_run`, `research_query_runs`, `research_idea`, `research_publish_html`, `research_export_latex` | Query workspaces & runs, log metrics/status, update hypothesis Kanban cards, push custom HTML visualizations into center tabs, and generate `booktabs` LaTeX tables. |
| **Paper Reader** (2) | `research_list_papers`, `research_read_paper_notes` | Discover local PDFs and read your Markdown notes + sidecar highlights for context-grounded implementation. |
| **Result Sync** (3) | `research_sync_list`, `research_sync_preview`, `research_sync_push` | List workspace sync bindings, preview read-only diffs, and push results one-way to Overleaf, Feishu Bitable, or Notion. |

</details>

---

## Paper Reproduction Examples

Four end-to-end paper reproduction scripts live in [`examples/`](examples/) and have been verified end-to-end on Colab T4 (~1.5 CU total across all four; see [`GETTING_STARTED.md`](GETTING_STARTED.md) for the step-by-step walkthrough):

<details>
<summary><strong>View the 4 included reproduction cases (PPO, FlashAttention, ResNet, LoRA)</strong></summary>

| Case | Paper Reproduced | Cockpit Workspace | T4 Time | What It Demonstrates |
| :--- | :--- | :--- | :--- | :--- |
| `ppo` | Schulman et al. 2017 — PPO Clipping | `ppo-clip` | ~4 min | RL multi-seed Mean ± CI band (clip vs unclipped, 5 seeds each) |
| `attention` | Dao et al. 2022 — FlashAttention IO | `attention-io` | ~2 min | Systems Pareto & OOM comparison (naive vs SDPA, seq 512–16384) |
| `resnet` | He et al. 2016 — ResNet Degradation | `resnet-degradation` | ~17 min | CV 20/56-layer Plain vs ResNet curves on CIFAR-10 |
| `lora` | Hu et al. 2021 — LoRA Rank Study | `lora-gsm8k` | ~17 min | LLM eval matrix & diff on Qwen2.5-0.5B GSM8K (zero-shot, `r=8`, `r=16`) |

</details>

---

## Roadmap

- [x] **v0.1.0** — Dual Compute (Colab + Agentless SSH), Local-First Research Cockpit (4 CS Domains, Changed-Only Diff, `booktabs` LaTeX Export, LTTB, `tfevents` import), Offline PDF.js + Vditor Reader, Embedded Metal `libghostty` Terminal, 18-tool MCP Server.
- [ ] **v0.2.0** — External Research Sync Connectors: Overleaf targeted LaTeX anchor & `\newcommand` macro sync, Notion Database upsert, Feishu/Lark Bitable & Docx weekly summaries.

---

## Development & Contributing

Contributions, bug reports, and new domain presets are welcome! Please open an [issue](https://github.com/Snseam/EpochDesk/issues) or submit a pull request.

<details>
<summary><strong>Run local test suite, linter, and Swift build</strong></summary>

```bash
# Python unit & API test suites
python3 -m unittest discover -s tests -v
pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py

# Lint
ruff check tests/test_reader_api.py epochdesk_mcp.py

# Native macOS SwiftPM build
swift build --package-path macos_app
```

</details>

---

## License & Acknowledgments

Released under the [Apache License 2.0](LICENSE). Full third-party attributions are listed in [NOTICE](NOTICE).

- Early Colab runtime bridge and studio foundations were inspired by and derived from [wy51ai/easycolab](https://github.com/wy51ai/easycolab) (Apache-2.0).
- Embedded native terminal powered by [Ghostty / libghostty](https://github.com/ghostty-org/ghostty) via [Lakr233/libghostty-spm](https://github.com/Lakr233/libghostty-spm) (MIT).
- Offline paper & Markdown reader powered by [Mozilla PDF.js](https://github.com/mozilla/pdf.js) (Apache-2.0) and [Vditor](https://github.com/Vanessa219/vditor) (MIT).

<p align="right">(<a href="#readme-top">↑ Back to top</a>)</p>
