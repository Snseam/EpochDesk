#!/usr/bin/env python3
"""
EpochDesk Lightweight MCP Server (JSON-RPC 2.0 over stdio, zero external MCP SDK required)

Allows local AI coding agents (Claude Code, Codex, Cursor, T3 Code, etc.) to directly:
  - Inspect Google Colab or SSH host GPU status (`colab_status` with optional `target="ssh:<alias>"`)
  - List SSH hosts from ~/.ssh/config + custom hosts (`ssh_hosts`)
  - Query or switch across multiple saved Google Colab accounts (`colab_accounts`)
  - Wake & deploy a Colab GPU with automatic fallback chain, queue retries & remote Cost Guard (`colab_wake`)
  - Execute Shell or Python commands on Colab or SSH GPU hosts (`colab_exec` with optional `target="ssh:<alias>"`)
  - Upload/download files to/from Colab or SSH hosts (`colab_upload`, `colab_download`)
  - Immediately terminate all active Colab VMs (`colab_stop_all`)
  - Query the local on-demand OpenAI/Anthropic + ComfyUI proxy gateway (`colab_gateway_info`)
  - List externalized models & ComfyUI preset workflows (`colab_list_models`)
  - Manage Research Cockpit experiments, ideas, interactive HTML reports & LaTeX tables
    (`research_overview`, `research_log_run`, `research_query_runs`, `research_idea`, `research_publish_html`,
    `research_export_latex`; each takes an optional `workspace`)
  - Sync results one way to Overleaf, Feishu Bitable or Notion (`research_sync_list`, `research_sync_preview`,
    `research_sync_push`; each takes an optional `workspace`)
  - Monitor and subscribe to Google Colab GPUs/runtimes and multi-host SSH machines
    (`monitor_status`, `monitor_subscribe`, `monitor_alerts`)
"""

import atexit
import contextlib
import gzip
import http.client
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import weakref
from typing import Any

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_SCRIPT = os.environ.get("EPOCHDESK_BRIDGE_SCRIPT", os.path.join(SCRIPT_DIR, "colab_bridge.py"))
SSH_BRIDGE_SCRIPT = os.environ.get("EPOCHDESK_SSH_BRIDGE_SCRIPT", os.path.join(SCRIPT_DIR, "ssh_bridge.py"))
APP_PY_PATH = os.environ.get("EPOCHDESK_APP_PY", os.path.join(SCRIPT_DIR, "app.py"))
GATEWAY_URL = os.environ.get("EPOCHDESK_GATEWAY_URL", "http://127.0.0.1:8787").rstrip("/")
RESEARCH_URL = os.environ.get("EPOCHDESK_RESEARCH_URL", "http://127.0.0.1:8790").rstrip("/")
USER_CONFIG_DIR = os.path.expanduser("~/Library/Application Support/EpochDesk/config")
REPO_CONFIG_DIR = os.path.join(SCRIPT_DIR, "config")

RESEARCH_WORKSPACE_PROP: dict[str, Any] = {
    "type": "string",
    "description": (
        "Research workspace (one per project, e.g. 'ppo-clip'). Omit to use the workspace open in the UI. "
        "Routing by this field never changes what the human is looking at. research_overview lists them."
    ),
}
RUN_STATUS_HELP = "running, done, baseline, keep, discard, crash"
IDEA_STATUS_HELP = "backlog, testing, confirmed, falsified"


