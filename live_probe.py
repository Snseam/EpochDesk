"""
EpochDesk zero-code active training probe (`live_probe.py`)

Discovers active GPU training processes on connected SSH hosts (via existing
ControlMaster sockets), locates native metric artifacts (`tfevents`,
`trainer_state.json`, `trainer_log.jsonl`, `wandb-history.jsonl`, `metrics.csv`,
`results.csv`, JSONL logs, redirected stdout/stderr logs, or `tmux` panes),
incrementally tails newly appended bytes without installing a remote daemon,
and ingests scalars into `ResearchStore` so curves stream live to the Research
Cockpit without modifying training scripts.
"""

from __future__ import annotations

import ast
import base64
import concurrent.futures
import copy
import csv
import json
import logging
import math
import re
import shlex
import struct
import subprocess
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import research_server
import ssh_bridge

logger = logging.getLogger(__name__)

PROBE_STATE_FILENAME = "probe_state.json"
DEFAULT_POLL_INTERVAL_SEC = 5
DEFAULT_DISCOVER_INTERVAL_SEC = 15
DEFAULT_MAX_READ_BYTES = 262_144
MAX_WHOLE_FILE_BYTES = 2 * 1024 * 1024
AUTO_ATTACH_MIN_SCORE = 65

ARTIFACT_LABELS: dict[str, str] = {
    "tfevents": "TensorBoard",
    "trainer_state": "HF Trainer",
    "trainer_log": "Trainer JSONL",
    "wandb": "W&B Local",
    "csv": "CSV Metrics",
    "jsonl": "JSONL Log",
    "stdout_log": "Stdout Log",
    "tmux_pane": "tmux Pane",
}

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PYTHON_DICT_RE = re.compile(
    r"^(?:\[[^\]]+\]\s*)*(\{[^{}]*'[A-Za-z0-9_./-]+'\s*:\s*[-+0-9eE.]+[^{}]*\})\s*$"
)
GENERIC_KV_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])([A-Za-zΔ][A-Za-z0-9_.-]{0,29})\s*=\s*([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)(?![A-Za-z0-9_./%])"
)
FRACTION_STEP_RE = re.compile(r"(?:^|[\s\[(|])(\d+)\s*/\s*(\d+)(?:[\s\])|,]|$)")
PROGRESS_DONE_RE = re.compile(r"(?:^|[\s\[(|])(\d+)\s*/\s*(\d+)\s+(?:done|completed|steps?|iters?|samples?)\b", re.IGNORECASE)
TQDM_NOISE_RE = re.compile(r"(?:\d+%\|[^|]*\||(?:it|MB|KB|GB|B|file)/s\]|s/(?:it|file)\]|Downloading:|Loading checkpoint shards:)")
CONFIG_BANNER_RE = re.compile(r"\b(?:n_layers|hidden_size|head_dim|vocab_size|num_parameters)\s*=", re.IGNORECASE)
TRACEBACK_RE = re.compile(r"(Traceback \(most recent call last\)|RuntimeError:|CUDA error:|NCCL error:)", re.IGNORECASE)

STDOUT_SKIP_KV_KEYS = frozenset(
    {
        "pid",
        "ppid",
        "port",
        "rank",
        "local_rank",
        "world_size",
        "gpu",
        "gpus",
        "device",
        "cuda",
        "seed",
        "workers",
        "num_workers",
        "batch_size",
        "micro_batch_size",
        "n_layers",
        "n_heads",
        "head_dim",
        "hidden_size",
        "vocab_size",
        "max_len",
        "seq_len",
        "epoch",
        "step",
        "iter",
        "iteration",
        "global_step",
        "elapsed",
        "eta",
        "timeout",
        "rc",
        "code",
        "exit_code",
        "version",
        "id",
        "uid",
        "gid",
        "index",
        "idx",
        "4bit",
        "8bit",
    }
)

META_SKIP_KEYS = frozenset(
    {
        "step",
        "_step",
        "iter",
        "iteration",
        "global_step",
        "current_steps",
        "total_steps",
        "epoch",
        "time",
        "timestamp",
        "_timestamp",
        "wall_time",
        "_runtime",
        "percentage",
        "remaining_time",
        "elapsed_time",
        "eta",
    }
)


# ---------------------------------------------------------------------------
# Remote Python Scripts (stdlib-only, Python 3.8+ compatible, read-only)
# ---------------------------------------------------------------------------

