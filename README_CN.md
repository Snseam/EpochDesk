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
  <a href="https://github.com/Snseam/EpochDesk/releases/tag/v0.1.3"><img src="https://img.shields.io/badge/release-v0.1.3%20preview-10b981?style=flat-square&labelColor=0f1216" alt="Release v0.1.3 Preview" /></a>
  <a href="https://github.com/Snseam/EpochDesk/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/Snseam/EpochDesk/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0f1216&color=10b981" alt="CI Status" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-334155?style=flat-square&labelColor=0f1216" alt="Apache-2.0 License" /></a>
  <img src="https://img.shields.io/badge/macOS-13%2B%20SwiftUI%20%2B%20Metal-1f2937?style=flat-square&labelColor=0f1216" alt="macOS 13+ SwiftUI + Metal" />
  <img src="https://img.shields.io/badge/python-3.11%2B-059669?style=flat-square&labelColor=0f1216" alt="Python 3.11+" />
</p>

<p>
  <a href="README.md">English</a> · <strong>简体中文</strong>
  &nbsp;|&nbsp;
  <a href="#quick-start">快速开始</a> ·
  <a href="#architecture">系统架构</a> ·
  <a href="#real-research-workflows">真实案例</a> ·
  <a href="#mcp-and-agents">MCP 与 Agent</a> ·
  <a href="#comparison">工具对比</a> ·
  <a href="#known-limitations">已知限制</a> ·
  <a href="GETTING_STARTED_CN.md">30 分钟上手</a>
</p>

</div>

---

<div align="center">
  <img src="docs/assets/screenshot-workbench.png" alt="EpochDesk 原生 macOS 实机截图：左栏 Colab 费用保护与隐私打码、中栏 10-seed PPO 裁剪实验 RL 置信带、右栏原生 Metal libghostty 终端" width="100%" />
  <p><sub>macOS 实机截图：左栏隐私打码后的 Colab 费用保护抽屉、中栏本地驾驶舱 10-seed PPO 裁剪实验 RL 视图、右栏原生 Metal <code>libghostty</code> 终端查看本地明文 SQLite/TSV 账本。</sub></p>
</div>

<div align="center">
  <img src="docs/assets/demo-workbench.gif" alt="EpochDesk macOS 20 秒实机操作演示：RL 置信带、实验账本、仅变项 Diff、实况曲线、模型中心、监控订阅与隧道" width="100%" />
  <p><sub>20 秒实机操作演示（RL 置信带 → 实验账本 → 仅变项 Diff → 实况曲线 → 模型中心 / 监控订阅 / 隧道，基于真实 <code>ppo-clip</code> 数据录制，<a href="docs/assets/demo-workbench.mp4">下载 30fps MP4 原片</a>）。</sub></p>
</div>

---

<a id="quick-start"></a>

## 快速开始

> **环境要求**：**macOS 13.0+**（Universal `arm64 + x86_64`，推荐 Apple Silicon）与 **Python 3.11+**。从源码编译需 **Xcode 26+ / Swift 6.2+**（macOS 13–14 用户请直接下载预编译 Release）。纯本地体验无需任何云账号。

### 1. 30 秒零配置体验（无需 Python、Git 或云账号）