TOOLS: list[dict[str, Any]] = [
    {
        "name": "colab_status",
        "description": "Check compute status. Default target='colab' checks Google Colab OAuth, CU balance, burn rate, active VMs & local gateway; target='ssh:<alias>' checks that remote SSH host's GPUs, VRAM, RAM, Disk, tmux & SLURM.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "Compute backend target: 'colab' (default) or 'ssh:<alias>' (e.g. 'ssh:a100-lab').",
                    "default": "colab",
                },
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias (Colab target only).",
                },
                "node": {
                    "type": "string",
                    "description": "Optional federated mesh node ID/name or 'all' for read-only multi-node Colab/SSH status.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "ssh_hosts",
        "description": "List all configured SSH GPU hosts discovered from ~/.ssh/config and EpochDesk custom hosts, or across federated mesh nodes when `node` is specified.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "node": {
                    "type": "string",
                    "description": "Optional federated mesh node ID/name or 'all' to list SSH hosts reported by remote peers (read-only).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_accounts",
        "description": "List all saved Google Colab accounts with real-time unified CU balances and active VM counts, or switch the active account.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["status", "list", "switch"],
                    "description": "'status' fetches live balances across all saved accounts, 'list' lists saved profiles, 'switch' activates `account`.",
                    "default": "status",
                },
                "account": {
                    "type": "string",
                    "description": "Account email or label (required when action='switch').",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_wake",
        "description": "Provision or reuse a Google Colab GPU VM with automatic stockout fallback chain, queue retries, and remote runtime-side Cost Guard, deploy EpochDesk server, and return the active GPU and tunnel URL.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "gpu": {
                    "type": "string",
                    "description": "Primary GPU type: G4, H100, A100, L4, or T4 (default G4).",
                    "default": "G4",
                },
                "fallback_gpus": {
                    "type": "string",
                    "description": "Comma-separated fallback GPU priority list if primary is out of stock (e.g. 'A100,L4').",
                    "default": "A100,L4",
                },
                "retry_rounds": {
                    "type": "integer",
                    "description": "Number of queue retry rounds across the fallback chain (1-5).",
                    "default": 2,
                },
                "idle_timeout_minutes": {
                    "type": "integer",
                    "description": "Remote idle auto-sleep timeout in minutes (default 30, 0 to disable).",
                    "default": 30,
                },
                "session_cu_cap": {
                    "type": "number",
                    "description": "Remote runtime-side hard CU spending cap for this session (0 to disable).",
                    "default": 30.0,
                },
                "balance_floor_cu": {
                    "type": "number",
                    "description": "Minimum remaining CU balance floor; auto-stops or refuses wake below this floor (0 to disable).",
                    "default": 50.0,
                },
                "max_uptime_minutes": {
                    "type": "integer",
                    "description": "Optional hard max runtime duration in minutes on the remote VM (0 to disable).",
                    "default": 0,
                },
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_exec",
        "description": "Execute a shell command or Python snippet on the active Google Colab GPU VM (target='colab') or a remote SSH GPU host (target='ssh:<alias>').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "Shell command (when mode='shell') or Python code (when mode='python') to run remotely.",
                },
                "mode": {
                    "type": "string",
                    "enum": ["shell", "python"],
                    "description": "Execution mode: 'shell' or 'python' (default 'shell').",
                    "default": "shell",
                },
                "timeout": {
                    "type": "integer",
                    "description": "Maximum execution time in seconds (default 120, max 1800).",
                    "default": 120,
                },
                "target": {
                    "type": "string",
                    "description": "Compute backend target: 'colab' (default) or 'ssh:<alias>'.",
                    "default": "colab",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional remote working directory (SSH target).",
                },
                "conda_env": {
                    "type": "string",
                    "description": "Optional Conda environment name to activate before running (SSH target).",
                },
                "cuda_devices": {
                    "type": "string",
                    "description": "Optional CUDA_VISIBLE_DEVICES string, e.g. '0,1' (SSH target).",
                },
                "tmux": {
                    "type": "string",
                    "description": "Optional tmux session name to launch the command detached inside (SSH target).",
                },
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias (Colab target).",
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_upload",
        "description": "Upload a local file from this Mac to Google Colab (target='colab') or an SSH GPU host via rsync/scp (target='ssh:<alias>').",
        "inputSchema": {
            "type": "object",
            "properties": {
                "local_path": {
                    "type": "string",
                    "description": "Absolute or ~/ path to the local file or directory to upload.",
                },
                "remote_path": {
                    "type": "string",
                    "description": "Destination path on the remote machine.",
                },
                "target": {
                    "type": "string",
                    "description": "Compute backend target: 'colab' (default) or 'ssh:<alias>'.",
                    "default": "colab",
                },
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias (Colab target).",
                },
            },
            "required": ["local_path", "remote_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_download",
        "description": "Download a file from Google Colab (target='colab') or an SSH GPU host via rsync/scp (target='ssh:<alias>') to this Mac.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "remote_path": {
                    "type": "string",
                    "description": "Source path on the remote machine.",
                },
                "local_path": {
                    "type": "string",
                    "description": "Destination path on this Mac.",
                },
                "target": {
                    "type": "string",
                    "description": "Compute backend target: 'colab' (default) or 'ssh:<alias>'.",
                    "default": "colab",
                },
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias (Colab target).",
                },
            },
            "required": ["remote_path", "local_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_stop_all",
        "description": "Immediately terminate and unassign all active Google Colab VMs to stop CU billing (0.00 CU/h).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {
                    "type": "string",
                    "description": "Optional saved Google account email or alias.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "colab_gateway_info",
        "description": "Inspect the local EpochDesk on-demand OpenAI/Anthropic & ComfyUI proxy gateway (default http://127.0.0.1:8787) and Research Cockpit server (http://127.0.0.1:8790).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "colab_list_models",
        "description": "List available EpochDesk models and ComfyUI workflow packs from the externalized JSON configuration files.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    # --- Research Cockpit MCP Tools (http://127.0.0.1:8790/api/...) ---
    {
        "name": "research_overview",
        "description": (
            "Start here. One-call snapshot of the Research Cockpit. Without workspace: every workspace with run counts "
            "by status, idea counts by status and unacknowledged alerts. With workspace: its latest runs (id, name, group, "
            "status, summary, summary_metrics), ideas (id, title, status, kill_test), open alerts and the UI link to "
            "show the human."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
                "limit": {"type": "integer", "description": "Max runs listed for one workspace (default 10).", "default": 10},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "research_log_run",
        "description": "Create (POST /api/runs) or update (PATCH /api/runs/<id>) an experiment run in the local EpochDesk Research Cockpit (hyperparams, metrics, status, domain, tags, notes).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {
                    "type": "string",
                    "description": "If provided with update=true (or when updating an existing run), PATCHes /api/runs/<run_id>; otherwise creates a new run via POST /api/runs.",
                },
                "update": {
                    "type": "boolean",
                    "description": "Force PATCH /api/runs/<run_id> when true (default auto: true if run_id is set and name is omitted).",
                },
                "name": {"type": "string", "description": "Human-readable run name."},
                "domain": {
                    "type": "string",
                    "description": "Research domain: llm, cv, rl, sys, or general.",
                },
                "workspace": RESEARCH_WORKSPACE_PROP,
                "status": {
                    "type": "string",
                    "enum": RUN_STATUS_HELP.split(", "),
                    "description": f"Run status: {RUN_STATUS_HELP}.",
                },
                "config": {
                    "type": "object",
                    "description": "Hyperparameters / experiment configuration dictionary.",
                },
                "metrics": {
                    "type": "object",
                    "description": "Latest or summary scalar metrics dictionary (e.g. {'val_loss': 1.42, 'acc': 0.91}).",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional tags for grouping & filtering runs.",
                },
                "notes": {"type": "string", "description": "Experiment notes or findings."},
                "host": {"type": "string", "description": "Compute host label (e.g. 'colab:G4' or 'ssh:a100-lab')."},
                "seed": {"type": "integer", "description": "Random seed, stored as config.seed (useful for RL multi-seed aggregation)."},
                "group": {"type": "string", "description": "Experiment group name (e.g. for multi-seed grouping)."},
                "idea_id": {"type": "string", "description": "Idea this run tests (e.g. 'IDEA-001'); links the run on the idea page."},
            },
            "additionalProperties": True,
        },
    },
    {
        "name": "research_query_runs",
        "description": "Query and filter experiment runs stored in the local EpochDesk Research Cockpit (GET /api/runs).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
                "domain": {"type": "string", "description": "Filter by domain (llm, cv, rl, sys)."},
                "status": {"type": "string", "enum": RUN_STATUS_HELP.split(", "), "description": f"Filter by status ({RUN_STATUS_HELP})."},
                "group_id": {"type": "string", "description": "Filter by experiment group (e.g. 'ppo-clip0.2')."},
                "idea_id": {"type": "string", "description": "Filter by linked idea (e.g. 'IDEA-001')."},
                "q": {"type": "string", "description": "Search query across run names/notes/configs."},
                "limit": {"type": "integer", "description": "Maximum number of runs to return, newest first (default 50).", "default": 50},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "research_idea",
        "description": "Read, create, or update research ideas & hypothesis Markdown notes in the Research Cockpit (/api/ideas).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "get", "create", "update"],
                    "description": "Operation to perform on /api/ideas (default 'list').",
                    "default": "list",
                },
                "workspace": RESEARCH_WORKSPACE_PROP,
                "idea_id": {"type": "string", "description": "Idea ID (required for 'get' and 'update')."},
                "title": {"type": "string", "description": "Idea title (for 'create' or 'update')."},
                "content": {"type": "string", "description": "Markdown body (supports KaTeX math)."},
                "status": {"type": "string", "enum": IDEA_STATUS_HELP.split(", "), "description": f"Idea status: {IDEA_STATUS_HELP}."},
                "kill_test": {"type": "string", "description": "Pre-registered falsification criterion, e.g. 'Kill if Δ is inside the 95% CI'."},
                "domain": {"type": "string", "description": "Research domain: llm, cv, rl, sys, or general."},
                "tags": {"type": "array", "items": {"type": "string"}},
                "linked_run_ids": {"type": "array", "items": {"type": "string"}},
            },
            "additionalProperties": True,
        },
    },
    {
        "name": "research_publish_html",
        "description": "Publish a self-contained HTML analysis report or interactive visualization to the Research Cockpit (POST /api/runs/<id>/reports or /api/reports), broadcasting an SSE event to auto-open it in the center workspace.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
                "title": {"type": "string", "description": "Report title shown in the Research Cockpit tab."},
                "html": {"type": "string", "description": "Self-contained HTML document content."},
                "filename": {"type": "string", "description": "Optional filename (e.g. 'ablation_report.html')."},
                "run_id": {"type": "string", "description": "Optional run_id to attach the report to."},
            },
            "required": ["title", "html"],
            "additionalProperties": False,
        },
    },
    {
        "name": "research_export_latex",
        "description": "Export selected experiment runs and metrics as a publication-ready LaTeX booktabs table (POST /api/export/latex).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of run IDs to include in the LaTeX table.",
                },
                "metrics": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Metric column names to display (e.g. ['val_loss', 'accuracy', 'throughput']).",
                },
                "workspace": RESEARCH_WORKSPACE_PROP,
                "caption": {"type": "string", "description": "Optional LaTeX table caption."},
                "bold_best": {"type": "boolean", "description": "Bold best values per metric column (default true).", "default": True},
            },
            "additionalProperties": True,
        },
    },
    {
        "name": "research_list_papers",
        "description": "List PDF papers under papers/ in the Research Cockpit workspace along with note availability and annotation counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "research_read_paper_notes",
        "description": "Read a paper's companion Markdown notes and saved PDF annotations from the Research Cockpit (no PDF text extraction).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
                "path": {
                    "type": "string",
                    "description": "Workspace-relative PDF path (e.g. 'papers/2402.03300.pdf') or paper stem/filename.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "research_sync_list",
        "description": (
            "List the one-way result sync bindings (Overleaf files, Feishu Bitable, Notion database) configured in the "
            "workspace's sync_bindings.json, with an example file and the Keychain command each token needs."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": RESEARCH_WORKSPACE_PROP,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "research_sync_preview",
        "description": (
            "Read-only: compute what pushing a sync binding would change (rows/pages to create, cells to update, "
            "files to write, missing columns) and its content hash. Never writes to the target."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "binding_id": {"type": "string", "description": "Binding id from research_sync_list."},
                "workspace": RESEARCH_WORKSPACE_PROP,
            },
            "required": ["binding_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "research_sync_push",
        "description": (
            "Push a sync binding's results to its target, writing only EpochDesk-owned columns and files. Run "
            "research_sync_preview first and pass its hash as expected_hash so the push applies exactly what was "
            "previewed. Skips (status 'unchanged') when nothing changed since the last push."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "binding_id": {"type": "string", "description": "Binding id from research_sync_list."},
                "expected_hash": {
                    "type": "string",
                    "description": "The hash returned by research_sync_preview; the push is refused if local results changed since.",
                },
                "force": {"type": "boolean", "description": "Push even if the content hash equals the last pushed hash.", "default": False},
                "workspace": RESEARCH_WORKSPACE_PROP,
            },
            "required": ["binding_id", "expected_hash"],
            "additionalProperties": False,
        },
    },
    # --- Machine Auto-Monitoring & Subscription Tools ---
    {
        "name": "monitor_status",
        "description": (
            "Return current machine auto-monitoring status: subscribed Colab GPUs & active runtime snapshot, "
            "subscribed SSH host snapshots (with GPU idle time & estimated session cost), watched GPU processes, "
            "and unread alert count. Pass poll=true to trigger a live refresh first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "poll": {
                    "type": "boolean",
                    "description": "When true, run a fresh poll across subscribed Colab and SSH machines first (default false).",
                    "default": False,
                },
                "skip_colab_telemetry": {
                    "type": "boolean",
                    "description": "When poll=true, skip live nvidia-smi telemetry inside the active Colab VM (default false).",
                    "default": False,
                },
                "node": {
                    "type": "string",
                    "description": "Optional federated mesh node filter: omit for local host, 'all' for all nodes, or a specific node ID / display name.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "mesh_peers",
        "description": (
            "List EpochDesk distributed mesh status, transport mode (LAN / Existing VPN / EasyTier --no-tun), "
            "connected remote host nodes with latency/P2P vs Relay state, and paired viewer devices."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "monitor_subscribe",
        "description": (
            "Subscribe or unsubscribe a Google Colab GPU (G4/H100/A100/L4/T4), an SSH host alias, "
            "or a GPU process PID (watch_process / unwatch_process) for exit alerts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {
                    "type": "string",
                    "enum": ["colab_gpu", "ssh_host", "watch_process", "unwatch_process"],
                    "description": "Subscription target kind.",
                },
                "gpu": {
                    "type": "string",
                    "description": "Colab GPU type for kind='colab_gpu' (e.g. G4, H100, A100, L4, T4).",
                },
                "alias": {
                    "type": "string",
                    "description": "SSH host alias for kind='ssh_host' (e.g. autodl1).",
                },
                "subscribed": {
                    "type": "boolean",
                    "description": "Whether to subscribe (true) or unsubscribe (false) for colab_gpu/ssh_host (default true).",
                    "default": True,
                },
                "backend": {
                    "type": "string",
                    "enum": ["ssh", "colab"],
                    "description": "Compute backend for kind='watch_process'.",
                },
                "target": {
                    "type": "string",
                    "description": "Host alias or Colab runtime target for kind='watch_process'.",
                },
                "pid": {
                    "type": "integer",
                    "description": "Remote process PID for kind='watch_process'.",
                },
                "gpu_index": {
                    "type": "integer",
                    "description": "GPU index for kind='watch_process' (default 0).",
                    "default": 0,
                },
                "user": {
                    "type": "string",
                    "description": "Process owner username for kind='watch_process'.",
                },
                "cmd": {
                    "type": "string",
                    "description": "Process command summary for kind='watch_process'.",
                },
                "process_id": {
                    "type": "string",
                    "description": "Watched process ID (backend:target:pid) for kind='unwatch_process'.",
                },
            },
            "required": ["kind"],
            "additionalProperties": False,
        },
    },
    {
        "name": "monitor_alerts",
        "description": "List, acknowledge, or clear machine monitoring alerts across Colab and SSH machines.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["list", "ack", "clear"],
                    "description": "'list' returns recent alerts, 'ack' acknowledges one or all alerts, 'clear' clears all alerts.",
                    "default": "list",
                },
                "alert_id": {
                    "type": "string",
                    "description": "Optional alert ID to acknowledge when action='ack'; omit to acknowledge all.",
                },
                "unread_only": {
                    "type": "boolean",
                    "description": "When action='list', return only unacknowledged alerts (default false).",
                    "default": False,
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of alerts to return when action='list' (default 50).",
                    "default": 50,
                },
            },
            "additionalProperties": False,
        },
    },
]


