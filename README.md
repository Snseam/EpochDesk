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
  <a href="https://github.com/Snseam/EpochDesk/releases/tag/v0.1.1"><img src="https://img.shields.io/badge/release-v0.1.1%20preview-10b981?style=flat-square&labelColor=0f1216" alt="Release v0.1.1 Preview" /></a>
  <a href="https://github.com/Snseam/EpochDesk/actions/workflows/ci.yml"><img src="https://github.com/Snseam/EpochDesk/actions/workflows/ci.yml/badge.svg" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-334155?style=flat-square&labelColor=0f1216" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/macOS-13%2B%20Universal%20SwiftUI%20%2B%20Metal-1f2937?style=flat-square&labelColor=0f1216" alt="macOS 13+ Universal SwiftUI + Metal" />
  <img src="https://img.shields.io/badge/python-3.11%2B-059669?style=flat-square&labelColor=0f1216" alt="Python 3.11+" />
</p>

<p>
  <a href="#quick-start">Quick Start</a> ·
  <a href="#workbench-overview">Workbench</a> ·
  <a href="#why-epochdesk">Comparison</a> ·
  <a href="#core-capabilities">Features</a> ·
  <a href="#mcp-and-agents">MCP &amp; Agents</a> ·
  <a href="#known-limitations">Limitations</a> ·
  <a href="#roadmap">Roadmap</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="GETTING_STARTED.md">30-Min Guide</a> ·
  <a href="README_CN.md">简体中文</a>
</p>

</div>

---

## Workbench Overview

<div align="center">
  <img src="docs/assets/screenshot-workbench.png" alt="EpochDesk native macOS workbench showing Colab Cost Guard sidebar, PPO multi-seed RL bands in the Research Cockpit, and embedded Metal libghostty terminal" width="100%" />
  <p><sub>Actual macOS capture: Privacy-masked Colab Cost Guard drawer (left), 10-seed PPO Clipping RL view in the local Research Cockpit (center), and embedded Metal <code>libghostty</code> terminal inspecting plain local SQLite/TSV files (right).</sub></p>
</div>

<details open>
<summary><strong>20-Second Real Walkthrough (RL Bands → Runs Ledger → Changed-Only Diff → Live Curves → Model Hub &amp; Monitor → Metal Terminal)</strong></summary>

<div align="center">
  <img src="docs/assets/demo-workbench.gif" alt="20-second real walkthrough of EpochDesk on macOS" width="100%" />
  <p><sub>Recorded directly from EpochDesk on macOS with real <code>ppo-clip</code> data (<a href="docs/assets/demo-workbench.mp4">Download 30fps MP4</a>).</sub></p>
</div>

</details>

<details>
<summary><strong>More Real Screenshots: Runs Diff + Model Hub, Systems Pareto + Monitor, LLM LoRA Diff + Tunnels</strong></summary>

| Runs Ablation & Changed-Only Diff (`resnet-degradation`) | Systems Pareto & OOM Crash Alerts (`attention-io`) |
| :---: | :---: |
| <img src="docs/assets/screenshot-runs-diff.png" alt="ResNet CIFAR-10 Runs ledger, Changed-Only Hyperparameter Diff modal, and HuggingFace/ModelScope Model Hub" width="100%" /> | <img src="docs/assets/screenshot-systems-pareto.png" alt="FlashAttention IO Pareto frontier, scaling curves, OOM alert banner, and Machine Monitor drawer" width="100%" /> |
| **Model Hub (HF + ModelScope)** + Changed-Only Hyperparam Diff across 4 CIFAR-10 runs | **Machine Monitor** + FlashAttention seq 512–16384 Pareto frontier & live OOM alert |

| LLM Benchmark Matrix & Word-Level Generation Diff (`lora-gsm8k`) |
| :---: |
| <img src="docs/assets/screenshot-llm-lora-diff.png" alt="LoRA GSM8K LLM benchmark matrix with baseline deltas, word-level generation diff, researcher note, and Tunnels & Services drawer" width="100%" /> |
| **Tunnels & Services** + Qwen2.5-0.5B GSM8K `+Δ` matrix and word-level generation diff with saved annotations |