_REMOTE_DISCOVER_PY = r"""
import json, os, re, socket, subprocess, sys, time

cfg = json.loads(sys.stdin.read() or "{}")
max_age = float(cfg.get("max_age_sec", 86400))
now = time.time()

SERVICE_RE = re.compile(
    r"(?:^|/|\s)(?:vllm|sglang|ollama|llama-server|comfyui|ipykernel|jupyter|"
    r"raylet|tensorboard|tritonserver|xorg|gnome-shell|nvidia-persistenced|"
    r"text-generation-launcher|lmdeploy|xinference)(?:\b|/|\.py)",
    re.IGNORECASE,
)
SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    "site-packages", ".cache", ".huggingface", "datasets", "dataset",
    "pretrained", "checkpoints_backup",
}
DIR_FLAGS = {
    "--output_dir", "--output-dir", "--logging_dir", "--logging-dir",
    "--log_dir", "--log-dir", "--logdir", "--save_dir", "--save-dir",
    "--work_dir", "--work-dir", "--run_dir", "--run-dir", "--project",
    "--checkpoint_dir", "--out_dir", "--out-dir", "-o",
}

def run_cmd(args, timeout=4):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return r.stdout if r.returncode == 0 else ""
    except Exception:
        return ""

def safe_float(s, d=0.0):
    s = (s or "").strip()
    if not s or s.lower() in ("n/a", "[n/a]", "[not supported]", "none"):
        return d
    try:
        return float(s)
    except Exception:
        return d

def safe_int(s, d=0):
    return int(round(safe_float(s, float(d))))

def classify_artifact(name, path, is_fd12=False):
    low = name.lower()
    if low.startswith("events.out.tfevents."):
        return "tfevents", 100
    if low == "trainer_state.json":
        return "trainer_state", 95
    if low == "trainer_log.jsonl":
        return "trainer_log", 92
    if low == "wandb-history.jsonl":
        return "wandb", 90
    if low in ("metrics.csv", "results.csv", "scalars.csv", "training_log.csv", "train_metrics.csv", "log.csv"):
        return "csv", 85
    if low.endswith(".log.json") or low in ("scalars.json", "metrics.jsonl", "train_log.jsonl", "log.jsonl", "logs.jsonl"):
        return "jsonl", 80
    if is_fd12:
        return "stdout_log", 70
    if low == "nohup.out" or low.endswith(".log") or (low.startswith("slurm-") and low.endswith(".out")):
        return "stdout_log", 65
    if low.endswith(".jsonl") and any(tok in low for tok in ("metric", "log", "train", "eval", "loss", "history")):
        return "jsonl", 72
    return "", 0

def process_start(pid):
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().rsplit(") ", 1)[1].split()[19]
    except (OSError, IndexError):
        return ""


def read_proc_args(pid):
    try:
        raw = open(f"/proc/{pid}/cmdline", "rb").read()
        parts = [p.decode("utf-8", "replace") for p in raw.split(b"\x00") if p]
        return parts
    except Exception:
        return []

def short_script_name(args, fallback):
    for idx, tok in enumerate(args):
        if tok == "-m" and idx + 1 < len(args):
            return args[idx + 1].split(".")[-1]
        base = os.path.basename(tok)
        if base.endswith((".py", ".sh")) and not base.startswith("-"):
            return base
    if args:
        return os.path.basename(args[0]) or fallback
    return fallback

def extract_flag_dirs(args, cwd):
    out = []
    for idx, tok in enumerate(args):
        val = ""
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k in DIR_FLAGS:
                val = v
        elif tok in DIR_FLAGS and idx + 1 < len(args):
            val = args[idx + 1]
        if not val or val.startswith("-"):
            continue
        expanded = os.path.expanduser(val)
        if not os.path.isabs(expanded) and cwd:
            expanded = os.path.join(cwd, expanded)
        real = os.path.realpath(expanded)
        if os.path.isdir(real) and real not in out:
            out.append(real)
        elif os.path.isfile(real):
            parent = os.path.dirname(real)
            if os.path.isdir(parent) and parent not in out:
                out.append(parent)
    return out[:3]

def is_fd_writable(pid, fd_name):
    try:
        for line in open(f"/proc/{pid}/fdinfo/{fd_name}", "r", encoding="utf-8", errors="ignore"):
            if line.startswith("flags:"):
                flags = int(line.split(":", 1)[1].strip(), 8)
                return (flags & 3) in (1, 2)
    except Exception:
        pass
    return False

gpus = []
uuid_to_gpu = {}
gpu_out = run_cmd([
    "nvidia-smi",
    "--query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
    "--format=csv,noheader,nounits",
])
for line in gpu_out.splitlines():
    cols = [c.strip() for c in line.split(",")]
    if len(cols) < 6:
        continue
    g = {
        "index": safe_int(cols[0]),
        "uuid": cols[1],
        "name": cols[2],
        "util_pct": safe_int(cols[3]),
        "vram_used_mb": safe_int(cols[4]),
        "vram_total_mb": safe_int(cols[5]),
        "temp_c": safe_int(cols[6]) if len(cols) > 6 else 0,
        "power_w": round(safe_float(cols[7]), 1) if len(cols) > 7 else 0.0,
    }
    gpus.append(g)
    uuid_to_gpu[cols[1]] = g

proc_map = {}
app_out = run_cmd([
    "nvidia-smi",
    "--query-compute-apps=gpu_uuid,pid,used_memory,process_name",
    "--format=csv,noheader,nounits",
])
for line in app_out.splitlines():
    cols = [c.strip() for c in line.split(",")]
    if len(cols) < 4:
        continue
    pid = safe_int(cols[1])
    if pid <= 0:
        continue
    g = uuid_to_gpu.get(cols[0], {})
    entry = proc_map.setdefault(pid, {
        "pid": pid,
        "gpu_indices": [],
        "gpu_name": g.get("name", ""),
        "mem_mb": 0,
        "process_name": cols[3],
    })
    if "index" in g and g["index"] not in entry["gpu_indices"]:
        entry["gpu_indices"].append(g["index"])
    entry["mem_mb"] += safe_int(cols[2])

tmux_by_tty = {}
tmux_by_pid = {}
if proc_map:
    tmux_out = run_cmd(["tmux", "list-panes", "-a", "-F", "#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_pid}\t#{pane_tty}"])
    for line in tmux_out.splitlines():
        parts = line.split("\t")
        if len(parts) < 5:
            continue
        target = f"{parts[0]}:{parts[1]}.{parts[2]}"
        tpid = safe_int(parts[3])
        tty = parts[4].strip()
        if tty:
            tmux_by_tty[tty] = target
            if tty.startswith("/dev/"):
                tmux_by_tty[tty[5:]] = target
        if tpid > 0:
            tmux_by_pid[tpid] = target

ps_meta = {}
if proc_map:
    pid_csv = ",".join(str(p) for p in sorted(proc_map)[:32])
    ps_out = run_cmd(["ps", "-o", "pid=,user=,etimes=,tty=,ppid=", "-p", pid_csv])
    for line in ps_out.splitlines():
        parts = line.split()
        if len(parts) >= 5:
            p = safe_int(parts[0])
            ps_meta[p] = {
                "user": parts[1],
                "elapsed_sec": safe_int(parts[2]),
                "tty": parts[3],
                "ppid": safe_int(parts[4]),
            }

processes = []
for pid, info in sorted(proc_map.items(), key=lambda kv: -kv[1]["mem_mb"])[:24]:
    args = read_proc_args(pid)
    cmd = " ".join(args)[:320] if args else info["process_name"]
    try:
        cwd = os.path.realpath(f"/proc/{pid}/cwd")
    except Exception:
        cwd = ""
    meta = ps_meta.get(pid, {})
    tty = meta.get("tty", "")
    tmux_target = tmux_by_tty.get(tty, "") or tmux_by_pid.get(meta.get("ppid", 0), "")
    category = "service" if SERVICE_RE.search(cmd) else "training"
    flag_dirs = extract_flag_dirs(args, cwd)

    found = {}
    def record_art(path, kind, base_score, source, st=None):
        real = os.path.realpath(path)
        if st is None:
            try:
                st = os.stat(real)
            except Exception:
                return
        if not os.path.isfile(real):
            return
        if st.st_size > 200 * 1024 * 1024 and kind != "tfevents":
            return
        if source == "dir_scan" and ("elapsed_sec" not in meta or now - st.st_mtime > meta["elapsed_sec"] + 2):
            return
        score = base_score
        in_output = any(real.startswith(d + os.sep) for d in flag_dirs)
        if source == "dir_scan" and flag_dirs and not in_output:
            return
        if source in ("fd", "fd1", "fd2"):
            score += 60
        if now - st.st_mtime <= 600:
            score += 10
        if in_output:
            score += 5
        if st.st_size == 0:
            score -= 10
        prev = found.get(real)
        if prev is None or score > prev["score"]:
            found[real] = {
                "kind": kind,
                "path": real,
                "size": int(st.st_size),
                "mtime": float(st.st_mtime),
                "source": source,
                "in_output": in_output,
                "file_id": f"{st.st_dev}:{st.st_ino}",
                "score": int(score),
            }

    # 1. Inspect open file descriptors (highest precision)
    fd_dir = f"/proc/{pid}/fd"
    try:
        for fd_name in os.listdir(fd_dir):
            try:
                target = os.readlink(os.path.join(fd_dir, fd_name))
            except Exception:
                continue
            if not target.startswith("/") or target.startswith(("/dev/", "/proc/", "/sys/")):
                continue
            if target.endswith(" (deleted)"):
                continue
            is_fd12 = fd_name in ("1", "2")
            writable = is_fd12 or is_fd_writable(pid, fd_name)
            name = os.path.basename(target)
            kind, bscore = classify_artifact(name, target, is_fd12=is_fd12)
            if kind and writable:
                record_art(target, kind, bscore, f"fd{fd_name}" if is_fd12 else "fd")
    except Exception:
        pass

    # 2. Bounded scan of flag output dirs + cwd
    scan_dirs = list(flag_dirs)
    if cwd and cwd not in scan_dirs and cwd not in ("/", "/root", "/tmp"):
        scan_dirs.append(cwd)
    elif cwd in ("/root",) and not scan_dirs:
        scan_dirs.append(cwd)

    for root_dir in scan_dirs[:4]:
        scanned = 0
        root_depth = root_dir.rstrip(os.sep).count(os.sep)
        for cur, dirs, files in os.walk(root_dir):
            depth = cur.rstrip(os.sep).count(os.sep) - root_depth
            if depth >= 3:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".git")][:40]
            for fn in files:
                scanned += 1
                if scanned > 400:
                    break
                kind, bscore = classify_artifact(fn, os.path.join(cur, fn), is_fd12=False)
                if not kind:
                    continue
                fp = os.path.join(cur, fn)
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                if now - st.st_mtime > max_age:
                    continue
                record_art(fp, kind, bscore, "dir_scan", st=st)
            if scanned > 400:
                break

    artifacts = sorted(found.values(), key=lambda x: (-x["score"], -x["mtime"]))[:6]
    if tmux_target:
        artifacts.append({
            "kind": "tmux_pane",
            "path": tmux_target,
            "size": 0,
            "mtime": now,
            "source": "tmux",
            "score": 55,
        })
        artifacts.sort(key=lambda x: (-x["score"], -x["mtime"]))

    processes.append({
        "pid": pid,
        "gpu_indices": sorted(info["gpu_indices"]),
        "gpu_name": info["gpu_name"],
        "mem_mb": info["mem_mb"],
        "user": meta.get("user", ""),
        "elapsed_sec": meta.get("elapsed_sec", 0),
        "process_start": process_start(pid),
        "short_name": short_script_name(args, info["process_name"]),
        "cwd": cwd,
        "category": category,
        "tmux_target": tmux_target,
        "artifacts": artifacts,
        "best_artifact": artifacts[0] if artifacts else None,
        "ambiguous": bool(artifacts and artifacts[0]["source"] == "dir_scan" and
                          (not artifacts[0]["in_output"] or sum(a.get("in_output", False) for a in artifacts) > 1)),
    })

print(json.dumps({
    "ok": True,
    "hostname": socket.gethostname() or "unknown",
    "probed_at": now,
    "gpus": gpus,
    "processes": processes,
}))
""".strip()


