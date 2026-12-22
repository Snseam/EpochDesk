<a id="readme-top"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg" />
  <img src="docs/assets/banner-dark.svg" alt="EpochDesk — 本地优先原生 macOS AI / CS 科研工作台" width="100%" />
</picture>

<p>
  <strong>一个原生 macOS 窗口，打通远程 GPU 算力、本地实验追踪、论文精读笔记与 AI 编程 Agent。</strong><br />
  零云端 SaaS 绑定 · 零远端守护进程 · 全部实验数据以 SQLite、Markdown、TSV 与 Git Diff 明文留在本地磁盘。
</p>

<p>
  <a href="https://github.com/Snseam/EpochDesk/releases/tag/v0.1.0"><img src="https://img.shields.io/badge/release-v0.1.0-10b981?style=flat-square&labelColor=0f1216" alt="Release v0.1.0" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-334155?style=flat-square&labelColor=0f1216" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/macOS-13%2B%20SwiftUI%20%2B%20Metal-1f2937?style=flat-square&labelColor=0f1216" alt="macOS 13+ SwiftUI + Metal" />
  <img src="https://img.shields.io/badge/python-3.11%2B-059669?style=flat-square&labelColor=0f1216" alt="Python 3.11+" />
</p>

<p>
  <a href="#quick-start">快速开始</a> ·
  <a href="#workbench-overview">工作台总览</a> ·
  <a href="#why-epochdesk">工具对比</a> ·
  <a href="#core-capabilities">核心能力</a> ·
  <a href="#mcp-and-agents">MCP 与 Agent</a> ·
  <a href="#roadmap">路线图</a> ·
  <a href="GETTING_STARTED.md">30 分钟上手</a> ·
  <a href="README.md">English</a>
</p>

</div>

---

<a id="quick-start"></a>

## 快速开始

环境要求：**macOS 13.0+**（推荐 Apple Silicon）、**Xcode Command Line Tools**（Swift 6.2+）、**Python 3.11+**。

### 1. 编译并启动原生 macOS App

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --dev --install --run
```

### 2. 零侵入接入任意训练脚本（CLI 包装器或 Python SDK）

```bash
pip install -e .

# 零改代码包装器（自动抓取 git diff 与 stdout 里的 loss / 指标）
epochdesk-sdk wrap --domain llm --idea IDEA-001 -- python train.py
```

```python
# 或使用与 wandb 风格兼容的 Python SDK
import research_sdk as lab