</details>

| Left Rail & Drawers · Compute & Ops | Center Pane · Research Cockpit | Right Pane · Agent & Logs |
| :--- | :--- | :--- |
| Switch via Activity Rail (`⌘1–⌘5`) across **Google Colab** (CU + Cost Guard), **Agentless SSH** (`~/.ssh/config` + `ControlMaster`), **HF / ModelScope Model Hub**, **Tunnels & Services**, and **Machine Monitor** | **Live** curves (LTTB 60fps), **Runs** ablation diff & `booktabs` LaTeX export, **Ideas** Kanban, **PDF.js + Vditor** reader, **4 CS domain views** | Native **`libghostty`** Metal terminal with 1-click **Claude Code / Codex / Shell / SSH** presets, pop-out center tabs, and structured logs |

---

## Quick Start

> **Requirements**
> - **Prebuilt App**: **macOS 13.0+** (Universal `arm64` + `x86_64`, Apple Silicon recommended) and **Python 3.11+**.
> - **Source Build**: Requires **Xcode 26+ / Command Line Tools (Swift 6.2+)** — users on macOS 13–14 should use the prebuilt GitHub Release.
> - **Optional Compute**: Your own SSH GPU hosts (`~/.ssh/config`) and/or your own Google Colab account with Compute Units (CU). No cloud account is required to try EpochDesk locally.

### 1. Download the Prebuilt macOS App (Recommended · v0.1.1 Preview)