_REMOTE_READ_PY = r"""
import base64, json, os, struct, subprocess, sys

req = json.loads(sys.stdin.read() or "{}")
mode = req.get("mode", "file")
path = os.path.expanduser(str(req.get("path", "")))
offset = max(0, int(req.get("offset", 0) or 0))
max_bytes = max(1024, min(2 * 1024 * 1024, int(req.get("max_bytes", 262144) or 262144)))
pid = int(req.get("pid", 0) or 0)
last_mtime = float(req.get("last_mtime", 0.0) or 0.0)
last_size = int(req.get("last_size", -1) if req.get("last_size") is not None else -1)

pid_alive = None
if pid > 0:
    pid_alive = os.path.isdir(f"/proc/{pid}")
    if pid_alive and req.get("process_start"):
        try:
            with open(f"/proc/{pid}/stat") as stat:
                start = stat.read().rsplit(") ", 1)[1].split()[19]
            if start != req["process_start"]:
                print(json.dumps({"ok": True, "pid_alive": False, "replaced": True}))
                raise SystemExit(0)
        except (OSError, IndexError):
            pid_alive = False

def classify(fn):
    low = fn.lower()
    if low.startswith("events.out.tfevents."):
        return "tfevents", 100
    if low == "trainer_state.json":
        return "trainer_state", 95
    if low == "trainer_log.jsonl":
        return "trainer_log", 92
    if low == "wandb-history.jsonl":
        return "wandb", 90
    if low in ("metrics.csv", "results.csv", "scalars.csv", "training_log.csv", "log.csv"):
        return "csv", 85
    if low.endswith(".log.json") or low.endswith(".jsonl"):
        return "jsonl", 75
    if low == "nohup.out" or low.endswith(".log") or low.endswith(".out"):
        return "stdout_log", 65
    return "", 0

if mode == "resolve":
    if not path:
        print(json.dumps({"ok": False, "error": "Empty path"}))
        raise SystemExit(0)
    real = os.path.realpath(path)
    if os.path.isfile(real):
        k, _ = classify(os.path.basename(real))
        st = os.stat(real)
        print(json.dumps({"ok": True, "path": real, "kind": k or "stdout_log", "file_id": f"{st.st_dev}:{st.st_ino}"}))
        raise SystemExit(0)
    if os.path.isdir(real):
        best = None
        root_depth = real.rstrip(os.sep).count(os.sep)
        scanned = 0
        for cur, dirs, files in os.walk(real):
            if cur.rstrip(os.sep).count(os.sep) - root_depth >= 3:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if not d.startswith(".git") and d != "__pycache__"][:40]
            for fn in files:
                scanned += 1
                if scanned > 600:
                    break
                k, sc = classify(fn)
                if not k:
                    continue
                fp = os.path.join(cur, fn)
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                cand = (sc, st.st_mtime, fp, k)
                if best is None or cand[:2] > best[:2]:
                    best = cand
            if scanned > 600:
                break
        if best:
            st = os.stat(best[2])
            print(json.dumps({"ok": True, "path": best[2], "kind": best[3], "file_id": f"{st.st_dev}:{st.st_ino}"}))
        else:
            print(json.dumps({"ok": False, "error": f"No supported metric log found under {real}"}))
        raise SystemExit(0)
    print(json.dumps({"ok": False, "error": f"Remote path not found: {path}"}))
    raise SystemExit(0)

if mode == "tmux":
    r = subprocess.run(["tmux", "capture-pane", "-p", "-J", "-S", "-200", "-t", path], capture_output=True, text=True, timeout=6)
    if r.returncode != 0:
        print(json.dumps({"ok": False, "error": (r.stderr or "tmux capture failed").strip(), "pid_alive": pid_alive}))
    else:
        print(json.dumps({"ok": True, "text": r.stdout, "pid_alive": pid_alive}))
    raise SystemExit(0)

if not os.path.isfile(path):
    print(json.dumps({"ok": True, "exists": False, "pid_alive": pid_alive, "b64": "", "size": 0, "mtime": 0.0, "offset": offset, "has_more": False}))
    raise SystemExit(0)

st = os.stat(path)
size = int(st.st_size)
mtime = float(st.st_mtime)
file_id = f"{st.st_dev}:{st.st_ino}"
if mode != "whole" and req.get("file_id") and req["file_id"] != file_id:
    print(json.dumps({"ok": True, "pid_alive": False, "replaced": True}))
    raise SystemExit(0)

def fail(message):
    print(json.dumps({"ok": False, "error": message}))
    raise SystemExit(0)

if mode == "whole":
    if last_size == size and abs(mtime - last_mtime) < 1e-4:
        print(json.dumps({"ok": True, "exists": True, "changed": False, "size": size, "mtime": mtime, "pid_alive": pid_alive, "b64": ""}))
        raise SystemExit(0)
    if size > 64 * 1024 * 1024:
        fail("Trainer state exceeds 64 MiB. Select a JSONL or TensorBoard log instead.")
    try:
        with open(path, "rb") as fh:
            history = json.load(fh).get("log_history")
        if not isinstance(history, list):
            raise ValueError()
    except (ValueError, AttributeError, OSError):
        fail("Cannot read trainer_state.json log_history. Check the file or retry after the next save.")
    start = int(req.get("seen_entries", 0))
    if start > len(history):
        start = 0
    end = min(start + 2048, len(history))
    while True:
        raw = json.dumps({"log_history": history[start:end]}, separators=(",", ":")).encode()
        if len(raw) <= max_bytes:
            break
        if end - start <= 1:
            fail("One trainer history entry exceeds 2 MiB. Select another log.")
        end = (start + end) // 2
    print(json.dumps({
        "ok": True, "exists": True, "changed": True, "size": size, "mtime": mtime,
        "history_start": start, "has_more": end < len(history),
        "pid_alive": pid_alive, "b64": base64.b64encode(raw).decode("ascii"),
    }))
    raise SystemExit(0)

reset = False
if size < offset:
    offset = 0
    reset = True

tail_bytes = max(0, int(req.get("tail_bytes", 0) or 0))
if offset == 0 and tail_bytes > 0 and size > tail_bytes:
    offset = size - tail_bytes
    with open(path, "rb") as fh:
        fh.seek(offset - 1)
        if fh.read(1) != b"\n":
            skipped = fh.readline(tail_bytes)
            if skipped.endswith(b"\n"):
                offset += len(skipped)
            else:
                offset = 0

to_read = min(max_bytes, max(0, size - offset))
raw = b""
if to_read > 0:
    with open(path, "rb") as fh:
        fh.seek(offset)
        raw = fh.read(to_read)
        if req.get("kind") == "tfevents" and len(raw) >= 12:
            frame_size = struct.unpack_from("<Q", raw)[0] + 16
            if frame_size > 64 * 1024 * 1024 + 16:
                fail("Invalid or oversized TensorBoard frame. Check the log format or select another file.")
            if len(raw) < frame_size <= size - offset:
                raw += fh.read(frame_size - len(raw))

        elif req.get("kind") != "tfevents" and b"\n" not in raw and offset + len(raw) < size:
            line_limit = 8 * 1024 * 1024
            raw += fh.readline(line_limit + 1 - len(raw))
            if len(raw) > line_limit:
                fail("Log line exceeds 8 MiB. Select a scalar-only log or shorten the record.")

print(json.dumps({
    "ok": True,
    "exists": True,
    "reset": reset,
    "file_id": file_id,
    "size": size,
    "mtime": mtime,
    "offset": offset,
    "bytes_read": len(raw),
    "has_more": (offset + len(raw)) < size,
    "pid_alive": pid_alive,
    "b64": base64.b64encode(raw).decode("ascii") if raw else "",
}))
""".strip()


# ---------------------------------------------------------------------------
# Incremental Parsers (pure Python, zero external dependencies)
# ---------------------------------------------------------------------------


def _extract_tensor_scalar(tblob: bytes) -> float | None:
    """Extract a scalar float from TensorBoard v2 TensorProto bytes."""
    dtype = 0
    float_val: float | None = None
    double_val: float | None = None
    content = b""
    for fnum, wtype, val in research_server._parse_proto_fields(tblob):
        if fnum == 1 and wtype == 0:
            dtype = int(val)
        elif fnum == 4 and wtype == 2:
            content = val
        elif fnum == 5 and wtype == 5 and float_val is None:
            float_val = struct.unpack("<f", val)[0]
        elif fnum == 5 and wtype == 2 and float_val is None and len(val) >= 4:
            float_val = struct.unpack_from("<f", val, 0)[0]
        elif fnum == 6 and wtype == 1 and double_val is None:
            double_val = struct.unpack("<d", val)[0]
        elif fnum == 6 and wtype == 2 and double_val is None and len(val) >= 8:
            double_val = struct.unpack_from("<d", val, 0)[0]
    if float_val is not None:
        return float(float_val)
    if double_val is not None:
        return float(double_val)
    if content:
        if dtype == 1 and len(content) == 4:
            return float(struct.unpack("<f", content)[0])
        if dtype == 2 and len(content) == 8:
            return float(struct.unpack("<d", content)[0])
    return None


def _parse_event_summary_scalars(payload: bytes) -> list[dict[str, Any]]:
    wall_time = 0.0
    step = 0
    summary_blobs: list[bytes] = []
    for fnum, wtype, val in research_server._parse_proto_fields(payload):
        if fnum == 1 and wtype == 1:
            wall_time = struct.unpack("<d", val)[0]
        elif fnum == 2 and wtype == 0:
            step = int(val)
        elif fnum == 5 and wtype == 2:
            summary_blobs.append(val)

    items: list[dict[str, Any]] = []
    for sblob in summary_blobs:
        for sfnum, swtype, sval in research_server._parse_proto_fields(sblob):
            if sfnum != 1 or swtype != 2:
                continue
            tag_name = ""
            simple_val: float | None = None
            tensor_val: float | None = None
            for vfnum, vwtype, vval in research_server._parse_proto_fields(sval):
                if vfnum == 1 and vwtype == 2:
                    tag_name = vval.decode("utf-8", errors="ignore")
                elif vfnum == 2 and vwtype == 5:
                    simple_val = struct.unpack("<f", vval)[0]
                elif vfnum == 8 and vwtype == 2:
                    tensor_val = _extract_tensor_scalar(vval)
            val_out = simple_val if simple_val is not None else tensor_val
            if tag_name and val_out is not None and math.isfinite(val_out):
                items.append(
                    {
                        "key": tag_name,
                        "step": float(step),
                        "wall_time": wall_time if wall_time > 0 else time.time(),
                        "value": float(val_out),
                    }
                )
    return items


def parse_tfevents_incremental(raw: bytes) -> tuple[list[dict[str, Any]], int]:
    """Parse complete TFRecord frames and return (metric_items, consumed_bytes)."""
    pos = 0
    n = len(raw)
    out: list[dict[str, Any]] = []
    while pos + 12 <= n:
        length = struct.unpack_from("<Q", raw, pos)[0]
        frame_end = pos + 12 + length + 4
        if length > 64 * 1024 * 1024 or frame_end > n:
            break
        payload = raw[pos + 12 : pos + 12 + length]
        pos = frame_end
        out.extend(_parse_event_summary_scalars(payload))
    return out, pos


_SENSITIVE = re.compile(
    r"(?i)(?:\b(?:bearer|authorization|password|passwd|secret|token|api[-_]?key|access[-_]?key|"
    r"private[-_]?key|credentials?)\b|(?:[-_])(?:token|secret|password|api[-_]?key)\b|\bhf_[A-Za-z0-9]{10,}|\bsk-[\w-]{12,})"
)


def _safe_log_line(text: str) -> str:
    return "[redacted]" if _SENSITIVE.search(text) else text


def _flatten_numeric_dict(obj: dict[str, Any], prefix: str = "") -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in obj.items():
        if not isinstance(k, str):
            continue
        low = k.lower()
        if (not prefix and low in META_SKIP_KEYS) or low.startswith("_") or _SENSITIVE.search(low):
            continue
        full_k = f"{prefix}/{k}" if prefix else k
        if isinstance(v, bool):
            continue
        if isinstance(v, (int, float)):
            fv = float(v)
            if math.isfinite(fv):
                out[full_k] = fv
        elif isinstance(v, dict) and not prefix:
            out.update(_flatten_numeric_dict(v, prefix=k))
    return out


def _extract_step(obj: dict[str, Any]) -> float | None:
    for key in ("step", "_step", "global_step", "current_steps", "iter", "iteration"):
        val = obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
            return float(val)
    return None


def _extract_epoch(obj: dict[str, Any]) -> float:
    val = obj.get("epoch")
    if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
        return float(val)
    return 0.0


def _extract_wall_time(obj: dict[str, Any]) -> float | None:
    for key in ("wall_time", "_timestamp", "timestamp"):
        val = obj.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool) and float(val) > 1_000_000_000:
            return float(val)
    return None


