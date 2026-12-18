---
name: easycolab-gpu
description: Orchestrate ML research experiments across Google Colab cloud GPUs (G4 96GB / H100 / A100 / L4) and remote SSH GPU servers (multi-GPU, Conda, tmux, SLURM) while logging runs, ideas, interactive HTML reports, and LaTeX tables directly into the local EasyColab Research Cockpit (http://127.0.0.1:8790).
---

# EasyColab Research Cockpit & Dual-Backend GPU Skill

Use this skill whenever running ML training, evaluation, ablation studies, or GPU compute tasks with the `easycolab` MCP server.

## 1. Choose Compute Backend (`colab` vs `ssh:<alias>`)

- **Google Colab (`target="colab"`, default)**:
  1. Call `colab_status` (or `colab_accounts(action="status")` across multiple accounts) to inspect remaining CU balance & active VMs.
  2. Call `colab_wake` with fallback chain & remote Cost Guard (`session_cu_cap`, `balance_floor_cu`, `idle_timeout_minutes`).
  3. Always call `colab_stop_all` once the experiment finishes and artifacts are downloaded, verifying `burn_rate_hourly == 0.0`.
- **Remote SSH GPU Servers (`target="ssh:<alias>"`)**:
  1. Call `ssh_hosts` to discover configured SSH hosts (`~/.ssh/config` + custom hosts).
  2. Call `colab_status(target="ssh:<alias>")` to inspect multi-GPU VRAM, utilization, active users/processes, `tmux` sessions, and `SLURM` jobs.
  3. Pick idle GPU indices and pass `cuda_devices="0,1"`, `cwd`, `conda_env`, and optionally `tmux="exp_name"` to `colab_exec(target="ssh:<alias>", ...)`.
  4. Use `colab_upload` / `colab_download` with `target="ssh:<alias>"` (powered by `rsync`/`scp`).

## 2. Research Cockpit Experiment Loop (`http://127.0.0.1:8790`)

Keep every experiment traceable, reproducible, and visually inspectable in the native EasyColab Research Cockpit:

0. **Orient (`research_overview`)**:
   - Call `research_overview()` first: every workspace (one per project) with run, idea and open-alert counts. Then `research_overview(workspace="<name>")` for its latest runs, ideas and the UI link to show the human.
   - Pass the same `workspace` to every other `research_*` call. It routes your reads and writes without switching what the human is looking at; a misspelled name returns an error listing the existing ones.
1. **Record Hypothesis (`research_idea`)**:
   - Before launching an ablation or new method, create a Markdown+KaTeX hypothesis note with a pre-registered falsification criterion: `research_idea(action="create", workspace=..., title=..., content=..., kill_test=...)`.
   - Idea statuses: `backlog` → `testing` → `confirmed` | `falsified`.
2. **Register & Update Runs (`research_log_run`)**:
   - Register the run with hyperparameters (`config`), `domain` (`llm` | `cv` | `rl` | `sys`), `seed`, `group`, `idea_id` and `host`:
     `research_log_run(workspace="lora-gsm8k", name="qwen-lora-lr2e4", domain="llm", status="running", group="lora-r16", idea_id="IDEA-001", config={...}, host="ssh:a100-lab")`.
   - For long training jobs, wrap commands with `research_sdk.py` (`python research_sdk.py wrap --run-id <id> -- ...`) and give the remote side a route back to the cockpit so live step metrics stream in: on Colab keep `python colab_bridge.py forward --reverse 8790` running; on SSH servers enable the `-R 8790` research forward.
   - Worked end-to-end examples (ResNet, PPO, attention IO, LoRA on a Colab T4) live in `examples/`; `bash examples/colab.sh help` lists the wake → tunnel → push → run → logs → sync → stop flow, and `GETTING_STARTED.md` explains it.
   - Upon completion, update final metrics and status with `research_log_run(run_id=..., update=True, status="done", metrics={...}, notes="one-line finding")`.
   - Run statuses: `running`, `done`, `baseline`, `keep` (adopted improvement), `discard`, `crash`.
3. **Compare Runs & Export Paper Tables (`research_query_runs`, `research_export_latex`)**:
   - Query past runs with `research_query_runs(workspace=..., domain=..., group_id=..., idea_id=..., status=...)`.
   - Generate publication-ready LaTeX tables via `research_export_latex(run_ids=[...], metrics=[...])`.
4. **Publish Interactive Visual Reports (`research_publish_html`)**:
   - Whenever an experiment produces rich comparisons, error analyses, or interactive charts, publish a self-contained HTML report with `research_publish_html(title=..., html=..., run_id=...)` — it automatically opens in a new tab inside EasyColab's Research Cockpit!

## 3. On-Demand Local API & ComfyUI Gateway

- Call `colab_gateway_info` to check local endpoints:
  - OpenAI-compatible API: `http://127.0.0.1:8787/v1`
  - Anthropic-compatible API: `http://127.0.0.1:8787`
  - ComfyUI Zero-GPU-Idle gateway: `http://127.0.0.1:8188`
  - Local Research Cockpit server: `http://127.0.0.1:8790`
