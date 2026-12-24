# Getting Started with EpochDesk

> [简体中文上手指南 (`GETTING_STARTED_CN.md`)](GETTING_STARTED_CN.md) · [English README (`README.md`)](README.md)

EpochDesk works out of the box locally (zero cloud account needed for the CPU PPO example) and connects to your own **SSH GPU servers** or **Google Colab** account with Compute Units (CU). Training metrics stream straight back into your local Research Cockpit (`http://127.0.0.1:8790`) stored as plain SQLite, Markdown, TSV, and Git diffs.

This guide walks through installation and the four included paper reproduction examples in [`examples/`](examples/) (~30 minutes total on a Colab T4, or ~2 minutes locally on CPU):

| Case Name   | Paper Reproduced                       | Cockpit Workspace    | T4 Runtime                          | What It Demonstrates                                           |
| ----------- | -------------------------------------- | -------------------- | ----------------------------------- | -------------------------------------------------------------- |
| `ppo`       | Schulman et al. 2017 — PPO Clipping    | `ppo-clip`           | ~4 min (10 parallel runs, CPU-only) | Clipped vs. unclipped PPO, 5 seeds each (RL multi-seed bands)  |
| `attention` | Dao et al. 2022 — FlashAttention IO    | `attention-io`       | ~2 min                              | Naive vs. SDPA math vs. mem-efficient across seq 512–16384     |
| `resnet`    | He et al. 2016 — ResNet Degradation    | `resnet-degradation` | ~17 min (4 parallel runs)           | Plain vs. ResNet (20 / 56 layers) on CIFAR-10                  |
| `lora`      | Hu et al. 2021 — LoRA Rank Study       | `lora-gsm8k`         | ~17 min (3 sequential runs)         | Qwen2.5-0.5B on GSM8K: zero-shot, `r=8`, `r=16` eval & diff    |

Running all four cases on a Colab T4 takes ~40 minutes (~1.5 CU total at ~2.2 CU/h). Start with `ppo` (runs on your local CPU too!) or `attention` for a fast end-to-end check.

---

## 1. Install EpochDesk

- **Prebuilt macOS App (Recommended)**: Requires **macOS 13.0+** (Universal binary for Apple Silicon & Intel; Apple Silicon recommended).
- **Source Build**: Requires **Xcode 26+ / Command Line Tools (Swift 6.2+)** and **Python 3.11+**. Users on macOS 13–14 should use the prebuilt Release archive.

### Option A: Download from GitHub Releases (Recommended)