1. 从 [GitHub Releases](https://github.com/Snseam/EpochDesk/releases/tag/v0.1.3) 将 `EpochDesk-v0.1.3-macOS-universal.zip` 和对应的 `.sha256` 文件下载到同一目录。在该目录下运行校验命令：

   ```bash
   shasum -a 256 -c EpochDesk-v0.1.3-macOS-universal.zip.sha256
   ```

2. 校验结果为 `OK` 后，解压并将 `EpochDesk.app` 拖入「应用程序」。此预览版使用临时签名，尚未经 Apple 公证。如果 macOS 阻止首次启动，请仅在确认来源可信后，前往「系统设置 → 隐私与安全性」选择「仍要打开」。

3. 打开 **EpochDesk**，在空白驾驶舱起始页点击 **载入演示数据**，即可立刻体验实时曲线、仅变项 Diff 与学科视图。随时按 `⌘⇧L` 可在 macOS 主界面与内嵌科研驾驶舱之间一键切换中/英文。

### 2. 接入你自己的 `train.py`（零代码主动探测 / CLI 包装器 / SDK）

- **零代码 SSH 主动训练探测（「实况」视图）**：远端 GPU 机器上已经在跑训练任务？在 `⌘2` 连接主机后点击 **立即扫描**（或开启 **自动追踪训练**），EpochDesk 通过只读 `ControlMaster` 发现活跃训练 PID（自动跳过 `vLLM`/`SGLang`/`ComfyUI` 等推理服务），增量解析 TensorBoard `tfevents`、HuggingFace `trainer_state.json`、LLaMA-Factory/TRL `trainer_log.jsonl`、本地 W&B JSONL、CSV、纯文本 `.log` 或 `tmux` 输出——完全不改动远端代码。
- **CLI 包装器或 Python SDK**：

```bash
git clone https://github.com/Snseam/EpochDesk.git && cd EpochDesk
pip install -e .

# 零改代码 CLI 包装器（自动抓取 git.diff 与 stdout 指标）
epochdesk-sdk wrap --domain llm --idea IDEA-001 -- python train.py
```

```python
# 或使用与 wandb 风格兼容的 Python SDK
import research_sdk as lab

run = lab.init(project="qwen-grpo", domain="rl", group="grpo_cosine", config={"lr": 5e-6})
lab.log({"loss": 0.42, "reward/total": 1.35}, step=100, env_step=12800)
lab.finish(status="keep", summary="KL 稳定，GSM8K +4.6%")
```

想无卡跑一条真实训练？执行 `.venv-examples/bin/python examples/ppo_cartpole.py --seed 1 --total-steps 20000`（详见 [`GETTING_STARTED_CN.md`](GETTING_STARTED_CN.md)）。

### 3. 连接远端 GPU 算力（可选）

- **无代理 SSH 集群（`⌘2`）**：自动解析 `~/.ssh/config`（含 `Include`、`ProxyJump`、`IdentityFile`）并通过 OpenSSH `ControlMaster` 复用连接（友好支持 MFA，远端零守护进程）；点击空闲卡即可拼装 `CUDA_VISIBLE_DEVICES`，在「实况」常驻显示 GPU 利用率和显存曲线，以及当前温度、功耗和小时费率，自动探测已在运行的远端训练日志（`live_probe.py`），并支持一键开启 `-R :8790` 让无外网集群回传 SDK 指标。
- **自有 Google Colab（`⌘1`）**：接入你自己的 Colab 账号，提供多账号 CU 余额总览、单次 CU 上限、余额底线熔断与空闲自动休眠。

<details>
<summary><strong>从源码编译（Swift 6.2+）、本地 Keychain 提示与 6 个 CLI 入口</strong></summary>

```bash
# Universal Release 编译安装（目标 macOS 13.0+，编译需 Xcode 26+ / Swift 6.2+）
bash macos_app/build_macos_app.sh --install --run

# 开发者本机架构增量调试编译（跳过打包 zip）
bash macos_app/build_macos_app.sh --dev --install --run

# 产出可分发发布包（ad-hoc 签名 zip + SHA256 + codesign 验签）
bash macos_app/build_macos_app.sh --release
```

- **消除本地增量重编的 Keychain 弹窗**：在「钥匙串访问 → 证书助理 → 创建证书」里建一个名为 `EpochDesk Dev` 的代码签名证书并设为「始终信任」，非 `--release` 构建会自动复用该证书。
- **已安装的 6 个 Python CLI**（`pip install -e .`）：`epochdesk-server`（驾驶舱 HTTP/SSE `:8790`）、`epochdesk-sdk`（包装器与 `tfevents`/CSV/TSV/JSONL 导入）、`epochdesk-ssh`（GPU/环境/隧道探测）、`epochdesk-monitor`（Colab 与多机 SSH 监控）、`epochdesk-mcp`（24 工具 stdio MCP 服务）、`epochdesk-gateway`（本地按需 OpenAI/Anthropic/ComfyUI 代理）。

</details>

---

<a id="architecture"></a>

## 系统架构

全部数据以明文留在你的 Mac 本地硬盘（`SQLite + TSV + Markdown + Git Diff`），通过无代理隧道打通远端 GPU，并经由 stdio MCP 直接暴露给你的 AI 编程 Agent：

```mermaid
flowchart LR
  subgraph Compute["远端算力（零远端守护进程）"]
    SSH["SSH GPU 集群<br/>~/.ssh/config · ControlMaster"]
    Colab["自有 Google Colab<br/>多账号 CU · 费用保护"]
  end

  subgraph Mac["EpochDesk.app（原生 SwiftUI + Metal libghostty）"]
    Cockpit["科研驾驶舱 (:8790)<br/>零代码探测 & LTTB · 4 学科视图 · PDF.js + Vditor"]
    Disk[("本地明文存储<br/>lab.sqlite · results.tsv · git.diff · .md")]
    MCP["epochdesk-mcp<br/>24 工具 stdio JSON-RPC 2.0"]
    Cockpit <--> Disk
    Disk <--> MCP
  end

  Agents["AI 编程 Agent<br/>Claude Code · Codex · Cursor"]

  SSH -- "只读日志探测 · -R :8790 / -L 服务映射" --> Cockpit
  Colab -- "隧道 + 模型中心" --> Cockpit
  MCP <--> Agents
```

<details>
<summary><strong>查看本地工作区目录结构（<code>~/EpochDeskWorkspaces/&lt;project&gt;/</code>）</strong></summary>

```text
~/EpochDeskWorkspaces/<project>/
├── lab.sqlite                           # 实验记录、高频指标、评测矩阵、样本、硬件遥测与告警
├── results.tsv                          # 自动同步的 Git 友好平铺消融账本
├── ideas/IDEA-001.md                    # 纯 Markdown + YAML Front-Matter（与 Obsidian 无缝互通）
├── papers/
│   ├── 2402.03300.pdf                   # 本地 / arXiv 论文 PDF（HTTP 206 Range 分块流）
│   ├── 2402.03300.pdf.annotations.json  # 非破坏性高亮与批注 Sidecar 文件
│   └── 2402.03300.md                    # 联动 Vditor 论文笔记（支持 [p. N] 跳转原文页）
├── reports/flamegraph.html              # 脚本或 Agent 发布的交互式 HTML 报告
└── runs/<run_id>/git.diff               # 实验启动时自动捕获的未提交代码差异
```

可通过环境变量 `EPOCHDESK_RESEARCH_ROOT` 自定义工作区根目录。

</details>

---

<a id="real-research-workflows"></a>

## 真实科研案例与实机画面

仓库 [`examples/`](examples/) 内置四套经典论文复现脚本，均已在 Colab T4 端到端实测通过（四套全跑共约 1.5 CU，详见 [`GETTING_STARTED_CN.md`](GETTING_STARTED_CN.md)）。以下每一张截图均来自这四组真实运行数据：

| ResNet 退化问题 · CV 消融与仅变项 Diff（`resnet-degradation`） | FlashAttention IO · 系统帕累托与 OOM 告警（`attention-io`） |
| :---: | :---: |
| <img src="docs/assets/screenshot-runs-diff.png" alt="ResNet CIFAR-10 实验账本、仅变项超参 Diff 弹窗与 HuggingFace/魔搭模型中心" width="100%" /> | <img src="docs/assets/screenshot-systems-pareto.png" alt="FlashAttention IO 帕累托前沿、扩展曲线、OOM 告警条与监控订阅抽屉" width="100%" /> |
| **He et al. 2016（T4，约 17 分钟）**：完整复现 56 层网络退化（`plain-56` 训练误差 `45.39%` > `plain-20` `11.67%`，`resnet-20` top-1 误差降至 `11.30%`）。同步展示 **HF / 魔搭模型中心**、**仅变项超参 Diff** 与 `booktabs` LaTeX 导出。 | **Dao et al. 2022（T4，约 2 分钟）**：`sdpa_mem_efficient` 在 `seq=16384` 时显存仅 `0.55 GB`（`337 ms`），而 `naive`（4096 占 `4.44 GB`）与 `sdpa_math`（4096 占 `10.04 GB`）在 `seq ≥ 8192` 触发 OOM。同步展示 **机器监控抽屉**。 |

| LoRA 秩消融 · LLM 评测榜单与词级生成 Diff（`lora-gsm8k`） |
| :---: |
| <img src="docs/assets/screenshot-llm-lora-diff.png" alt="LoRA GSM8K LLM 评测榜单、词级生成对比 Diff、人工标注与隧道服务面板" width="100%" /> |
| **Hu et al. 2021（T4，约 17 分钟）**：Qwen2.5-0.5B 在 200 道 GSM8K 测试题上，LoRA `r=8`（`34.0%`）与 `r=16`（`33.5%`）显著超越零样本严格解析基线（`5.5%`；词级 Diff 直接揪出基线缺少 `####` 停止符导致的评测漏算，重算准确率为 `31.0%`）。同步展示 **隧道与本地服务**。 |

而顶部 **首屏主图（`ppo-clip` · Schulman et al. 2017，T4 约 4 分钟或本机 CPU 可跑）** 展示了 10 个 CartPole 随机种子（5 组 `ppo-clip0.2` vs 5 组 `ppo-noclip`）自动聚合为 **Mean ± Std / IQM / 95% CI 阴影置信带**（`476.28 ± 8.59` vs `478.34 ± 24.51`，裁剪后跨 seed 方差收窄近 3 倍）。

### 三栏原生工作台核心特性

- **左栏 Activity Rail 与抽屉（`⌘1–⌘5`）**：**Colab**（多账号 CU + 费用保护 + 本机按需 OpenAI/Anthropic/ComfyUI 代理）、**无代理 SSH**（每卡显存/利用率/PIDs、远端 `Python/CUDA/PyTorch/Triton/vLLM` 库探测、`tmux`/SLURM、`-L`/`-R` 隧道）、**HF & 魔搭模型中心**（量化显存适配 + `vLLM`/`Ollama`/`ComfyUI` 部署）、**隧道与服务**、**机器监控与订阅**（GPU/主机/进程规则 + 通知与 Webhook），以及一键 **录屏隐私打码**。
- **中栏本地科研驾驶舱（完整 `中 / EN` 双语）**：面向已有 SSH 任务的 **零代码主动探测**（`live_probe.py`）+ 常驻 **硬件实况曲线**（GPU 利用率与显存），附当前温度、功耗和小时费率，LTTB 60fps 曲线（5 万+步、EMA、Log-Y、多 X 轴、HTTP `gzip`），纯 Python `tfevents`/CSV/TSV/JSONL 导入器、**Ideas 假设看板**（`@run_id` 双向关联）与 **离线论文阅读器**（`文件树 | PDF.js | Vditor`，HTTP 206 流式加载、非破坏性 Sidecar 高亮、`[p. N]` 跳转引用、KaTeX/Mermaid 与 arXiv 一键抓取）。
- **右栏原生 Metal 终端（`libghostty`）**：内嵌 `GhosttyKit` 硬件加速与完整 Kitty 键盘协议（`Shift+Enter`、真彩色），应对 Claude Code / Codex 大段流式 Diff 零掉帧，支持一键启动 **Claude Code / Codex / 本机 Shell / SSH** 及弹入中栏大屏标签页。

---

<a id="mcp-and-agents"></a>

## MCP 与 AI 编程 Agent 协同

EpochDesk 内置零外部 SDK 依赖的 stdio JSON-RPC 2.0 MCP 服务（`epochdesk_mcp.py`，共 **24 个工具**），接入 **Claude Code**、**Codex**、**Cursor** 或 **T3 Code** 后，你可以直接这样指挥 Agent：

- *“查一下我的 SSH 机器，挑两张最空的卡跑一组 3-seed GRPO 消融，把指标记录到 `qwen-grpo` 工作区。”*
- *“读一下我对 `2402.03300.pdf` 的高亮笔记，对比 `lora-gsm8k` 最近 4 个实验，导出 `booktabs` LaTeX 表格。”*
- *“订阅 Colab A100 有卡提醒并盯住我当前 SSH 的训练进程，把未读告警列给我。”*

```json
{
  "mcpServers": {
    "epochdesk": {
      "command": "python3",
      "args": ["/path/to/EpochDesk/epochdesk_mcp.py"],
      "env": { "EPOCHDESK_RESEARCH_URL": "http://127.0.0.1:8790" }
    }
  }
}
```

<details>
<summary><strong>完整清单：24 个内置 MCP 工具一览</strong></summary>

| 分类 | 工具名称 | Agent 可执行的操作 |
| :--- | :--- | :--- |
| **双引擎算力与 SSH**（10） | `colab_status`, `ssh_hosts`, `colab_accounts`, `colab_wake`, `colab_exec`, `colab_upload`, `colab_download`, `colab_stop_all`, `colab_gateway_info`, `colab_list_models` | 查询 Colab 或 `ssh:<alias>` 显卡状态、带费用保护唤醒 VM、指定 `cuda_devices`/`conda_env`/`tmux` 执行远端命令、传文件与一键停机止损。 |
| **机器监控与订阅**（3） | `monitor_status`, `monitor_subscribe`, `monitor_alerts` | 查询已订阅 Colab GPU/实例与多台 SSH 快照，管理 GPU/主机/进程订阅，并查看或确认监控告警。 |
| **科研驾驶舱**（6） | `research_overview`, `research_log_run`, `research_query_runs`, `research_idea`, `research_publish_html`, `research_export_latex` | 查询实验记录、写入指标与状态、维护假设看板、推送自定义 HTML 图表到中栏标签页、生成 `booktabs` LaTeX 表格。 |
| **论文阅读器**（2） | `research_list_papers`, `research_read_paper_notes` | 检索本地论文库并读取用户的 Markdown 笔记与 PDF 划词高亮，辅助复现。 |
| **结果同步 · Experimental**（3） | `research_sync_list`, `research_sync_preview`, `research_sync_push` | *实验性（仅离线 mock 与 bare-repo 测试，尚未在真实平台 API 联调）*：列出同步绑定、预览只读差异并单向推送至 Overleaf、飞书多维表格或 Notion。 |

</details>

---

<a id="comparison"></a>

## 工具对比

EpochDesk 面向**使用 macOS 的个人 ML/CS 研究者与本地优先小课题组**，把算力、遥测、论文与 AI Agent 整合进一个轻量原生窗口——而非面向大型企业的多租户云端 MLOps 平台。

| 核心能力 | **EpochDesk** | Weights & Biases | Trackio / Aim | Termius | VS Code |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **100% 本地优先（`SQLite + Markdown + TSV`）** | ✅ | ❌ SaaS | ✅ | ❌ | 部分 |
| **无代理 SSH 多卡选卡 + 零代码日志探测 + `tmux`/SLURM** | ✅ | ❌ | ❌ | 基础 SSH | 需插件 |
| **自有 Colab 费用保护 + 多账号 CU + HF/魔搭模型中心** | ✅ | ❌ | ❌ | ❌ | 官方插件 |
| **4 大 CS 学科视图（LLM Diff / CV 卷帘 / RL 置信带 / Sys 帕累托）** | ✅ | 部分 | 部分 | ❌ | ❌ |
| **仅变项超参 Diff + `git.diff` 快照 + `booktabs` LaTeX 导出** | ✅ | 部分 | 部分 | ❌ | ❌ |
| **离线 PDF.js 高亮批注 + 联动 Vditor 笔记 + arXiv 一键抓取** | ✅ | ❌ | ❌ | ❌ | 需插件 |
| **原生 Metal `libghostty` 终端 + 24 工具统一 MCP 服务** | ✅ | ❌ | 仅 CLI | 自绘/JS | xterm.js |
| **团队云端协作与多用户权限管理（RBAC）** | ❌ 仅个人本地优先 | ✅ | 需自建服务 | ✅ | 依赖 Git/云 |
| **Linux / Windows 原生支持** | ❌ 仅 macOS 原生 | ✅ 网页端 | ✅ | ✅ | ✅ |

---

<a id="known-limitations"></a>

## 已知限制（v0.1 技术预览）

- **macOS 签名与公证**：v0.1.x 预编译包采用 ad-hoc 签名（`codesign --sign -`），尚未经 Apple Developer ID 公证。
- **结果同步仍属实验性（Experimental）**：Overleaf / 飞书多维表格 / Notion 同步（`research_sync.py`、`research_sync_*` MCP 工具）已通过 49 项离线单测与本地 bare-repo 验证，但**尚未在真实第三方平台 API 环境完成端到端联调**，推送前请务必核对预览差异。
- **驾驶舱网页端语言**：原生 macOS SwiftUI 外壳（`⌘⇧L`）与内嵌科研驾驶舱网页端（`research_ui/`，另附浏览器 `EN / 中` 切换与 `?lang=en|zh`）自 `v0.1.2` 起均支持中英双语。
- **零代码 SSH 主动探测适用范围**：`live_probe.py` 依赖远端 Linux 的 `/proc/<pid>` 与 `nvidia-smi`（复用已建立的 `ControlMaster` 连接）；非 NVIDIA 或非 Linux 远端主机不会自动发现，但仍可在「实况」面板手动指定远端日志文件、目录或 `tmux` 目标。
- **RL IQM 样本数门槛（`n < 4`）**：四分位截尾均值需至少 4 个样本；样本数 `< 4` 时会自动退回算术均值，并在接口（`iqm_fallback: true`）与界面显式标注。
- **Colab CLI 单次 `exec` 延迟**：`colab_bridge.py exec` 每次均为无状态冷连接（通常数秒至十余秒），高频交互建议使用内嵌终端或 SSH `ControlMaster`。
- **源码编译与集群覆盖范围**：源码编译需 Xcode 26+ / Swift 6.2+；SSH 目前主要在单节点 GPU 机器上实测，大规模多节点 SLURM/ProxyJump/MFA 压测计划在 v0.2 补齐。

---

<a id="roadmap"></a>

## 路线图

- [x] **v0.1.0** — 双引擎算力（自有 Colab + 无代理 SSH）、本地优先科研驾驶舱（4 大 CS 视图、仅变项 Diff、`booktabs` LaTeX、LTTB、`tfevents` 导入）、离线 PDF.js + Vditor 阅读器、Metal `libghostty` 终端、初代 18 工具 MCP。
- [x] **v0.1.1** — Activity Rail（`⌘1–⌘5`）、HF/魔搭模型中心、远端环境探测器、机器监控与订阅（**24 工具 MCP**）、点阵收敛 E 品牌、Experimental 离线验证结果同步、RL IQM `n < 4` 透明退回提示、Universal macOS 发布包与 GitHub CI。
- [x] **v0.1.2** — 零代码 SSH 主动训练探测（`live_probe.py`，6 类增量日志解析器）与常驻硬件实况曲线（GPU 利用率和显存），附当前温度、功耗和小时费率、科研驾驶舱完整中英双语（与 macOS `⌘⇧L` 联动）、约 3× SQLite/LTTB/IQM + HTTP `gzip` 与 20 ms MCP 冷启动性能优化、原生账号栏邮箱打码，以及 Universal macOS 预发布包。
- [x] **v0.1.3（当前技术预览）** — 修复 SSH 探测死锁和大日志同步停滞，按设备区分硬件曲线，减少敏感信息留存，切换语言时保留草稿，并修正单时间点的 95% 置信区间。
- [ ] **v0.2.0** — Overleaf / 飞书 / Notion 真实平台 API 端到端联调、低延迟 `colab_exec` 长连接会话复用、多节点 SSH/SLURM 压测、Apple Developer ID 公证。

---

## 开发测试、协议与致谢

欢迎通过 [Issues](https://github.com/Snseam/EpochDesk/issues) 或 PR 参与共建，详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)、[`SECURITY.md`](SECURITY.md) 与 [`CHANGELOG.md`](CHANGELOG.md)。

<details>
<summary><strong>本地运行测试、代码检查、JS 语法校验与 SwiftPM 编译</strong></summary>

```bash
python3 -m py_compile research_server.py research_sync.py live_probe.py research_sdk.py ssh_bridge.py colab_bridge.py machine_monitor.py model_hub.py local_gateway.py epochdesk_mcp.py runtime_auth.py
python3 -m unittest discover -s tests -v
pytest -v tests/test_research_cockpit.py tests/test_ssh_bridge.py tests/test_machine_monitor.py tests/test_live_probe.py
node --test tests/research_ui.test.js
ruff check tests/test_reader_api.py tests/test_research_sync.py tests/test_machine_monitor.py tests/test_live_probe.py epochdesk_mcp.py research_sync.py machine_monitor.py model_hub.py live_probe.py
for f in research_ui/*.js; do node --check "$f"; done
swift build --package-path macos_app
```

</details>

基于 [Apache License 2.0](LICENSE) 开源（完整第三方组件声明见 [NOTICE](NOTICE)）。

- 早期 Colab 运行时桥接与工作台原型受启发并衍生自 [wy51ai/easycolab](https://github.com/wy51ai/easycolab)（Apache-2.0）。
- 内嵌原生 Metal 终端基于 [Ghostty / libghostty](https://github.com/ghostty-org/ghostty) 与 [Lakr233/libghostty-spm](https://github.com/Lakr233/libghostty-spm)（MIT）。
- 离线论文阅读与 Markdown 笔记引擎基于 [Mozilla PDF.js](https://github.com/mozilla/pdf.js)（Apache-2.0）与 [Vditor](https://github.com/Vanessa219/vditor)（MIT）。

<p align="right">(<a href="#readme-top">↑ 返回顶部</a>)</p>