def parse_trainer_state(raw: bytes, seen_entries: int = 0) -> tuple[list[dict[str, Any]], int]:
    """Parse HuggingFace / LLaMA-Factory `trainer_state.json` `log_history` incrementally."""
    try:
        doc = json.loads(raw.decode("utf-8", errors="ignore"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Invalid trainer_state.json. Retry after the next save.") from exc
    history = doc.get("log_history") if isinstance(doc, dict) else None
    if not isinstance(history, list):
        raise TypeError("Missing trainer_state.json log_history. Check the log format.")
    if len(history) < seen_entries:
        seen_entries = 0
    items: list[dict[str, Any]] = []
    for idx, entry in enumerate(history[seen_entries:], start=seen_entries):
        if not isinstance(entry, dict):
            continue
        metrics = _flatten_numeric_dict(entry)
        if not metrics:
            continue
        step = _extract_step(entry)
        item: dict[str, Any] = {
            "step": step if step is not None else float(idx + 1),
            "epoch": _extract_epoch(entry),
            "metrics": metrics,
        }
        wt = _extract_wall_time(entry)
        if wt is not None:
            item["wall_time"] = wt
        items.append(item)
    return items, len(history)


def _split_complete_lines(raw: bytes) -> tuple[list[str], int]:
    last_nl = raw.rfind(b"\n")
    if last_nl < 0:
        return [], 0
    chunk = raw[: last_nl + 1]
    lines = chunk.decode("utf-8", errors="ignore").splitlines()
    return lines, last_nl + 1


def parse_jsonl_incremental(
    raw: bytes, line_counter: int = 0
) -> tuple[list[dict[str, Any]], int, int, list[dict[str, str]]]:
    """Parse appended JSONL lines (`trainer_log.jsonl`, `wandb-history.jsonl`, MMEngine JSON)."""
    lines, consumed = _split_complete_lines(raw)
    if consumed == 0:
        return [], 0, line_counter, []
    items: list[dict[str, Any]] = []
    alerts: list[dict[str, str]] = []
    for line in lines:
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except ValueError:
            logger.debug("Skipping non-JSON line in JSONL log")
            continue
        if not isinstance(obj, dict):
            continue
        metrics = _flatten_numeric_dict(obj)
        for k, v in obj.items():
            if isinstance(v, float) and not math.isfinite(v):
                alerts.append({"kind": "nan", "line": f"{k}={v}"})
        if not metrics:
            continue
        step = _extract_step(obj)
        if step is None:
            line_counter += 1
            step = float(line_counter)
        else:
            line_counter = max(line_counter, int(step))
        item: dict[str, Any] = {"step": step, "epoch": _extract_epoch(obj), "metrics": metrics}
        wt = _extract_wall_time(obj)
        if wt is not None:
            item["wall_time"] = wt
        items.append(item)
    return items, consumed, line_counter, alerts


def parse_csv_incremental(
    raw: bytes, header: list[str] | None = None, line_counter: int = 0
) -> tuple[list[dict[str, Any]], int, list[str] | None, int]:
    """Parse appended CSV/TSV rows (`metrics.csv`, Ultralytics `results.csv`)."""
    lines, consumed = _split_complete_lines(raw)
    if consumed == 0:
        return [], 0, header, line_counter
    items: list[dict[str, Any]] = []
    cur_header = list(header) if header else None
    delim = "\t" if (lines and "\t" in lines[0] and "," not in lines[0]) else ","

    for line in lines:
        if not line.strip():
            continue
        if '"' not in line:
            row = line.split(delim)
        else:
            try:
                row = next(csv.reader([line], delimiter=delim))
            except (csv.Error, StopIteration):
                logger.debug("Skipping malformed CSV row in metric log")
                continue
        cols = [c.strip() for c in row]
        if cur_header is None:
            # First line is header unless all tokens are numeric
            if any(not _is_float_token(c) for c in cols if c):
                cur_header = cols
                continue
            cur_header = [f"col_{i}" for i in range(len(cols))]
        row_map = {cur_header[i]: cols[i] for i in range(min(len(cur_header), len(cols))) if cur_header[i]}
        step: float | None = None
        epoch = 0.0
        metrics: dict[str, float] = {}
        for k, v in row_map.items():
            if not v or _SENSITIVE.search(k):
                continue
            try:
                fv = float(v)
            except ValueError:
                continue
            if not math.isfinite(fv):
                continue
            kl = k.lower()
            if kl in ("step", "iter", "iteration", "global_step"):
                step = fv
            elif kl == "epoch":
                epoch = fv
                if step is None:
                    step = fv
            elif kl not in ("wall_time", "timestamp", "time"):
                metrics[k] = fv
        if not metrics:
            continue
        if step is None:
            line_counter += 1
            step = float(line_counter)
        else:
            line_counter = max(line_counter, int(step))
        items.append({"step": step, "epoch": epoch, "metrics": metrics})
    return items, consumed, cur_header, line_counter


def _is_float_token(tok: str) -> bool:
    try:
        float(tok)
        return True
    except ValueError:
        return False


def _parse_python_dict_line(line: str) -> dict[str, Any] | None:
    m = PYTHON_DICT_RE.match(line.strip())
    if not m:
        return None
    try:
        parsed = ast.literal_eval(m.group(1))
        return parsed if isinstance(parsed, dict) else None
    except (SyntaxError, ValueError):
        return None


def _extract_generic_kv_metrics(seg: str) -> dict[str, float]:
    if TQDM_NOISE_RE.search(seg) or CONFIG_BANNER_RE.search(seg):
        return {}
    out: dict[str, float] = {}
    for m in GENERIC_KV_RE.finditer(seg):
        k = m.group(1)
        if k.lower() in STDOUT_SKIP_KV_KEYS:
            continue
        try:
            fv = float(m.group(2))
        except ValueError:
            continue
        if math.isfinite(fv):
            out[k] = fv
    return out


def _parse_stdout_lines(
    lines: list[str], line_counter: int
) -> tuple[list[dict[str, Any]], int, list[dict[str, str]], list[str]]:
    items: list[dict[str, Any]] = []
    alerts: list[dict[str, str]] = []
    clean_tail: deque[str] = deque(maxlen=20)
    for raw_line in lines:
        # Handle tqdm carriage-return updates cleanly by taking non-empty segments
        segments = [seg.strip() for seg in ANSI_RE.sub("", raw_line).split("\r") if seg.strip()]
        for seg in segments:
            seg = _safe_log_line(seg)
            is_tqdm = bool(TQDM_NOISE_RE.search(seg))
            if not is_tqdm:
                clean_tail.append(seg[:240])

            metrics, step, epoch, alert_kind = research_server.parse_stdout_metrics(seg)
            if alert_kind:
                alerts.append({"kind": alert_kind, "line": seg[:300]})
            elif TRACEBACK_RE.search(seg):
                alerts.append({"kind": "crash_hint", "line": seg[:300]})

            if not metrics:
                py_dict = _parse_python_dict_line(seg)
                if py_dict:
                    metrics = _flatten_numeric_dict(py_dict)
                    if step is None:
                        st_val = _extract_step(py_dict)
                        step = int(st_val) if st_val is not None else None
                    if epoch is None and "epoch" in py_dict:
                        epoch = _extract_epoch(py_dict)

            if not metrics:
                metrics = _extract_generic_kv_metrics(seg)

            prog_m = PROGRESS_DONE_RE.search(seg)
            if prog_m:
                cur_n, tot_n = int(prog_m.group(1)), int(prog_m.group(2))
                if tot_n > 0:
                    metrics = dict(metrics)
                    metrics.setdefault("progress_pct", round((cur_n / tot_n) * 100.0, 2))
                    if step is None:
                        step = cur_n

            if not metrics:
                continue

            if step is None:
                fm = FRACTION_STEP_RE.search(seg)
                if fm:
                    step = int(fm.group(1))
            if step is None:
                line_counter += 1
                step = line_counter
            else:
                line_counter = max(line_counter, int(step))
            items.append({"step": float(step), "epoch": float(epoch or 0.0), "metrics": metrics})
    return items, line_counter, alerts, list(clean_tail)[-12:]


def parse_stdout_incremental(
    raw: bytes, line_counter: int = 0
) -> tuple[list[dict[str, Any]], int, int, list[dict[str, str]], list[str]]:
    """Parse appended plain-text training log lines (regex + HF dict + custom key=val + OOM/NaN)."""
    lines, consumed = _split_complete_lines(raw)
    if consumed == 0:
        return [], 0, line_counter, [], []
    items, next_counter, alerts, clean_tail = _parse_stdout_lines(lines, line_counter)
    return items, consumed, next_counter, alerts, clean_tail


def parse_tmux_snapshot(
    text: str, prev_tail: list[str] | None = None, line_counter: int = 0
) -> tuple[list[dict[str, Any]], list[str], int, list[dict[str, str]], list[str]]:
    """Diff a fresh `tmux capture-pane` snapshot against the previous tail and parse new lines."""
    lines = [_safe_log_line(ln.rstrip()) for ln in (text or "").splitlines() if ln.strip()]
    prev = [ln for ln in (prev_tail or []) if ln]
    new_lines = lines
    if prev and lines:
        max_k = min(len(prev), len(lines), 40)
        matched = False
        for k in range(max_k, 0, -1):
            anchor = prev[-k:]
            # Search from the end backwards to handle repeated identical lines
            for idx in range(len(lines) - k, -1, -1):
                if lines[idx : idx + k] == anchor:
                    new_lines = lines[idx + k :]
                    matched = True
                    break
            if matched:
                break
    items, next_counter, alerts, clean_tail = _parse_stdout_lines(new_lines, line_counter)
    return items, lines[-40:], next_counter, alerts, clean_tail


# ---------------------------------------------------------------------------
# SSH Execution Backend (injectable via ProbeDeps for offline unit tests)
# ---------------------------------------------------------------------------


def _default_list_connected_hosts() -> list[str]:
    try:
        candidates = [(str(h.get("alias") or "").strip(), h) for h in ssh_bridge.list_hosts()]
        candidates = [(a, h) for a, h in candidates if a]
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("Failed to list connected SSH hosts: %s", exc)
        return []
    if not candidates:
        return []
    if len(candidates) == 1:
        a, h = candidates[0]
        try:
            return [a] if ssh_bridge.is_control_connected(a, h) else []
        except (OSError, ValueError, RuntimeError):
            return []
    connected: list[str] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(candidates))) as pool:
        checks = [(a, pool.submit(ssh_bridge.is_control_connected, a, h)) for a, h in candidates]
        for a, fut in checks:
            try:
                if fut.result():
                    connected.append(a)
            except (OSError, ValueError, RuntimeError):
                pass
    return connected


