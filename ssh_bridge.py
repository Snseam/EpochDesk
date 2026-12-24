#!/usr/bin/env python3
"""
EpochDesk Agentless SSH Compute Provider (`ssh_bridge.py`)

Features:
  - Zero server-side installation required (pure OpenSSH + ControlMaster multiplexing)
  - Auto-parses `~/.ssh/config` (including `Include`, `ProxyJump`, `IdentityFile`) and
    merges custom profiles saved in `~/Library/Application Support/EpochDesk/config/ssh_hosts.json`
  - Single-command batched hardware telemetry: multi-GPU `nvidia-smi` (index, name, util,
    VRAM, temp, power, per-GPU user processes), RAM, Disk, `tmux` sessions, `SLURM` jobs,
    and `conda` environments
  - Remote command execution (`exec`) with `CUDA_VISIBLE_DEVICES`, Conda env activation,
    working directory, and optional `tmux` background launch + `tmux_tail`
  - Bidirectional port forwarding:
      * `-L` local forward (e.g. remote TensorBoard :6006 / Jupyter :8888 / Marimo / Rerun -> localhost)
      * `-R` reverse forward (e.g. local Research Server :8790 -> remote localhost:8790)
  - Fast `rsync` file upload/download (reusing SSH ControlMaster) with `scp` fallback
"""

from __future__ import annotations

import argparse
import concurrent.futures
import glob
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any


APP_SUPPORT_DIR = Path(
    os.environ.get(
        "EPOCHDESK_APP_SUPPORT_DIR",
        os.path.expanduser("~/Library/Application Support/EpochDesk"),
    )
)
CONFIG_DIR = APP_SUPPORT_DIR / "config"
CUSTOM_HOSTS_FILE = CONFIG_DIR / "ssh_hosts.json"
FORWARDS_STATE_FILE = APP_SUPPORT_DIR / "ssh_forwards.json"
# Keep ControlPath short (<104 bytes on macOS) to avoid Unix domain socket length errors
CONTROL_DIR = Path(os.environ.get("EPOCHDESK_SSH_CTL_DIR", "/tmp/epochdesk_ssh_ctl"))


_ENSURED_DIRS: set[tuple[Path, Path, Path]] = set()
_HOSTS_CACHE_LOCK = threading.Lock()
_HOSTS_CACHE: tuple[tuple[Any, ...], list[dict[str, Any]]] | None = None


def _ensure_dirs() -> None:
    key = (CONFIG_DIR, APP_SUPPORT_DIR, CONTROL_DIR)
    if key in _ENSURED_DIRS and CONFIG_DIR.is_dir() and APP_SUPPORT_DIR.is_dir() and CONTROL_DIR.is_dir():
        return
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    APP_SUPPORT_DIR.mkdir(parents=True, exist_ok=True)
    CONTROL_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(CONTROL_DIR, 0o700)
    except OSError:
        pass
    _ENSURED_DIRS.add(key)


def _json_out(payload: dict[str, Any], exit_code: int = 0) -> int:
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return exit_code


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


_TMUX_SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_tmux_session(session: str) -> str:
    s = (session or "").strip()
    if not _TMUX_SESSION_RE.match(s):
        raise ValueError(
            f"Invalid tmux session name {session!r}: must match ^[A-Za-z0-9_-]{{1,64}}$"
        )
    return s


def _validate_host_alias(alias: str) -> str:
    if not isinstance(alias, str) or not alias:
        raise ValueError("SSH host alias must not be empty")
    if alias.startswith("-"):
        raise ValueError(f"Invalid SSH host alias {alias!r}: must not start with '-'")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in alias):
        raise ValueError(
            f"Invalid SSH host alias {alias!r}: must not contain whitespace or control characters"
        )
    return alias


def _quote_shell_path(path: str) -> str:
    """Quote a shell path while preserving leading `~` / `~/` expansion via `$HOME`."""
    s = (path or "").strip()
    if s == "~":
        return '"$HOME"'
    if s.startswith("~/"):
        return '"$HOME"/' + shlex.quote(s[2:])
    return shlex.quote(s)


def _control_socket_path(alias: str) -> str:
    _ensure_dirs()
    digest = hashlib.sha1(alias.encode("utf-8")).hexdigest()[:16]
    return str(CONTROL_DIR / f"ed_{digest}.sock")