1. Download `EpochDesk-v0.1.3-macOS-universal.zip` and its `.sha256` file from [GitHub Releases](https://github.com/Snseam/EpochDesk/releases/tag/v0.1.3) into the same directory. Run this command there:

   ```bash
   shasum -a 256 -c EpochDesk-v0.1.3-macOS-universal.zip.sha256
   ```

2. If the checksum reports `OK`, unzip the archive and move `EpochDesk.app` to `/Applications`. This preview is ad-hoc signed and not notarized by Apple. If macOS blocks the first launch, use **System Settings → Privacy & Security → Open Anyway** only if you trust the source.

### Option B: Build from Source

```bash
git clone https://github.com/Snseam/EpochDesk.git
cd EpochDesk
bash macos_app/build_macos_app.sh --install --run
```

`--install` copies the bundle to `/Applications/EpochDesk.app` and `--run` launches it. (For local contributor iteration, `--dev` performs a faster native-architecture debug build without zipping.)

---

## 2. Try Locally in 2 Minutes (No GPU or Colab Required)

Launch EpochDesk — the local Research Cockpit starts automatically at `http://127.0.0.1:8790`. Run one local CPU PPO seed to see live metrics immediately:

```bash
python3 -m venv .venv-examples
.venv-examples/bin/pip install -r examples/requirements.txt
.venv-examples/bin/python examples/ppo_cartpole.py --seed 1 --total-steps 20000
```

Switch to the `ppo-clip` workspace in the top-left of the Research Cockpit to inspect live curves, hyperparameters, `results.tsv`, and the RL domain view.

---

## 3. Locate the Examples

- **Source users**: Run the commands below from the repository root (`examples/`).
- **Prebuilt App users**: Choose **Help → Open Research Examples** from the macOS menu bar. EpochDesk copies `examples/`, `research_sdk.py`, and the guides to `~/Library/Application Support/EpochDesk/quickstart/` on first use without overwriting your edits later:

```bash
cd ~/Library/Application\ Support/EpochDesk/quickstart
```

---

## 4. Connect Compute (SSH GPU Server or Google Colab)

### Option A: Your Own SSH GPU Cluster (Agentless)

1. Open the **SSH** drawer in the left Activity Rail (`⌘2`). EpochDesk reads `~/.ssh/config` automatically (`Include`, `ProxyJump`, `IdentityFile`) and multiplexes via OpenSSH `ControlMaster`.
2. Select a host, click free GPUs to populate `CUDA_VISIBLE_DEVICES`, and enable the reverse telemetry tunnel (`-R :8790`).
3. Copy `examples/` and `research_sdk.py` onto the server in the same directory structure and run:

```bash
bash examples/run_case.sh attention
```

### Option B: Your Own Google Colab Account (with CU Quota)

1. Open the **Colab** drawer (`⌘1`), click **Bind**, complete Google OAuth in your browser, and paste the authorization code back into EpochDesk. On first bind, EpochDesk provisions its local runtime venv in `~/Library/Application Support/EpochDesk/venv` (~1–2 minutes).
   CLI alternative: `python3 colab_bridge.py auth_url`, then `python3 colab_bridge.py auth_code <CODE>`.
2. Select **T4** and click **Wake & Deploy**, or use the CLI with explicit Cost Guard caps:

```bash
bash examples/colab.sh wake T4 --session-cu-cap 15 --max-uptime-minutes 180
```

3. Open the reverse telemetry tunnel in a separate terminal window and keep it open until the run finishes:

```bash
bash examples/colab.sh tunnel
```

Wait until you see `FORWARD_READY`. If it reports that nothing is listening on `127.0.0.1:8790`, make sure EpochDesk is open (or run `python3 research_server.py`).

4. Upload scripts and launch a case in the background on Colab:

```bash
bash examples/colab.sh push        # Uploads research_sdk.py & examples/ to /content/epochdesk
bash examples/colab.sh run ppo     # Starts in the background on Colab and returns immediately
bash examples/colab.sh logs ppo    # Streams the latest 40 log lines
```

Replace `ppo` with `attention`, `resnet`, `lora`, or `all`.

5. **Stop the runtime when finished** so you stop burning CU:

```bash
bash examples/colab.sh stop
```

(Or click **Stop All Runtimes** in the app. App-woken runtimes default to a 30-minute idle auto-stop; CLI-woken runtimes rely on `--max-uptime-minutes` until you run `stop`.)

---

## 5. Review Results in the Research Cockpit

Each example writes into its dedicated workspace (switch via the top-left workspace selector):

- **Live**: Real-time LTTB curves, always-on GPU utilization & VRAM curves (with temp/power/rate), zero-code Active Probe for already-running SSH training jobs (`tfevents`, HF Trainer, W&B local, CSV, `.log`, `tmux`), OOM/NaN crash alerts, and bottleneck hints.
- **Runs**: Full config/metric ledger, changed-only hyperparameter diff, `git.diff` snapshot, and 1-click `booktabs` LaTeX table export.
- **Ideas**: Hypothesis Kanban cards (`IDEA-001`). Pass `IDEA=IDEA-001 bash examples/colab.sh run resnet` to link runs to an idea.
- **Domain Views (LLM / CV / RL / Systems)**:
  - `lora-gsm8k` → LLM eval matrix + side-by-side generation diff.
  - `ppo-clip` → RL multi-seed Mean ± Std / 95% CI / IQM bands (when sample count `< 4`, IQM transparently falls back to mean and labels it in the UI).
  - `attention-io` → Systems Pareto frontier & memory comparison.

Reference T4 verification results (Dec 2026; single-seed except PPO, so small run-to-run variance is expected):

- **resnet**: `plain-56` train error `0.454` vs. `plain-20` `0.117` (reproduces degradation). At 30 epochs (~1/6 of the full paper schedule), `resnet-56` val error (`0.138`) has not yet crossed below `resnet-20` (`0.113`).
- **ppo**: Clipped `476.3 ± 8.6` vs. unclipped `478.3 ± 24.5` on CartPole (both near the 500 ceiling; unclipped variance is ~3× higher).
- **attention**: At sequence length `4096`, `mem-efficient` runs in `21.1 ms / 0.14 GB` vs. `naive` `75.3 ms / 4.44 GB`. `naive` and `math` OOM from `8192`, while `mem-efficient` reaches `16384` using `0.55 GB`.
- **lora**: `r=8` accuracy `34.0%` (`0.340`), `r=16` `33.5%` (`0.335`), vs. zero-shot base `5.5%` (`0.055`) under strict `####` parsing — inspecting the word-level diff immediately surfaces missing stop tokens where stop-aware accuracy is `31.0%` (`0.310`; 200 questions, binomial SE ~±3.3 pts).

---

## 6. Recovering from a Dropped Tunnel

If the reverse tunnel drops mid-run, `research_sdk.py` spools events to `~/.epochdesk_lab_spool` on the remote host without interrupting training. Re-open the tunnel and replay spooled events (deduplicated automatically):

```bash
bash examples/colab.sh tunnel
bash examples/colab.sh sync
```

---

## 7. Driving Experiments with AI Coding Agents (MCP)

1. In EpochDesk, open **Settings → Agent & API** and click **Copy MCP JSON Config** (or **Install Agent Skill (`~/.claude`)**).
2. Paste the JSON into Claude Code, Codex, Cursor, or T3 Code.
3. Your agent can inspect GPUs (`colab_status`, `ssh_hosts`), subscribe to monitoring alerts (`monitor_subscribe`, `monitor_alerts`), run commands, query runs (`research_query_runs`), read your PDF highlights (`research_read_paper_notes`), and export LaTeX tables (`research_export_latex`).

---

## 8. Instrumenting Your Own Training Script

```python
import research_sdk as rs

run = rs.init(project="my-project", name="baseline", domain="cv", config={"lr": 0.1})
for step in range(1000):
    ...
    run.log({"train/loss": loss}, step=step)
run.finish(summary="top1 err 0.12")
```

Or wrap any existing script with zero code changes:

```bash
python3 research_sdk.py wrap --project my-project -- python train.py
```

### Key Environment Variables

| Variable                  | Purpose                                            | Default                                                             |
| ------------------------- | -------------------------------------------------- | ------------------------------------------------------------------- |
| `EPOCHDESK_RESEARCH_URL`  | Research Cockpit endpoint for SDK telemetry        | `http://127.0.0.1:8790`                                             |
| `EPOCHDESK_RESEARCH_PORT` | Local Research Cockpit server port                 | `8790`                                                              |
| `EPOCHDESK_HOME`          | Where `colab.sh` looks for `colab_bridge.py`       | Repo root, then `/Applications/EpochDesk.app/Contents/Resources`    |
| `EPOCHDESK_PYTHON`        | Python interpreter used by `colab.sh`              | Repo `.venv`, then EpochDesk bundled venv                           |
| `EPOCHDESK_REMOTE_DIR`    | Remote directory on Colab for uploaded examples    | `/content/epochdesk`                                                |
| `IDEA`                    | Links launched example runs to a hypothesis card   | Unset                                                               |