def _default_run_remote_python(host: str, script: str, payload: dict[str, Any], timeout: float = 15.0) -> dict[str, Any]:
    spec = ssh_bridge.get_host_spec(host)
    if not ssh_bridge.is_control_connected(host, spec):
        return {"ok": False, "error": f"SSH host '{host}' is not connected"}
    args, target = ssh_bridge._build_ssh_base_args(host, spec, use_control=True)
    b64_script = base64.b64encode(script.encode("utf-8")).decode("ascii")
    remote_cmd = (
        'PY=""; '
        'for _p in "$(command -v python3 2>/dev/null)" "$(command -v python 2>/dev/null)" '
        '"$HOME/miniconda3/bin/python3" "$HOME/anaconda3/bin/python3" '
        '"/opt/conda/bin/python3" "/usr/local/bin/python3" "/usr/bin/python3"; do '
        '[ -n "$_p" ] && [ -x "$_p" ] && PY="$_p" && break; done; '
        '[ -n "$PY" ] || { printf \'%s\\n\' \'{"ok":false,"error":"python3 not found on remote host"}\'; exit 0; }; '
        f'exec "$PY" -c "import base64,sys; exec(base64.b64decode(sys.argv[1]))" {shlex.quote(b64_script)}'
    )
    cmd = args + ["-o", "BatchMode=yes", target, "sh -c " + shlex.quote(remote_cmd)]
    try:
        res = subprocess.run(
            cmd,
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip() or f"SSH exit code {res.returncode}"
            return {"ok": False, "error": err}
        out_text = (res.stdout or "").strip()
        if not out_text:
            return {"ok": False, "error": "Empty response from remote probe"}
        # Take the last JSON line in case login shell printed a banner
        for line in reversed(out_text.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                parsed = json.loads(line)
                if isinstance(parsed, dict):
                    return parsed
        return {"ok": False, "error": f"Unparseable remote probe output: {out_text[:180]}"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Remote probe timed out after {timeout:.0f}s"}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}


@dataclass
class ProbeDeps:
    list_connected_hosts: Callable[[], list[str]] = _default_list_connected_hosts
    run_remote_python: Callable[[str, str, dict[str, Any], float], dict[str, Any]] = _default_run_remote_python
    now: Callable[[], float] = time.time


# ---------------------------------------------------------------------------
# Helpers for Run Naming & Artifact Inference
# ---------------------------------------------------------------------------


def infer_artifact_kind(path: str, explicit_kind: str = "") -> str:
    k = (explicit_kind or "").strip().lower()
    if k in ARTIFACT_LABELS:
        return k
    name = Path(path).name.lower()
    if name.startswith("events.out.tfevents."):
        return "tfevents"
    if name == "trainer_state.json":
        return "trainer_state"
    if name == "trainer_log.jsonl":
        return "trainer_log"
    if name == "wandb-history.jsonl":
        return "wandb"
    if name.endswith((".csv", ".tsv")):
        return "csv"
    if name.endswith((".jsonl", ".log.json")):
        return "jsonl"
    return "stdout_log"


def derive_run_name(host: str, pid: int, short_name: str, remote_path: str, cwd: str) -> str:
    if short_name:
        base = re.sub(r"\.(py|sh)$", "", short_name)
    elif remote_path:
        p = Path(remote_path)
        parent_name = p.parent.name if p.parent.name not in ("", "files", "logs", "runs") else ""
        base = parent_name or p.stem
    elif cwd:
        base = Path(cwd).name
    else:
        base = "training"
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("_")[:36] or "job"
    return f"{host}/{base}#{pid}" if pid > 0 else f"{host}/{base}"


def infer_domain_from_cmd(cmd: str) -> str:
    low = (cmd or "").lower()
    if any(k in low for k in ("ppo", "grpo", "dpo", "rlhf", "gym", "mujoco", "isaac", "verl", "openrlhf")):
        return "rl"
    if any(k in low for k in ("yolo", "mmdet", "diffusers", "sdxl", "flux", "vit", "resnet", "imagenet", "coco")):
        return "cv"
    if any(k in low for k in ("sft", "lora", "llamafactory", "trl", "unsloth", "axolotl", "deepspeed", "megatron", "qwen", "llama", "llm")):
        return "llm"
    return "general"


# ---------------------------------------------------------------------------
# LiveProbeManager
# ---------------------------------------------------------------------------


class LiveProbeManager:
    """Manages active discovery snapshots, persisted watchers, and incremental polling."""

    def __init__(
        self,
        store: research_server.ResearchStore,
        *,
        deps: ProbeDeps | None = None,
        auto_start: bool = False,
    ) -> None:
        self.store = store
        self.deps = deps or ProbeDeps()
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._active_hosts: dict[str, tuple[str, float]] = {}  # host -> (workspace, last_seen_ts)
        self._discoveries: dict[str, dict[str, Any]] = {}  # host -> discovery payload
        self._last_discover_ts: dict[str, float] = {}
        self._last_connected_scan_ts: float = float("-inf")
        self._scan_in_flight: set[str] = set()
        self._poll_in_flight: set[str] = set()
        self._ws_states: dict[str, dict[str, Any]] = {}

        if auto_start:
            self.start()

    # ---- Persistence per workspace ----

    def _state_file(self, ws: str) -> Path:
        return self.store.workspace_dir(ws) / PROBE_STATE_FILENAME

    def _default_ws_state(self) -> dict[str, Any]:
        return {
            "auto_track": True,
            "poll_interval_sec": DEFAULT_POLL_INTERVAL_SEC,
            "watchers": [],
            "ignored": [],
        }

    def _get_ws_state(self, ws: str | None = None) -> tuple[str, dict[str, Any]]:
        ws_name = research_server._safe_name(ws or self.store.active_workspace, "default")
        if ws_name in self._ws_states:
            return ws_name, self._ws_states[ws_name]
        state = self._default_ws_state()
        sf = self._state_file(ws_name)
        if sf.is_file():
            try:
                loaded = json.loads(sf.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    state["auto_track"] = bool(loaded.get("auto_track", True))
                    state["poll_interval_sec"] = max(2, min(60, int(loaded.get("poll_interval_sec", DEFAULT_POLL_INTERVAL_SEC))))
                    if isinstance(loaded.get("watchers"), list):
                        state["watchers"] = loaded["watchers"]
                        for watcher in state["watchers"]:
                            self._sanitize_watcher(watcher)
                    if isinstance(loaded.get("ignored"), list):
                        state["ignored"] = loaded["ignored"]
            except (OSError, ValueError) as exc:
                logger.debug("Failed to load probe state %s: %s", sf, exc)
        self._ws_states[ws_name] = state
        return ws_name, state

    @staticmethod
    def _sanitize_watcher(watcher: dict[str, Any]) -> None:
        watcher.pop("cmd", None)
        watcher["last_error"] = _safe_log_line(watcher.get("last_error", ""))
        watcher["tail_lines"] = [_safe_log_line(line) for line in watcher.get("tail_lines", [])]
        cursor = watcher.setdefault("cursor", {})
        cursor["last_tmux_tail"] = [_safe_log_line(line) for line in cursor.get("last_tmux_tail", [])]

    def _save_ws_state(self, ws_name: str) -> None:
        state = self._ws_states.get(ws_name)
        if state is None:
            return
        sf = self._state_file(ws_name)
        sf.parent.mkdir(parents=True, exist_ok=True)
        tmp = sf.parent / f".{sf.name}.{uuid.uuid4().hex[:6]}.tmp"
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(sf)

    def _emit_probe_update(self, ws_name: str, reason: str = "update") -> None:
        self.store._emit("probe_updated", {"reason": reason, "ts": self.deps.now()}, ws_name)

    # ---- Background worker lifecycle ----

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._loop, name="EpochDeskLiveProbe", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._tick_once()
            except (OSError, ValueError, RuntimeError) as exc:
                logger.debug("Live probe loop tick error: %s", exc)
            self._stop_event.wait(2.0)

    def _tick_once(self) -> None:
        now = self.deps.now()
        # 1. Discover on connected/active SSH hosts periodically
        hosts_to_scan: list[tuple[str, str]] = []
        should_list_connected = False
        with self._lock:
            for host, (ws, last_seen) in list(self._active_hosts.items()):
                if now - last_seen > 180:
                    continue
                if now - self._last_discover_ts.get(host, 0.0) >= DEFAULT_DISCOVER_INTERVAL_SEC:
                    hosts_to_scan.append((host, ws))
            if not hosts_to_scan and (now - self._last_connected_scan_ts) >= DEFAULT_DISCOVER_INTERVAL_SEC:
                self._last_connected_scan_ts = now
                should_list_connected = True
        if should_list_connected:
            for host in self.deps.list_connected_hosts():
                with self._lock:
                    if now - self._last_discover_ts.get(host, 0.0) >= DEFAULT_DISCOVER_INTERVAL_SEC:
                        hosts_to_scan.append((host, self.store.active_workspace))
        if len(hosts_to_scan) == 1:
            try:
                self.scan_host(hosts_to_scan[0][0], ws_name=hosts_to_scan[0][1])
            except (OSError, ValueError, RuntimeError) as exc:
                logger.debug("Live probe scan_host error: %s", exc)
        elif len(hosts_to_scan) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(hosts_to_scan))) as pool:
                futs = [pool.submit(self.scan_host, host, ws_name=ws) for host, ws in hosts_to_scan]
                for f in futs:
                    try:
                        f.result()
                    except (OSError, ValueError, RuntimeError) as exc:
                        logger.debug("Live probe scan_host error: %s", exc)

        # 2. Poll active watchers due for refresh
        due: list[tuple[str, str]] = []
        with self._lock:
            ws_names = list(self._ws_states.keys()) or [self.store.active_workspace]
            for ws_name in ws_names:
                _, st = self._get_ws_state(ws_name)
                interval = float(st.get("poll_interval_sec", DEFAULT_POLL_INTERVAL_SEC))
                for w in st["watchers"]:
                    if not w.get("active"):
                        continue
                    if now - float(w.get("last_poll_at", 0.0)) >= interval:
                        due.append((ws_name, w["id"]))
        if len(due) == 1:
            try:
                self.poll_watcher(due[0][1], ws_name=due[0][0])
            except (OSError, ValueError, RuntimeError) as exc:
                logger.debug("Live probe poll_watcher error: %s", exc)
        elif len(due) > 1:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(due))) as pool:
                futs = [pool.submit(self.poll_watcher, wid, ws_name=ws_name) for ws_name, wid in due]
                for f in futs:
                    try:
                        f.result()
                    except (OSError, ValueError, RuntimeError) as exc:
                        logger.debug("Live probe poll_watcher error: %s", exc)

    def note_active_host(self, host: str, ws_name: str | None = None) -> None:
        """Called when SSH telemetry arrives; marks host active and nudges async discovery."""
        alias = (host or "").strip()
        if not alias:
            return
        ws = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        now = self.deps.now()
        should_spawn = False
        with self._lock:
            self._active_hosts[alias] = (ws, now)
            if (
                self._thread is not None
                and self._thread.is_alive()
                and alias not in self._scan_in_flight
                and now - self._last_discover_ts.get(alias, 0.0) >= DEFAULT_DISCOVER_INTERVAL_SEC
            ):
                self._scan_in_flight.add(alias)
                should_spawn = True
        if should_spawn:
            threading.Thread(
                target=self._scan_host_bg,
                args=(alias, ws),
                daemon=True,
            ).start()

    def _scan_host_bg(self, host: str, ws_name: str) -> None:
        try:
            self.scan_host(host, ws_name=ws_name)
        finally:
            with self._lock:
                self._scan_in_flight.discard(host)

    # ---- Ignored matching ----

    @staticmethod
    def _is_ignored(ignored: list[dict[str, Any]], host: str, pid: int = 0, remote_path: str = "") -> bool:
        for item in ignored:
            if item.get("host") != host:
                continue
            if pid > 0 and item.get("pid") == pid:
                return True
            if remote_path and item.get("remote_path") == remote_path:
                return True
        return False

    # ---- Discovery & Auto-Attach ----

    def scan_host(self, host: str, *, ws_name: str | None = None, allow_auto_attach: bool = True) -> dict[str, Any]:
        alias = (host or "").strip()
        if not alias:
            return {"ok": False, "error": "Missing SSH host alias"}
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        now = self.deps.now()
        with self._lock:
            self._last_discover_ts[alias] = now
            self._active_hosts[alias] = (ws_clean, now)

        res = self.deps.run_remote_python(alias, _REMOTE_DISCOVER_PY, {"max_age_sec": 86400}, 15.0)
        if not res.get("ok"):
            err_snap = {
                "ok": False,
                "host": alias,
                "probed_at": now,
                "error": _safe_log_line(str(res.get("error") or "Discovery failed")),
                "gpus": [],
                "processes": [],
            }
            with self._lock:
                self._discoveries[alias] = err_snap
            self._emit_probe_update(ws_clean, "scan_error")
            return err_snap

        snap = {
            "ok": True,
            "host": alias,
            "hostname": str(res.get("hostname") or alias),
            "probed_at": float(res.get("probed_at") or now),
            "gpus": res.get("gpus") or [],
            "processes": [{k: v for k, v in proc.items() if k != "cmd"} for proc in res.get("processes") or []],
        }
        auto_candidates: list[dict[str, Any]] = []
        with self._lock:
            self._discoveries[alias] = snap
            _, st = self._get_ws_state(ws_clean)
            if allow_auto_attach and st.get("auto_track"):
                auto_candidates = self._select_auto_attach_candidates(alias, snap["processes"], st)

        attached_ids: list[str] = []
        for proc in auto_candidates:
            art = proc["best_artifact"]
            att = self.attach_watcher(
                host=alias,
                pid=int(proc["pid"]),
                remote_path=str(art["path"]),
                artifact_kind=str(art["kind"]),
                short_name=str(proc.get("short_name") or ""),
                cwd=str(proc.get("cwd") or ""),
                process_start=proc.get("process_start", ""),
                file_id=art.get("file_id", ""),
                gpu_name=str(proc.get("gpu_name") or ""),
                ws_name=ws_clean,
                auto_attached=True,
                poll_now=True,
            )
            if att.get("ok") and att.get("watcher"):
                attached_ids.append(att["watcher"]["id"])

        self._emit_probe_update(ws_clean, "scan")
        return {**snap, "auto_attached": attached_ids}

    @staticmethod
    def _blocks_auto(w, host, proc, art):
        if w["host"] != host or w.get("finished") or (not w["active"] and w.get("pid_alive") is False):
            return False
        same_path = w["remote_path"] == art["path"]
        if w.get("active"):
            return same_path or w.get("pid") == proc.get("pid")
        if w.get("pid") and w["pid"] != proc.get("pid"):
            return False
        if w.get("process_start") and proc.get("process_start") != w["process_start"]:
            return False
        if w.get("file_id") and art.get("file_id") and art["file_id"] != w["file_id"]:
            return False
        return same_path or bool(w.get("pid"))

    def _select_auto_attach_candidates(
        self, host: str, processes: list[dict[str, Any]], ws_state: dict[str, Any]
    ) -> list[dict[str, Any]]:
        ignored = ws_state.get("ignored") or []
        chosen: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for proc in processes:
            if proc.get("category") != "training" or proc.get("ambiguous"):
                continue
            art = proc.get("best_artifact")
            if not isinstance(art, dict):
                continue
            if int(art.get("score") or 0) < AUTO_ATTACH_MIN_SCORE:
                continue
            pid = int(proc.get("pid") or 0)
            rpath = str(art.get("path") or "")
            if not rpath or rpath in seen_paths:
                continue
            if any(self._blocks_auto(w, host, proc, art) for w in ws_state["watchers"]):
                continue
            if self._is_ignored(ignored, host, pid=pid, remote_path=rpath):
                continue
            seen_paths.add(rpath)
            chosen.append(proc)
        return chosen

    def scan_all_connected(self, *, host: str = "", ws_name: str | None = None) -> dict[str, Any]:
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        if host:
            targets = [host.strip()]
        else:
            connected = list(self.deps.list_connected_hosts())
            with self._lock:
                recent_active = [
                    h
                    for h, (_, ts) in self._active_hosts.items()
                    if self.deps.now() - ts <= 180 and h not in connected
                ]
            targets = connected + recent_active
        results = [self.scan_host(h, ws_name=ws_clean) for h in targets]
        return {"ok": True, "scanned_hosts": targets, "results": results, **self.get_status(ws_name=ws_clean)}

    # ---- Attach / Detach / Ignore / Config ----

    def _new_watcher(self, st, ws_clean, *, alias, pid, short_name, rpath, cwd, kind, run_name,
                     gpu_name, process_start, file_id, auto_attached):
        final_name = (run_name or "").strip() or derive_run_name(alias, pid, short_name, rpath, cwd)
        domain = infer_domain_from_cmd(short_name)
        run = self.store.create_run(
            {
                "name": final_name,
                "domain": domain,
                "status": "running",
                "gpu_type": gpu_name,
                "compute_source": "ssh",
                "host": alias,
                "tags": ["auto-probe", alias, kind],
                "config": {
                    "probe_host": alias,
                    "probe_pid": pid,
                    "probe_kind": kind,
                    "probe_path": rpath,
                    "cwd": cwd,
                },
                "summary": f"Auto-probed ({ARTIFACT_LABELS.get(kind, kind)}) from {alias}:{Path(rpath).name}",
            },
            ws_name=ws_clean,
        )
        wid = f"watch_{uuid.uuid4().hex[:8]}"
        watcher = {
            "id": wid,
            "workspace": ws_clean,
            "host": alias,
            "pid": int(pid),
            "run_id": run["id"],
            "run_name": run["name"],
            "artifact_kind": kind,
            "remote_path": rpath,
            "short_name": short_name,
            "cwd": cwd,
            "process_start": process_start,
            "file_id": file_id,
            "gpu_name": gpu_name,
            "active": True,
            "auto_attached": bool(auto_attached),
            "created_at": self.deps.now(),
            "last_poll_at": 0.0,
            "last_data_at": 0.0,
            "points_ingested": 0,
            "pid_alive": True if pid > 0 else None,
            "idle_after_exit": 0,
            "saw_error_alert": False,
            "last_error": "",
            "cursor": {
                "offset": 0,
                "header": None,
                "seen_entries": 0,
                "line_counter": 0,
                "last_mtime": 0.0,
                "last_size": -1,
                "last_tmux_tail": [],
            },
        }
        st["watchers"].insert(0, watcher)
        # Remove from ignored if user explicitly re-attached
        st["ignored"] = [
            ig
            for ig in st["ignored"]
            if not (ig.get("host") == alias and (ig.get("remote_path") == rpath or (pid > 0 and ig.get("pid") == pid)))
        ]
        return wid

    def _reusable(self, w, ws, *, pid, process_start, file_id):
        if w.get("finished") or w.get("deleted") or w.get("closed_by_user"):
            return False
        if pid and w.get("pid") and w["pid"] != pid:
            return False
        if process_start and w.get("process_start") and process_start != w["process_start"]:
            return False
        if file_id and w.get("file_id") and file_id != w["file_id"] and w["artifact_kind"] != "trainer_state":
            return False
        run = self.store.get_run(w["run_id"], ws_name=ws)
        return run is not None and run["status"] == "running"

    def _resolve_artifact(self, alias, path, kind, *, auto_attached, file_id):
        if kind == "tmux_pane":
            return path, kind, file_id
        if not auto_attached:
            resolved = self.deps.run_remote_python(alias, _REMOTE_READ_PY, {"mode": "resolve", "path": path}, 12.0)
            if not resolved.get("ok"):
                message = resolved.get("error") or "Cannot resolve the path. Check the log and SSH connection."
                raise ValueError(_safe_log_line(str(message)))
            path = str(resolved.get("path") or path)
            file_id = str(resolved.get("file_id") or "")
            kind = kind or str(resolved.get("kind") or "")
        return path, infer_artifact_kind(path, kind), file_id

    def _activate_watcher(self, ws, *, alias, pid, rpath, process_start, file_id, **metadata):
        with self._lock:
            _, st = self._get_ws_state(ws)
            existing = next((w for w in st["watchers"] if w["host"] == alias and w["remote_path"] == rpath), None)
            if existing and self._reusable(existing, ws, pid=pid, process_start=process_start, file_id=file_id):
                existing["active"] = True
                if pid:
                    existing.update(pid=pid, process_start=process_start)
                wid = existing["id"]
            else:
                if existing and existing["active"]:
                    existing.update(active=False, finished=True)
                    self.store.update_run(existing["run_id"], {"status": "done"}, ws_name=ws)
                wid = self._new_watcher(
                    st, ws, alias=alias, pid=pid, rpath=rpath, process_start=process_start, file_id=file_id, **metadata,
                )
            self._save_ws_state(ws)
            return wid

    def _poll_on_attach(self, wid, ws):
        for _ in range(4):
            outcome = self.poll_watcher(wid, ws_name=ws)
            if not outcome.get("ok") or not outcome.get("has_more"):
                break
        return outcome

    def attach_watcher(
        self,
        *,
        host: str,
        remote_path: str = "",
        artifact_kind: str = "",
        pid: int = 0,
        run_name: str = "",
        short_name: str = "",
        cwd: str = "",
        process_start: str = "",
        file_id: str = "",
        gpu_name: str = "",
        ws_name: str | None = None,
        auto_attached: bool = False,
        poll_now: bool = True,
    ) -> dict[str, Any]:
        alias = (host or "").strip()
        if not alias:
            return {"ok": False, "error": "Missing SSH host alias"}
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")

        # Fill metadata from latest discovery snapshot when attaching by PID
        if pid > 0 and not auto_attached:
            with self._lock:
                snap = self._discoveries.get(alias) or {}
                proc = next((p for p in (snap.get("processes") or []) if int(p.get("pid") or 0) == pid), None)
            if proc:
                short_name = short_name or str(proc.get("short_name") or "")
                cwd = cwd or str(proc.get("cwd") or "")
                process_start = str(proc.get("process_start") or "")
                gpu_name = gpu_name or str(proc.get("gpu_name") or "")
                if not remote_path and isinstance(proc.get("best_artifact"), dict):
                    remote_path = str(proc["best_artifact"].get("path") or "")
                    artifact_kind = artifact_kind or str(proc["best_artifact"].get("kind") or "")

        rpath = (remote_path or "").strip()
        if not rpath:
            return {"ok": False, "error": "No metric artifact or remote path specified"}

        try:
            rpath, kind, file_id = self._resolve_artifact(
                alias, rpath, artifact_kind.strip().lower(), auto_attached=auto_attached, file_id=file_id,
            )
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        wid = self._activate_watcher(
            ws_clean, alias=alias, pid=pid, short_name=short_name, rpath=rpath, cwd=cwd, kind=kind,
            run_name=run_name, gpu_name=gpu_name, process_start=process_start, file_id=file_id,
            auto_attached=auto_attached,
        )
        poll_res = self._poll_on_attach(wid, ws_clean) if poll_now else None
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            cur = next((w for w in st["watchers"] if w["id"] == wid), None)
        self._emit_probe_update(ws_clean, "attached")
        return {"ok": True, "watcher": self._public_watcher(cur) if cur else None, "poll": poll_res}

    def run_deleted(self, run_id: str, ws_name: str) -> None:
        with self._lock:
            _, st = self._get_ws_state(ws_name)
            watcher = next((w for w in st["watchers"] if w["run_id"] == run_id), None)
            if not watcher:
                return
            watcher.update(active=False, deleted=True)
            self._save_ws_state(ws_name)
        self._emit_probe_update(ws_name, "deleted")

    def detach_watcher(self, watcher_id: str, *, mark_done: bool = False, ws_name: str | None = None) -> dict[str, Any]:
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        run_id = ""
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            w = next((x for x in st["watchers"] if x["id"] == watcher_id), None)
            if not w:
                return {"ok": False, "error": f"Watcher '{watcher_id}' not found"}
            w["active"] = False
            w["generation"] = w.get("generation", 0) + 1
            if mark_done:
                w["closed_by_user"] = True
            run_id = str(w.get("run_id") or "")
            self._save_ws_state(ws_clean)
        if mark_done and run_id:
            self.store.update_run(run_id, {"status": "done"}, ws_name=ws_clean)
        self._emit_probe_update(ws_clean, "detached")
        return {"ok": True, "watcher_id": watcher_id}

    def set_ignored(
        self,
        *,
        host: str,
        pid: int = 0,
        remote_path: str = "",
        unignore: bool = False,
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        alias = (host or "").strip()
        if not alias or (pid <= 0 and not remote_path):
            return {"ok": False, "error": "Provide host and pid or remote_path"}
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            if unignore:
                st["ignored"] = [
                    ig
                    for ig in st["ignored"]
                    if not (
                        ig.get("host") == alias
                        and (pid > 0 and ig.get("pid") == pid or remote_path and ig.get("remote_path") == remote_path)
                    )
                ]
            else:
                if not self._is_ignored(st["ignored"], alias, pid=pid, remote_path=remote_path):
                    st["ignored"].append({"host": alias, "pid": int(pid), "remote_path": remote_path})
                # Also stop any matching active watcher
                for w in st["watchers"]:
                    if w.get("host") == alias and (
                        (pid > 0 and w.get("pid") == pid) or (remote_path and w.get("remote_path") == remote_path)
                    ):
                        w["active"] = False
                        w["generation"] = w.get("generation", 0) + 1
            self._save_ws_state(ws_clean)
        self._emit_probe_update(ws_clean, "ignored")
        return {"ok": True, "ignored": st["ignored"]}

    def update_config(
        self,
        *,
        auto_track: bool | None = None,
        poll_interval_sec: int | None = None,
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            if auto_track is not None:
                st["auto_track"] = bool(auto_track)
            if poll_interval_sec is not None:
                st["poll_interval_sec"] = max(2, min(60, int(poll_interval_sec)))
            self._save_ws_state(ws_clean)
            cfg = {"auto_track": st["auto_track"], "poll_interval_sec": st["poll_interval_sec"]}
        self._emit_probe_update(ws_clean, "config")
        return {"ok": True, **cfg}

    # ---- Incremental Watcher Polling ----

    def poll_watcher(self, watcher_id: str, *, ws_name: str | None = None) -> dict[str, Any]:
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        with self._lock:
            if watcher_id in self._poll_in_flight:
                return {"ok": True, "skipped": True}
            _, st = self._get_ws_state(ws_clean)
            w = next((x for x in st["watchers"] if x["id"] == watcher_id), None)
            if not w or not w.get("active"):
                return {"ok": False, "error": "Watcher inactive or not found"}
            self._poll_in_flight.add(watcher_id)
            snap = copy.deepcopy(w)

        try:
            return self._execute_watcher_poll(ws_clean, snap)
        finally:
            with self._lock:
                self._poll_in_flight.discard(watcher_id)

    def _execute_watcher_poll(self, ws_clean: str, snap: dict[str, Any]) -> dict[str, Any]:
        if self.store.get_run(snap["run_id"], ws_name=ws_clean) is None:
            self.run_deleted(snap["run_id"], ws_clean)
            return {"ok": False, "error": "Linked run was deleted"}
        now = self.deps.now()
        kind = snap["artifact_kind"]
        cursor = dict(snap.get("cursor") or {})
        req_mode = "tmux" if kind == "tmux_pane" else ("whole" if kind == "trainer_state" else "file")
        req: dict[str, Any] = {
            "mode": req_mode,
            "kind": kind,
            "seen_entries": cursor.get("seen_entries", 0),
            "file_id": snap.get("file_id", ""),
            "process_start": snap.get("process_start", ""),
            "path": snap["remote_path"],
            "pid": int(snap.get("pid") or 0),
            "offset": int(cursor.get("offset") or 0),
            "max_bytes": MAX_WHOLE_FILE_BYTES if req_mode == "whole" else DEFAULT_MAX_READ_BYTES,
            "tail_bytes": 512 * 1024 if kind == "stdout_log" and not cursor.get("offset") else 0,
            "last_mtime": float(cursor.get("last_mtime") or 0.0),
            "last_size": int(cursor.get("last_size") if cursor.get("last_size") is not None else -1),
        }

        res = self.deps.run_remote_python(snap["host"], _REMOTE_READ_PY, req, 12.0)
        try:
            parsed = self._parse_poll_response(kind, res, cursor) if res.get("ok") else None
        except (ValueError, TypeError) as exc:
            res = {"error": str(exc)}
            parsed = None
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            w = next((x for x in st["watchers"] if x["id"] == snap["id"]), None)
            if not w or not w["active"] or w.get("generation") != snap.get("generation"):
                return {"ok": False, "error": "Watcher stopped during read. Reattach to resume."}
            prev_error = w.get("last_error")
            prev_cursor = copy.deepcopy(w.get("cursor"))
            prev_points = w.get("points_ingested")
            prev_active = w.get("active")
            prev_alive = w.get("pid_alive")
            prev_tail = list(w.get("tail_lines") or [])
            prev_file_id = w.get("file_id")
            prev_idle_exit = w.get("idle_after_exit")
            prev_saw_err = w.get("saw_error_alert")
            w["last_poll_at"] = now
            had_error = bool(prev_error)
            if parsed is None:
                w["last_error"] = _safe_log_line(str(res.get("error") or "Poll failed. Retry the probe."))
                outcome = {"ok": False, "error": w["last_error"]}
            else:
                outcome = self._commit_poll(w, res, parsed)
            # Only flush probe_state.json when persistent watcher fields actually changed.
            dirty = (
                w.get("last_error") != prev_error
                or w.get("cursor") != prev_cursor
                or w.get("points_ingested") != prev_points
                or w.get("active") != prev_active
                or w.get("pid_alive") != prev_alive
                or (w.get("tail_lines") or []) != prev_tail
                or w.get("file_id") != prev_file_id
                or w.get("idle_after_exit") != prev_idle_exit
                or w.get("saw_error_alert") != prev_saw_err
            )
            if dirty:
                self._save_ws_state(ws_clean)
        if had_error != bool(outcome.get("error")) or outcome.get("finished") or outcome.get("ingested"):
            self._emit_probe_update(ws_clean, "poll")
        return outcome

    def _commit_poll(self, w, res, parsed):
        items, cursor, alerts, tail = parsed
        alive = res.get("pid_alive")
        more = bool(res.get("has_more"))
        idle = alive is False and not more and not items
        w["idle_after_exit"] = w.get("idle_after_exit", 0) + 1 if idle else 0
        if alerts:
            w["saw_error_alert"] = True
        status = None
        if res.get("replaced") or w["idle_after_exit"] >= 2:
            status = "crash" if w.get("saw_error_alert") else "done"
        count = self.store.commit_probe(w["run_id"], items, alerts, ws_name=w["workspace"], status=status)
        if count is None:
            w.update(active=False, deleted=True)
            return {"ok": False, "error": "Linked run was deleted. Attach to a new run to resume."}
        w.update(cursor=cursor, last_error="", pid_alive=alive)
        if res.get("file_id"):
            w["file_id"] = res["file_id"]
        if status:
            w.update(active=False, finished=True)
        if tail:
            w["tail_lines"] = (w.get("tail_lines", []) + tail)[-12:]
        if count:
            w["points_ingested"] += count
            w["last_data_at"] = w["last_poll_at"]
        return {"ok": True, "ingested": count, "has_more": more, "pid_alive": alive, "finished": status}

    @staticmethod
    def _check_frame_progress(cur, consumed, res):
        size = res.get("size")
        if consumed or not size:
            cur.pop("pending_size", None)
            cur.pop("pending_polls", None)
            return
        if size != cur.get("pending_size"):
            cur.update(pending_size=size, pending_polls=1)
        else:
            cur["pending_polls"] += 1
        if cur["pending_polls"] >= 3 or res.get("pid_alive") is False:
            raise ValueError("Incomplete TensorBoard frame. Check the log or wait for the writer to finish.")

    @staticmethod
    def _parse_history(raw, res, cur):
        if not res.get("changed", True):
            return []
        start = res.get("history_start")
        skip = 0 if start is not None else int(cur.get("seen_entries") or 0)
        items, seen = parse_trainer_state(raw, skip)
        cur["seen_entries"] = (start or 0) + seen
        if not res.get("has_more"):
            cur["last_mtime"] = float(res.get("mtime") or 0.0)
            cur["last_size"] = int(res.get("size") or 0)
        return items

    def _parse_poll_response(
        self, kind: str, res: dict[str, Any], cursor: dict[str, Any]
    ) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, str]], list[str]]:
        cur = dict(cursor)
        alerts: list[dict[str, str]] = []

        if kind == "tmux_pane":
            text = str(res.get("text") or "")
            items, tail, lc, alerts, clean_tail = parse_tmux_snapshot(
                text, cur.get("last_tmux_tail") or [], int(cur.get("line_counter") or 0)
            )
            cur["last_tmux_tail"] = tail
            cur["line_counter"] = lc
            return items, cur, alerts, clean_tail

        if res.get("replaced") or not res.get("exists", True):
            return [], cur, alerts, []

        if res.get("reset"):
            cur["offset"] = 0
            cur["header"] = None
            cur["seen_entries"] = 0

        raw = base64.b64decode(res.get("b64") or b"")
        if kind == "trainer_state":
            return self._parse_history(raw, res, cur), cur, alerts, []

        if not raw:
            return [], cur, alerts, []

        base_offset = int(res.get("offset") or cur.get("offset") or 0)
        if kind == "tfevents":
            items, consumed = parse_tfevents_incremental(raw)
            self._check_frame_progress(cur, consumed, res)
            cur["offset"] = base_offset + consumed
            return items, cur, alerts, []
        if kind in ("trainer_log", "wandb", "jsonl"):
            items, consumed, lc, alerts = parse_jsonl_incremental(raw, int(cur.get("line_counter") or 0))
            cur["offset"] = base_offset + consumed
            cur["line_counter"] = lc
            return items, cur, alerts, []
        if kind == "csv":
            items, consumed, header, lc = parse_csv_incremental(raw, cur.get("header"), int(cur.get("line_counter") or 0))
            cur["offset"] = base_offset + consumed
            cur["header"] = header
            cur["line_counter"] = lc
            return items, cur, alerts, []

        # Default: stdout_log
        items, consumed, lc, alerts, clean_tail = parse_stdout_incremental(raw, int(cur.get("line_counter") or 0))
        cur["offset"] = base_offset + consumed
        cur["line_counter"] = lc
        return items, cur, alerts, clean_tail

    # ---- Status Snapshot for UI / API ----

    @staticmethod
    def _public_watcher(w: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": w["id"],
            "workspace": w["workspace"],
            "host": w["host"],
            "pid": w.get("pid", 0),
            "run_id": w["run_id"],
            "run_name": w["run_name"],
            "artifact_kind": w["artifact_kind"],
            "artifact_label": ARTIFACT_LABELS.get(w["artifact_kind"], w["artifact_kind"]),
            "remote_path": w["remote_path"],
            "short_name": w.get("short_name", ""),
            "cwd": w.get("cwd", ""),
            "gpu_name": w.get("gpu_name", ""),
            "active": bool(w.get("active")),
            "auto_attached": bool(w.get("auto_attached")),
            "created_at": w.get("created_at", 0.0),
            "last_poll_at": w.get("last_poll_at", 0.0),
            "last_data_at": w.get("last_data_at", 0.0),
            "points_ingested": int(w.get("points_ingested") or 0),
            "pid_alive": w.get("pid_alive"),
            "last_error": w.get("last_error", ""),
            "tail_lines": list(w.get("tail_lines") or [])[-8:],
        }

    def get_status(self, *, ws_name: str | None = None) -> dict[str, Any]:
        ws_clean = research_server._safe_name(ws_name or self.store.active_workspace, "default")
        connected = list(self.deps.list_connected_hosts())
        with self._lock:
            _, st = self._get_ws_state(ws_clean)
            watchers = [self._public_watcher(w) for w in st["watchers"]]
            active_by_pid = {
                (w["host"], int(w["pid"])): w["id"]
                for w in st["watchers"]
                if w.get("active") and int(w.get("pid") or 0) > 0
            }
            active_by_path = {
                (w["host"], w["remote_path"]): w["id"]
                for w in st["watchers"]
                if w.get("active") and w.get("remote_path")
            }
            ignored = list(st.get("ignored") or [])

            all_hosts = list(dict.fromkeys([*connected, *self._discoveries.keys()]))
            candidates: list[dict[str, Any]] = []
            host_summaries: list[dict[str, Any]] = []
            for h in all_hosts:
                snap = self._discoveries.get(h)
                host_summaries.append(
                    {
                        "host": h,
                        "connected": h in connected or (h in self._active_hosts and self.deps.now() - self._active_hosts[h][1] <= 180),
                        "hostname": (snap or {}).get("hostname", h),
                        "probed_at": (snap or {}).get("probed_at", 0.0),
                        "error": (snap or {}).get("error", ""),
                        "gpu_count": len((snap or {}).get("gpus") or []),
                        "process_count": len((snap or {}).get("processes") or []),
                    }
                )
                for proc in (snap or {}).get("processes") or []:
                    pid = int(proc.get("pid") or 0)
                    best = proc.get("best_artifact")
                    best_path = str(best.get("path") or "") if isinstance(best, dict) else ""
                    watcher_id = active_by_pid.get((h, pid)) or active_by_path.get((h, best_path), "")
                    candidates.append(
                        {
                            **proc,
                            "host": h,
                            "watcher_id": watcher_id,
                            "tracked": bool(watcher_id),
                            "ignored": self._is_ignored(ignored, h, pid=pid, remote_path=best_path),
                        }
                    )

            return {
                "ok": True,
                "workspace": ws_clean,
                "auto_track": bool(st.get("auto_track", True)),
                "poll_interval_sec": int(st.get("poll_interval_sec", DEFAULT_POLL_INTERVAL_SEC)),
                "hosts": host_summaries,
                "candidates": candidates,
                "watchers": watchers,
                "ignored": ignored,
            }