def _build_ssh_config_host_entries(aliases: list[str], attrs: dict[str, str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for alias in aliases:
        if not alias or any(ch in alias for ch in ("*", "?", "!")):
            continue
        try:
            port_val = int(attrs.get("port", "22"))
        except ValueError:
            port_val = 22
        entries.append(
            {
                "alias": alias,
                "hostname": attrs.get("hostname", alias),
                "user": attrs.get("user", ""),
                "port": port_val,
                "identity_file": attrs.get("identityfile", ""),
                "proxy_jump": attrs.get("proxyjump", ""),
                "source": "ssh_config",
                "hourly_cost": 0.0,
                "currency": "CNY",
                "default_cwd": "",
                "default_conda": "",
                "default_model_dir": "",
            }
        )
    return entries


def _parse_ssh_config_line(raw: str) -> tuple[str, str] | None:
    line = raw.strip()
    if not line or line.startswith("#"):
        return None
    if "#" in line:
        line = line.split("#", 1)[0].strip()
    if not line:
        return None
    m = re.match(r"^([A-Za-z0-9_-]+)[\s=]+(.*)$", line)
    if not m:
        return None
    key = m.group(1).lower()
    val = m.group(2).strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        val = val[1:-1]
    return key, val


def _expand_ssh_config_includes(
    val: str,
    base_dir: Path,
    visited: set[Path],
    include_patterns: list[str] | None = None,
) -> list[dict[str, Any]]:
    hosts: list[dict[str, Any]] = []
    for pattern in val.split():
        inc_pattern = os.path.expanduser(pattern)
        if not os.path.isabs(inc_pattern):
            inc_pattern = str(base_dir / inc_pattern)
        if include_patterns is not None:
            include_patterns.append(inc_pattern)
        for matched in sorted(glob.glob(inc_pattern)):
            hosts.extend(_parse_ssh_config_file(Path(matched), visited, include_patterns))
    return hosts


def _read_unvisited_ssh_config_lines(path: Path, visited: set[Path]) -> tuple[Path | None, list[str]]:
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        return None, []
    if resolved in visited or not resolved.is_file():
        return None, []
    visited.add(resolved)
    try:
        return resolved, resolved.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return None, []


def _parse_ssh_config_file(
    path: Path,
    visited: set[Path] | None = None,
    include_patterns: list[str] | None = None,
) -> list[dict[str, Any]]:
    seen = set() if visited is None else visited
    resolved, lines = _read_unvisited_ssh_config_lines(path, seen)
    if resolved is None:
        return []

    hosts: list[dict[str, Any]] = []
    current_aliases: list[str] = []
    current_attrs: dict[str, str] = {}

    for raw in lines:
        parsed = _parse_ssh_config_line(raw)
        if parsed is None:
            continue
        key, val = parsed
        if key in ("include", "host", "match"):
            hosts.extend(_build_ssh_config_host_entries(current_aliases, current_attrs))
            current_aliases = [a for a in val.split() if a] if key == "host" else []
            current_attrs = {}
            if key == "include":
                hosts.extend(_expand_ssh_config_includes(val, resolved.parent, seen, include_patterns))
        elif current_aliases and key not in current_attrs:
            current_attrs[key] = val

    hosts.extend(_build_ssh_config_host_entries(current_aliases, current_attrs))
    return hosts


def load_custom_hosts() -> dict[str, dict[str, Any]]:
    _ensure_dirs()
    if not CUSTOM_HOSTS_FILE.is_file():
        return {}
    try:
        data = json.loads(CUSTOM_HOSTS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(h.get("alias", "")): h for h in data if isinstance(h, dict) and h.get("alias")}
        if isinstance(data, dict):
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
    except Exception:
        return {}
    return {}


def save_custom_hosts(hosts_map: dict[str, dict[str, Any]]) -> None:
    global _HOSTS_CACHE
    _ensure_dirs()
    ordered = sorted(hosts_map.values(), key=lambda x: str(x.get("alias", "")).lower())
    CUSTOM_HOSTS_FILE.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
    with _HOSTS_CACHE_LOCK:
        _HOSTS_CACHE = None


def _file_sig(path: Path) -> tuple[str, int, int, int]:
    try:
        expanded = path.expanduser()
        st = expanded.stat()
        return (str(expanded), st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1, -1)


def _compute_hosts_cache_key(
    cfg: Path,
    include_patterns: tuple[str, ...],
) -> tuple[Any, ...]:
    inc_sigs: list[tuple[str, tuple[tuple[str, int, int, int], ...]]] = []
    for pat in include_patterns:
        matched_sigs = tuple(_file_sig(Path(m)) for m in sorted(glob.glob(pat)))
        inc_sigs.append((pat, matched_sigs))
    return (_file_sig(cfg), _file_sig(CUSTOM_HOSTS_FILE), tuple(inc_sigs))


def list_hosts(ssh_config_path: str | None = None) -> list[dict[str, Any]]:
    global _HOSTS_CACHE
    cfg = Path(ssh_config_path or os.environ.get("EPOCHDESK_SSH_CONFIG", "~/.ssh/config"))
    with _HOSTS_CACHE_LOCK:
        cached = _HOSTS_CACHE
    if cached is not None:
        cached_meta, cached_val = cached
        cached_patterns: tuple[str, ...] = cached_meta[0]
        cached_key = cached_meta[1]
        if _compute_hosts_cache_key(cfg, cached_patterns) == cached_key:
            return [dict(item) for item in cached_val]

    include_patterns: list[str] = []
    parsed = _parse_ssh_config_file(cfg, include_patterns=include_patterns)
    custom = load_custom_hosts()

    merged: dict[str, dict[str, Any]] = {}
    for item in parsed:
        alias = item["alias"]
        merged[alias] = dict(item)

    for alias, citem in custom.items():
        if alias in merged:
            # Overlay user metadata (hourly_cost, default_cwd, default_conda, etc.)
            entry = dict(merged[alias])
            for k, v in citem.items():
                if v not in ("", None) or k in ("hourly_cost", "currency", "default_cwd", "default_conda", "default_model_dir"):
                    entry[k] = v
            if citem.get("source") == "custom":
                entry["source"] = "custom"
            merged[alias] = entry
        else:
            merged[alias] = {
                "alias": alias,
                "hostname": citem.get("hostname", alias),
                "user": citem.get("user", ""),
                "port": int(citem.get("port", 22) or 22),
                "identity_file": citem.get("identity_file", ""),
                "proxy_jump": citem.get("proxy_jump", ""),
                "source": "custom",
                "hourly_cost": float(citem.get("hourly_cost", 0.0) or 0.0),
                "currency": str(citem.get("currency", "CNY") or "CNY"),
                "default_cwd": str(citem.get("default_cwd", "") or ""),
                "default_conda": str(citem.get("default_conda", "") or ""),
                "default_model_dir": str(citem.get("default_model_dir", "") or ""),
            }

    ordered = sorted(merged.values(), key=lambda h: (0 if h.get("source") == "custom" else 1, h["alias"].lower()))
    pat_tuple = tuple(dict.fromkeys(include_patterns))
    cache_key = _compute_hosts_cache_key(cfg, pat_tuple)
    with _HOSTS_CACHE_LOCK:
        _HOSTS_CACHE = ((pat_tuple, cache_key), [dict(item) for item in ordered])
    return ordered


def get_host_spec(alias: str, ssh_config_path: str | None = None) -> dict[str, Any]:
    for h in list_hosts(ssh_config_path):
        if h["alias"] == alias:
            return h
    # Allow ad-hoc user@host or hostname
    user = ""
    host = alias
    if "@" in alias:
        user, host = alias.split("@", 1)
    return {
        "alias": alias,
        "hostname": host,
        "user": user,
        "port": 22,
        "identity_file": "",
        "proxy_jump": "",
        "source": "adhoc",
        "hourly_cost": 0.0,
        "currency": "CNY",
        "default_cwd": "",
        "default_conda": "",
    }


def _build_ssh_base_args(alias: str, host_spec: dict[str, Any], *, use_control: bool = True) -> tuple[list[str], str]:
    sock = _control_socket_path(alias)
    args = [
        "ssh",
        "-o",
        "ConnectTimeout=10",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "StrictHostKeyChecking=accept-new",
    ]
    if use_control:
        args.extend(
            [
                "-o",
                "ControlMaster=auto",
                "-o",
                f"ControlPath={sock}",
                "-o",
                "ControlPersist=10m",
            ]
        )

    if host_spec.get("source") == "ssh_config":
        # Let OpenSSH natively honor every directive in ~/.ssh/config
        target = alias
    else:
        port = int(host_spec.get("port", 22) or 22)
        if port != 22:
            args.extend(["-p", str(port)])
        ident = str(host_spec.get("identity_file", "") or "").strip()
        if ident:
            args.extend(["-i", os.path.expanduser(ident)])
        jump = str(host_spec.get("proxy_jump", "") or "").strip()
        if jump:
            args.extend(["-J", jump])
        user = str(host_spec.get("user", "") or "").strip()
        hostname = str(host_spec.get("hostname", alias) or alias).strip()
        target = f"{user}@{hostname}" if user else hostname

    return args, target


def is_control_connected(alias: str, host_spec: dict[str, Any] | None = None) -> bool:
    try:
        alias = _validate_host_alias(alias)
    except ValueError:
        return False
    sock = _control_socket_path(alias)
    if not os.path.exists(sock):
        return False
    spec = host_spec or get_host_spec(alias)
    _, target = _build_ssh_base_args(alias, spec, use_control=False)
    try:
        res = subprocess.run(
            ["ssh", "-S", sock, "-O", "check", "--", target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return res.returncode == 0
    except Exception:
        return False


def connect_host(alias: str, timeout: int = 20) -> dict[str, Any]:
    try:
        alias = _validate_host_alias(alias)
    except ValueError as exc:
        return {"ok": False, "host": str(alias or ""), "connected": False, "error": str(exc)}
    spec = get_host_spec(alias)
    sock = _control_socket_path(alias)
    if is_control_connected(alias, spec):
        return {"ok": True, "host": alias, "connected": True, "socket": sock, "reused": True}

    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    cmd = args + ["-o", "BatchMode=yes", "-MNf", "--", target]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if res.returncode == 0:
            return {"ok": True, "host": alias, "connected": True, "socket": sock, "reused": False}
        err = (res.stderr or res.stdout or "").strip() or f"SSH exit code {res.returncode}"
        return {"ok": False, "host": alias, "connected": False, "error": err}
    except subprocess.TimeoutExpired:
        return {"ok": False, "host": alias, "connected": False, "error": f"SSH connect timed out after {timeout}s"}
    except Exception as exc:
        return {"ok": False, "host": alias, "connected": False, "error": str(exc)}


def disconnect_host(alias: str) -> dict[str, Any]:
    try:
        alias = _validate_host_alias(alias)
    except ValueError as exc:
        return {"ok": False, "host": str(alias or ""), "error": str(exc)}
    spec = get_host_spec(alias)
    sock = _control_socket_path(alias)
    _, target = _build_ssh_base_args(alias, spec, use_control=False)
    try:
        if os.path.exists(sock):
            subprocess.run(
                ["ssh", "-S", sock, "-O", "exit", "--", target],
                capture_output=True,
                text=True,
                timeout=8,
            )
            if os.path.exists(sock):
                try:
                    os.unlink(sock)
                except OSError:
                    pass
        # Also stop active port forwards belonging to this host
        forwards = _load_forwards()
        remaining = []
        for f in forwards:
            if f.get("host") == alias:
                _kill_pid(int(f.get("pid", 0) or 0))
            else:
                remaining.append(f)
        _save_forwards(remaining)
        return {"ok": True, "host": alias, "connected": False}
    except Exception as exc:
        return {"ok": False, "host": alias, "error": str(exc)}


_REMOTE_STATUS_SCRIPT = r"""
echo "===HOSTNAME==="
hostname 2>/dev/null || echo unknown
echo "===CWD==="
pwd 2>/dev/null || echo ""
_GPU_PROCS=""
echo "===GPUS==="
if command -v nvidia-smi >/dev/null 2>&1; then
  nvidia-smi --query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw --format=csv,noheader,nounits 2>/dev/null || true
  _GPU_PROCS=$(nvidia-smi --query-compute-apps=gpu_uuid,pid,used_memory,process_name --format=csv,noheader,nounits 2>/dev/null || true)
fi
echo "===GPU_PROCS==="
[ -n "$_GPU_PROCS" ] && printf '%s\n' "$_GPU_PROCS"
echo "===PS_USERS==="
if [ -n "$_GPU_PROCS" ]; then
  _PIDS=$(printf '%s\n' "$_GPU_PROCS" | awk -F',' 'NF>=2 {gsub(/ /,"",$2); if ($2 ~ /^[0-9]+$/) p = (p ? p "," $2 : $2)} END {print p}')
  [ -n "$_PIDS" ] && ps -o pid=,user=,args= -p "$_PIDS" 2>/dev/null || true
fi
echo "===MEM==="
free -m 2>/dev/null | awk '/^Mem:/ {print $3, $2}' || true
echo "===DISK==="
df -BG . 2>/dev/null | awk 'NR==2 {gsub(/G/,"",$2); gsub(/G/,"",$4); print $4, $2}' || true
echo "===TMUX==="
if command -v tmux >/dev/null 2>&1; then
  tmux ls -F "#{session_name}	#{session_windows}	#{session_attached}" 2>/dev/null || true
fi
echo "===SLURM==="
if command -v squeue >/dev/null 2>&1; then
  squeue --me -h -o "%i	%j	%t	%M	%N" 2>/dev/null || true
fi
echo "===CONDA==="
_FOUND_ENVS=0
_HAS_CUSTOM_CONDARC=0
if [ -f "$HOME/.condarc" ] && grep -q "envs_dirs" "$HOME/.condarc" 2>/dev/null; then
  _HAS_CUSTOM_CONDARC=1
fi
if [ "$_HAS_CUSTOM_CONDARC" = "0" ]; then
  _BASE_PRINTED=0
  for _cd in "$HOME/miniconda3" "$HOME/anaconda3" "$HOME/miniforge3" "$HOME/mambaforge" "/opt/conda" "${CONDA_PREFIX%/envs/*}"; do
    if [ -n "$_cd" ] && [ -d "$_cd/envs" ]; then
      if [ "$_BASE_PRINTED" = "0" ] && [ -d "$_cd/conda-meta" ]; then
        echo "base"
        _BASE_PRINTED=1
      fi
      for _e in "$_cd/envs"/*/; do
        [ -d "$_e" ] || continue
        _en="${_e%/}"
        echo "${_en##*/}"
        _FOUND_ENVS=1
      done
    fi
  done
  if [ -f "$HOME/.conda/environments.txt" ]; then
    while IFS= read -r _p; do
      _p="${_p%/}"
      [ -n "$_p" ] && [ -d "$_p" ] || continue
      case "$_p" in
        */envs/*)
          echo "${_p##*/}"
          _FOUND_ENVS=1
          ;;
        *)
          if [ "$_BASE_PRINTED" = "0" ] && [ -d "$_p/conda-meta" ]; then
            echo "base"
            _BASE_PRINTED=1
          fi
          ;;
      esac
    done < "$HOME/.conda/environments.txt"
  fi
fi
if [ "$_FOUND_ENVS" = "0" ] && command -v conda >/dev/null 2>&1; then
  conda env list 2>/dev/null | awk '!/^#/ && NF>0 {print $1}' || true
fi
echo "===END==="
""".strip()


def _safe_float(val: str, default: float = 0.0) -> float:
    s = (val or "").strip()
    if not s or s.lower() in ("n/a", "[n/a]", "[not supported]", "none"):
        return default
    try:
        return float(s)
    except ValueError:
        return default


def _safe_int(val: str, default: int = 0) -> int:
    return int(round(_safe_float(val, float(default))))


def _split_status_sections(raw_stdout: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current = None
    for line in raw_stdout.splitlines():
        m = re.match(r"^===([A-Z_]+)===$", line.strip())
        if m:
            current = m.group(1)
            sections.setdefault(current, [])
            continue
        if current is not None:
            sections[current].append(line)
    return sections


def _parse_ps_map(lines: list[str]) -> dict[int, tuple[str, str]]:
    ps_map: dict[int, tuple[str, str]] = {}
    for line in lines:
        parts = line.strip().split(None, 2)
        if len(parts) < 2:
            continue
        try:
            pid = int(parts[0])
            ps_map[pid] = (parts[1], parts[2][:140] if len(parts) > 2 else "")
        except ValueError:
            pass
    return ps_map


def _parse_gpus_and_procs(
    gpu_lines: list[str], proc_lines: list[str], ps_map: dict[int, tuple[str, str]]
) -> list[dict[str, Any]]:
    gpus: list[dict[str, Any]] = []
    uuid_to_gpu: dict[str, dict[str, Any]] = {}
    for line in gpu_lines:
        cols = [c.strip() for c in line.split(",")] if line.strip() else []
        if len(cols) < 6:
            continue
        gpu_entry: dict[str, Any] = {
            "index": _safe_int(cols[0]),
            "name": cols[2],
            "util_pct": _safe_int(cols[3]),
            "vram_used_mb": _safe_int(cols[4]),
            "vram_total_mb": _safe_int(cols[5]),
            "temp_c": _safe_int(cols[6]) if len(cols) > 6 else 0,
            "power_w": round(_safe_float(cols[7]), 1) if len(cols) > 7 else 0.0,
            "processes": [],
        }
        gpus.append(gpu_entry)
        uuid_to_gpu[cols[1]] = gpu_entry

    for line in proc_lines:
        cols = [c.strip() for c in line.split(",")] if line.strip() else []
        if len(cols) < 4:
            continue
        target_gpu = uuid_to_gpu.get(cols[0])
        if target_gpu is None:
            continue
        pid = _safe_int(cols[1])
        user, full_cmd = ps_map.get(pid, ("", cols[3]))
        target_gpu["processes"].append(
            {"pid": pid, "user": user, "mem_mb": _safe_int(cols[2]), "cmd": full_cmd or cols[3]}
        )
    return gpus


def _parse_pair_float(lines: list[str], divisor: float = 1.0) -> tuple[float, float]:
    for line in lines:
        parts = line.strip().split()
        if len(parts) >= 2:
            return round(_safe_float(parts[0]) / divisor, 2), round(_safe_float(parts[1]) / divisor, 2)
    return 0.0, 0.0


def _parse_tmux_sessions(lines: list[str]) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("\t")
        sessions.append(
            {
                "name": parts[0].strip(),
                "windows": _safe_int(parts[1]) if len(parts) > 1 else 1,
                "attached": (parts[2].strip() not in ("", "0")) if len(parts) > 2 else False,
            }
        )
    return sessions


def _parse_slurm_jobs(lines: list[str]) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            jobs.append(
                {
                    "job_id": parts[0].strip(),
                    "name": parts[1].strip(),
                    "state": parts[2].strip(),
                    "time": parts[3].strip() if len(parts) > 3 else "",
                    "nodes": parts[4].strip() if len(parts) > 4 else "",
                }
            )
    return jobs


def _parse_conda_envs(lines: list[str]) -> list[str]:
    envs: list[str] = []
    seen: set[str] = set()
    for line in lines:
        name = line.strip()
        if name and not name.startswith("/") and name not in seen:
            seen.add(name)
            envs.append(name)
    return envs


def parse_remote_status_output(alias: str, raw_stdout: str) -> dict[str, Any]:
    sections = _split_status_sections(raw_stdout)
    hostname = (sections.get("HOSTNAME") or ["unknown"])[0].strip() or "unknown"
    cwd = (sections.get("CWD") or [""])[0].strip()
    ps_map = _parse_ps_map(sections.get("PS_USERS", []))
    gpus = _parse_gpus_and_procs(sections.get("GPUS", []), sections.get("GPU_PROCS", []), ps_map)
    ram_used_gb, ram_total_gb = _parse_pair_float(sections.get("MEM", []), divisor=1024.0)
    disk_free_gb, disk_total_gb = _parse_pair_float(sections.get("DISK", []), divisor=1.0)
    return {
        "ok": True,
        "host": alias,
        "connected": True,
        "hostname": hostname,
        "gpus": gpus,
        "ram_used_gb": ram_used_gb,
        "ram_total_gb": ram_total_gb,
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "tmux_sessions": _parse_tmux_sessions(sections.get("TMUX", [])),
        "slurm_jobs": _parse_slurm_jobs(sections.get("SLURM", [])),
        "conda_envs": _parse_conda_envs(sections.get("CONDA", [])),
        "cwd": cwd,
    }


def query_status(alias: str, timeout: int = 15) -> dict[str, Any]:
    try:
        alias = _validate_host_alias(alias)
    except ValueError as exc:
        return {"ok": False, "host": str(alias or ""), "connected": False, "error": str(exc)}
    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    cmd = args + ["-o", "BatchMode=yes", "--", target, "bash -s"]
    try:
        res = subprocess.run(cmd, input=_REMOTE_STATUS_SCRIPT, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip() or f"SSH exit code {res.returncode}"
            return {"ok": False, "host": alias, "connected": False, "error": err}
        parsed = parse_remote_status_output(alias, res.stdout)
        parsed["hourly_cost"] = float(spec.get("hourly_cost", 0.0) or 0.0)
        parsed["currency"] = str(spec.get("currency", "CNY") or "CNY")
        return parsed
    except subprocess.TimeoutExpired:
        return {"ok": False, "host": alias, "connected": False, "error": f"Status query timed out after {timeout}s"}
    except Exception as exc:
        return {"ok": False, "host": alias, "connected": False, "error": str(exc)}


def _poll_single_host(alias: str, *, auto_connect: bool, timeout: int) -> dict[str, Any]:
    try:
        alias = _validate_host_alias(alias)
        if auto_connect and not is_control_connected(alias):
            conn = connect_host(alias, timeout=min(max(3, int(timeout)), 12))
            if not conn.get("ok"):
                return {
                    "ok": False,
                    "host": alias,
                    "connected": False,
                    "error": str(conn.get("error") or "SSH connect failed"),
                }
        return query_status(alias, timeout=timeout)
    except Exception as exc:
        return {"ok": False, "host": str(alias or ""), "connected": False, "error": str(exc)}


def _partition_batch_aliases(
    aliases: list[str],
) -> tuple[list[str], list[str], dict[str, dict[str, Any]]]:
    ordered: list[str] = []
    valid: list[str] = []
    errors: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for raw in aliases or []:
        raw_str = "" if raw is None else str(raw)
        if not raw_str.strip(" "):
            continue
        has_ctrl = any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_str)
        candidate = raw_str if has_ctrl else raw_str.strip(" ")
        if candidate in seen:
            continue
        seen.add(candidate)
        ordered.append(candidate)
        try:
            valid.append(_validate_host_alias(candidate))
        except ValueError as exc:
            errors[candidate] = {"ok": False, "host": candidate, "connected": False, "error": str(exc)}
    return ordered, valid, errors


def query_batch_status(
    aliases: list[str],
    *,
    auto_connect: bool = True,
    timeout: int = 15,
    max_workers: int = 6,
) -> dict[str, Any]:
    ordered, valid, results = _partition_batch_aliases(aliases)
    if not ordered:
        return {"ok": True, "results": {}}
    if valid:
        workers = min(max(1, int(max_workers)), len(valid))
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            future_map = {
                pool.submit(_poll_single_host, alias, auto_connect=auto_connect, timeout=timeout): alias
                for alias in valid
            }
            for fut, alias in future_map.items():
                try:
                    results[alias] = fut.result()
                except Exception as exc:
                    results[alias] = {"ok": False, "host": alias, "connected": False, "error": str(exc)}
    return {"ok": True, "results": {alias: results[alias] for alias in ordered}}


def build_remote_exec_script(
    command: str,
    *,
    cwd: str = "",
    conda_env: str = "",
    cuda_devices: str = "",
    tmux_session: str = "",
) -> str:
    prefix_parts: list[str] = []
    if cwd:
        prefix_parts.append(f"cd {_quote_shell_path(cwd)}")
    if cuda_devices:
        prefix_parts.append(f"export CUDA_VISIBLE_DEVICES={shlex.quote(cuda_devices)}")
    if conda_env:
        q_env = shlex.quote(conda_env)
        prefix_parts.append(
            '{ for _c in "$HOME/miniconda3/etc/profile.d/conda.sh" '
            '"$HOME/anaconda3/etc/profile.d/conda.sh" '
            '"/opt/conda/etc/profile.d/conda.sh"; do '
            '[ -f "$_c" ] && . "$_c" && break; done; '
            f"command -v conda >/dev/null 2>&1 && conda activate {q_env} || true; }}"
        )
    full_cmd = (" && ".join(prefix_parts) + f" && {{ {command}\n}}") if prefix_parts else command
    if tmux_session:
        safe_sess = _validate_tmux_session(tmux_session)
        q_sess = shlex.quote(safe_sess)
        started_msg = shlex.quote(f"Started tmux session: {safe_sess}")
        inner = f"bash -lc {shlex.quote(full_cmd)}"
        return f"tmux new-session -d -s {q_sess} {shlex.quote(inner)} && echo {started_msg}"
    return full_cmd


def exec_remote(
    alias: str,
    command: str,
    *,
    cwd: str = "",
    conda_env: str = "",
    cuda_devices: str = "",
    tmux_session: str = "",
    timeout: int = 600,
    use_defaults: bool = True,
) -> dict[str, Any]:
    try:
        alias = _validate_host_alias(alias)
    except ValueError as exc:
        return {"ok": False, "host": str(alias or ""), "exit_code": -1, "stdout": "", "stderr": str(exc), "error": str(exc)}
    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    eff_cwd = cwd or (str(spec.get("default_cwd", "") or "") if use_defaults else "")
    eff_conda = conda_env or (str(spec.get("default_conda", "") or "") if use_defaults else "")
    try:
        remote_script = build_remote_exec_script(
            command,
            cwd=eff_cwd,
            conda_env=eff_conda,
            cuda_devices=cuda_devices,
            tmux_session=tmux_session,
        )
    except ValueError as exc:
        return {"ok": False, "host": alias, "exit_code": -1, "stdout": "", "stderr": str(exc), "error": str(exc)}
    cmd = args + ["-o", "BatchMode=yes", "--", target, "bash -lc " + shlex.quote(remote_script)]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=max(5, int(timeout)))
        return {
            "ok": res.returncode == 0,
            "host": alias,
            "exit_code": res.returncode,
            "stdout": res.stdout,
            "stderr": res.stderr,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "ok": False,
            "host": alias,
            "exit_code": 124,
            "stdout": exc.stdout or "",
            "stderr": f"Command timed out after {timeout}s",
        }
    except Exception as exc:
        return {"ok": False, "host": alias, "exit_code": -1, "stdout": "", "stderr": str(exc)}


def build_interactive_ssh_argv(
    alias: str,
    *,
    cwd: str = "",
    conda_env: str = "",
    cuda_devices: str = "",
    remote_cmd: str = "",
) -> list[str]:
    """argv for an interactive `ssh -t` session that reuses the host's ControlMaster socket.

    The remote side runs one `bash -lc` script: cd, CUDA_VISIBLE_DEVICES, then either
    `remote_cmd` or a shell. A conda env is activated through bash's --rcfile so the
    user's .bashrc (which may auto-activate base) runs first and cannot override it.
    """
    alias = _validate_host_alias(alias)
    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    cwd = cwd or str(spec.get("default_cwd", "") or "")
    conda_env = conda_env or str(spec.get("default_conda", "") or "")
    steps: list[str] = []
    if cwd:
        steps.append(f"cd {_quote_shell_path(cwd)}")
    if cuda_devices:
        steps.append(f"export CUDA_VISIBLE_DEVICES={shlex.quote(cuda_devices)}")
    activate = ""
    if conda_env:
        activate = (
            "for f in ~/miniconda3/etc/profile.d/conda.sh ~/anaconda3/etc/profile.d/conda.sh "
            '/opt/conda/etc/profile.d/conda.sh; do [ -f "$f" ] && . "$f" && break; done; '
            f"conda activate {shlex.quote(conda_env)}"
        )
    if remote_cmd:
        steps.extend([activate, remote_cmd] if activate else [remote_cmd])
    elif activate:
        rcfile = f"[ -f ~/.bashrc ] && . ~/.bashrc; {activate}"
        steps.append(f"exec bash --rcfile <(printf '%s\\n' {shlex.quote(rcfile)}) -i")
    else:
        steps.append('exec "${SHELL:-bash}" -l')
    # ssh joins its trailing arguments with spaces, so the remote command must be one quoted string.
    return args + ["-t", target, "bash -lc " + shlex.quote("; ".join(steps))]


def tmux_tail(alias: str, session: str, lines: int = 120) -> dict[str, Any]:
    safe_lines = max(10, min(2000, int(lines)))
    res = exec_remote(
        alias,
        f"tmux capture-pane -pt {shlex.quote(session)} -S -{safe_lines}",
        timeout=15,
        use_defaults=False,
    )
    return {
        "ok": res["ok"],
        "host": alias,
        "session": session,
        "output": res.get("stdout", ""),
        "error": res.get("stderr", "") if not res["ok"] else "",
    }


def _load_forwards() -> list[dict[str, Any]]:
    _ensure_dirs()
    if not FORWARDS_STATE_FILE.is_file():
        return []
    try:
        items = json.loads(FORWARDS_STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(items, list):
            return []
        alive = [it for it in items if isinstance(it, dict) and _pid_alive(int(it.get("pid", 0) or 0))]
        if len(alive) != len(items):
            _save_forwards(alive)
        return alive
    except Exception:
        return []


def _save_forwards(items: list[dict[str, Any]]) -> None:
    _ensure_dirs()
    FORWARDS_STATE_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _kill_pid(pid: int) -> None:
    if pid <= 0:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass


def start_forward(alias: str, mode: str, local_port: int, remote_port: int) -> dict[str, Any]:
    if mode not in ("local", "remote"):
        return {"ok": False, "error": "mode must be 'local' or 'remote'"}
    if not (1 <= local_port <= 65535 and 1 <= remote_port <= 65535):
        return {"ok": False, "error": "Invalid port number"}

    forwards = _load_forwards()
    for existing in forwards:
        if (
            existing.get("host") == alias
            and existing.get("mode") == mode
            and int(existing.get("local_port", 0)) == local_port
            and int(existing.get("remote_port", 0)) == remote_port
            and _pid_alive(int(existing.get("pid", 0)))
        ):
            return {"ok": True, "forward": existing, "reused": True}

    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    flag = "-L" if mode == "local" else "-R"
    spec_str = (
        f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}"
        if mode == "local"
        else f"127.0.0.1:{remote_port}:127.0.0.1:{local_port}"
    )
    cmd = args + [
        "-N",
        "-o",
        "BatchMode=yes",
        "-o",
        "ExitOnForwardFailure=yes",
        flag,
        spec_str,
        "--",
        target,
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        time.sleep(0.75)
        if proc.poll() is not None:
            err = (proc.stderr.read() if proc.stderr else "").strip() or f"SSH forward exited with {proc.returncode}"
            return {"ok": False, "error": err}
        entry = {
            "id": f"fwd_{uuid.uuid4().hex[:10]}",
            "host": alias,
            "mode": mode,
            "local_port": local_port,
            "remote_port": remote_port,
            "pid": proc.pid,
            "url": f"http://127.0.0.1:{local_port}" if mode == "local" else f"remote://127.0.0.1:{remote_port}",
            "created_at": time.time(),
        }
        forwards.append(entry)
        _save_forwards(forwards)
        return {"ok": True, "forward": entry, "reused": False}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def stop_forward(forward_id: str) -> dict[str, Any]:
    forwards = _load_forwards()
    found = False
    remaining = []
    for item in forwards:
        if item.get("id") == forward_id:
            _kill_pid(int(item.get("pid", 0) or 0))
            found = True
        else:
            remaining.append(item)
    _save_forwards(remaining)
    return {"ok": True, "stopped": found, "id": forward_id}


def _build_scp_base_cmd(alias: str, spec: dict[str, Any]) -> list[str]:
    sock = _control_socket_path(alias)
    scp_cmd = [
        "scp",
        "-r",
        "-o",
        "BatchMode=yes",
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPath={sock}",
        "-o",
        "ControlPersist=10m",
    ]
    if spec.get("source") != "ssh_config":
        port = int(spec.get("port", 22) or 22)
        if port != 22:
            scp_cmd.extend(["-P", str(port)])
        ident = str(spec.get("identity_file", "") or "").strip()
        if ident:
            scp_cmd.extend(["-i", os.path.expanduser(ident)])
        jump = str(spec.get("proxy_jump", "") or "").strip()
        if jump:
            scp_cmd.extend(["-J", jump])
    return scp_cmd


def transfer_file(alias: str, local_path: str, remote_path: str, *, direction: str) -> dict[str, Any]:
    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    ssh_rsh = " ".join(shlex.quote(a) for a in args + ["-o", "BatchMode=yes"])
    local_expanded = os.path.expanduser(local_path)

    if direction == "upload" and not os.path.exists(local_expanded):
        return {"ok": False, "error": f"Local path does not exist: {local_expanded}"}
    if direction == "download":
        parent = os.path.dirname(os.path.abspath(local_expanded))
        if parent:
            os.makedirs(parent, exist_ok=True)

    remote_spec = f"{target}:{remote_path}"
    src, dst = (local_expanded, remote_spec) if direction == "upload" else (remote_spec, local_expanded)
    if shutil.which("rsync"):
        res = subprocess.run(["rsync", "-az", "-e", ssh_rsh, src, dst], capture_output=True, text=True, timeout=600)
        if res.returncode == 0:
            return {"ok": True, "method": "rsync", "host": alias, "local": local_expanded, "remote": remote_path}

    res = subprocess.run(_build_scp_base_cmd(alias, spec) + [src, dst], capture_output=True, text=True, timeout=600)
    if res.returncode == 0:
        return {"ok": True, "method": "scp", "host": alias, "local": local_expanded, "remote": remote_path}
    return {"ok": False, "method": "scp", "error": (res.stderr or res.stdout or "").strip() or f"exit {res.returncode}"}


# MARK: - Environment Probe & Model Hub (Download / List / Multi-Engine Serve)


def _import_model_hub():
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import model_hub

    return model_hub


def probe_remote_env(
    alias: str,
    *,
    conda_env: str = "",
    extra_packages: list[str] | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Fast (<300ms) on-demand probe of CUDA, driver, Python & ML library versions on SSH host."""
    mh = _import_model_hub()
    py_snippet = mh.build_remote_env_probe_python(
        extra_packages=extra_packages, backend="ssh", host=alias
    )
    res = exec_remote(
        alias,
        f"python3 -c {shlex.quote(py_snippet)}",
        conda_env=conda_env,
        timeout=timeout,
    )
    if not res.get("ok"):
        return {
            "ok": False,
            "backend": "ssh",
            "host": alias,
            "error": (res.get("stderr") or res.get("stdout") or "Remote env probe failed").strip(),
        }
    lines = [ln.strip() for ln in (res.get("stdout") or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                parsed = json.loads(ln)
                parsed["ok"] = True
                parsed["backend"] = "ssh"
                parsed["host"] = alias
                return parsed
            except json.JSONDecodeError:
                continue
    return {"ok": False, "backend": "ssh", "host": alias, "error": "Failed to parse env probe output"}


def _upload_remote_secret_file(alias: str, secret: str, *, timeout: int = 15) -> tuple[str, str]:
    """Upload a hub token over `ssh ... bash -s` stdin into a `0600` temp file under `$HOME/.cache/epochdesk/`."""
    try:
        alias = _validate_host_alias(alias)
    except ValueError as exc:
        return "", str(exc)
    tok_name = f"tok_{uuid.uuid4().hex}"
    delim = f"__EPOCHDESK_TOK_{uuid.uuid4().hex}__"
    spec = get_host_spec(alias)
    args, target = _build_ssh_base_args(alias, spec, use_control=True)
    cmd = args + ["-o", "BatchMode=yes", "--", target, "bash -s"]
    stdin_script = (
        "umask 077\n"
        'mkdir -p "$HOME/.cache/epochdesk" && chmod 700 "$HOME/.cache/epochdesk"\n'
        f'cat <<\'{delim}\' > "$HOME/.cache/epochdesk/{tok_name}"\n'
        f"{secret}\n"
        f"{delim}\n"
        f'chmod 600 "$HOME/.cache/epochdesk/{tok_name}"\n'
    )
    try:
        res = subprocess.run(cmd, check=False, input=stdin_script, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "", f"Timed out uploading hub token to {alias}"
    except (subprocess.SubprocessError, OSError) as exc:
        return "", str(exc)
    if res.returncode != 0:
        return "", (res.stderr or res.stdout or f"Failed to upload hub token (exit {res.returncode})").strip()
    return f"~/.cache/epochdesk/{tok_name}", ""


def _cleanup_remote_secret_file(alias: str, token_file: str) -> None:
    if not token_file:
        return
    exec_remote(alias, f"rm -f {_quote_shell_path(token_file)}", timeout=10, use_defaults=False)


def _resolve_download_session(clean_repo: str, tmux_session: str, background: bool) -> str:
    sess = (tmux_session or "").strip()
    if sess:
        return _validate_tmux_session(sess)
    if not background:
        return ""
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", clean_repo.split("/")[-1])[:18].strip("_") or "model"
    hash6 = hashlib.sha256(clean_repo.encode("utf-8")).hexdigest()[:6]
    return f"ed_dl_{slug}_{hash6}"


def download_model_remote(
    alias: str,
    *,
    source: str,
    repo_id: str,
    dest_dir: str = "",
    include_pattern: str = "",
    token: str = "",
    hf_endpoint: str = "",
    conda_env: str = "",
    tmux_session: str = "",
    background: bool = True,
) -> dict[str, Any]:
    mh = _import_model_hub()
    spec = get_host_spec(alias)
    effective_dir = (dest_dir or str(spec.get("default_model_dir") or "") or "~/EpochDesk_Models").strip()
    clean_repo, detected_src = mh.normalize_repo_id(repo_id, source=source or "huggingface")
    if not mh.is_valid_repo_id(clean_repo):
        return {"ok": False, "host": alias, "error": f"Invalid repository ID: {repo_id}"}

    try:
        sess = _resolve_download_session(clean_repo, tmux_session, background)
    except ValueError as exc:
        return {"ok": False, "host": alias, "source": detected_src, "repo_id": clean_repo, "error": str(exc)}

    eff_token = (token or os.environ.get("EPOCHDESK_HUB_TOKEN", "")).strip()
    token_file = ""
    if eff_token:
        token_file, tok_err = _upload_remote_secret_file(alias, eff_token)
        if tok_err:
            return {"ok": False, "host": alias, "source": detected_src, "repo_id": clean_repo, "error": tok_err}

    try:
        dl_script, target_path = mh.build_download_shell_script(
            detected_src,
            clean_repo,
            effective_dir,
            include_pattern=include_pattern,
            token="",
            token_file=token_file,
            hf_endpoint=hf_endpoint,
        )
    except ValueError as exc:
        _cleanup_remote_secret_file(alias, token_file)
        return {"ok": False, "host": alias, "source": detected_src, "repo_id": clean_repo, "error": str(exc)}

    if background:
        exec_remote(
            alias,
            f"tmux kill-session -t {shlex.quote('=' + sess)} 2>/dev/null || true",
            timeout=10,
            use_defaults=False,
        )

    res = exec_remote(
        alias,
        dl_script,
        conda_env=conda_env,
        tmux_session=sess if background else "",
        timeout=30 if background else 1800,
    )
    if not res.get("ok"):
        _cleanup_remote_secret_file(alias, token_file)
        return {
            "ok": False,
            "host": alias,
            "source": detected_src,
            "repo_id": clean_repo,
            "error": (res.get("stderr") or res.get("stdout") or "Download launch failed").strip(),
        }
    return {
        "ok": True,
        "host": alias,
        "source": detected_src,
        "repo_id": clean_repo,
        "dest_path": target_path,
        "tmux_session": sess if background else "",
        "background": background,
        "message": f"Started {detected_src} download for {clean_repo} -> {target_path}",
    }


def list_local_models_remote(alias: str, *, dest_dir: str = "", timeout: int = 20) -> dict[str, Any]:
    spec = get_host_spec(alias)
    base_dir = (dest_dir or str(spec.get("default_model_dir") or "") or "~/EpochDesk_Models").strip()
    py_scan = f"""
import json, os
base = os.path.expanduser({json.dumps(base_dir)})
items = []
if os.path.isdir(base):
    for name in sorted(os.listdir(base)):
        full = os.path.join(base, name)
        if not os.path.isdir(full) or name.startswith('.'):
            continue
        total_b = 0
        fcount = 0
        ggufs = []
        has_st = False
        for root, dirs, files in os.walk(full):
            dirs[:] = [d for d in dirs if not d.startswith('.')]
            for fn in files:
                fp = os.path.join(root, fn)
                try:
                    total_b += os.path.getsize(fp)
                    fcount += 1
                except OSError:
                    pass
                low = fn.lower()
                if low.endswith('.gguf'):
                    ggufs.append(os.path.relpath(fp, full))
                elif low.endswith('.safetensors'):
                    has_st = True
        if fcount > 0:
            items.append({{
                "name": name.replace("__", "/"),
                "path": full,
                "size_gb": round(total_b / (1024 ** 3), 2),
                "file_count": fcount,
                "gguf_files": sorted(ggufs)[:16],
                "has_safetensors": has_st,
            }})
print(json.dumps({{"ok": True, "base_dir": base, "models": items}}, ensure_ascii=False))
""".strip()
    res = exec_remote(alias, f"python3 -c {shlex.quote(py_scan)}", timeout=timeout, use_defaults=False)
    if not res.get("ok"):
        return {
            "ok": False,
            "host": alias,
            "base_dir": base_dir,
            "models": [],
            "error": (res.get("stderr") or res.get("stdout") or "Failed to scan models").strip(),
        }
    lines = [ln.strip() for ln in (res.get("stdout") or "").splitlines() if ln.strip()]
    for ln in reversed(lines):
        if ln.startswith("{") and ln.endswith("}"):
            try:
                parsed = json.loads(ln)
                parsed["host"] = alias
                return parsed
            except json.JSONDecodeError:
                continue
    return {
        "ok": False,
        "host": alias,
        "base_dir": base_dir,
        "models": [],
        "error": "Failed to parse local models scan output",
    }


def _validate_serve_params(
    engine: str,
    model_path: str,
    remote_port: int,
    local_port: int,
    tmux_session: str,
) -> tuple[int, int, str]:
    eng_low = (engine or "").strip().lower()
    if eng_low in ("vllm", "llamacpp", "sglang") and not (model_path or "").strip():
        raise ValueError(f"model_path is required for {eng_low}")
    rport = int(remote_port)
    if not (1 <= rport <= 65535):
        raise ValueError(f"Invalid remote_port: {rport} (must be 1-65535)")
    lport = int(local_port or 0)
    if lport != 0 and not (1 <= lport <= 65535):
        raise ValueError(f"Invalid local_port: {lport} (must be 1-65535)")
    eff_local = lport if lport > 0 else (rport if rport >= 10000 else rport + 10000)
    sess = _validate_tmux_session((tmux_session or "").strip() or f"ed_srv_{eng_low}_{rport}")
    return rport, eff_local, sess


def _serve_error(
    alias: str,
    engine: str,
    error: str,
    *,
    tmux_session: str = "",
    remote_port: int = 0,
    local_port: int = 0,
) -> dict[str, Any]:
    return {
        "ok": False,
        "host": alias,
        "engine": engine,
        "tmux_session": tmux_session,
        "remote_port": remote_port,
        "local_port": local_port,
        "local_url": "",
        "forward_id": "",
        "forward_error": "",
        "error": error,
    }


def _setup_serve_forward(alias: str, eff_local: int, rport: int, auto_forward: bool) -> tuple[str, str, str]:
    if not auto_forward:
        return "", "", ""
    fwd = start_forward(alias, "local", eff_local, rport)
    if fwd.get("ok") and isinstance(fwd.get("forward"), dict):
        fwd_id = str(fwd["forward"].get("id") or "")
        local_url = str(fwd["forward"].get("url") or f"http://127.0.0.1:{eff_local}")
        return fwd_id, local_url, ""
    return "", "", str(fwd.get("error") or "port forward failed")


def serve_model_remote(
    alias: str,
    *,
    engine: str,
    model_path: str,
    remote_port: int,
    local_port: int = 0,
    conda_env: str = "",
    cuda_devices: str = "",
    tensor_parallel: int = 1,
    gguf_file: str = "",
    comfy_dir: str = "~/ComfyUI",
    extra_args: str = "",
    tmux_session: str = "",
    auto_forward: bool = True,
) -> dict[str, Any]:
    mh = _import_model_hub()
    try:
        rport, eff_local, sess = _validate_serve_params(engine, model_path, remote_port, local_port, tmux_session)
        serve_cmd = mh.build_serve_shell_script(
            engine=engine,
            model_path=model_path,
            port=rport,
            host="127.0.0.1",
            tensor_parallel=tensor_parallel,
            gguf_file=gguf_file,
            comfy_dir=comfy_dir,
            extra_args=extra_args,
        )
    except (ValueError, TypeError) as exc:
        return _serve_error(alias, engine, str(exc))

    exec_remote(
        alias,
        f"tmux kill-session -t {shlex.quote('=' + sess)} 2>/dev/null || true",
        timeout=10,
        use_defaults=False,
    )
    res = exec_remote(
        alias,
        serve_cmd,
        conda_env=conda_env,
        cuda_devices=cuda_devices,
        tmux_session=sess,
        timeout=25,
    )
    if not res.get("ok"):
        err = (res.get("stderr") or res.get("stdout") or "Failed to launch serving tmux session").strip()
        return _serve_error(alias, engine, err, tmux_session=sess, remote_port=rport, local_port=eff_local)

    alive = exec_remote(
        alias,
        f"sleep 1 && tmux has-session -t {shlex.quote('=' + sess)}",
        timeout=10,
        use_defaults=False,
    )
    if not alive.get("ok"):
        detail = (alive.get("stderr") or alive.get("stdout") or "").strip()
        msg = f"Serving process in tmux '{sess}' exited immediately after launch"
        if detail:
            msg = f"{msg}: {detail}"
        return _serve_error(alias, engine, msg, tmux_session=sess, remote_port=rport, local_port=eff_local)

    fwd_id, local_url, fwd_err = _setup_serve_forward(alias, eff_local, rport, auto_forward)
    return {
        "ok": True,
        "host": alias,
        "engine": engine,
        "tmux_session": sess,
        "remote_port": rport,
        "local_port": eff_local,
        "local_url": local_url,
        "forward_id": fwd_id,
        "forward_error": fwd_err,
        "error": "",
        "command": serve_cmd,
        "message": (
            f"Launched {engine} in tmux '{sess}' on :{rport}"
            + (f" -> {local_url}" if local_url else "")
        ),
    }


def stop_serve_remote(alias: str, *, tmux_session: str, forward_id: str = "") -> dict[str, Any]:
    try:
        safe_sess = _validate_tmux_session(tmux_session)
    except ValueError as exc:
        return {"ok": False, "host": alias, "tmux_session": tmux_session, "forward_id": forward_id, "error": str(exc)}
    res = exec_remote(
        alias,
        f"tmux kill-session -t {shlex.quote('=' + safe_sess)} 2>/dev/null || true",
        timeout=12,
        use_defaults=False,
    )
    if forward_id:
        stop_forward(forward_id)
    return {"ok": res.get("ok", True), "host": alias, "tmux_session": safe_sess, "forward_id": forward_id}


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="EpochDesk Agentless SSH Compute Bridge")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("hosts")

    p_save = sub.add_parser("save_host")
    p_save.add_argument("--json", required=True)

    p_del = sub.add_parser("delete_host")
    p_del.add_argument("--alias", required=True)

    p_conn = sub.add_parser("connect")
    p_conn.add_argument("--host", required=True)
    p_conn.add_argument("--timeout", type=int, default=20)

    p_disc = sub.add_parser("disconnect")
    p_disc.add_argument("--host", required=True)

    p_stat = sub.add_parser("status")
    p_stat.add_argument("--host", required=True)
    p_stat.add_argument("--timeout", type=int, default=15)

    p_bstat = sub.add_parser("batch_status")
    p_bstat.add_argument("--hosts", required=True)
    p_bstat.add_argument("--no-auto-connect", action="store_true")
    p_bstat.add_argument("--timeout", type=int, default=15)

    p_env = sub.add_parser("env")
    p_env.add_argument("--host", required=True)
    p_env.add_argument("--conda-env", default="")
    p_env.add_argument("--extra-packages", default="")
    p_env.add_argument("--timeout", type=int, default=20)

    p_exec = sub.add_parser("exec")
    p_exec.add_argument("--host", required=True)
    p_exec.add_argument("--cmd", required=True, dest="remote_cmd")
    p_exec.add_argument("--cwd", default="")
    p_exec.add_argument("--conda-env", default="")
    p_exec.add_argument("--cuda-devices", default="")
    p_exec.add_argument("--tmux", default="")
    p_exec.add_argument("--timeout", type=int, default=600)

    p_tail = sub.add_parser("tmux_tail")
    p_tail.add_argument("--host", required=True)
    p_tail.add_argument("--session", required=True)
    p_tail.add_argument("--lines", type=int, default=120)

    p_shell = sub.add_parser("shell_argv")
    p_shell.add_argument("--host", required=True)
    p_shell.add_argument("--cwd", default="")
    p_shell.add_argument("--conda-env", default="")
    p_shell.add_argument("--cuda-devices", default="")
    p_shell.add_argument("--remote-cmd", default="")

    p_fstart = sub.add_parser("forward_start")
    p_fstart.add_argument("--host", required=True)
    p_fstart.add_argument("--mode", choices=["local", "remote"], default="local")
    p_fstart.add_argument("--local-port", type=int, required=True)
    p_fstart.add_argument("--remote-port", type=int, required=True)

    p_flist = sub.add_parser("forward_list")
    p_flist.add_argument("--host", default="")

    p_fstop = sub.add_parser("forward_stop")
    p_fstop.add_argument("--id", required=True)

    p_up = sub.add_parser("upload")
    p_up.add_argument("--host", required=True)
    p_up.add_argument("--local", required=True)
    p_up.add_argument("--remote", required=True)

    p_down = sub.add_parser("download")
    p_down.add_argument("--host", required=True)
    p_down.add_argument("--remote", required=True)
    p_down.add_argument("--local", required=True)

    p_mdl = sub.add_parser("model_download")
    p_mdl.add_argument("--host", required=True)
    p_mdl.add_argument("--source", default="huggingface", choices=["huggingface", "modelscope"])
    p_mdl.add_argument("--repo-id", required=True)
    p_mdl.add_argument("--dest-dir", default="")
    p_mdl.add_argument("--include-pattern", default="")
    p_mdl.add_argument("--token", default="")
    p_mdl.add_argument("--hf-endpoint", default="")
    p_mdl.add_argument("--conda-env", default="")
    p_mdl.add_argument("--tmux", default="")
    p_mdl.add_argument("--foreground", action="store_true")

    p_mlist = sub.add_parser("model_list_local")
    p_mlist.add_argument("--host", required=True)
    p_mlist.add_argument("--dest-dir", default="")
    p_mlist.add_argument("--timeout", type=int, default=20)

    p_mserve = sub.add_parser("model_serve")
    p_mserve.add_argument("--host", required=True)
    p_mserve.add_argument("--engine", required=True, choices=["vllm", "llamacpp", "sglang", "ollama", "comfyui"])
    p_mserve.add_argument("--model-path", default="")
    p_mserve.add_argument("--remote-port", type=int, required=True)
    p_mserve.add_argument("--local-port", type=int, default=0)
    p_mserve.add_argument("--conda-env", default="")
    p_mserve.add_argument("--cuda-devices", default="")
    p_mserve.add_argument("--tensor-parallel", type=int, default=1)
    p_mserve.add_argument("--gguf-file", default="")
    p_mserve.add_argument("--comfy-dir", default="~/ComfyUI")
    p_mserve.add_argument("--extra-args", default="")
    p_mserve.add_argument("--tmux", default="")
    p_mserve.add_argument("--no-forward", action="store_true")

    p_mstop = sub.add_parser("model_stop_serve")
    p_mstop.add_argument("--host", required=True)
    p_mstop.add_argument("--session", required=True)
    p_mstop.add_argument("--forward-id", default="")

    return parser


def _cmd_hosts(_ns: argparse.Namespace) -> int:
    hosts = list_hosts()
    for h in hosts:
        h["connected"] = is_control_connected(h["alias"], h)
    return _json_out({"ok": True, "hosts": hosts})


def _cmd_save_host(ns: argparse.Namespace) -> int:
    try:
        obj = json.loads(ns.json)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        return _json_out({"ok": False, "error": f"Invalid JSON: {exc}"}, 1)
    if not isinstance(obj, dict):
        return _json_out({"ok": False, "error": "Invalid JSON: host payload must be an object"}, 1)
    alias = str(obj.get("alias", "") or "").strip()
    if not alias:
        return _json_out({"ok": False, "error": "alias is required"}, 1)
    try:
        port_val = int(obj.get("port", 22) or 22)
        cost_val = float(obj.get("hourly_cost", 0.0) or 0.0)
    except (TypeError, ValueError) as exc:
        return _json_out({"ok": False, "error": f"Invalid numeric field: {exc}"}, 1)
    custom = load_custom_hosts()
    entry = {
        "alias": alias,
        "hostname": str(obj.get("hostname", alias) or alias).strip(),
        "user": str(obj.get("user", "") or "").strip(),
        "port": port_val,
        "identity_file": str(obj.get("identity_file", "") or "").strip(),
        "proxy_jump": str(obj.get("proxy_jump", "") or "").strip(),
        "source": str(obj.get("source", "custom") or "custom"),
        "hourly_cost": cost_val,
        "currency": str(obj.get("currency", "CNY") or "CNY"),
        "default_cwd": str(obj.get("default_cwd", "") or "").strip(),
        "default_conda": str(obj.get("default_conda", "") or "").strip(),
        "default_model_dir": str(obj.get("default_model_dir", "") or "").strip(),
    }
    custom[alias] = entry
    save_custom_hosts(custom)
    return _json_out({"ok": True, "host": entry})


def _cmd_delete_host(ns: argparse.Namespace) -> int:
    custom = load_custom_hosts()
    removed = custom.pop(ns.alias, None) is not None
    save_custom_hosts(custom)
    return _json_out({"ok": True, "removed": removed, "alias": ns.alias})


def _cmd_forward_list(ns: argparse.Namespace) -> int:
    fwds = _load_forwards()
    if ns.host:
        fwds = [f for f in fwds if f.get("host") == ns.host]
    return _json_out({"ok": True, "forwards": fwds})


def _cmd_batch_status(ns: argparse.Namespace) -> int:
    aliases = [h.strip() for h in (ns.hosts or "").split(",") if h.strip()]
    return _res_out(query_batch_status(aliases, auto_connect=not ns.no_auto_connect, timeout=ns.timeout))


def _res_out(res: dict[str, Any]) -> int:
    return _json_out(res, 0 if res.get("ok") else 1)


def main(argv: list[str] | None = None) -> int:
    ns = _build_cli_parser().parse_args(argv)
    handlers = {
        "hosts": _cmd_hosts,
        "save_host": _cmd_save_host,
        "delete_host": _cmd_delete_host,
        "connect": lambda a: _res_out(connect_host(a.host, timeout=a.timeout)),
        "disconnect": lambda a: _res_out(disconnect_host(a.host)),
        "status": lambda a: _res_out(query_status(a.host, timeout=a.timeout)),
        "batch_status": _cmd_batch_status,
        "env": lambda a: _res_out(
            probe_remote_env(
                a.host,
                conda_env=a.conda_env,
                extra_packages=[p.strip() for p in a.extra_packages.split(",") if p.strip()],
                timeout=a.timeout,
            )
        ),
        "exec": lambda a: _res_out(
            exec_remote(
                a.host,
                a.remote_cmd,
                cwd=a.cwd,
                conda_env=a.conda_env,
                cuda_devices=a.cuda_devices,
                tmux_session=a.tmux,
                timeout=a.timeout,
            )
        ),
        "shell_argv": lambda a: _json_out(
            {
                "ok": True,
                "host": a.host,
                "argv": build_interactive_ssh_argv(
                    a.host, cwd=a.cwd, conda_env=a.conda_env, cuda_devices=a.cuda_devices, remote_cmd=a.remote_cmd
                ),
            }
        ),
        "tmux_tail": lambda a: _res_out(tmux_tail(a.host, a.session, lines=a.lines)),
        "forward_start": lambda a: _res_out(start_forward(a.host, a.mode, a.local_port, a.remote_port)),
        "forward_list": _cmd_forward_list,
        "forward_stop": lambda a: _res_out(stop_forward(a.id)),
        "upload": lambda a: _res_out(transfer_file(a.host, a.local, a.remote, direction="upload")),
        "download": lambda a: _res_out(transfer_file(a.host, a.local, a.remote, direction="download")),
        "model_download": lambda a: _res_out(
            download_model_remote(
                a.host,
                source=a.source,
                repo_id=a.repo_id,
                dest_dir=a.dest_dir,
                include_pattern=a.include_pattern,
                token=a.token,
                hf_endpoint=a.hf_endpoint,
                conda_env=a.conda_env,
                tmux_session=a.tmux,
                background=not a.foreground,
            )
        ),
        "model_list_local": lambda a: _res_out(list_local_models_remote(a.host, dest_dir=a.dest_dir, timeout=a.timeout)),
        "model_serve": lambda a: _res_out(
            serve_model_remote(
                a.host,
                engine=a.engine,
                model_path=a.model_path,
                remote_port=a.remote_port,
                local_port=a.local_port,
                conda_env=a.conda_env,
                cuda_devices=a.cuda_devices,
                tensor_parallel=a.tensor_parallel,
                gguf_file=a.gguf_file,
                comfy_dir=a.comfy_dir,
                extra_args=a.extra_args,
                tmux_session=a.tmux,
                auto_forward=not a.no_forward,
            )
        ),
        "model_stop_serve": lambda a: _res_out(stop_serve_remote(a.host, tmux_session=a.session, forward_id=a.forward_id)),
    }
    handler = handlers.get(ns.cmd)
    if handler is None:
        return _json_out({"ok": False, "error": f"Unknown command: {ns.cmd}"}, 1)
    return handler(ns)


if __name__ == "__main__":
    raise SystemExit(main())