def _run_script(script_path: str, args: list[str], env_extra: dict[str, str] | None = None, timeout: int = 45) -> tuple[int, str, str]:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    proc = subprocess.run(
        [sys.executable, script_path, *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _run_bridge(args: list[str], env_extra: dict[str, str] | None = None, timeout: int = 45) -> tuple[int, str, str]:
    return _run_script(BRIDGE_SCRIPT, args, env_extra=env_extra, timeout=timeout)


def _run_ssh_bridge(args: list[str], env_extra: dict[str, str] | None = None, timeout: int = 45) -> tuple[int, str, str]:
    return _run_script(SSH_BRIDGE_SCRIPT, args, env_extra=env_extra, timeout=timeout)


def _parse_last_json(text: str) -> dict[str, Any]:
    for line in reversed(text.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
    return {"raw": text}


def _parse_ssh_target(target: str) -> str | None:
    raw = (target or "colab").strip()
    if raw.lower().startswith("ssh:"):
        alias = raw[4:].strip()
        if not alias:
            raise ValueError("SSH target must be formatted as 'ssh:<host_alias>'")
        return alias
    return None


_LOCAL_HTTP_TLS = threading.local()
_LOCAL_HOLDERS: weakref.WeakSet[Any] = weakref.WeakSet()
_LOCAL_HOLDERS_LOCK = threading.Lock()
_JSON_CFG_CACHE: dict[str, tuple[int, int, Any]] = {}


def _close_local_conns_dict(conns: dict[tuple[str, int], http.client.HTTPConnection]) -> None:
    for conn in list(conns.values()):
        with contextlib.suppress(OSError, http.client.HTTPException):
            conn.close()
    conns.clear()


class _LocalPoolHolder:
    def __init__(self) -> None:
        self.conns: dict[tuple[str, int], http.client.HTTPConnection] = {}
        weakref.finalize(self, _close_local_conns_dict, self.conns)


def _close_all_local_conns() -> None:
    with _LOCAL_HOLDERS_LOCK:
        holders = list(_LOCAL_HOLDERS)
    for holder in holders:
        _close_local_conns_dict(holder.conns)


atexit.register(_close_all_local_conns)


def _get_local_conns() -> dict[tuple[str, int], http.client.HTTPConnection]:
    holder: _LocalPoolHolder | None = getattr(_LOCAL_HTTP_TLS, "holder", None)
    if holder is None:
        holder = _LocalPoolHolder()
        _LOCAL_HTTP_TLS.holder = holder
        with _LOCAL_HOLDERS_LOCK:
            _LOCAL_HOLDERS.add(holder)
    return holder.conns


def _get_local_conn(host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    conns = _get_local_conns()
    key = (host, port)
    conn = conns.get(key)
    if conn is not None:
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                conns.pop(key, None)
                with contextlib.suppress(OSError, http.client.HTTPException):
                    conn.close()
                conn = None
    if conn is None:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conns[key] = conn
    return conn


def _drop_local_conn(host: str, port: int) -> None:
    holder: _LocalPoolHolder | None = getattr(_LOCAL_HTTP_TLS, "holder", None)
    if holder is not None:
        conn = holder.conns.pop((host, port), None)
        if conn is not None:
            with contextlib.suppress(OSError, http.client.HTTPException):
                conn.close()


def _http_json_local(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20.0,
) -> tuple[int, Any, str]:
    """Zero-overhead stdlib HTTP/1.1 keep-alive client for local loopback endpoints."""
    if params:
        clean_params = {k: v for k, v in params.items() if v is not None}
        if clean_params:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode(clean_params, doseq=True)}"
    req_headers = {"Accept-Encoding": "gzip", "Connection": "keep-alive"}
    if headers:
        req_headers.update(headers)
    body: bytes | None = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    parsed = urllib.parse.urlparse(url)
    upper_method = method.upper()
    if parsed.scheme.lower() == "http":
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        target = parsed.path or "/"
        if parsed.query:
            target = f"{target}?{parsed.query}"
        for attempt in range(2):
            conn = _get_local_conn(host, port, timeout)
            reused = conn.sock is not None
            try:
                conn.request(upper_method, target, body=body, headers=req_headers)
                resp = conn.getresponse()
                status = int(resp.status)
                raw_bytes = resp.read()
                if (resp.getheader("Connection") or "").lower() == "close":
                    _drop_local_conn(host, port)
                if (resp.getheader("Content-Encoding") or "").lower() == "gzip" and raw_bytes:
                    raw_bytes = gzip.decompress(raw_bytes)
                raw_text = raw_bytes.decode("utf-8", errors="replace")
                break
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                _drop_local_conn(host, port)
                if attempt == 0 and (reused or upper_method in ("GET", "HEAD", "OPTIONS")):
                    continue
                raise urllib.error.URLError(exc) from exc
            except http.client.HTTPException as exc:
                _drop_local_conn(host, port)
                raise urllib.error.URLError(exc) from exc
            except Exception:
                _drop_local_conn(host, port)
                raise
    else:
        req_headers.pop("Connection", None)
        req = urllib.request.Request(url, data=body, headers=req_headers, method=upper_method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(resp.status)
                raw_bytes = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" and raw_bytes:
                    raw_bytes = gzip.decompress(raw_bytes)
                raw_text = raw_bytes.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            status = int(e.code)
            try:
                err_bytes = e.read()
                if (e.headers.get("Content-Encoding") or "").lower() == "gzip" and err_bytes:
                    err_bytes = gzip.decompress(err_bytes)
                raw_text = err_bytes.decode("utf-8", errors="replace")
            finally:
                with contextlib.suppress(OSError, http.client.HTTPException):
                    e.close()
    try:
        parsed_json = json.loads(raw_text) if raw_text else {}
    except json.JSONDecodeError:
        parsed_json = None
    return status, parsed_json, raw_text


def _check_local_gateway() -> dict[str, Any]:
    try:
        status, data, _ = _http_json_local("GET", f"{GATEWAY_URL}/gateway/status", timeout=2.0)
        if status == 200 and isinstance(data, dict):
            return data
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"running": False, "url": GATEWAY_URL}
    return {"running": False, "url": GATEWAY_URL}


def _check_research_server() -> dict[str, Any]:
    try:
        status, data, _ = _http_json_local("GET", f"{RESEARCH_URL}/health", timeout=2.0)
        if status == 200 and isinstance(data, dict):
            data.setdefault("running", True)
            data.setdefault("url", RESEARCH_URL)
            return data
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"running": False, "url": RESEARCH_URL}
    return {"running": False, "url": RESEARCH_URL}


def _research_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 20.0,
    workspace: str = "",
) -> dict[str, Any]:
    url = f"{RESEARCH_URL}{path}"
    headers = {"X-EpochDesk-Workspace": workspace} if workspace else None
    try:
        status, data, raw_text = _http_json_local(
            method, url, params=params, payload=payload, headers=headers, timeout=timeout
        )
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {
            "ok": False,
            "error": f"Unable to reach Research Cockpit server at {RESEARCH_URL}: {e}",
        }
    ok = 200 <= status < 300
    if data is None:
        data = {"ok": ok, "status_code": status, "text": raw_text}
    if isinstance(data, dict):
        data.setdefault("ok", ok)
        data.setdefault("status_code", status)
        return data
    return {"ok": ok, "status_code": status, "data": data}


def _unknown_workspace_error(workspace: str) -> dict[str, Any] | None:
    """The server creates any workspace it is routed to, so a typo on a read would silently return nothing."""
    if not workspace:
        return None
    index = _research_request("GET", "/api/workspaces")
    if not index.get("ok"):
        return index
    names = [str(w.get("name")) for w in index.get("workspaces", [])]
    if workspace in names:
        return None
    return {
        "ok": False,
        "error": (
            f"Unknown research workspace '{workspace}'. Existing: {', '.join(names) or '(none)'}. "
            "Check the spelling, or create it by logging a run there (research_log_run with this workspace)."
        ),
    }


def _count_by(items: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in items:
        value = str(item.get(key) or "")
        counts[value] = counts.get(value, 0) + 1
    return counts


def _workspace_snapshot(workspace: str) -> dict[str, Any]:
    runs = _research_request("GET", "/api/runs", workspace=workspace)
    ideas = _research_request("GET", "/api/ideas", workspace=workspace)
    alerts = _research_request("GET", "/api/alerts", workspace=workspace)
    for resp in (runs, ideas, alerts):
        if not resp.get("ok"):
            return {"ok": False, "workspace": workspace, "error": resp.get("error") or str(resp)}
    return {
        "ok": True,
        "runs": runs.get("runs", []),
        "ideas": ideas.get("ideas", []),
        "open_alerts": [a for a in alerts.get("alerts", []) if not a.get("acknowledged")],
    }


def _pick(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
    return {k: item.get(k) for k in keys}


def _research_overview(workspace: str, limit: int) -> dict[str, Any]:
    if workspace:
        error = _unknown_workspace_error(workspace)
        if error:
            return error
        snap = _workspace_snapshot(workspace)
        if not snap["ok"]:
            return snap
        return {
            "ok": True,
            "workspace": workspace,
            "ui_link": f"{RESEARCH_URL}/#/runs?ws={workspace}",
            "run_counts": _count_by(snap["runs"], "status"),
            "runs": [
                _pick(r, ("id", "name", "group_id", "domain", "status", "idea_id", "summary", "summary_metrics"))
                for r in snap["runs"][: max(1, limit)]
            ],
            "ideas": [_pick(i, ("id", "title", "status", "kill_test")) for i in snap["ideas"]],
            "open_alerts": [_pick(a, ("id", "level", "title", "run_id")) for a in snap["open_alerts"]],
        }
    overview = _research_request("GET", "/api/overview")
    if overview.get("ok") and isinstance(overview.get("workspaces"), list):
        return {
            "ok": True,
            "workspaces": overview["workspaces"],
            "next": "Call research_overview with workspace=<name> for its runs, ideas and alerts.",
        }
    index = _research_request("GET", "/api/workspaces")
    if not index.get("ok"):
        return index
    rows: list[dict[str, Any]] = []
    for ws in index.get("workspaces", []):
        snap = _workspace_snapshot(str(ws.get("name")))
        row: dict[str, Any] = {"workspace": ws.get("name"), "open_in_ui": bool(ws.get("active"))}
        if snap["ok"]:
            row.update(
                runs=_count_by(snap["runs"], "status"),
                ideas=_count_by(snap["ideas"], "status"),
                open_alerts=len(snap["open_alerts"]),
            )
        else:
            row["error"] = snap["error"]
        rows.append(row)
    return {"ok": True, "workspaces": rows, "next": "Call research_overview with workspace=<name> for its runs, ideas and alerts."}


def _rename_keys(payload: dict[str, Any], pairs: tuple[tuple[str, str], ...]) -> dict[str, Any]:
    for src, dst in pairs:
        if src in payload and dst not in payload:
            payload[dst] = payload.pop(src)
    return payload


def _research_log_run(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    run_id = str(arguments.get("run_id") or arguments.get("id") or "").strip()
    is_update = bool(arguments.get("update")) if "update" in arguments else (bool(run_id) and not arguments.get("name"))
    payload = {k: v for k, v in arguments.items() if k not in ("update", "run_id", "seed")}
    if run_id:
        payload["id"] = run_id
    if arguments.get("seed") is not None:
        payload["config"] = {**(payload.get("config") or {}), "seed": arguments["seed"]}
    _rename_keys(payload, (("metrics", "summary_metrics"), ("notes", "summary"), ("group", "group_id")))
    if is_update and run_id:
        return _research_request("PATCH", f"/api/runs/{run_id}", payload=payload, workspace=workspace)
    return _research_request("POST", "/api/runs", payload=payload, workspace=workspace)


def _research_query_runs(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    params = {k: arguments[k] for k in ("domain", "status", "group_id", "idea_id", "q") if str(arguments.get(k) or "").strip()}
    resp = _research_request("GET", "/api/runs", params=params, workspace=workspace)
    runs = resp.get("runs")
    if isinstance(runs, list):
        resp["total"] = len(runs)
        resp["runs"] = runs[: max(1, int(arguments.get("limit") or 50))]
    return resp


def _research_idea(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    action = str(arguments.get("action") or "list").strip().lower()
    idea_id = str(arguments.get("idea_id") or "").strip()
    payload = {k: v for k, v in arguments.items() if k not in ("action", "idea_id")}
    _rename_keys(payload, (("content", "body"), ("linked_run_ids", "linked_runs")))
    routes = {
        "list": ("GET", "/api/ideas", None),
        "get": ("GET", f"/api/ideas/{idea_id}", None),
        "create": ("POST", "/api/ideas", payload),
        "update": ("PUT", f"/api/ideas/{idea_id}", payload),
    }
    if action not in routes:
        raise ValueError(f"Unsupported research_idea action '{action}'. Use list, get, create or update.")
    if action in ("get", "update") and not idea_id:
        raise ValueError(f"`idea_id` is required for action='{action}'. Call research_idea with action='list' to see ids.")
    if action in ("list", "get"):
        error = _unknown_workspace_error(workspace)
        if error:
            return error
    method, path, body = routes[action]
    return _research_request(method, path, payload=body, workspace=workspace)


def _research_publish_html(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    title = str(arguments.get("title") or "").strip()
    html_body = str(arguments.get("html") or "")
    if not title or not html_body:
        raise ValueError("`title` and `html` are required")
    run_id = str(arguments.get("run_id") or "").strip()
    payload = {
        "title": title,
        "html": html_body,
        "filename": str(arguments.get("filename") or "").strip(),
        "run_id": run_id,
    }
    path = f"/api/runs/{run_id}/reports" if run_id else "/api/reports"
    return _research_request("POST", path, payload=payload, workspace=workspace)


def _normalize_paper_paths(raw_path: str) -> tuple[str, str]:
    clean = (raw_path or "").strip()
    if not clean:
        raise ValueError("`path` is required (e.g. 'papers/2402.03300.pdf'). Call research_list_papers to inspect available PDFs.")
    if clean.startswith("/") or ".." in clean.replace("\\", "/").split("/"):
        return clean, clean
    if not clean.lower().endswith(".pdf"):
        clean = f"{clean}.pdf"
    if "/" not in clean:
        clean = f"papers/{clean}"
    return clean, f"{clean[:-4]}.md"


def _research_list_papers(_arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    tree = _research_request(
        "GET", "/api/files/tree", params={"dir": "papers", "include_annotations": "1"}, workspace=workspace
    )
    if not tree.get("ok"):
        return tree
    entries = tree.get("entries") or []
    md_paths = {str(e.get("path") or "") for e in entries if e.get("type") == "file" and str(e.get("path") or "").lower().endswith(".md")}
    papers: list[dict[str, Any]] = []
    for entry in entries:
        rel_path = str(entry.get("path") or "")
        if entry.get("type") != "file" or not rel_path.lower().endswith(".pdf"):
            continue
        md_path = f"{rel_path[:-4]}.md"
        if isinstance(entry.get("annotation_count"), int):
            ann_count = int(entry["annotation_count"])
        else:
            ann = _research_request("GET", "/api/papers/annotations", params={"path": rel_path}, workspace=workspace)
            ann_items = ann.get("items") if ann.get("ok") and isinstance(ann.get("items"), list) else []
            ann_count = len(ann_items)
        papers.append(
            {
                "path": rel_path,
                "name": entry.get("name"),
                "size": entry.get("size", 0),
                "mtime": entry.get("mtime"),
                "has_notes": md_path in md_paths,
                "md_path": md_path if md_path in md_paths else "",
                "annotation_count": ann_count,
            }
        )
    return {"ok": True, "workspace": workspace, "papers": papers, "total": len(papers)}


def _research_read_paper_notes(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    pdf_path, md_path = _normalize_paper_paths(str(arguments.get("path") or ""))
    ann = _research_request("GET", "/api/papers/annotations", params={"path": pdf_path}, workspace=workspace)
    if not ann.get("ok"):
        return ann
    md = _research_request("GET", "/api/files/md", params={"path": md_path}, workspace=workspace)
    if not md.get("ok") and md.get("status_code") != 404:
        return md
    has_notes = bool(md.get("ok"))
    items = ann.get("items") if isinstance(ann.get("items"), list) else []
    return {
        "ok": True,
        "pdf": pdf_path,
        "md_path": md_path,
        "has_notes": has_notes,
        "notes": str(md.get("content") or "") if has_notes else "",
        "mtime": md.get("mtime") if has_notes else None,
        "annotations": items,
        "annotation_count": len(items),
    }


def _research_sync_list(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    return _research_request("GET", "/api/sync/list", workspace=workspace)


def _sync_binding_payload(arguments: dict[str, Any]) -> dict[str, Any]:
    binding_id = str(arguments.get("binding_id") or "").strip()
    if not binding_id:
        raise ValueError("`binding_id` is required. Call research_sync_list to see the bindings of this workspace.")
    return {"binding_id": binding_id}


def _research_sync_preview(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    payload = _sync_binding_payload(arguments)
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    return _research_request("POST", "/api/sync/preview", payload=payload, timeout=120.0, workspace=workspace)


def _research_sync_push(arguments: dict[str, Any], workspace: str) -> dict[str, Any]:
    payload = _sync_binding_payload(arguments)
    expected_hash = str(arguments.get("expected_hash") or "").strip()
    if not expected_hash:
        raise ValueError("`expected_hash` is required. Call research_sync_preview first and pass its hash.")
    error = _unknown_workspace_error(workspace)
    if error:
        return error
    payload["expected_hash"] = expected_hash
    payload["force"] = arguments.get("force") is True
    return _research_request("POST", "/api/sync/push", payload=payload, timeout=300.0, workspace=workspace)


def _load_machine_monitor():
    if SCRIPT_DIR not in sys.path:
        sys.path.insert(0, SCRIPT_DIR)
    import machine_monitor

    return machine_monitor


def _redact_monitor_payload(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    cfg = out.get("config")
    if isinstance(cfg, dict):
        cfg_copy = dict(cfg)
        notif = cfg_copy.get("notifications")
        if isinstance(notif, dict):
            notif_copy = dict(notif)
            raw_url = str(notif_copy.pop("webhook_url", "") or "").strip()
            notif_copy["webhook_configured"] = bool(raw_url)
            cfg_copy["notifications"] = notif_copy
        out["config"] = cfg_copy
    return out


def _fetch_mesh_endpoint(path: str) -> dict[str, Any]:
    try:
        return _research_request("GET", path)
    except (OSError, urllib.error.URLError, RuntimeError, ValueError):
        import mesh_federation

        mgr = mesh_federation.MeshFederationManager(auto_start=False)
        parsed = urllib.parse.urlparse(path)
        qs = urllib.parse.parse_qs(parsed.query)
        payload, _ = mgr.handle_local_api("GET", parsed.path, qs, {})
        return payload


def _mesh_peers(_arguments: dict[str, Any]) -> dict[str, Any]:
    st = _fetch_mesh_endpoint("/api/mesh/status")
    fed = _fetch_mesh_endpoint("/api/mesh/federated")
    return {
        "ok": bool(st.get("ok")),
        "enabled": bool((st.get("config") or {}).get("enabled")),
        "local_node": {
            "node_id": (st.get("config") or {}).get("node_id", ""),
            "display_name": (st.get("config") or {}).get("display_name", ""),
            "transport_mode": ((st.get("config") or {}).get("transport") or {}).get("mode", "lan_direct"),
        },
        "gateway": st.get("gateway") or {},
        "easytier": {
            "running": bool((st.get("easytier") or {}).get("running")),
            "virtual_ip": ((st.get("easytier") or {}).get("topology") or {}).get("virtual_ip", ""),
            "peers": ((st.get("easytier") or {}).get("topology") or {}).get("peers") or [],
        },
        "summary": fed.get("summary") or {},
        "nodes": [n.get("node") for n in (fed.get("nodes") or []) if isinstance(n, dict)],
        "inbound_clients": st.get("inbound_clients") or [],
    }


def _monitor_status(arguments: dict[str, Any]) -> dict[str, Any]:
    node = str(arguments.get("node") or "").strip()
    if node:
        qs = urllib.parse.urlencode({"node": node})
        return _fetch_mesh_endpoint(f"/api/mesh/federated?{qs}")
    mm = _load_machine_monitor()
    if arguments.get("poll") is True:
        payload = mm.run_poll(skip_colab_telemetry=arguments.get("skip_colab_telemetry") is True)
    else:
        payload = mm.get_state_payload()
    cfg = payload.get("config") or {}
    return {
        "ok": bool(payload.get("ok")),
        "error": payload.get("error", ""),
        "enabled": bool(cfg.get("enabled", True)),
        "poll_interval_sec": cfg.get("poll_interval_sec", 30),
        "colab": cfg.get("colab") or {},
        "ssh_hosts": cfg.get("ssh_hosts") or [],
        "watched_processes": cfg.get("watched_processes") or [],
        "colab_snapshot": payload.get("colab_snapshot"),
        "ssh_snapshots": payload.get("ssh_snapshots") or [],
        "unread_count": int(payload.get("unread_count", 0)),
        "recent_alerts": (payload.get("alerts") or [])[:10],
        "actions": payload.get("actions") or [],
        "last_poll_at": payload.get("last_poll_at") or "",
    }


def _monitor_subscribe(arguments: dict[str, Any]) -> dict[str, Any]:
    mm = _load_machine_monitor()
    kind = str(arguments.get("kind") or "").strip().lower()
    if kind == "colab_gpu":
        gpu = str(arguments.get("gpu") or "").strip()
        if not gpu:
            raise ValueError("`gpu` is required when kind='colab_gpu'")
        return _redact_monitor_payload(mm.set_colab_gpu(gpu, arguments.get("subscribed", True) is not False))
    if kind == "ssh_host":
        alias = str(arguments.get("alias") or "").strip()
        if not alias:
            raise ValueError("`alias` is required when kind='ssh_host'")
        return _redact_monitor_payload(mm.set_ssh_host(alias, arguments.get("subscribed", True) is not False))
    if kind == "watch_process":
        backend = str(arguments.get("backend") or "").strip().lower()
        target = str(arguments.get("target") or "").strip()
        pid_raw = arguments.get("pid")
        if not backend or not target or pid_raw is None:
            raise ValueError("`backend`, `target`, and `pid` are required when kind='watch_process'")
        return _redact_monitor_payload(
            mm.watch_process(
                backend,
                target,
                int(pid_raw),
                gpu_index=int(arguments.get("gpu_index") or 0),
                user=str(arguments.get("user") or ""),
                cmd=str(arguments.get("cmd") or ""),
            )
        )
    if kind == "unwatch_process":
        proc_id = str(arguments.get("process_id") or arguments.get("id") or "").strip()
        if not proc_id:
            raise ValueError("`process_id` is required when kind='unwatch_process'")
        return _redact_monitor_payload(mm.unwatch_process(proc_id))
    raise ValueError(f"Unsupported monitor_subscribe kind: {kind!r}")


def _monitor_alerts(arguments: dict[str, Any]) -> dict[str, Any]:
    mm = _load_machine_monitor()
    action = str(arguments.get("action") or "list").strip().lower()
    if action == "ack":
        payload = mm.ack_alerts(str(arguments.get("alert_id") or "").strip())
    elif action == "clear":
        payload = mm.clear_alerts()
    elif action == "list":
        payload = mm.get_state_payload()
    else:
        raise ValueError(f"Unsupported monitor_alerts action: {action!r}. Use list, ack, or clear.")
    alerts = list(payload.get("alerts") or [])
    if action == "list" and arguments.get("unread_only") is True:
        alerts = [a for a in alerts if not a.get("acknowledged")]
    limit = max(1, int(arguments.get("limit") or 50))
    return {
        "ok": bool(payload.get("ok")),
        "error": payload.get("error", ""),
        "action": action,
        "unread_count": int(payload.get("unread_count", 0)),
        "total": len(alerts),
        "alerts": alerts[:limit],
    }


MONITOR_HANDLERS = {
    "monitor_status": _monitor_status,
    "monitor_subscribe": _monitor_subscribe,
    "monitor_alerts": _monitor_alerts,
    "mesh_peers": _mesh_peers,
}


RESEARCH_HANDLERS = {
    "research_overview": lambda args, ws: _research_overview(ws, int(args.get("limit") or 10)),
    "research_log_run": _research_log_run,
    "research_query_runs": _research_query_runs,
    "research_idea": _research_idea,
    "research_publish_html": _research_publish_html,
    "research_export_latex": lambda args, ws: _research_request("POST", "/api/export/latex", payload=dict(args), workspace=ws),
    "research_list_papers": _research_list_papers,
    "research_read_paper_notes": _research_read_paper_notes,
    "research_sync_list": _research_sync_list,
    "research_sync_preview": _research_sync_preview,
    "research_sync_push": _research_sync_push,
}


def _load_json_config(filename: str) -> Any:
    for base in (USER_CONFIG_DIR, REPO_CONFIG_DIR):
        p = os.path.join(base, filename)
        try:
            st = os.stat(p)
        except OSError:
            continue
        cached = _JSON_CFG_CACHE.get(p)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return {"source": p, "items": cached[2]}
        with open(p, "r", encoding="utf-8") as f:
            items = json.load(f)
        _JSON_CFG_CACHE[p] = (st.st_mtime_ns, st.st_size, items)
        return {"source": p, "items": items}
    return {"source": None, "items": []}


def _bridge_args_with_account(args: list[str], account: str = "") -> list[str]:
    clean = (account or "").strip()
    if clean:
        return ["--account", clean, *args]
    return list(args)


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    account = str(arguments.get("account") or "").strip()
    ssh_alias = _parse_ssh_target(str(arguments.get("target") or "colab"))

    if name == "ssh_hosts":
        node = str(arguments.get("node") or "").strip()
        if node:
            qs = urllib.parse.urlencode({"node": node})
            fed = _fetch_mesh_endpoint(f"/api/mesh/federated?{qs}")
            hosts: list[dict[str, Any]] = []
            for env in fed.get("nodes") or []:
                nmeta = env.get("node") or {}
                for snap in env.get("ssh_snapshots") or []:
                    item = dict(snap)
                    item["source_node"] = nmeta
                    hosts.append(item)
            return {"ok": bool(fed.get("ok")), "node_filter": node, "hosts": hosts}
        rc, out, err = _run_ssh_bridge(["hosts"], timeout=20)
        data = _parse_last_json(out)
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        return data

    if name == "colab_status":
        node = str(arguments.get("node") or "").strip()
        if node:
            qs = urllib.parse.urlencode({"node": node})
            fed = _fetch_mesh_endpoint(f"/api/mesh/federated?{qs}")
            items = []
            for env in fed.get("nodes") or []:
                nmeta = env.get("node") or {}
                if ssh_alias:
                    match = next((s for s in (env.get("ssh_snapshots") or []) if s.get("alias") == ssh_alias), None)
                    if match is not None:
                        items.append({"source_node": nmeta, "ssh_snapshot": match})
                else:
                    items.append(
                        {
                            "source_node": nmeta,
                            "colab_snapshot": env.get("colab_snapshot"),
                            "colab_queue": env.get("colab_queue"),
                        }
                    )
            return {"ok": bool(fed.get("ok")), "target": f"ssh:{ssh_alias}" if ssh_alias else "colab", "node_filter": node, "nodes": items}
        if ssh_alias:
            rc, out, err = _run_ssh_bridge(["status", "--host", ssh_alias], timeout=35)
            data = _parse_last_json(out)
            data["target"] = f"ssh:{ssh_alias}"
            data["exit_code"] = rc
            if err and not data.get("ok"):
                data["stderr"] = err
            return data
        rc, out, err = _run_bridge(_bridge_args_with_account(["auth_status"], account), timeout=30)
        data = _parse_last_json(out)
        data["target"] = "colab"
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        data["local_gateway"] = _check_local_gateway()
        data["research_server"] = _check_research_server()
        return data

    if name == "colab_accounts":
        action = str(arguments.get("action") or "status").strip().lower()
        if action == "list":
            rc, out, err = _run_bridge(["accounts_list"], timeout=20)
        elif action == "switch":
            if not account:
                raise ValueError("`account` is required when action='switch'")
            rc, out, err = _run_bridge(["account_switch", account], timeout=30)
        else:
            rc, out, err = _run_bridge(["accounts_status"], timeout=45)
        data = _parse_last_json(out)
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        return data

    if name == "colab_stop_all":
        rc, out, err = _run_bridge(_bridge_args_with_account(["stop_all"], account), timeout=60)
        data = _parse_last_json(out)
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        return data

    if name == "colab_wake":
        gpu = str(arguments.get("gpu") or "G4")
        fallback = str(arguments.get("fallback_gpus") or "A100,L4")
        rounds = max(1, min(int(arguments.get("retry_rounds") or 2), 5))
        idle_min = max(0, int(arguments.get("idle_timeout_minutes") if arguments.get("idle_timeout_minutes") is not None else 30))
        session_cu_cap = max(0.0, float(arguments.get("session_cu_cap") if arguments.get("session_cu_cap") is not None else 30.0))
        balance_floor_cu = max(0.0, float(arguments.get("balance_floor_cu") if arguments.get("balance_floor_cu") is not None else 50.0))
        max_uptime_minutes = max(0, int(arguments.get("max_uptime_minutes") or 0))
        password = secrets.token_urlsafe(36)
        rc, out, err = _run_bridge(
            _bridge_args_with_account(
                [
                    "wake",
                    "--gpu",
                    gpu,
                    "--fallback-gpus",
                    fallback,
                    "--retry-rounds",
                    str(rounds),
                    "--session-cu-cap",
                    str(session_cu_cap),
                    "--balance-floor-cu",
                    str(balance_floor_cu),
                    "--max-uptime-minutes",
                    str(max_uptime_minutes),
                    "--app-py",
                    APP_PY_PATH,
                ],
                account,
            ),
            env_extra={
                "EPOCHDESK_ADMIN_PASSWORD": password,
                "EPOCHDESK_IDLE_TIMEOUT_MINUTES": str(idle_min),
                "EPOCHDESK_COST_GUARD_ENABLED": "1" if (session_cu_cap > 0 or balance_floor_cu > 0 or max_uptime_minutes > 0) else "0",
                "EPOCHDESK_SESSION_CU_CAP": str(session_cu_cap),
                "EPOCHDESK_BALANCE_FLOOR_CU": str(balance_floor_cu),
                "EPOCHDESK_MAX_UPTIME_MINUTES": str(max_uptime_minutes),
            },
            timeout=600,
        )
        url = ""
        actual_gpu = gpu
        logs = []
        wake_err = ""
        for line in out.splitlines():
            if line.startswith("WAKE_URL:"):
                url = line.split(":", 1)[1].strip()
            elif line.startswith("WAKE_GPU:"):
                actual_gpu = line.split(":", 1)[1].strip()
            elif line.startswith("WAKE_ERROR:"):
                wake_err = line.split(":", 1)[1].strip()
            elif line.startswith("WAKE_LOG:"):
                logs.append(line.split(":", 1)[1].strip())

        if url:
            try:
                _http_json_local(
                    "POST",
                    f"{GATEWAY_URL}/gateway/config",
                    payload={"upstream_url": url, "admin_password": password},
                    timeout=2.0,
                )
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                logs.append(f"Local gateway at {GATEWAY_URL} did not accept the new upstream URL: {e}")

        return {
            "ok": bool(url) and not wake_err,
            "exit_code": rc,
            "gpu": actual_gpu,
            "url": url,
            "admin_user": "epochdesk",
            "admin_password": password if url else "",
            "remote_cost_guard": {
                "session_cu_cap": session_cu_cap,
                "balance_floor_cu": balance_floor_cu,
                "max_uptime_minutes": max_uptime_minutes,
            },
            "error": wake_err or (err if not url else ""),
            "logs": logs[-15:],
        }

    if name == "colab_exec":
        command = str(arguments.get("command") or "")
        if not command.strip():
            raise ValueError("`command` must not be empty")
        mode = str(arguments.get("mode") or "shell").strip().lower()
        if mode not in ("shell", "python"):
            mode = "shell"
        timeout_s = max(5, min(int(arguments.get("timeout") or 120), 1800))

        if ssh_alias:
            exec_cmd = command
            if mode == "python":
                exec_cmd = f"python3 -c {json.dumps(command)}"
            ssh_args = ["exec", "--host", ssh_alias, "--cmd", exec_cmd, "--timeout", str(timeout_s)]
            if arguments.get("cwd"):
                ssh_args += ["--cwd", str(arguments["cwd"])]
            if arguments.get("conda_env"):
                ssh_args += ["--conda-env", str(arguments["conda_env"])]
            if arguments.get("cuda_devices"):
                ssh_args += ["--cuda-devices", str(arguments["cuda_devices"])]
            if arguments.get("tmux"):
                ssh_args += ["--tmux", str(arguments["tmux"])]
            rc, out, err = _run_ssh_bridge(ssh_args, timeout=timeout_s + 30)
            data = _parse_last_json(out)
            data["target"] = f"ssh:{ssh_alias}"
            if err and not data.get("ok"):
                data.setdefault("stderr", err)
            data.setdefault("bridge_exit_code", rc)
            return data

        rc, out, err = _run_bridge(
            _bridge_args_with_account(
                ["exec", "--command", command, "--mode", mode, "--timeout", str(timeout_s)],
                account,
            ),
            timeout=timeout_s + 30,
        )
        data = _parse_last_json(out)
        data["target"] = "colab"
        if err and not data.get("ok"):
            data.setdefault("stderr", err)
        data.setdefault("bridge_exit_code", rc)
        return data

    if name == "colab_upload":
        local_path = str(arguments.get("local_path") or "").strip()
        remote_path = str(arguments.get("remote_path") or "").strip()
        if not local_path or not remote_path:
            raise ValueError("`local_path` and `remote_path` are required")
        if ssh_alias:
            rc, out, err = _run_ssh_bridge(
                ["upload", "--host", ssh_alias, "--local", local_path, "--remote", remote_path],
                timeout=300,
            )
            data = _parse_last_json(out)
            data["target"] = f"ssh:{ssh_alias}"
            data["exit_code"] = rc
            if err and not data.get("ok"):
                data["stderr"] = err
            return data
        rc, out, err = _run_bridge(
            _bridge_args_with_account(["upload", local_path, remote_path], account),
            timeout=180,
        )
        data = _parse_last_json(out)
        data["target"] = "colab"
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        return data

    if name == "colab_download":
        remote_path = str(arguments.get("remote_path") or "").strip()
        local_path = str(arguments.get("local_path") or "").strip()
        if not remote_path or not local_path:
            raise ValueError("`remote_path` and `local_path` are required")
        if ssh_alias:
            rc, out, err = _run_ssh_bridge(
                ["download", "--host", ssh_alias, "--remote", remote_path, "--local", local_path],
                timeout=300,
            )
            data = _parse_last_json(out)
            data["target"] = f"ssh:{ssh_alias}"
            data["exit_code"] = rc
            if err and not data.get("ok"):
                data["stderr"] = err
            return data
        rc, out, err = _run_bridge(
            _bridge_args_with_account(["download", remote_path, local_path], account),
            timeout=180,
        )
        data = _parse_last_json(out)
        data["target"] = "colab"
        data["exit_code"] = rc
        if err and not data.get("ok"):
            data["stderr"] = err
        return data

    if name == "colab_gateway_info":
        st = _check_local_gateway()
        comfy_port = st.get("comfy_port")
        return {
            "gateway_url": GATEWAY_URL,
            "openai_base_url": f"{GATEWAY_URL}/v1",
            "anthropic_base_url": GATEWAY_URL,
            "comfy_gateway_url": f"http://127.0.0.1:{comfy_port}" if comfy_port else "",
            "research_url": RESEARCH_URL,
            "research_status": _check_research_server(),
            "status": st,
        }

    if name == "colab_list_models":
        models = _load_json_config("models.json")
        workflows = _load_json_config("comfyui_workflows.json")
        return {
            "models_source": models["source"],
            "models": [
                {
                    "id": m.get("id"),
                    "name": m.get("nameZh") or m.get("nameEn"),
                    "repo_id": m.get("repoId"),
                    "modality": m.get("modality"),
                    "approx_size_gb": m.get("approxSizeGB"),
                }
                for m in (models["items"] if isinstance(models["items"], list) else [])
            ],
            "workflows_source": workflows["source"],
            "comfyui_workflows": [
                {
                    "id": w.get("id"),
                    "title": w.get("title"),
                    "approx_size_gb": w.get("approx_size_gb"),
                    "workflows": w.get("workflows", []),
                }
                for w in (workflows["items"] if isinstance(workflows["items"], list) else [])
            ],
        }

    # --- Machine Auto-Monitoring MCP Tools ---
    monitor_handler = MONITOR_HANDLERS.get(name)
    if monitor_handler:
        return monitor_handler(arguments)

    # --- Research Cockpit MCP Tools ---
    research_handler = RESEARCH_HANDLERS.get(name)
    if research_handler:
        workspace = str(arguments.get("workspace") or "").strip()
        return research_handler({k: v for k, v in arguments.items() if k != "workspace"}, workspace)

    raise ValueError(f"Unknown tool: {name}")


def handle_rpc(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "epochdesk-mcp", "version": "0.1.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        try:
            res = call_tool(tool_name, arguments)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except Exception as e:  # noqa: BLE001 - any tool failure must become an MCP error result, not kill the stdio server
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False)}],
                    "isError": True,
                },
            }

    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main():
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as e:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {e}"},
            }
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_rpc(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
