# EpochDesk 上手指南

> [English Guide (`GETTING_STARTED.md`)](GETTING_STARTED.md) · [中文 README (`README_CN.md`)](README_CN.md)

EpochDesk 既可以在本机零依赖试用（纯 CPU 跑 PPO 案例），也支持接入你自己的 **SSH GPU 集群** 或有 CU 额度的 **Google Colab** 账号，训练指标实时回到本机科研驾驶舱（`http://127.0.0.1:8790`）。这份指南用仓库自带的四个论文复现案例，带你从安装到看到第一组实验结果，大约 30 分钟。

四个案例都在 Colab T4 上实测跑通过，脚本在 [`examples/`](examples/)：

| 命令里的名字 | 复现的论文                          | 驾驶舱工作区         | T4 上耗时                             | 验证什么                                                |
| ------------ | ----------------------------------- | -------------------- | ------------------------------------- | ------------------------------------------------------- |
| `ppo`        | Schulman 2017，PPO 裁剪目标         | `ppo-clip`           | 约 4 分钟（10 个 run 并行，只用 CPU） | 裁剪对比不裁剪，各 5 个 seed                            |
| `attention`  | Dao 2022，FlashAttention 的 IO 开销 | `attention-io`       | 约 2 分钟                             | naive、SDPA math、SDPA mem-efficient，序列 512 到 16384 |
| `resnet`     | He 2016，ResNet 退化问题            | `resnet-degradation` | 约 17 分钟（4 个 run 并行）           | CIFAR-10 上 plain 和 resnet 各 20 / 56 层               |
| `lora`       | Hu 2021，LoRA 秩的影响              | `lora-gsm8k`         | 约 17 分钟（3 个 run 依次跑）         | Qwen2.5-0.5B 在 GSM8K 上：零样本、r=8、r=16             |

四个全跑约 40 分钟。T4 每小时约 2.2 CU，合计约 1.5 CU。第一次建议先跑 `ppo`（支持本机纯 CPU 2 分钟体验）或 `attention`。

## 1. 安装

预编译 App 需要 **macOS 13.0+**（Universal 二进制，支持 Apple Silicon 与 Intel，推荐 Apple Silicon）。若计划运行 Colab 示例，需要一个有 CU 额度的 Google Colab 账号（Pro、Pro+ 等）；如使用自有 GPU 服务器则只需配置 `~/.ssh/config`。

**方式 A：直接下载预编译 App（推荐）**

