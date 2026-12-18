# EpochDesk

**面向 CS / AI 科研人员的本地优先 macOS 原生科研工作台。**

[![License](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Platform](https://img.shields.io/badge/macOS-13%2B%20SwiftUI%20%2B%20Metal-black.svg)](#快速开始)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](#python-sdk-与命令行接入)
[![MCP](https://img.shields.io/badge/MCP-Claude%20Code%20%7C%20Codex-10b981.svg)](#mcp-服务配置)

[English](README.md) | [简体中文](README_CN.md) | [快速上手指南](GETTING_STARTED.md)

> **EpochDesk** 是一款开源、**本地优先（Local-First）的 macOS 原生科研工作台**，在一个桌面窗口中打通 **Google Colab 与无 Agent SSH 多卡 GPU 集群**、**SQLite 实验台账与论文 LaTeX 消融导出**、**离线 PDF.js + Vditor 论文精读与笔记**、**内嵌 Metal 加速 `libghostty` 终端（直跑 Claude Code / Codex）** 以及 **MCP Server**——不依赖云端 SaaS，不在远端机器装守护进程，所有数据以可读文件沉淀在你自己的硬盘里。

---

## 核心架构

```text
┌───────────────────┬──────────────────────────────────────────┬──────────────────────┐
│ 左栏：异构算力     │ 中栏：本地科研驾驶舱 (WKWebView)          │ 右栏：Agent 与日志    │
│                   │                                          │                      │
│ [Colab | SSH]     │ • 实况：LTTB 降采样、EMA 平滑、GPU/CU 监控 │ [终端 | 日志]        │
│ • 多账号 CU 看板   │ • 实验：差异超参 Diff、git.diff、LaTeX 导出│ • 原生 libghostty    │
│   远端费用保护     │ • 假设：4 列看板 + Vditor 公式/Mermaid    │   Metal GPU 加速终端 │
│ • 无 Agent SSH    │ • 文献：PDF.js + Vditor 分屏精读与高亮    │ • 一键拉起 Claude /  │
│   读 ~/.ssh/config│ • 四方向视图：LLM · CV · RL · Systems     │   Codex / SSH 主机   │
│ • 多卡选卡 & tmux │ • 多标签挂载 TensorBoard / Jupyter /      │ • 内置 MCP Server    │
│ • 双向 -L/-R 隧道 │   Marimo / Rerun / 自定义 HTML 报告       │   (stdio JSON-RPC)   │
└───────────────────┴──────────────────────────────────────────┴──────────────────────┘
```

---

## 核心特性

1. **双算力引擎（Colab + 无 Agent SSH 远程机器）**
   - **SSH 模式（`ssh_bridge.py`）**：自动解析 `~/.ssh/config`（含 `Include` / `ProxyJump`），基于 `ControlMaster` 复用连接（对校园网跳板机 MFA 友好）；逐卡显示多 GPU 显存/利用率/温度与占用人，点击空闲卡即设 `CUDA_VISIBLE_DEVICES`；内置 `tmux` / `SLURM` / `conda` 感知与双向端口转发（`-L` 挂载 TensorBoard/Jupyter/Marimo/Rerun，`-R 8790` 让无外网内网集群实时回传训练曲线）。
   - **Colab 模式（`colab_bridge.py`）**：多账号 CU 余额看板、GPU 缺货自动回退队列、本地+远端双保险 Cost Guard 与余额底线保护、以及 Zero-GPU-Idle 本地 OpenAI/Anthropic/ComfyUI 网关。
2. **Local-First 科研驾驶舱（`research_server.py` + `research_ui/`）**
   - 本地目录即课题工作区（`lab.sqlite` + 自动同步 `results.tsv` + `ideas/*.md` + `artifacts/`），天然兼容 Git 与 Obsidian。
   - **消融实验利器**：自动捕获 `git commit` 与 `git.diff`，勾选多个 Run 仅高亮**存在差异的超参**，一键导出 Overleaf 可编译的 **`booktabs` LaTeX 表格**（自动 `\textbf{}` 加粗最优、`\underline{}` 标次优）。
   - **四大方向专属面板**：LLM（Eval 矩阵 + 词级并排 Diff）、CV/多模态（样本网格 + 卷帘对比 + 曲线联动）、RL（多 Seed Mean±Std/IQM/95% CI 阴影带 + Reward 拆解）、Systems（Pareto 前沿散点图 + P50/P95/P99 + 火焰图直嵌）。
   - 支持 TensorBoard `tfevents`、CSV、TSV、JSONL 历史日志导入。
3. **离线 PDF & Markdown 论文精读器（`PDF.js` + `Vditor`）**
   - 文件树 | PDF | 同名 Markdown 笔记三栏分屏，支持 HTTP `Range / 206` 大 PDF 秒开。
   - 划词高亮存为非破坏外置 `papers/<id>.pdf.annotations.json`，划词引用自动生成带页码锚点的 Markdown 链接（点击跳回对应页），支持 `base_mtime` 冲突检测（`409`）与 arXiv 一键下载入库。
4. **原生 Metal `libghostty` 终端 + 统一 MCP 闭环**
   - 内嵌原生 Metal 加速 `GhosttyTerminal`，完整支持 Kitty 键盘协议（Claude Code `Shift+Enter` 换行、高刷 Diff 零卡顿），支持右侧栏常驻或弹出至中间全屏标签页。
   - 内置 `epochdesk_mcp.py`，让 Claude Code / Codex 直接调用算力执行、写入实验台账、发布 HTML 分析报告、导出 LaTeX 表格和读取论文笔记。

---

## 快速开始

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --dev --install --run
```

> **开发签名小贴士**：在系统「钥匙串访问 → 证书助理」建一张名为 `EpochDesk Dev` 的自签名代码签名证书并设为「代码签名：始终信任」，构建脚本会自动识别并签名，避免每次重编译反复弹钥匙串授权框。

### Python SDK 与命令行接入

```bash
pip install -e .

# 零改代码包裹任意训练脚本（自动捕获 git diff 与 stdout 曲线）
python research_sdk.py wrap --domain llm --idea IDEA-001 -- python train.py
```

更多端到端论文复现案例请见 [`examples/`](examples/) 与 [`GETTING_STARTED.md`](GETTING_STARTED.md)。

### MCP 服务配置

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

## 路线图

- **v0.1.0（当前版本）**：Colab + 无 Agent SSH 双算力、Local-First 四方向科研驾驶舱、离线 PDF.js + Vditor 阅读器、原生 Metal `libghostty` 终端、MCP Server。
- **v0.2.0（规划中）**：外链同步引擎——Overleaf 特定 LaTeX 表格锚点与正文 `\newcommand` 宏变量同步、Notion Database 自动匹配 Upsert、飞书多维表格与周报云文档同步。

---

## 协议与致谢

本项目采用 [Apache License 2.0](LICENSE) 开源协议，详见 [NOTICE](NOTICE)。

- 早期 Google Colab 运行时桥接与基础框架源自 [wy51ai/easycolab](https://github.com/wy51ai/easycolab)（Apache-2.0），在此致谢原作者。
- 原生嵌入式终端基于 [Ghostty / libghostty](https://github.com/ghostty-org/ghostty)（[Lakr233/libghostty-spm](https://github.com/Lakr233/libghostty-spm)，MIT）。
- 离线阅读器集成 [Mozilla PDF.js](https://github.com/mozilla/pdf.js)（Apache-2.0）与 [Vditor](https://github.com/Vanessa219/vditor)（MIT）。