run = lab.init(project="qwen-grpo", domain="rl", group="grpo_cosine", config={"lr": 5e-6})
lab.log({"loss": 0.42, "reward/total": 1.35}, step=100, env_step=12800)
lab.finish(status="keep", summary="KL 稳定，GSM8K +4.6%")
```

<details>
<summary><strong>本地开发提示：消除重复编译时的 macOS 钥匙串弹窗 + 全部 CLI 入口</strong></summary>

- **消除本地增量编译的 Keychain 弹窗**：打开「钥匙串访问 → 证书助理 → 创建证书」，名称填 `EpochDesk Dev`，证书类型选「代码签名」，创建后设为「始终信任」。`build_macos_app.sh` 会自动识别并复用该证书签名，避免每次编译重新授权。
- **`pip install -e .` 提供的命令行工具**：
  - `epochdesk-server` — 启动本地 HTTP + SSE 科研驾驶舱服务（默认 `127.0.0.1:8790`）
  - `epochdesk-sdk` — 零改代码实验包装器与 `tfevents` / CSV / TSV / JSONL 导入工具
  - `epochdesk-ssh` — 无代理 SSH GPU 状态与隧道检查工具
  - `epochdesk-mcp` — 面向 Claude Code / Codex / Cursor 的 stdio MCP 服务
  - `epochdesk-gateway` — 本机按需唤醒 OpenAI / Anthropic / ComfyUI 网关

</details>

---

<a id="workbench-overview"></a>

## 工作台总览

<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workbench-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/workbench-light.svg" />
    <img src="docs/assets/workbench-dark.svg" alt="EpochDesk 三栏原生 macOS 工作台：左栏双引擎算力、中栏科研驾驶舱与 PDF/Vditor 阅读器、右栏 Metal Ghostty 终端" width="100%" />
  </picture>
</div>

| 左栏 · 双引擎算力控制 | 中栏 · 本地优先科研驾驶舱 | 右栏 · Agent 终端与日志 |
| :--- | :--- | :--- |
| 在 **无代理 SSH 集群**（`~/.ssh/config` + `ControlMaster`）与 **Google Colab**（多账号 CU + 费用保护）间一键切换 | **实时曲线**（LTTB 60fps）、**消融 Diff 与 LaTeX 导出**、**Idea 看板**、**PDF.js + Vditor 论文阅读器**、**4 大 CS 学科视图** | 原生 **`libghostty`** Metal GPU 终端，一键打开 **Claude Code / Codex / SSH**，支持弹入中栏大屏 |

---

<a id="why-epochdesk"></a>

## 为什么做 EpochDesk？

做 ML 与 CS 研究时，一次实验往往被割裂在五个互不相通的工具里：SSH 终端连实验室 GPU、浏览器标签管 Google Colab、SaaS 面板看 Loss 曲线、PDF 阅读器 + Obsidian 记论文笔记、再开一个终端跑 Claude Code 或 Codex。

**EpochDesk 把整条科研闭环收拢进一个原生 SwiftUI + Metal 窗口**，同时把每一份数据以明文文件（`SQLite + Markdown + TSV + Git Diff`）存在你自己的硬盘上，人眼和 AI Agent 都能直接读写。

| 核心能力 | **EpochDesk** | Weights & Biases | Trackio / Aim | Termius | VS Code |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **100% 本地优先（`SQLite + Markdown + TSV`）** | ✅ | ❌ SaaS | ✅ | ❌ | 部分 |
| **无代理 SSH 多卡选卡（`CUDA_VISIBLE_DEVICES`）+ `tmux`/SLURM** | ✅ | ❌ | ❌ | 基础 SSH | 需插件 |
| **Google Colab 缺货回退 + 远端费用保护 + 多账号 CU** | ✅ | ❌ | ❌ | ❌ | 官方插件 |
| **4 大 CS 学科专精视图（LLM / CV / RL 多 Seed 置信带 / Sys 帕累托）** | ✅ | 部分 | 部分 | ❌ | ❌ |
| **仅变项超参 Diff + `git.diff` 快照 + `booktabs` LaTeX 导出** | ✅ | 部分 | 部分 | ❌ | ❌ |
| **离线 PDF.js 高亮批注 + 联动 Vditor 笔记 + arXiv 一键下载** | ✅ | ❌ | ❌ | ❌ | 需插件 |
| **原生 Metal `libghostty` 终端（适配 Claude Code / Codex）** | ✅ | ❌ | ❌ | 自绘/JS | xterm.js |
| **统一 MCP 服务（算力 + 实验账本 + 论文笔记）** | ✅ | ❌ | 仅 CLI | ❌ | 需单独配 |

---

<a id="core-capabilities"></a>

## 核心能力

### 1. 双引擎算力控制（`无代理 SSH` + `Google Colab`）
- **无代理 SSH 集群（`ssh_bridge.py`）**：自动解析 `~/.ssh/config`（含 `Include`、`ProxyJump`、`IdentityFile`），通过 OpenSSH `ControlMaster` 复用连接（约 30ms 轮询，友好支持双因素认证，无需在远端装任何守护进程）。直观展示每张 GPU 显存、利用率、温度、功耗与占用者，点击空闲卡自动拼装 `CUDA_VISIBLE_DEVICES`；内建 `tmux` / `SLURM` / `conda` 透视与双向隧道（`-L` 嵌入 TensorBoard/Jupyter/Marimo/Rerun，`-R 8790` 让无外网集群也能实时回传指标）。
- **Google Colab 算力（`colab_bridge.py`）**：多账号统一 CU 余额面板、GPU 缺货自动回退队列（`G4 → A100 → L4`）、本地+远端双保险费用保护（单次 CU 上限、余额底线熔断、空闲自动释放）以及零空烧本地 OpenAI/Anthropic/ComfyUI 网关（`local_gateway.py`）。

### 2. 本地优先科研驾驶舱（`research_server.py` + `research_ui/`）
- **实时遥测与高精度曲线**：LTTB 降采样（5 万+步 60fps 流畅缩放）、EMA 平滑、Log-Y、多 X 轴切换（`step` / `epoch` / `env_step` / `wall_time` / `cu_spent`）、OOM/NaN/崩溃告警与 GPU/IO 瓶颈提示。
- **消融实验账本与论文级导出**：自动同步 Git 友好的 `results.tsv`，自动记录 `git commit` 与 `git.diff`，以 `baseline / keep / discard / crash` 保留负结果；提供**仅变项超参 Diff**与**一键 `booktabs` LaTeX 表格导出**（自动 `\textbf` 标最优、`\underline` 标次优）。
- **4 大 CS 学科专精视图**：
  - **LLM**：基准评测矩阵（相对 baseline 自动标 `+Δ / -Δ`）+ 词级生成对比 Diff。
  - **CV / 多模态**：跨步采样网格 + 交互式卷帘对比（Before/After Slider）+ 曲线与样本联动。
  - **RL**：自动多随机种子聚合（**Mean ± Std / IQM / 95% CI 阴影置信带**）+ Reward 分项拆解。
  - **Systems**：自动计算**帕累托前沿（Pareto Frontier）**、P50/P95/P99 延迟对比、软硬件指纹 Diff 与内嵌 Flamegraph HTML 报告。
- **零依赖导入器**：纯 Python 解析 TensorBoard `tfevents`（无需安装 TensorFlow）、CSV、TSV 与 JSONL 日志。

### 3. 离线 PDF 与 Markdown 论文阅读器（`PDF.js` + `Vditor`）
- 三栏联动 **文件树 | PDF.js | Vditor**（Typora 风格即时渲染，完整支持 KaTeX 数学公式与 Mermaid 图表）。
- 支持大体积 PDF 的 HTTP `206 Partial Content` 分块流式加载、**无损 Sidecar 批注文件**（`papers/<id>.pdf.annotations.json`）、划词高亮、带页码锚点的 Markdown 引用（`[p. 7](paper.pdf#page=7)`）、并发编辑乐观锁冲突保护（`409`），以及一键拉取 arXiv 论文 PDF 与笔记骨架。
- **Ideas** 假设看板与实验笔记本同样由 Vditor 驱动，支持 `@run_id` 与实验记录双向跳转。

### 4. 原生 Metal 终端（`libghostty`）与统一 MCP 服务
- 通过 SwiftPM 内嵌 **`libghostty` (`GhosttyKit`)**，Metal GPU 硬件加速与完整 Kitty 键盘协议（`Shift+Enter`、真彩色），在 Claude Code / Codex 大段流式输出 diff 时依旧丝滑。
- 支持停靠右侧或弹入中栏大屏标签页；一键启动 **Claude Code**、**Codex**、**本地 Shell** 或 **当前 SSH 节点**。

<details>
<summary><strong>查看本地工作区目录结构（<code>~/EpochDeskWorkspaces/&lt;project&gt;/</code>）</strong></summary>

```text
~/EpochDeskWorkspaces/<project>/
├── lab.sqlite                        # 实验记录、高频指标、评测矩阵、多模态样本、硬件遥测与告警
├── results.tsv                       # 自动同步的 Git 友好平铺实验账本
├── ideas/
│   └── IDEA-001.md                   # 纯 Markdown + YAML Front-Matter（与 Obsidian 无缝互通）
├── papers/
│   ├── 2402.03300.pdf                # 本地 / arXiv 论文 PDF（支持 HTTP 206 Range 分块流）
│   ├── 2402.03300.pdf.annotations.json  # 非破坏性高亮与批注 Sidecar 文件
│   └── 2402.03300.md                 # 联动 Vditor 论文笔记（支持 [p. N] 跳转原文页）
├── reports/
│   └── flamegraph.html               # 脚本或 Agent 发布的交互式 HTML 报告
└── runs/
    └── <run_id>/
        ├── git.diff                  # 实验启动时自动捕获的未提交代码差异
        └── artifacts/                # 媒体样本与产物元信息
```

可通过环境变量 `EPOCHDESK_RESEARCH_ROOT` 自定义工作区根目录。

</details>

---

<a id="mcp-and-agents"></a>

## MCP 与 AI 编程 Agent 协同

EpochDesk 内置零外部 SDK 依赖的 stdio JSON-RPC 2.0 MCP 服务（`epochdesk_mcp.py`，共 24 个工具），让 **Claude Code**、**Codex**、**Cursor**、**T3 Code** 能直接查看 GPU、订阅机器监控告警、提交远端训练、查询历史消融、读取你的论文笔记与高亮、发布交互式 HTML 报告、导出 LaTeX 表格并单向同步实验结果。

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
<summary><strong>完整清单：24 个内置 MCP 工具一览</strong></summary>

| 分类 | 工具名称 | Agent 可执行的操作 |
| :--- | :--- | :--- |
| **双引擎算力与 SSH**（10） | `colab_status`, `ssh_hosts`, `colab_accounts`, `colab_wake`, `colab_exec`, `colab_upload`, `colab_download`, `colab_stop_all`, `colab_gateway_info`, `colab_list_models` | 查询 Colab 或 `ssh:<alias>` 显卡状态、带费用保护唤醒 VM、指定 `cuda_devices`/`conda_env`/`tmux` 执行远端命令、传输文件、一键停机止损。 |
| **机器监控与订阅**（3） | `monitor_status`, `monitor_subscribe`, `monitor_alerts` | 查询已订阅 Colab GPU/实例与多台 SSH 节点快照，订阅/取消订阅 GPU、SSH 主机或 GPU 进程，并查看或确认监控告警。 |
| **科研驾驶舱**（6） | `research_overview`, `research_log_run`, `research_query_runs`, `research_idea`, `research_publish_html`, `research_export_latex` | 查询工作区与实验记录、写入指标与状态、维护假设看板、推送自定义 HTML 图表到中栏标签页、生成 `booktabs` LaTeX 表格。 |
| **论文阅读器**（2） | `research_list_papers`, `research_read_paper_notes` | 检索本地论文库并读取用户的 Markdown 笔记与 PDF 划词高亮，辅助复现实验。 |
| **结果同步**（3） | `research_sync_list`, `research_sync_preview`, `research_sync_push` | 列出工作区同步绑定、只读预览差异，并将结果单向推送至 Overleaf、飞书多维表格或 Notion。 |

</details>

---

## 内置论文复现示例

仓库 [`examples/`](examples/) 自带四个已在 Colab T4 端到端实测通过的经典论文复现脚本（四套全跑约 1.5 CU，详见 [`GETTING_STARTED.md`](GETTING_STARTED.md)）：

<details>
<summary><strong>展开查看 4 个复现案例（PPO / FlashAttention / ResNet / LoRA）</strong></summary>

| 案例名 | 复现论文 | 驾驶舱工作区 | T4 耗时 | 核心演示能力 |
| :--- | :--- | :--- | :--- | :--- |
| `ppo` | Schulman et al. 2017 — PPO 裁剪目标 | `ppo-clip` | 约 4 分钟 | RL 多随机种子 Mean ± CI 置信带（5 seeds 对比） |
| `attention` | Dao et al. 2022 — FlashAttention IO 开销 | `attention-io` | 约 2 分钟 | Systems 帕累托与显存 OOM 对比（序列 512–16384） |
| `resnet` | He et al. 2016 — ResNet 退化问题 | `resnet-degradation` | 约 17 分钟 | CV 20 / 56 层 Plain 与 ResNet CIFAR-10 曲线对比 |
| `lora` | Hu et al. 2021 — LoRA 秩的影响 | `lora-gsm8k` | 约 17 分钟 | LLM Qwen2.5-0.5B GSM8K 评测矩阵与词级 Diff（零样本 / `r=8` / `r=16`） |

</details>

---

<a id="roadmap"></a>

## 路线图

- [x] **v0.1.0** — 双引擎算力（Colab + 无代理 SSH）、本地优先科研驾驶舱（4 大 CS 学科视图、仅变项 Diff、`booktabs` LaTeX 导出、LTTB、`tfevents` 导入）、离线 PDF.js + Vditor 论文阅读器、原生 Metal `libghostty` 终端、18 工具 MCP 服务。
- [ ] **v0.2.0** — 外部科研文档同步连接器：Overleaf 锚点表格与 `\newcommand` 宏定向同步、Notion Database 自动建列 Upsert、飞书多维表格与周报文档同步。

---

## 开发测试与参与贡献

欢迎提交 [Issue](https://github.com/Snseam/EpochDesk/issues) 或 Pull Request，一起完善本地优先 AI/CS 科研工具链。

<details>
<summary><strong>本地运行单测、代码检查与 Swift 编译</strong></summary>

```bash
# Python 单测与 API 测试
python3 -m unittest discover -s tests -v
pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py

# 代码检查
ruff check tests/test_reader_api.py epochdesk_mcp.py

# 原生 macOS SwiftPM 编译
swift build --package-path macos_app
```

</details>

---

## 开源协议与致谢

本项目基于 [Apache License 2.0](LICENSE) 开源，完整第三方组件声明见 [NOTICE](NOTICE)。

- 早期 Colab 运行时桥接与工作台原型受启发并衍生自 [wy51ai/easycolab](https://github.com/wy51ai/easycolab)（Apache-2.0）。
- 内嵌原生 Metal 终端基于 [Ghostty / libghostty](https://github.com/ghostty-org/ghostty) 与 [Lakr233/libghostty-spm](https://github.com/Lakr233/libghostty-spm)（MIT）。
- 离线论文阅读与 Markdown 笔记引擎基于 [Mozilla PDF.js](https://github.com/mozilla/pdf.js)（Apache-2.0）与 [Vditor](https://github.com/Vanessa219/vditor)（MIT）。

<p align="right">(<a href="#readme-top">↑ 返回顶部</a>)</p>
