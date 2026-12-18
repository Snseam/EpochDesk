# EpochDesk 上手指南

EpochDesk 用你自己的 Google Colab 额度跑 GPU 实验，训练指标实时回到本机的科研驾驶舱（`http://127.0.0.1:8790`）。这份指南用仓库自带的四个论文复现案例，带你从安装到看到第一组实验结果，大约 30 分钟。

四个案例都在 Colab T4 上实测跑通过，脚本在 [`examples/`](examples/)：

| 命令里的名字 | 复现的论文                          | 驾驶舱工作区         | T4 上耗时                             | 验证什么                                                |
| ------------ | ----------------------------------- | -------------------- | ------------------------------------- | ------------------------------------------------------- |
| `ppo`        | Schulman 2017，PPO 裁剪目标         | `ppo-clip`           | 约 4 分钟（10 个 run 并行，只用 CPU） | 裁剪对比不裁剪，各 5 个 seed                            |
| `attention`  | Dao 2022，FlashAttention 的 IO 开销 | `attention-io`       | 约 2 分钟                             | naive、SDPA math、SDPA mem-efficient，序列 512 到 16384 |
| `resnet`     | He 2016，ResNet 退化问题            | `resnet-degradation` | 约 17 分钟（4 个 run 并行）           | CIFAR-10 上 plain 和 resnet 各 20 / 56 层               |
| `lora`       | Hu 2021，LoRA 秩的影响              | `lora-gsm8k`         | 约 17 分钟（3 个 run 依次跑）         | Qwen2.5-0.5B 在 GSM8K 上：零样本、r=8、r=16             |

四个全跑约 40 分钟。T4 每小时约 2.2 CU，合计约 1.5 CU。第一次建议先跑 `ppo` 或 `attention`，几分钟就能走完整个流程。

## 1. 安装

需要 macOS 13 或更高版本，以及一个有 CU 额度的 Google Colab 账号（Pro、Pro+ 等）。

**直接下载 App**：从 GitHub Releases 下载 `EpochDesk.app`，拖进「应用程序」。如果首次打开提示「无法验证开发者」或「已损坏」，在终端执行一次：

```bash
xattr -cr /Applications/EpochDesk.app
```