1. Download `EpochDesk-v0.1.1-macOS-universal.zip` (and optional `.sha256` checksum) from [GitHub Releases](https://github.com/Snseam/EpochDesk/releases/tag/v0.1.1).
2. Unzip and drag `EpochDesk.app` to `/Applications`.
3. **First-launch note**: This v0.1 Technical Preview is ad-hoc signed and **not yet notarized with an Apple Developer ID**. Clear quarantine once in Terminal before opening:

```bash
xattr -cr /Applications/EpochDesk.app
```

### 2. Try Locally in 2 Minutes (Zero GPU / Zero Cloud Account)

Launch EpochDesk (the local Research Cockpit starts automatically at `http://127.0.0.1:8790`), then run one CPU PPO seed locally:

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
python3 -m venv .venv-examples
.venv-examples/bin/pip install -r examples/requirements.txt
.venv-examples/bin/python examples/ppo_cartpole.py --seed 1 --total-steps 20000
```

Switch to workspace `ppo-clip` in EpochDesk to see live curves, config snapshots, and the RL domain view immediately.

### 3. Track Any Training Run (Zero Code Changes or Drop-in SDK)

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
<summary><strong>Build from Source (Swift 6.2+) + Developer Tips + All CLI Entrypoints</strong></summary>

```bash
# Release Universal build (macOS 13.0+ target; requires Xcode 26+ / Swift 6.2+)
bash macos_app/build_macos_app.sh --install --run

# Fast local contributor incremental debug build (native arch only, skips zip)
bash macos_app/build_macos_app.sh --dev --install --run

# Distributable release archive (ad-hoc signed zip + SHA256 + codesign verify)
bash macos_app/build_macos_app.sh --release
```

- **Smooth macOS Keychain access on local rebuilds**: Open *Keychain Access → Certificate Assistant → Create a Certificate*, name it `EpochDesk Dev`, set type to **Code Signing**, and mark **Always Trust**. Non-`--release` builds detect `EpochDesk Dev` automatically so incremental builds keep Keychain access without re-prompting.
- **Installed Python CLI commands** (`pip install -e .`):
  - `epochdesk-server` — local HTTP + SSE Research Cockpit server (`127.0.0.1:8790`)
  - `epochdesk-sdk` — experiment wrapper & `tfevents` / CSV / TSV / JSONL importer
  - `epochdesk-ssh` — agentless SSH GPU, env probe & tunnel inspector
  - `epochdesk-monitor` — background Colab & multi-host SSH monitoring & alerts
  - `epochdesk-mcp` — stdio JSON-RPC 2.0 MCP server (24 tools) for coding agents
  - `epochdesk-gateway` — local OpenAI / Anthropic / ComfyUI on-demand proxy

</details>

---

## Why EpochDesk?

ML and CS researchers typically split one experiment across five disconnected apps: SSH terminals for lab servers, browser tabs for Google Colab, SaaS trackers for loss curves, PDF readers + Obsidian for papers, and another terminal for Claude Code or Codex.

**EpochDesk brings compute, telemetry, papers, and AI coding agents into one native SwiftUI + Metal workspace**, while storing every byte in plain local files (`SQLite + Markdown + TSV + Git diffs`) that both humans and agents can inspect directly.

| Capability | **EpochDesk** | Weights & Biases | Trackio / Aim | Termius | VS Code |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **100% Local-First (`SQLite + Markdown + TSV`)** | ✅ | ❌ SaaS | ✅ | ❌ | Partial |
| **Agentless SSH Multi-GPU + `CUDA_VISIBLE_DEVICES` + `tmux`/SLURM** | ✅ | ❌ | ❌ | Basic SSH | Extensions |
| **BYO Google Colab Cost Guard + Multi-Account CU + Model Hub** | ✅ | ❌ | ❌ | ❌ | Official ext |
| **4 Domain Views (LLM Diff, CV Slider, RL Multi-Seed Band, Sys Pareto)** | ✅ | Partial | Partial | ❌ | ❌ |
| **Changed-Only Hyperparam Diff + `git.diff` + `booktabs` LaTeX Export** | ✅ | Partial | Partial | ❌ | ❌ |
| **Offline PDF.js Highlighter + Linked Vditor Notes + arXiv Fetch** | ✅ | ❌ | ❌ | ❌ | Extensions |
| **Embedded Metal `libghostty` Terminal for Claude Code & Codex** | ✅ | ❌ | ❌ | Custom/JS | xterm.js |
| **Unified MCP Server (Compute + Monitor + Cockpit + Papers)** | ✅ | ❌ | CLI only | ❌ | Separate |

---

## Core Capabilities

### 1. Dual Compute, Model Hub & Machine Monitor (`⌘1–⌘5`)
- **Agentless SSH (`ssh_bridge.py`)**: Reads `~/.ssh/config` (`Include`, `ProxyJump`, `IdentityFile`) and multiplexes via OpenSSH `ControlMaster` (MFA-friendly, zero daemon installed on remote servers). Inspects per-GPU VRAM, utilization, temperature, power, active PIDs, and remote library versions (`Python / CUDA / PyTorch / Triton / vLLM`); click free GPUs to set `CUDA_VISIBLE_DEVICES`; runs bidirectional tunnels (`-L` for TensorBoard/Jupyter/Marimo/Rerun, `-R 8790` to stream metrics out of air-gapped clusters).
- **BYO Google Colab with Cost Guard (`colab_bridge.py`)**: Connects to your own Colab account(s) with multi-account CU overview, optional fallback queue, explicit session CU cap, balance floor circuit breaker, and idle auto-stop — plus an on-demand OpenAI/Anthropic/ComfyUI local gateway (`local_gateway.py`).
- **Unified Model Hub (`model_hub.py`)**: Search, inspect quantization/VRAM fit, download, and launch models from **HuggingFace** and **ModelScope** across Colab/Google Drive and SSH hosts (`vLLM`, `Ollama`, `ComfyUI`).
- **Machine Monitor (`machine_monitor.py`)**: Subscribe to Colab GPU availability, SSH hosts, or running GPU PIDs with configurable idle/crash/balance alert rules, macOS menu bar notifications, and optional webhooks.

### 2. Local-First Research Cockpit (`research_server.py` + `research_ui/`)
- **Live Telemetry & Curves**: LTTB downsampling (50k+ steps at 60fps), EMA smoothing, Log-Y scale, switchable X-axis (`step` / `epoch` / `env_step` / `wall_time` / `cu_spent`), OOM/NaN/crash alerts, and GPU/DataLoader bottleneck hints.
- **Ablation Ledger & Publication Export**: Auto-synced Git-friendly `results.tsv`, automatic `git commit` + `git.diff` snapshots, `baseline / keep / discard / crash` status tracking (preserving negative results), **Changed-Only Hyperparameter Diff**, and **1-click `booktabs` LaTeX table export** (`\textbf` best, `\underline` second-best).
- **4 Built-in CS Domain Views**:
  - **LLM** — benchmark eval matrix with `+Δ / -Δ` vs baseline + side-by-side word-level generation diff and inline annotations.
  - **CV / Multimodal** — cross-step sample grid, interactive Before/After image slider, and curve-to-sample linkage.
  - **RL** — automatic multi-seed aggregation (**Mean ± Std / IQM / 95% CI shaded bands**, transparently noting when `n < 4` falls back to mean) and reward component breakdown.
  - **Systems** — automatic **Pareto Frontier** scatter plot, scaling curves, P50/P95/P99 latency comparison, env fingerprint diff, and embedded HTML Flamegraphs.
- **Zero-Dependency Importer**: Import existing TensorBoard `tfevents` (pure Python, no TensorFlow needed), CSV, TSV, or JSONL logs straight into SQLite.

### 3. Offline PDF & Markdown Paper Reader (`PDF.js` + `Vditor`)
- Split-view **File Tree | PDF.js | Vditor** with instant Typora-style Markdown rendering, KaTeX math, and Mermaid diagrams.
- Streams large PDFs via HTTP `206 Partial Content`, stores **non-destructive sidecar annotations** (`papers/<id>.pdf.annotations.json`), supports text-selection highlights, page-anchored Markdown citations (`[p. 7](paper.pdf#page=7)`), optimistic-locking conflict protection (`409`), and 1-click arXiv PDF + note skeleton import.
- Built-in **Ideas** Kanban & research notebook with `@run_id` cross-links back to experiments.

### 4. Native Metal Terminal (`libghostty`) & Privacy Mask
- Embedded **`libghostty` (`GhosttyKit`)** via SwiftPM delivers Metal GPU acceleration, full Kitty keyboard protocol (`Shift+Enter`, true color), and zero stutter under heavy streaming agent diffs.
- Dock in the right pane or pop out into full-width center tabs; 1-click presets for **Claude Code**, **Codex**, **Local Shell**, and **Active SSH Host**; 1-click **Privacy Mask** in the Activity Rail for screen sharing & demos.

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

EpochDesk ships a zero-SDK stdio JSON-RPC 2.0 MCP server (`epochdesk_mcp.py`, **24 tools**) so **Claude Code**, **Codex**, **Cursor**, and **T3 Code** can inspect GPUs, subscribe to machine alerts, run remote jobs, query past ablations, read your paper highlights, publish HTML plots, and export LaTeX tables directly.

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
| **Result Sync · Experimental** (3) | `research_sync_list`, `research_sync_preview`, `research_sync_push` | *Experimental (offline unit/bare-repo tested only; live API verification pending)*: list workspace sync bindings, preview read-only diffs, and push one-way to Overleaf, Feishu Bitable, or Notion. |

</details>

---

## Paper Reproduction Examples

Four end-to-end paper reproduction scripts live in [`examples/`](examples/) and have been verified end-to-end on Colab T4 (~1.5 CU total across all four; see [`GETTING_STARTED.md`](GETTING_STARTED.md) or [`GETTING_STARTED_CN.md`](GETTING_STARTED_CN.md)):

<details>
<summary><strong>View the 4 included reproduction cases (PPO, FlashAttention, ResNet, LoRA)</strong></summary>

| Case | Paper Reproduced | Cockpit Workspace | T4 Time | What It Demonstrates |
| :--- | :--- | :--- | :--- | :--- |
| `ppo` | Schulman et al. 2017 — PPO Clipping | `ppo-clip` | ~4 min (also runs on local CPU) | RL multi-seed Mean ± CI band (clip vs unclipped, 5 seeds each) |
| `attention` | Dao et al. 2022 — FlashAttention IO | `attention-io` | ~2 min | Systems Pareto & OOM comparison (naive vs SDPA, seq 512–16384) |
| `resnet` | He et al. 2016 — ResNet Degradation | `resnet-degradation` | ~17 min | CV 20/56-layer Plain vs ResNet curves on CIFAR-10 |
| `lora` | Hu et al. 2021 — LoRA Rank Study | `lora-gsm8k` | ~17 min | LLM eval matrix & diff on Qwen2.5-0.5B GSM8K (zero-shot, `r=8`, `r=16`) |

</details>

---

<a id="known-limitations"></a>

## Known Limitations (v0.1 Technical Preview)

- **macOS App Signing & Notarization**: Prebuilt archives in v0.1.x use ad-hoc signing (`codesign --sign -`) and are not yet notarized by Apple; first launch requires running `xattr -cr /Applications/EpochDesk.app`.
- **Result Sync Is Experimental**: One-way sync to Overleaf, Feishu Bitable, and Notion (`research_sync.py`, `research_ui/sync.js`, `research_sync_*` MCP tools) passes 49 offline mock/bare-repo tests but has **not yet been verified end-to-end against live third-party APIs**. Always review the preview diff first.
- **RL IQM Fallback (`n < 4`)**: Interquartile Mean requires at least 4 samples to trim the top/bottom 25%. When a group has `< 4` seeds, EpochDesk falls back to the arithmetic mean and labels it explicitly (`iqm_fallback: true` / UI badge).
- **Stateless `colab_exec` Latency**: Single-shot `colab_bridge.py exec` performs a cold session sync and runtime WebSocket handshake per invocation (typically several seconds, up to ~17s). Use the embedded terminal or SSH `ControlMaster` for low-latency interactive work.
- **Source Build Toolchain**: `macos_app/Package.swift` uses `swift-tools-version: 6.2` (Xcode 26+). Users on macOS 13–14 should install the prebuilt Universal archive from Releases rather than building from source.
- **Lab Cluster Coverage**: Multi-host SSH has been exercised on single-node GPU servers; large multi-node SLURM/ProxyJump/MFA stress testing is planned for v0.2.

---

<a id="roadmap"></a>

## Roadmap

- [x] **v0.1.0** — Dual Compute (BYO Colab + Agentless SSH), Local-First Research Cockpit (4 CS Domains, Changed-Only Diff, `booktabs` LaTeX Export, LTTB, `tfevents` import), Offline PDF.js + Vditor Reader, Embedded Metal `libghostty` Terminal, initial 18-tool MCP Server.
- [x] **v0.1.1 (Current Technical Preview)** — Activity Rail (`⌘1–⌘5`), HF/ModelScope Model Hub, Remote Environment Inspector, Machine Monitor & Subscriptions (**24-tool MCP Server**), rebuilt Onboarding Guide, Dot-Matrix Convergence brand & Obsidian+Emerald theme, Experimental offline-tested Result Sync, transparent RL IQM `n < 4` fallback, Universal macOS Release packaging + green GitHub CI.
- [ ] **v0.2.0** — Live end-to-end verification of Overleaf / Feishu / Notion Result Sync connectors, persistent low-latency `colab_exec` daemon/session reuse, multi-node lab SSH/SLURM stress testing, and Apple Developer ID notarization.

---

## Development & Contributing

Contributions, bug reports, and new domain presets are welcome! Please open an [issue](https://github.com/Snseam/EpochDesk/issues) or submit a pull request. See [`CHANGELOG.md`](CHANGELOG.md) for release history.

<details>
<summary><strong>Run local test suite, linter, and Swift build</strong></summary>

```bash
# Python syntax, unit & API test suites
python3 -m py_compile research_server.py research_sync.py research_sdk.py ssh_bridge.py colab_bridge.py machine_monitor.py model_hub.py local_gateway.py epochdesk_mcp.py runtime_auth.py
python3 -m unittest discover -s tests -v
pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py tests/test_machine_monitor.py

# Lint
ruff check tests/test_reader_api.py tests/test_research_sync.py tests/test_machine_monitor.py epochdesk_mcp.py research_sync.py machine_monitor.py model_hub.py

# Native macOS SwiftPM build (Xcode 26+ / Swift 6.2+)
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