1. 从 [GitHub Releases](https://github.com/Snseam/EpochDesk/releases/tag/v0.1.3) 将 `EpochDesk-v0.1.3-macOS-universal.zip` 和对应的 `.sha256` 文件下载到同一目录。在该目录下运行校验命令：

   ```bash
   shasum -a 256 -c EpochDesk-v0.1.3-macOS-universal.zip.sha256
   ```

2. 校验结果为 `OK` 后，解压并将 `EpochDesk.app` 拖入「应用程序」。此预览版使用临时签名，尚未经 Apple 公证。如果 macOS 阻止首次启动，请仅在确认来源可信后，前往「系统设置 → 隐私与安全性」选择「仍要打开」。

**方式 B：从源码编译**

从源码编译需要 **Xcode 26+ / Xcode Command Line Tools（Swift 6.2+）** 与 **Python 3.11+**（macOS 13/14 用户请优先使用方式 A 的预编译包）：

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --install --run
```

`--install` 会把 App 装到 `/Applications`，`--run` 编译完直接打开。日常开发者增量调试可加 `--dev`（仅编译本机架构 Debug 包，跳过打包 zip）。

## 2. 2 分钟本机零 GPU 体验（不用 Colab 也能试）

打开 EpochDesk 后，科研驾驶舱会自动在 `http://127.0.0.1:8790` 启动。PPO 案例只用 CPU，可以直接在本机跑（需要 Python 3.11+）：

```bash
python3 -m venv .venv-examples
.venv-examples/bin/pip install -r examples/requirements.txt
.venv-examples/bin/python examples/ppo_cartpole.py --seed 1 --total-steps 20000
```

几秒后就能在 EpochDesk 中栏切换到 `ppo-clip` 工作区，看到实时曲线、运行配置与 RL 视图。

## 3. 找到示例

- **源码用户**：示例就在仓库的 `examples/` 里，下面的命令都在仓库根目录执行。
- **App 用户**：在菜单栏选「帮助 → 打开科研示例」。App 会把示例、`research_sdk.py` 和上手指南复制到 `~/Library/Application Support/EpochDesk/quickstart/`，并在访达里打开。之后在终端进入这个目录，执行下面的命令：

```bash
cd ~/Library/Application\ Support/EpochDesk/quickstart
```

复制只在第一次进行，之后你改过的脚本不会被覆盖。想拿到新版 App 自带的示例，删掉 `quickstart` 文件夹后再点一次菜单即可。

## 4. 打开 App，绑定 Google 账号（或切换自有 SSH 集群）

1. 打开 EpochDesk。驾驶舱服务会自动在 `127.0.0.1:8790` 启动，在 App 的「科研驾驶舱」页面就能看到。
2. **使用 Colab**：在左侧 Activity Rail 切到「Colab」，点「绑定」，在浏览器里授权，再把授权码贴回 App。第一次绑定时，App 会在 `~/Library/Application Support/EpochDesk/venv` 安装连接组件，需要一两分钟。
   只用命令行也可以：先执行 `python colab_bridge.py auth_url`，打开输出里的链接授权，再执行 `python colab_bridge.py auth_code <授权码>`。
3. **使用自有 SSH GPU 集群**：切到「SSH 机器」（自动解析 `~/.ssh/config`），选择节点并勾选「自动开启科研回传隧道 (`-R :8790`)」，把 `examples/` 和 `research_sdk.py` 拷到服务器上同一目录后执行 `bash examples/run_case.sh <案例名>`。

## 5. 唤醒一台 T4（Colab 路径）

在 App 的 Colab 抽屉把 GPU 选成 T4，点「唤醒实例并部署」。也可以用命令行：

```bash
bash examples/colab.sh wake T4 --session-cu-cap 15 --max-uptime-minutes 180
```

后面两个参数是费用保护（Cost Guard）：这台机器最多花 15 CU、最长开 3 小时，超出就自动释放。

## 6. 打开回传隧道

Colab 上的训练脚本要把指标发回本机驾驶舱，需要一条反向隧道。**新开一个终端窗口**执行：

```bash
bash examples/colab.sh tunnel
```

看到 `FORWARD_READY` 就说明通了：Colab 上的 `127.0.0.1:8790` 已经接到本机驾驶舱。这个窗口在实验跑完之前不要关，按 Ctrl-C 可以关闭隧道。

如果提示「本机 127.0.0.1:[8790] 没有服务在监听」，说明驾驶舱没启动：打开 App，或在仓库目录执行 `python research_server.py`。

## 7. 上传并开跑

```bash
bash examples/colab.sh push        # 上传 research_sdk.py 和示例脚本到 Colab 的 /content/epochdesk
bash examples/colab.sh run ppo     # 在 Colab 后台启动，立刻返回
bash examples/colab.sh logs ppo    # 看最近 40 行输出
```

把 `ppo` 换成 `attention`、`resnet`、`lora` 或 `all`，就是跑别的案例。实验在 Colab 后台运行，关掉本机终端不会中断它。

## 8. 在驾驶舱里看结果

每个案例写进同名的工作区，在驾驶舱左上角切换工作区。

- **实况**：训练中的曲线实时刷新，提供常驻 GPU 利用率/显存曲线（含温度、功耗与费率）以及面向已有远端 SSH 训练任务的**零代码主动探测**（自动发现并增量解析 `tfevents`、HF Trainer、本地 W&B、CSV、`.log` 与 `tmux`）；OOM 等崩溃的 run 会标成 crash 并弹告警。
- **实验**：所有 run 的配置、指标、耗时和花费；勾选两个以上的 run 可以对比配置与代码，并一键导出 `booktabs` LaTeX 表格。
- **假设**：记录你要验证什么、什么结果算推翻。先在这里建一条假设（例如 `IDEA-001`），再用 `IDEA=IDEA-001 bash examples/colab.sh run resnet` 启动，run 就会关联到这条假设。
- **LLM / CV / RL / 系统**：按领域整理的视图，例如 LoRA 案例在 LLM 视图里可以逐题对比模型输出；PPO 案例在 RL 视图里展示多 seed 置信带（当样本数 `< 4` 时，IQM 会明确标注并退回均值）。

下面是 2026 年 12 月在 T4 上实测的结果，供你核对。都是单 seed（PPO 除外），复跑会有小幅波动：

- **resnet**：plain-56 的训练误差 0.454，明显高于 plain-20 的 0.117，退化现象复现。30 个 epoch 只有论文训练量的约 1/6，所以 resnet-56 的验证误差（0.138）还没低于 resnet-20（0.113）。
- **ppo**：裁剪 476.3 ± 8.6，不裁剪 478.3 ± 24.5。CartPole 太简单，两者都接近 500 分上限，区分不出裁剪的作用；不裁剪的方差约是裁剪的 3 倍。
- **attention**：序列长度 4096 时，mem-efficient 21.1 ms / 0.14 GB，naive 75.3 ms / 4.44 GB。naive 和 math 从 8192 开始 OOM，mem-efficient 到 16384 只用 0.55 GB。
- **lora**：r=8 准确率 `34.0%`（0.340），r=16 为 `33.5%`（0.335），零样本基座严格 `####` 解析为 `5.5%`（0.055）——在 LLM 视图词级 Diff 中可直接看到基座缺少停止符导致的漏算，重算准确率为 `31.0%`（0.310；200 道题，二项误差约 ±3.3 个点）。

## 9. 收尾：释放机器

```bash
bash examples/colab.sh stop
```

或者在 App 里点「释放全部实例」。机器不释放会一直扣 CU。用 App 唤醒的机器默认闲置 30 分钟自动释放；用 `colab.sh wake` 唤醒的机器只靠 `--max-uptime-minutes` 兜底，跑完请手动释放。

## 隧道断了怎么办

驾驶舱连不上时，SDK 会把数据先存在 Colab 的 `~/.epochdesk_lab_spool`，训练本身不会中断。重新执行 `bash examples/colab.sh tunnel` 后，再执行：

```bash
bash examples/colab.sh sync
```

断线期间的数据会补回驾驶舱，已经补过的不会重复写入。

## 让 Agent 来跑

EpochDesk 自带 MCP 服务和 Agent Skill，Claude Code / Codex / Cursor 等 Agent 可以替你完成整个流程：

1. 在 App 的「设置 → Agent 与 API」里点「复制 MCP JSON 配置」，粘贴到 Agent 的 MCP 配置里；或点「安装 Agent Skill (~/.claude)」。
2. 让 Agent 执行上面的 `examples/colab.sh` 命令，或通过 `monitor_*` 工具订阅 GPU / 进程告警。
3. Agent 可以用 MCP 工具 `research_query_runs`、`research_overview`、`research_export_latex` 读取结果与生成 LaTeX 表格，用 `research_idea` 记录假设和结论。

## 接入你自己的训练脚本

在脚本里加几行：

```python
import research_sdk as rs

run = rs.init(project="my-project", name="baseline", domain="cv", config={"lr": 0.1})
for step in range(1000):
    ...
    run.log({"train/loss": loss}, step=step)
run.finish(summary="top1 err 0.12")
```

`project` 就是驾驶舱里的工作区名，`domain` 可选 `general`、`llm`、`cv`、`rl`、`sys`。不想改代码的话，可以用 `python research_sdk.py wrap --project my-project -- python train.py` 包一层。四个示例脚本也是很好的参考，它们还用到了 `log_benchmark`、`log_sample`、`log_html`。

## 常用环境变量

| 变量                      | 作用                                  | 默认值                                                              |
| ------------------------- | ------------------------------------- | ------------------------------------------------------------------- |
| `EPOCHDESK_RESEARCH_URL`  | 训练脚本把指标发到哪里                | `http://127.0.0.1:8790`                                             |
| `EPOCHDESK_RESEARCH_PORT` | 本机驾驶舱的端口                      | `8790`                                                              |
| `EPOCHDESK_HOME`          | `colab.sh` 去哪里找 `colab_bridge.py` | 仓库根目录，其次是 `/Applications/EpochDesk.app/Contents/Resources` |
| `EPOCHDESK_PYTHON`        | `colab.sh` 用哪个 Python              | 仓库 `.venv`，其次是 App 自带的 venv                                |
| `EPOCHDESK_REMOTE_DIR`    | 示例上传到 Colab 的哪个目录           | `/content/epochdesk`                                                |
| `IDEA`                    | 启动的 run 关联到哪条假设             | 不关联                                                              |

## examples/ 里有什么

- `ppo_cartpole.py`、`attn_bench.py`、`resnet_cifar.py`、`lora_gsm8k.py`：四个案例，每个都可以单独运行，`--help` 查看参数。
- `run_case.sh`：在 GPU 机器上按论文设置批量启动一个案例，日志写到 `examples/logs/`。
- `colab.sh`：在本机执行，负责唤醒、隧道、上传、启动、看日志、补传和释放。
- `requirements.txt`：在 Colab 以外运行示例需要的依赖，Colab 的 GPU 镜像里都已自带。