# ---------------------------------------------------------------------------
# HTTP API Dispatcher (called from research_server.py)
# ---------------------------------------------------------------------------


def handle_api(
    manager: LiveProbeManager,
    ws_name: str,
    method: str,
    path: str,
    body: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    if method == "GET" and path in ("/api/probe", "/api/probe/status"):
        return manager.get_status(ws_name=ws_name), 200

    if method == "POST":
        if path == "/api/probe/scan":
            res = manager.scan_all_connected(host=str(body.get("host") or ""), ws_name=ws_name)
            return res, 200
        if path == "/api/probe/attach":
            res = manager.attach_watcher(
                host=str(body.get("host") or ""),
                remote_path=str(body.get("remote_path") or body.get("path") or ""),
                artifact_kind=str(body.get("artifact_kind") or body.get("kind") or ""),
                pid=int(body.get("pid") or 0),
                run_name=str(body.get("run_name") or ""),
                ws_name=ws_name,
                auto_attached=False,
                poll_now=bool(body.get("poll_now", True)),
            )
            return res, (201 if res.get("ok") else 400)
        if path == "/api/probe/detach":
            wid = str(body.get("watcher_id") or body.get("id") or "")
            res = manager.detach_watcher(wid, mark_done=bool(body.get("mark_done", False)), ws_name=ws_name)
            return res, (200 if res.get("ok") else 404)
        if path == "/api/probe/poll":
            wid = str(body.get("watcher_id") or body.get("id") or "")
            res = manager.poll_watcher(wid, ws_name=ws_name)
            return res, (200 if res.get("ok") else 400)
        if path == "/api/probe/ignore":
            res = manager.set_ignored(
                host=str(body.get("host") or ""),
                pid=int(body.get("pid") or 0),
                remote_path=str(body.get("remote_path") or ""),
                unignore=bool(body.get("unignore", False)),
                ws_name=ws_name,
            )
            return res, (200 if res.get("ok") else 400)
        if path == "/api/probe/config":
            res = manager.update_config(
                auto_track=body.get("auto_track") if "auto_track" in body else None,
                poll_interval_sec=body.get("poll_interval_sec") if "poll_interval_sec" in body else None,
                ws_name=ws_name,
            )
            return res, 200

    return {"ok": False, "error": f"Unknown probe endpoint: {method} {path}"}, 404
