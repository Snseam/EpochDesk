# EpochDesk

**Local-first native macOS research workbench for ML & CS researchers.**

[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/macOS-13%2B%20SwiftUI%20%2B%20Metal-black.svg)](#quick-start)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](#python-sdk--cli)
[![MCP](https://img.shields.io/badge/MCP-Claude%20Code%20%7C%20Codex-10b981.svg)](#mcp-server-for-coding-agents)

[English](README.md) | [简体中文](README_CN.md) | [Getting Started](GETTING_STARTED.md)

> **EpochDesk** is an open-source, **local-first native macOS AI & CS research workbench** that unifies **Google Colab & agentless SSH GPU clusters**, **SQLite experiment tracking & LaTeX ablation export**, an **offline PDF & Markdown paper reader (PDF.js + Vditor)**, an **embedded Metal-accelerated Ghostty terminal** for **Claude Code & Codex**, and a built-in **MCP server** — with zero cloud lock-in and zero remote server agents.

---

## Why EpochDesk?

Machine learning and systems researchers juggle five disconnected tools every day: SSH terminals for lab GPUs, browser tabs for Google Colab, SaaS dashboards for loss curves, PDF readers + Obsidian for papers, and separate terminals for Claude Code or Codex.

**EpochDesk collapses the entire research loop into one native macOS window**, backed by plain local files (`SQLite + Markdown + TSV + Git diffs`) that both humans and AI coding agents can read and write directly.

```text
┌───────────────────┬──────────────────────────────────────────┬──────────────────────┐
│ Left: Compute     │ Center: Local-First Research Cockpit     │ Right: Agent & Logs  │
│                   │                                          │                      │
│ [Colab | SSH]     │ • Live: LTTB curves, EMA, Log-Y, GPU/CU  │ [Terminal | Logs]    │
│ • Multi-account   │ • Runs: Ablation diff, git.diff, LaTeX   │ • Native libghostty  │
│   CU + Cost Guard │ • Ideas: Kanban + Vditor KaTeX/Mermaid   │   Metal GPU terminal │
│ • Agentless SSH   │ • Reader: PDF.js + Vditor split view     │ • 1-click Claude /   │
│   ~/.ssh/config   │ • Domains: LLM · CV · RL · Systems       │   Codex / SSH shell  │
│ • Multi-GPU pick  │ • Multi-tab WKWebView (TensorBoard,      │ • Built-in MCP       │
│ • -L/-R tunnels   │   Jupyter, Marimo, Rerun, HTML reports)  │   Server (stdio)     │
└───────────────────┴──────────────────────────────────────────┴──────────────────────┘
```

---

## Comparison with Existing Tools

| Capability | **EpochDesk** | Weights & Biases | Trackio / Aim | Termius / SSH Apps | VS Code |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **100% Local-First (SQLite + Markdown + TSV)** | ✅ | ❌ SaaS | ✅ | ❌ | Partial |
| **Agentless SSH Multi-GPU + `CUDA_VISIBLE_DEVICES` + `tmux`/SLURM** | ✅ | ❌ | ❌ | Basic SSH | Extensions |
| **Google Colab GPU Fallback + Remote Cost Guard + Multi-Account** | ✅ | ❌ | ❌ | ❌ | Official ext |
| **4 Domain Views (LLM Diff, CV Slider, RL Multi-Seed Band, Sys Pareto)** | ✅ | Partial | Partial | ❌ | ❌ |
| **Changed-Only Hyperparam Diff + `git.diff` + Overleaf LaTeX Export** | ✅ | Partial | Partial | ❌ | ❌ |
| **Offline PDF.js Highlighter + Linked Vditor Markdown Notes + arXiv** | ✅ | ❌ | ❌ | ❌ | Extensions |
| **Embedded Metal `libghostty` Terminal for Claude Code & Codex** | ✅ | ❌ | ❌ | Custom/JS | xterm.js |
| **Unified MCP Server (Compute + Experiments + Paper Notes)** | ✅ | ❌ | CLI only | ❌ | Separate |

---

## Core Features

### 1. Dual Compute Backend (`Colab` + `Agentless SSH`)
- **Agentless SSH (`ssh_bridge.py`)**: Parses `~/.ssh/config` (including `Include`, `ProxyJump`, `IdentityFile`) and reuses connections via OpenSSH `ControlMaster` (MFA-friendly, ~30ms polls). Displays per-GPU VRAM, utilization, temperature, power, and active users; click free GPUs to set `CUDA_VISIBLE_DEVICES`; inspects `tmux` sessions, `SLURM` jobs, and `conda` environments; supports bidirectional port forwarding (`-L` to embed TensorBoard/Jupyter/Marimo/Rerun; `-R 8790` to stream training metrics back from air-gapped clusters).
- **Google Colab (`colab_bridge.py`)**: Multi-account CU dashboard, GPU stockout fallback queue (`G4 -> A100 -> L4`), dual local + remote runtime-side Cost Guard (session CU cap, remaining balance floor, idle auto-sleep), and Zero-GPU-Idle local OpenAI/Anthropic/ComfyUI gateway (`local_gateway.py`).

### 2. Local-First Research Cockpit (`research_server.py` + `research_ui/`)
- **Live Telemetry & Curves**: LTTB downsampling (50k+ steps at 60fps), EMA smoothing, Log-Y scale, multi X-axis (`step` / `epoch` / `env_step` / `wall_time` / `cu_spent`), OOM/NaN/crash alerts, and heuristic GPU/DataLoader IO bottleneck hints.
- **Runs Ledger & Ablation Study**: Auto-synced Git-friendly `results.tsv`, automatic `git commit` + `git.diff` capture, `baseline / keep / discard / crash` status tracking (preserving negative results), **Changed-Only Hyperparameter Diff**, and **1-click publication-ready `booktabs` LaTeX table export** (auto-bolding best & underlining second-best).
- **4 Built-in CS Domain Views**:
  - **LLM**: Eval Benchmark matrix with `+Δ/-Δ` vs baseline + side-by-side word-level generation diff.
  - **CV / Multimodal**: Cross-step sample grid + interactive Before/After image slider + click-curve-to-sample linkage.
  - **RL**: Automatic multi-seed aggregation (**Mean ± Std / IQM / 95% CI shaded bands**) + reward component breakdown.
  - **Systems**: Automatic **Pareto Frontier** scatter plot + P50/P95/P99 latency comparison + environment fingerprint diff + embedded Flamegraph HTML reports.
- **Zero-Friction Ingestion**: Drop-in `wandb`-compatible Python SDK (`research_sdk.py`), zero-code-change CLI wrapper (`python research_sdk.py wrap -- python train.py`), and pure-Python importer for TensorBoard `tfevents`, CSV, TSV, and JSONL.

### 3. Offline PDF & Markdown Paper Reader (`PDF.js` + `Vditor`)
- Split-view **File Tree | PDF.js | Vditor** (Typora-style instant rendering with KaTeX math & Mermaid diagrams).
- Supports HTTP `Range` (`206 Partial Content`) streaming for large PDFs, **non-destructive sidecar annotations** (`papers/<id>.pdf.annotations.json`), text-selection highlights & page-anchored Markdown quotes (`[p. 7](paper.pdf#page=7)`), optimistic-locking conflict detection (`409`), and 1-click arXiv PDF + note skeleton download.
- `Ideas` Kanban & lab notebook powered by the same Vditor Markdown engine with `@run_id` cross-links.

### 4. Embedded Native Metal Terminal (`libghostty`) & MCP Server
- Powered by **`libghostty` (`GhosttyKit`)** via SwiftPM — GPU-accelerated Metal rendering with full Kitty keyboard protocol support (`Shift+Enter`, true color, zero stutter under heavy streaming diffs).
- Dockable in the right panel or popped out into full-width center tabs; 1-click launch presets for **Claude Code**, **Codex**, **Local Shell**, and **Active SSH Host**.
- **Built-in MCP Server (`epochdesk_mcp.py`)**: Gives Claude Code, Codex, Cursor, and T3 Code direct tools for `colab_*` / `ssh_hosts` compute, `research_overview`, `research_log_run`, `research_query_runs`, `research_idea`, `research_publish_html`, `research_export_latex`, `research_list_papers`, and `research_read_paper_notes`.

---

## Quick Start

### Requirements
- macOS 13.0+ (Apple Silicon recommended)
- Swift 6.2+ / Xcode Command Line Tools
- Python 3.11+

### 1. Build & Launch the Native macOS App
```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --dev --install --run
```
> **Tip for macOS Keychain prompts during local builds**: Create a self-signed Code Signing certificate named `EpochDesk Dev` in Keychain Access (Certificate Assistant → Create a Certificate → Code Signing → Always Trust). `build_macos_app.sh` automatically detects it so rebuilds preserve Keychain access without re-prompting.

### 2. Python SDK & Zero-Code-Change CLI
```bash
pip install -e .

# Zero-code-change wrapper (captures git diff + stdout loss/metrics automatically)
python research_sdk.py wrap --domain llm --idea IDEA-001 -- python train.py

# Or drop-in Python SDK
python -c '
import research_sdk as lab
run = lab.init(project="qwen-grpo", domain="rl", group="grpo_v1", config={"lr": 5e-6})
lab.log({"loss": 0.42, "reward/total": 1.35}, step=100, env_step=12800)
lab.finish(status="keep", summary="Stable KL, +4.6% GSM8K")
'
```
See [`examples/`](examples/) and [`GETTING_STARTED.md`](GETTING_STARTED.md) for four complete paper-reproduction workflows (Attention benchmark, LoRA GSM8K, PPO CartPole, ResNet CIFAR).

### 3. MCP Server for Coding Agents
Add EpochDesk to Claude Code, Codex, or Cursor MCP configuration:
```json
{
  "mcpServers": {
    "epochdesk": {
      "command": "python3",
      "args": ["/path/to/EpochDesk/epochdesk_mcp.py"],
      "env": {
        "EASYCOLAB_RESEARCH_URL": "http://127.0.0.1:8790"
      }
    }
  }
}
```

---

## Roadmap

- **v0.1.0 (Current)**: Dual Compute (Colab + Agentless SSH), Local-First Research Cockpit (4 CS Domains + LaTeX Export + LTTB + `tfevents` import), Offline PDF.js + Vditor Reader, Native Metal `libghostty` Terminal, MCP Server.
- **v0.2.0 (Planned)**: External Research Connectors — Overleaf targeted LaTeX table anchor & `\newcommand` macro sync, Notion Database auto-schema upsert, Feishu/Lark Bitable & Docx weekly report sync.

---

## Testing

```bash
python3 -m unittest discover -s tests -v
```

---

## License & Acknowledgments

Released under the [Apache License 2.0](LICENSE). See [NOTICE](NOTICE) for full attribution.

- Early Colab runtime bridge and studio foundations were inspired by and derived from [wy51ai/easycolab](https://github.com/wy51ai/easycolab) (Apache-2.0).
- Embedded native terminal powered by [Ghostty / libghostty](https://github.com/ghostty-org/ghostty) via [Lakr233/libghostty-spm](https://github.com/Lakr233/libghostty-spm) (MIT).
- Offline paper & Markdown reader powered by [Mozilla PDF.js](https://github.com/mozilla/pdf.js) (Apache-2.0) and [Vditor](https://github.com/Vanessa219/vditor) (MIT).