**从源码编译**：只需要 Xcode Command Line Tools（没有就先执行 `xcode-select --install`）。

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --install --run
```

`--install` 会把 App 装到 `/Applications`，`--run` 编译完直接打开。

## 2. 找到示例

- **源码用户**：示例就在仓库的 `examples/` 里，下面的命令都在仓库根目录执行。
- **App 用户**：在菜单栏选「帮助 → 打开科研示例」。App 会把示例、`research_sdk.py` 和这份指南复制到 `~/Library/Application Support/EpochDesk/quickstart/`，并在访达里打开。之后在终端进入这个目录，执行下面的命令：

```bash
cd ~/Library/Application\ Support/EpochDesk/quickstart
```

复制只在第一次进行，之后你改过的脚本不会被覆盖。想拿到新版 App 自带的示例，删掉 `quickstart` 文件夹后再点一次菜单即可。

## 3. 打开 App，绑定 Google 账号

1. 打开 EpochDesk。驾驶舱服务会自动在 `127.0.0.1:8790` 启动，在 App 的「科研驾驶舱」页面就能看到。
2. 在左侧边栏「Colab 算力实例」卡片里点「绑定」，在浏览器里授权，再把授权码贴回 App。第一次绑定时，App 会在 `~/Library/Application Support/EpochDesk/venv` 安装连接组件，需要一两分钟。

只用命令行也可以：先执行 `python colab_bridge.py auth_url`，打开输出里的链接授权，再执行 `python colab_bridge.py auth_code <授权码>`。

## 4. 唤醒一台 T4

在 App 侧边栏把 GPU 选成 T4，点「唤醒实例并部署」。也可以用命令行：

```bash
bash examples/colab.sh wake T4 --session-cu-cap 15 --max-uptime-minutes 180
```

后面两个参数是费用保护：这台机器最多花 15 CU、最长开 3 小时，超出就自动释放。

## 5. 打开回传隧道

Colab 上的训练脚本要把指标发回本机驾驶舱，需要一条反向隧道。**新开一个终端窗口**执行：

```bash
bash examples/colab.sh tunnel
```

看到 `FORWARD_READY` 就说明通了：Colab 上的 `127.0.0.1:8790` 已经接到本机驾驶舱。这个窗口在实验跑完之前不要关，按 Ctrl-C 可以关闭隧道。

如果提示「本机 127.0.0.1:[8790] 没有服务在监听」，说明驾驶舱没启动：打开 App，或在仓库目录执行 `python research_server.py`。

## 6. 上传并开跑

```bash
bash examples/colab.sh push        # 上传 research_sdk.py 和示例脚本到 Colab 的 /content/epochdesk
bash examples/colab.sh run ppo     # 在 Colab 后台启动，立刻返回
bash examples/colab.sh logs ppo    # 看最近 40 行输出
```

把 `ppo` 换成 `attention`、`resnet`、`lora` 或 `all`，就是跑别的案例。实验在 Colab 后台运行，关掉本机终端不会中断它。

## 7. 在驾驶舱里看结果

每个案例写进同名的工作区，在驾驶舱左上角切换工作区。

- **实况**：训练中的曲线实时刷新；OOM 等崩溃的 run 会标成 crash 并弹告警。
- **实验**：所有 run 的配置、指标、耗时和花费；勾选两个以上的 run 可以对比配置与代码。
- **假设**：记录你要验证什么、什么结果算推翻。先在这里建一条假设（例如 `IDEA-001`），再用 `IDEA=IDEA-001 bash examples/colab.sh run resnet` 启动，run 就会关联到这条假设。
- **LLM / CV / RL / 系统**：按领域整理的视图，例如 LoRA 案例在 LLM 视图里可以逐题对比模型输出。

下面是 2026 年 12 月在 T4 上实测的结果，供你核对。都是单 seed（PPO 除外），复跑会有小幅波动：

- **resnet**：plain-56 的训练误差 0.454，明显高于 plain-20 的 0.117，退化现象复现。30 个 epoch 只有论文训练量的约 1/6，所以 resnet-56 的验证误差（0.138）还没低于 resnet-20（0.113）。
- **ppo**：裁剪 476.3 ± 8.6，不裁剪 478.3 ± 24.5。CartPole 太简单，两者都接近 500 分上限，区分不出裁剪的作用；不裁剪的方差约是裁剪的 3 倍。
- **attention**：序列长度 4096 时，mem-efficient 21.1 ms / 0.14 GB，naive 75.3 ms / 4.44 GB。naive 和 math 从 8192 开始 OOM，mem-efficient 到 16384 只用 0.55 GB。
- **lora**：r=8 准确率 0.340，r=16 为 0.335，零样本基座约 0.31（200 道题，二项误差约 ±3.3 个点）。

## 8. 收尾：释放机器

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

## 不用 Colab，在本机试

PPO 案例只用 CPU，可以直接在本机跑（需要 Python 3.10+）：

```bash
python3 -m venv .venv-examples
.venv-examples/bin/pip install -r examples/requirements.txt
.venv-examples/bin/python examples/ppo_cartpole.py --seed 1 --total-steps 20000
```

其余三个案例需要 CUDA GPU。有自己的 GPU 服务器的话，在 App 里切到「SSH 机器」，勾选「自动开启科研回传隧道 (-R :8790)」，把 `examples/` 和 `research_sdk.py` 拷到服务器上同一个目录结构里，执行 `bash examples/run_case.sh <案例名>`。

## 让 Agent 来跑

EpochDesk 自带 MCP 服务和 Agent Skill，Claude Code 等 Agent 可以替你完成整个流程：

1. 在 App 的「设置 → Agent 与 API」里点「复制 MCP JSON 配置」，粘贴到 Agent 的 MCP 配置里；或点「安装 Agent Skill (~/.claude)」。
2. 让 Agent 执行上面的 `examples/colab.sh` 命令。出错时脚本会说明原因和修复办法（例如没有运行中的实例、驾驶舱没启动），Agent 可以据此决定下一步。
3. Agent 可以用 MCP 工具 `research_query_runs`、`research_overview` 读取结果，用 `research_idea` 记录假设和结论。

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
