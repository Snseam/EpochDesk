#!/usr/bin/env python3
"""
EpochDesk Machine Auto-Monitoring & Subscription Engine (`machine_monitor.py`)

Monitors BOTH Google Colab (GPU availability, active runtime lifecycle, live GPU telemetry,
CU balance) AND multi-host SSH machines (parallel health/GPU/disk/cost telemetry) with:
  - Atomic JSON config (`machine_subscriptions.json`, 0600) & state (`machine_monitor_state.json`)
  - Pure deterministic rule engine (`evaluate_poll`) with cooldowns & anti-flap hysteresis
  - SSRF-hardened optional webhook notifications (disabled & blank by default)
  - Uniform `MonitorPayload` JSON CLI aligned with EpochDesk macOS SwiftUI app, HTTP API & MCP
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import copy
import http.client
import ipaddress
import json
import math
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None  # type: ignore[assignment]


DEFAULT_MONITOR_DIR = Path.home() / "Library" / "Application Support" / "EpochDesk" / "config"
CONFIG_FILENAME = "machine_subscriptions.json"
STATE_FILENAME = "machine_monitor_state.json"
LOCK_FILENAME = "machine_monitor.lock"
MAX_ALERTS = 200
OVERHEAT_HYSTERESIS_C = 5.0
VALID_WEBHOOK_CHANNELS = ("feishu", "slack", "generic")
VALID_BACKENDS = ("ssh", "colab")
VALID_ALERT_LEVELS = frozenset({"info", "success", "warning", "critical"})
VALID_ALERT_BACKENDS = ("colab", "ssh", "system")
_FEISHU_LEVEL_COLORS = {"critical": "red", "warning": "orange", "success": "green"}
_G4_TOKENS = ("G4", "PRO 6000", "PRO_6000", "BLACKWELL")

_STATE_LOCK = threading.RLock()
_THREAD_LOCAL = threading.local()

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "enabled": True,
    "poll_interval_sec": 30,
    "cooldown_minutes": 15,
    "rules": {
        "idle_enabled": True,
        "idle_util_pct": 15.0,
        "idle_vram_pct": 12.0,
        "idle_minutes": 10,
        "process_exit_enabled": True,
        "offline_enabled": True,
        "offline_consecutive_fails": 2,
        "temp_enabled": True,
        "temp_threshold_c": 85.0,
        "disk_enabled": True,
        "disk_min_free_gb": 10.0,
        "cost_enabled": True,
        "ssh_session_cost_limit": 50.0,
        "colab_balance_floor_cu": 20.0,
    },
    "notifications": {
        "macos_enabled": True,
        "in_app_toast_enabled": True,
        "webhook_enabled": False,
        "webhook_channel": "feishu",
        "webhook_url": "",
    },
    "colab": {
        "monitor_active_runtime": True,
        "subscribed_gpus": [],
        "auto_wake_on_available": False,
    },
    "ssh_hosts": [],
    "watched_processes": [],
}


# ---------------------------------------------------------------------------
# Time, Storage Paths, Locking & Atomic Persistence
# ---------------------------------------------------------------------------


def _iso_utc(ts: float) -> str:
    if not ts or ts <= 0.0:
        return ""
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017


def _parse_ts(val: Any, default: float = 0.0) -> float:
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val) if math.isfinite(val) and val >= 0.0 else default
    if isinstance(val, str) and val.strip():
        txt = val.strip()
        iso_txt = f"{txt[:-1]}+00:00" if txt.endswith(("Z", "z")) else txt
        try:
            dt = datetime.fromisoformat(iso_txt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)  # noqa: UP017
            return max(0.0, dt.timestamp())
        except ValueError:
            try:
                num = float(txt)
                return num if math.isfinite(num) and num >= 0.0 else default
            except ValueError:
                return default
    return default


def monitor_dir() -> Path:
    override = os.environ.get("EPOCHDESK_MONITOR_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return DEFAULT_MONITOR_DIR


def config_path() -> Path:
    return monitor_dir() / CONFIG_FILENAME


def state_path() -> Path:
    return monitor_dir() / STATE_FILENAME


@contextlib.contextmanager
def _monitor_lock() -> Iterator[None]:
    with _STATE_LOCK:
        depth = int(getattr(_THREAD_LOCAL, "lock_depth", 0))
        lock_file = None
        if depth == 0 and fcntl is not None:
            mdir = monitor_dir()
            mdir.mkdir(parents=True, exist_ok=True)
            lock_file = (mdir / LOCK_FILENAME).open("a+", encoding="utf-8")
            try:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            except Exception:
                lock_file.close()
                raise
        _THREAD_LOCAL.lock_depth = depth + 1
        try:
            yield
        finally:
            _THREAD_LOCAL.lock_depth = depth
            if lock_file is not None:
                try:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
                finally:
                    lock_file.close()


def _atomic_write_json(path: Path, data: dict[str, Any], *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(path.parent),
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tf:
            tmp_name = tf.name
            json.dump(data, tf, ensure_ascii=False, indent=2)
            tf.write("\n")
            tf.flush()
            os.fsync(tf.fileno())
        if mode is not None:
            os.chmod(tmp_name, mode)
        os.replace(tmp_name, path)
    except Exception:
        if tmp_name and os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
        raise


def _read_json_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


# ---------------------------------------------------------------------------
# Normalization Helpers
# ---------------------------------------------------------------------------


def _safe_float(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _safe_int(val: Any, default: int = 0) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        num = _safe_float(val, default=float("nan"))
        return int(num) if math.isfinite(num) else default


def _coerce_bool(val: Any, default: bool) -> bool:
    if isinstance(val, bool):
        return val
    if val is None:
        return default
    if isinstance(val, str):
        try:
            return _parse_bool(val)
        except ValueError:
            return default
    return bool(val)


def _validate_ssh_alias(raw: Any) -> str | None:
    if raw is None:
        return None
    text = str(raw)
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return None
    clean = text.strip(" ")
    if not clean or clean.startswith("-"):
        return None
    if any(ch.isspace() for ch in clean):
        return None
    return clean


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    num = _safe_float(val, default=float("nan"))
    if not math.isfinite(num):
        return default
    return max(lo, min(hi, num))


def _clamp_int(val: Any, default: int, lo: int, hi: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _dedupe_strings(items: Any, *, upper: bool = False) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = str(raw.get("alias") if isinstance(raw, dict) else raw or "").strip()
        if upper:
            text = text.upper()
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _normalize_ssh_hosts(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            alias = _validate_ssh_alias(item.get("alias") or item.get("host"))
            enabled = _coerce_bool(item.get("enabled"), True)
            auto_connect = _coerce_bool(item.get("auto_connect"), False)
        else:
            alias = _validate_ssh_alias(item)
            enabled = True
            auto_connect = False
        if alias and alias not in seen:
            seen.add(alias)
            out.append({"alias": alias, "enabled": enabled, "auto_connect": auto_connect})
    return out


def _enabled_ssh_aliases(config: dict[str, Any]) -> list[str]:
    return [h["alias"] for h in config.get("ssh_hosts") or [] if isinstance(h, dict) and h.get("enabled", True)]


def _normalize_rules(raw: Any) -> dict[str, Any]:
    base = copy.deepcopy(DEFAULT_CONFIG["rules"])
    src = raw if isinstance(raw, dict) else {}
    bool_keys = (
        "idle_enabled",
        "process_exit_enabled",
        "offline_enabled",
        "temp_enabled",
        "disk_enabled",
        "cost_enabled",
    )
    for key in bool_keys:
        if key in src:
            base[key] = bool(src[key])
    base["idle_util_pct"] = _clamp_float(src.get("idle_util_pct", base["idle_util_pct"]), 15.0, 0.0, 100.0)
    base["idle_vram_pct"] = _clamp_float(src.get("idle_vram_pct", base["idle_vram_pct"]), 12.0, 0.0, 100.0)
    base["idle_minutes"] = _clamp_float(src.get("idle_minutes", base["idle_minutes"]), 10.0, 0.0, 1440.0)
    base["offline_consecutive_fails"] = _clamp_int(
        src.get("offline_consecutive_fails", base["offline_consecutive_fails"]), 2, 1, 20
    )
    base["temp_threshold_c"] = _clamp_float(src.get("temp_threshold_c", base["temp_threshold_c"]), 85.0, 30.0, 120.0)
    base["disk_min_free_gb"] = _clamp_float(src.get("disk_min_free_gb", base["disk_min_free_gb"]), 10.0, 0.0, 100000.0)
    base["ssh_session_cost_limit"] = _clamp_float(
        src.get("ssh_session_cost_limit", base["ssh_session_cost_limit"]), 50.0, 0.0, 1000000.0
    )
    base["colab_balance_floor_cu"] = _clamp_float(
        src.get("colab_balance_floor_cu", base["colab_balance_floor_cu"]), 20.0, 0.0, 100000.0
    )
    return base


def _normalize_notifications(raw: Any) -> dict[str, Any]:
    base = copy.deepcopy(DEFAULT_CONFIG["notifications"])
    src = raw if isinstance(raw, dict) else {}
    for key in ("macos_enabled", "in_app_toast_enabled", "webhook_enabled"):
        if key in src:
            base[key] = bool(src[key])
    channel = str(src.get("webhook_channel", base["webhook_channel"]) or "feishu").strip().lower()
    base["webhook_channel"] = channel if channel in VALID_WEBHOOK_CHANNELS else "feishu"
    base["webhook_url"] = str(src.get("webhook_url", base["webhook_url"]) or "").strip()
    return base


def _normalize_colab_cfg(raw: Any) -> dict[str, Any]:
    base = copy.deepcopy(DEFAULT_CONFIG["colab"])
    src = raw if isinstance(raw, dict) else {}
    if "monitor_active_runtime" in src:
        base["monitor_active_runtime"] = bool(src["monitor_active_runtime"])
    if "auto_wake_on_available" in src:
        base["auto_wake_on_available"] = bool(src["auto_wake_on_available"])
    base["subscribed_gpus"] = _dedupe_strings(src.get("subscribed_gpus", []), upper=True)
    return base


def _normalize_watched_process(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    backend = str(item.get("backend") or "").strip().lower()
    raw_target = item.get("target")
    target = _validate_ssh_alias(raw_target) if backend == "ssh" else str(raw_target or "").strip()
    pid = _safe_int(item.get("pid"), 0)
    if backend not in VALID_BACKENDS or not target or pid <= 0:
        return None
    added_ts = _parse_ts(item.get("added_at"), default=time.time())
    last_seen_ts = _parse_ts(item.get("last_seen_at"), default=added_ts)
    return {
        "id": f"{backend}:{target}:{pid}",
        "backend": backend,
        "target": target,
        "pid": pid,
        "gpu_index": _clamp_int(item.get("gpu_index", 0), 0, 0, 64),
        "user": str(item.get("user") or "").strip(),
        "cmd": str(item.get("cmd") or "").strip()[:240],
        "added_at": _iso_utc(added_ts),
        "last_seen_at": _iso_utc(last_seen_ts),
        "alive": _coerce_bool(item.get("alive"), True),
    }


def _normalize_watched_processes(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        norm = _normalize_watched_process(item)
        if norm and norm["id"] not in seen:
            seen.add(norm["id"])
            out.append(norm)
    return out


def normalize_config(raw: Any) -> dict[str, Any]:
    src = raw if isinstance(raw, dict) else {}
    return {
        "version": 1,
        "enabled": bool(src.get("enabled", DEFAULT_CONFIG["enabled"])),
        "poll_interval_sec": _clamp_int(src.get("poll_interval_sec", 30), 30, 5, 3600),
        "cooldown_minutes": _clamp_int(src.get("cooldown_minutes", 15), 15, 0, 1440),
        "rules": _normalize_rules(src.get("rules")),
        "notifications": _normalize_notifications(src.get("notifications")),
        "colab": _normalize_colab_cfg(src.get("colab")),
        "ssh_hosts": _normalize_ssh_hosts(src.get("ssh_hosts", [])),
        "watched_processes": _normalize_watched_processes(src.get("watched_processes")),
    }


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "last_poll_at": 0.0,
        "colab_prev_eligible_gpus": [],
        "colab_active_endpoints": {},
        "colab_expected_release_until": 0.0,
        "colab_idle_since": 0.0,
        "colab_overheat_active": {},
        "colab_snapshot": None,
        "ssh_hosts": {},
        "ssh_snapshots": {},
        "process_states": {},
        "cooldowns": {},
        "alerts": [],
    }


def normalize_state(raw: Any) -> dict[str, Any]:
    st = default_state()
    if not isinstance(raw, dict):
        return st
    st["last_poll_at"] = _parse_ts(raw.get("last_poll_at"), default=0.0)
    st["colab_prev_eligible_gpus"] = _dedupe_strings(raw.get("colab_prev_eligible_gpus", []), upper=True)
    if isinstance(raw.get("colab_active_endpoints"), dict):
        st["colab_active_endpoints"] = {
            str(k): str(v) for k, v in raw["colab_active_endpoints"].items() if k
        }
    st["colab_expected_release_until"] = _parse_ts(raw.get("colab_expected_release_until"), default=0.0)
    st["colab_idle_since"] = _parse_ts(raw.get("colab_idle_since"), default=0.0)
    if isinstance(raw.get("colab_overheat_active"), dict):
        st["colab_overheat_active"] = {str(k): bool(v) for k, v in raw["colab_overheat_active"].items()}
    if isinstance(raw.get("colab_snapshot"), dict):
        st["colab_snapshot"] = copy.deepcopy(raw["colab_snapshot"])
    for key in ("ssh_hosts", "ssh_snapshots", "process_states", "cooldowns"):
        if isinstance(raw.get(key), dict):
            st[key] = copy.deepcopy(raw[key])
    if isinstance(raw.get("alerts"), list):
        st["alerts"] = [copy.deepcopy(a) for a in raw["alerts"] if isinstance(a, dict)][:MAX_ALERTS]
    return st


def load_config() -> dict[str, Any]:
    with _monitor_lock():
        return normalize_config(_read_json_dict(config_path()))


def write_config(cfg: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_config(cfg)
    with _monitor_lock():
        _atomic_write_json(config_path(), normalized, mode=0o600)
    return normalized


def load_state() -> dict[str, Any]:
    with _monitor_lock():
        return normalize_state(_read_json_dict(state_path()))


def write_state(state: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_state(state)
    with _monitor_lock():
        _atomic_write_json(state_path(), normalized, mode=0o600)
    return normalized


# ---------------------------------------------------------------------------
# Pure Deterministic Rule Engine (`evaluate_poll`)
# ---------------------------------------------------------------------------


def _make_alert(
    kind: str,
    level: str,
    backend: str,
    target: str,
    title: str,
    body: str,
    now_ts: float,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"mon_{uuid.uuid4().hex[:12]}",
        "level": level,
        "severity": level,
        "kind": kind,
        "backend": backend,
        "target": target,
        "title": title,
        "body": body,
        "created_at": _iso_utc(now_ts),
        "created_at_ts": float(now_ts),
        "acknowledged": False,
        "meta": meta or {},
    }


def _cooldown_ready(state: dict[str, Any], key: str, now_ts: float, cooldown_sec: float) -> bool:
    last = float(state["cooldowns"].get(key, 0.0) or 0.0)
    return last <= 0.0 or (now_ts - last) >= cooldown_sec


def _emit_with_cooldown(
    state: dict[str, Any],
    alerts: list[dict[str, Any]],
    key: str,
    now_ts: float,
    cooldown_sec: float,
    alert: dict[str, Any],
) -> bool:
    if not _cooldown_ready(state, key, now_ts, cooldown_sec):
        return False
    state["cooldowns"][key] = float(now_ts)
    alerts.append(alert)
    return True


def _is_gpu_idle(gpu: dict[str, Any], rules: dict[str, Any]) -> bool:
    util = _safe_float(gpu.get("util_pct"), 0.0)
    vram_used = _safe_float(gpu.get("vram_used_mb"), 0.0)
    vram_total = _safe_float(gpu.get("vram_total_mb"), 0.0)
    vram_pct = (vram_used / max(1.0, vram_total)) * 100.0
    return util <= float(rules["idle_util_pct"]) and vram_pct <= float(rules["idle_vram_pct"])


def _colab_gpu_matches(gpu: str, eligible_list: list[str]) -> bool:
    target = (gpu or "").strip().upper()
    if not target:
        return False
    if target in eligible_list:
        return True
    if target == "G4":
        return any(any(tok in item for tok in _G4_TOKENS) for item in eligible_list)
    return any(target in item for item in eligible_list)


def _eval_single_gpu_overheat(
    *,
    backend: str,
    target: str,
    gpu: dict[str, Any],
    overheat_map: dict[str, bool],
    rules: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    thresh = float(rules["temp_threshold_c"])
    clear_thresh = thresh - OVERHEAT_HYSTERESIS_C
    gpu_idx = _safe_int(gpu.get("index"), 0)
    idx_str = str(gpu_idx)
    temp = _safe_float(gpu.get("temp_c"), 0.0)
    if temp < thresh:
        if temp <= clear_thresh:
            overheat_map[idx_str] = False
        return
    if bool(overheat_map.get(idx_str, False)):
        return
    if not rules["temp_enabled"]:
        overheat_map[idx_str] = True
        return
    sev = "critical" if temp >= (thresh + OVERHEAT_HYSTERESIS_C) else "warning"
    alert = _make_alert(
        "gpu_overheat",
        sev,
        backend,
        target,
        f"GPU {idx_str} overheat on {backend}:{target} ({temp:.0f}°C)",
        f"GPU {idx_str} ({gpu.get('name') or 'GPU'}) reached {temp:.0f}°C (threshold {thresh:.0f}°C).",
        now_ts,
        {"gpu_index": gpu_idx, "temp_c": temp, "threshold_c": thresh},
    )
    if _emit_with_cooldown(
        state, new_alerts, f"gpu_overheat:{backend}:{target}:{idx_str}", now_ts, cooldown_sec, alert
    ):
        overheat_map[idx_str] = True


def _eval_gpu_overheat(
    *,
    backend: str,
    target: str,
    gpus: list[dict[str, Any]],
    overheat_map: dict[str, bool],
    rules: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    for gpu in gpus:
        _eval_single_gpu_overheat(
            backend=backend,
            target=target,
            gpu=gpu,
            overheat_map=overheat_map,
            rules=rules,
            state=state,
            new_alerts=new_alerts,
            now_ts=now_ts,
            cooldown_sec=cooldown_sec,
        )


def _eval_disk_low(
    *,
    backend: str,
    target: str,
    snap: dict[str, Any],
    rules: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    if not rules["disk_enabled"]:
        return
    total_gb = _safe_float(snap.get("disk_total_gb"), 0.0)
    free_gb = _safe_float(snap.get("disk_free_gb"), 0.0)
    min_gb = float(rules["disk_min_free_gb"])
    if total_gb > 0.0 and free_gb < min_gb:
        alert = _make_alert(
            "disk_low",
            "warning",
            backend,
            target,
            f"Low disk space on {backend}:{target} ({free_gb:.1f} GB free)",
            f"Only {free_gb:.1f} GB / {total_gb:.1f} GB free (threshold {min_gb:.1f} GB).",
            now_ts,
            {"disk_free_gb": free_gb, "disk_total_gb": total_gb, "min_free_gb": min_gb},
        )
        _emit_with_cooldown(state, new_alerts, f"disk_low:{backend}:{target}", now_ts, cooldown_sec, alert)


def _eval_colab_availability(
    config: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    actions: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    if "eligible_gpus" not in colab_snap or colab_snap["eligible_gpus"] is None:
        return
    curr_eligible = _dedupe_strings(colab_snap.get("eligible_gpus", []), upper=True)
    prev_eligible = _dedupe_strings(state.get("colab_prev_eligible_gpus", []), upper=True)
    subscribed = config["colab"]["subscribed_gpus"]

    for gpu in subscribed:
        if _colab_gpu_matches(gpu, curr_eligible) and not _colab_gpu_matches(gpu, prev_eligible):
            alert = _make_alert(
                "colab_gpu_available",
                "info",
                "colab",
                gpu,
                f"Colab {gpu} is now available",
                f"Subscribed Google Colab GPU {gpu} became eligible for assignment.",
                now_ts,
                {"gpu": gpu, "eligible_gpus": curr_eligible},
            )
            _emit_with_cooldown(state, new_alerts, f"colab_gpu_available:{gpu}", now_ts, cooldown_sec, alert)

    active_assignments = _safe_int(colab_snap.get("active_assignments"), 0)
    has_sessions = bool(colab_snap.get("sessions"))
    if config["colab"].get("auto_wake_on_available") and active_assignments == 0 and not has_sessions:
        target_gpu = next((gpu for gpu in subscribed if _colab_gpu_matches(gpu, curr_eligible)), "")
        if target_gpu and _cooldown_ready(state, "colab_auto_wake", now_ts, cooldown_sec):
            state["cooldowns"]["colab_auto_wake"] = float(now_ts)
            actions.append({"action": "colab_auto_wake", "gpu": target_gpu})

    state["colab_prev_eligible_gpus"] = curr_eligible


def _emit_colab_reclaimed_alerts(
    config: dict[str, Any],
    state: dict[str, Any],
    disappeared: dict[str, str],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
) -> None:
    if _safe_float(state.get("colab_expected_release_until"), 0.0) >= now_ts:
        state["colab_expected_release_until"] = 0.0
        return
    if not (config["colab"].get("monitor_active_runtime", True) and config["rules"]["offline_enabled"]):
        return
    for ep, accel in disappeared.items():
        new_alerts.append(
            _make_alert(
                "colab_runtime_reclaimed",
                "critical",
                "colab",
                accel,
                f"Colab {accel} runtime reclaimed",
                f"Active Colab {accel} runtime ({ep}) disappeared unexpectedly.",
                now_ts,
                {"endpoint": ep, "accelerator": accel},
            )
        )


def _eval_colab_runtime_lifecycle(
    config: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
) -> None:
    active_assignments = _safe_int(colab_snap.get("active_assignments"), 0)
    if "sessions" not in colab_snap and active_assignments > 0:
        return
    curr_endpoints = {
        str(s["endpoint"]): str(s.get("accelerator") or "GPU")
        for s in (colab_snap.get("sessions") or [])
        if isinstance(s, dict) and s.get("endpoint")
    }
    if not curr_endpoints and active_assignments > 0:
        return
    prev_endpoints = dict(state.get("colab_active_endpoints") or {})
    disappeared = {ep: accel for ep, accel in prev_endpoints.items() if ep not in curr_endpoints}
    if disappeared:
        _emit_colab_reclaimed_alerts(config, state, disappeared, new_alerts, now_ts)
    state["colab_active_endpoints"] = curr_endpoints
    if not curr_endpoints:
        state["colab_idle_since"] = 0.0
        state["colab_overheat_active"] = {}


def _eval_colab_balance(
    rules: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    floor = float(rules["colab_balance_floor_cu"])
    raw_balance = colab_snap.get("paid_balance")
    if not (rules["cost_enabled"] and floor > 0.0 and raw_balance is not None):
        return
    balance = _safe_float(raw_balance, default=float("nan"))
    if not math.isfinite(balance) or balance > floor:
        return
    alert = _make_alert(
        "colab_balance_low",
        "warning",
        "colab",
        "account",
        f"Colab CU balance low ({balance:.2f} CU)",
        f"Remaining paid compute units ({balance:.2f} CU) fell to or below floor ({floor:.2f} CU).",
        now_ts,
        {"paid_balance": balance, "floor_cu": floor},
    )
    _emit_with_cooldown(state, new_alerts, "colab_balance_low", now_ts, cooldown_sec, alert)


def _update_colab_idle_state(
    rules: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any],
    accel_label: str,
    gpus: list[dict[str, Any]],
    has_active: bool,
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    if has_active and gpus and all(_is_gpu_idle(g, rules) for g in gpus):
        if _safe_float(state.get("colab_idle_since"), 0.0) <= 0.0:
            state["colab_idle_since"] = float(now_ts)
        idle_sec = max(0.0, now_ts - _safe_float(state.get("colab_idle_since"), now_ts))
        colab_snap["idle_seconds"] = round(idle_sec, 1)
        colab_snap["idle_gpu_count"] = len(gpus)
        if rules["idle_enabled"] and idle_sec >= float(rules["idle_minutes"]) * 60.0:
            burn = _safe_float(colab_snap.get("burn_rate_hourly"), 0.0)
            alert = _make_alert(
                "gpu_idle",
                "warning",
                "colab",
                accel_label,
                f"Colab {accel_label} idle for {idle_sec / 60.0:.0f}m",
                f"Colab {accel_label} has been idle for {idle_sec / 60.0:.1f} min (burn rate: {burn:.2f} CU/h).",
                now_ts,
                {"idle_seconds": round(idle_sec, 1), "burn_rate_hourly": burn},
            )
            _emit_with_cooldown(state, new_alerts, "gpu_idle:colab", now_ts, cooldown_sec, alert)
        return
    if not has_active or gpus:
        state["colab_idle_since"] = 0.0
        colab_snap["idle_seconds"] = 0.0
        colab_snap["idle_gpu_count"] = 0
        return
    # Preserve `colab_idle_since` across transient empty-GPU telemetry probes while runtime is active.
    prev_idle = _safe_float(state.get("colab_idle_since"), 0.0)
    colab_snap["idle_seconds"] = round(max(0.0, now_ts - prev_idle), 1) if prev_idle > 0.0 else 0.0
    colab_snap["idle_gpu_count"] = 0


def _eval_colab_idle_and_health(
    config: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    rules = config["rules"]
    _eval_colab_balance(rules, state, colab_snap, new_alerts, now_ts, cooldown_sec)
    if not config["colab"].get("monitor_active_runtime", True):
        return

    sessions = colab_snap.get("sessions") or []
    accel_label = str(sessions[0].get("accelerator") or "GPU") if sessions and isinstance(sessions[0], dict) else "GPU"
    gpus = [g for g in (colab_snap.get("gpus") or []) if isinstance(g, dict)]
    has_active = _safe_int(colab_snap.get("active_assignments"), 0) > 0 or bool(sessions)

    _update_colab_idle_state(
        rules, state, colab_snap, accel_label, gpus, has_active, new_alerts, now_ts, cooldown_sec
    )
    _eval_gpu_overheat(
        backend="colab",
        target=accel_label,
        gpus=gpus,
        overheat_map=state["colab_overheat_active"],
        rules=rules,
        state=state,
        new_alerts=new_alerts,
        now_ts=now_ts,
        cooldown_sec=cooldown_sec,
    )
    _eval_disk_low(
        backend="colab",
        target=accel_label,
        snap=colab_snap,
        rules=rules,
        state=state,
        new_alerts=new_alerts,
        now_ts=now_ts,
        cooldown_sec=cooldown_sec,
    )


def _get_ssh_host_state(state: dict[str, Any], alias: str) -> dict[str, Any]:
    existing = state["ssh_hosts"].get(alias)
    if not isinstance(existing, dict):
        existing = {}
    hstate = {
        "consecutive_failures": int(existing.get("consecutive_failures", 0) or 0),
        "offline": bool(existing.get("offline", False)),
        "connected_since": float(existing.get("connected_since", 0.0) or 0.0),
        "idle_since": float(existing.get("idle_since", 0.0) or 0.0),
        "gpu_idle_since": dict(existing.get("gpu_idle_since") or {}),
        "overheat_active": dict(existing.get("overheat_active") or {}),
    }
    state["ssh_hosts"][alias] = hstate
    return hstate


def _eval_ssh_gpu_idle(
    alias: str,
    snap: dict[str, Any],
    hstate: dict[str, Any],
    rules: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    gpus = [g for g in (snap.get("gpus") or []) if isinstance(g, dict)]
    old_map = hstate.get("gpu_idle_since") or {}
    new_map: dict[str, float] = {}
    for gpu in gpus:
        idx_str = str(gpu.get("index", 0))
        if _is_gpu_idle(gpu, rules):
            prev_ts = float(old_map.get(idx_str, 0.0) or 0.0)
            new_map[idx_str] = prev_ts if prev_ts > 0.0 else float(now_ts)
    hstate["gpu_idle_since"] = new_map
    if not new_map:
        hstate["idle_since"] = 0.0
        snap["idle_seconds"] = 0.0
        snap["idle_gpu_count"] = 0
        return

    earliest = min(new_map.values())
    idle_sec = max(0.0, now_ts - earliest)
    hstate["idle_since"] = earliest
    snap["idle_seconds"] = round(idle_sec, 1)
    snap["idle_gpu_count"] = len(new_map)

    threshold_sec = float(rules["idle_minutes"]) * 60.0
    long_idle = sorted(
        (idx for idx, ts in new_map.items() if (now_ts - ts) >= threshold_sec),
        key=lambda x: int(x) if x.isdigit() else 999,
    )
    if not (rules["idle_enabled"] and long_idle):
        return

    hourly_cost = _safe_float(snap.get("hourly_cost"), 0.0)
    currency = str(snap.get("currency") or "CNY")
    gpu_desc = ", ".join(f"GPU {i}" for i in long_idle)
    cost_note = f" (rate: {hourly_cost:.2f} {currency}/h)" if hourly_cost > 0.0 else ""
    alert = _make_alert(
        "gpu_idle",
        "warning",
        "ssh",
        alias,
        f"SSH {alias}: {len(long_idle)}/{len(gpus)} GPU idle ({idle_sec / 60.0:.0f}m)",
        f"{gpu_desc} on {alias} idle for {idle_sec / 60.0:.1f} min{cost_note}.",
        now_ts,
        {
            "idle_gpu_indices": [int(i) for i in long_idle if i.isdigit()],
            "idle_seconds": round(idle_sec, 1),
            "hourly_cost": hourly_cost,
            "currency": currency,
        },
    )
    _emit_with_cooldown(state, new_alerts, f"gpu_idle:ssh:{alias}", now_ts, cooldown_sec, alert)


def _eval_ssh_cost(
    alias: str,
    snap: dict[str, Any],
    hstate: dict[str, Any],
    rules: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> None:
    hourly_cost = _safe_float(snap.get("hourly_cost"), 0.0)
    currency = str(snap.get("currency") or "CNY")
    connected_since = _safe_float(hstate.get("connected_since"), 0.0)
    hours = max(0.0, (now_ts - connected_since) / 3600.0) if connected_since > 0.0 else 0.0
    est_cost = round(hours * hourly_cost, 2)
    snap["connected_since"] = connected_since
    snap["estimated_session_cost"] = est_cost
    limit = float(rules["ssh_session_cost_limit"])
    if rules["cost_enabled"] and hourly_cost > 0.0 and limit > 0.0 and est_cost >= limit:
        alert = _make_alert(
            "cost_limit_exceeded",
            "warning",
            "ssh",
            alias,
            f"SSH {alias} session cost reached {est_cost:.2f} {currency}",
            f"Estimated session spend ({est_cost:.2f} {currency} at {hourly_cost:.2f} {currency}/h) reached limit {limit:.2f} {currency}.",
            now_ts,
            {"estimated_cost": est_cost, "limit": limit, "hourly_cost": hourly_cost, "currency": currency},
        )
        _emit_with_cooldown(state, new_alerts, f"cost_limit:ssh:{alias}", now_ts, cooldown_sec, alert)


def _eval_ssh_host(
    alias: str,
    raw_snap: dict[str, Any],
    config: dict[str, Any],
    state: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> dict[str, Any]:
    rules = config["rules"]
    snap = copy.deepcopy(raw_snap)
    snap["alias"] = alias
    snap.setdefault("host", alias)
    snap["polled_at"] = _iso_utc(now_ts)
    hstate = _get_ssh_host_state(state, alias)

    if not snap.get("ok"):
        hstate["consecutive_failures"] += 1
        hstate["gpu_idle_since"] = {}
        hstate["idle_since"] = 0.0
        snap["connected"] = False
        snap["idle_seconds"] = 0.0
        snap["idle_gpu_count"] = 0
        snap["consecutive_failures"] = hstate["consecutive_failures"]
        snap["connected_since"] = hstate["connected_since"]
        snap["estimated_session_cost"] = 0.0
        if hstate["consecutive_failures"] >= int(rules["offline_consecutive_fails"]) and not hstate["offline"]:
            hstate["offline"] = True
            hstate["connected_since"] = 0.0
            snap["connected_since"] = 0.0
            if rules["offline_enabled"]:
                err_txt = str(snap.get("error") or "unreachable")
                new_alerts.append(
                    _make_alert(
                        "host_offline",
                        "critical",
                        "ssh",
                        alias,
                        f"SSH host {alias} is offline",
                        f"Host {alias} failed {hstate['consecutive_failures']} consecutive polls: {err_txt}",
                        now_ts,
                        {"consecutive_failures": hstate["consecutive_failures"], "error": err_txt},
                    )
                )
        return snap

    was_offline = hstate["offline"]
    hstate["consecutive_failures"] = 0
    hstate["offline"] = False
    snap["connected"] = bool(snap.get("connected", True))
    snap["consecutive_failures"] = 0
    if hstate["connected_since"] <= 0.0:
        hstate["connected_since"] = float(now_ts)
    if was_offline and rules["offline_enabled"]:
        new_alerts.append(
            _make_alert(
                "host_recovered",
                "info",
                "ssh",
                alias,
                f"SSH host {alias} recovered",
                f"Connection to SSH host {alias} has been restored.",
                now_ts,
            )
        )

    gpus = [g for g in (snap.get("gpus") or []) if isinstance(g, dict)]
    _eval_ssh_gpu_idle(alias, snap, hstate, rules, state, new_alerts, now_ts, cooldown_sec)
    _eval_gpu_overheat(
        backend="ssh",
        target=alias,
        gpus=gpus,
        overheat_map=hstate["overheat_active"],
        rules=rules,
        state=state,
        new_alerts=new_alerts,
        now_ts=now_ts,
        cooldown_sec=cooldown_sec,
    )
    _eval_disk_low(
        backend="ssh",
        target=alias,
        snap=snap,
        rules=rules,
        state=state,
        new_alerts=new_alerts,
        now_ts=now_ts,
        cooldown_sec=cooldown_sec,
    )
    _eval_ssh_cost(alias, snap, hstate, rules, state, new_alerts, now_ts, cooldown_sec)
    return snap


def _pid_present_in_gpus(gpus: list[dict[str, Any]], pid: int) -> bool:
    for gpu in gpus:
        for proc in gpu.get("processes") or []:
            if isinstance(proc, dict) and _safe_int(proc.get("pid"), -1) == pid:
                return True
    return False


def _gpus_have_processes(gpus: list[dict[str, Any]]) -> bool:
    return bool(gpus) and any(isinstance(g.get("processes"), list) for g in gpus)


def _resolve_process_snapshot(
    proc: dict[str, Any],
    colab_snap: dict[str, Any] | None,
    ssh_snaps: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    if proc["backend"] == "colab":
        if isinstance(colab_snap, dict) and colab_snap.get("ok") is True and colab_snap.get("logged_in") is True:
            return colab_snap
        return None
    snap = ssh_snaps.get(proc["target"])
    if isinstance(snap, dict) and snap.get("ok") is True:
        return snap
    return None


def _eval_watched_processes(
    config: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any] | None,
    ssh_snaps: dict[str, dict[str, Any]],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
) -> None:
    rules = config["rules"]
    for proc in config["watched_processes"]:
        snap = _resolve_process_snapshot(proc, colab_snap, ssh_snaps)
        gpus = [g for g in (snap.get("gpus") or []) if isinstance(g, dict)] if snap else []
        if not _gpus_have_processes(gpus):
            continue

        proc_id = proc["id"]
        pstate = state["process_states"].setdefault(
            proc_id,
            {"alive": True, "last_seen_at": _parse_ts(proc.get("added_at"), default=now_ts), "alerted": False},
        )
        if _pid_present_in_gpus(gpus, int(proc["pid"])):
            pstate["alive"] = True
            pstate["last_seen_at"] = float(now_ts)
            pstate["alerted"] = False
            continue

        pstate["alive"] = False
        if not pstate.get("alerted", False):
            pstate["alerted"] = True
            if rules["process_exit_enabled"]:
                cmd_desc = proc.get("cmd") or "unknown"
                new_alerts.append(
                    _make_alert(
                        "process_exited",
                        "warning",
                        proc["backend"],
                        proc["target"],
                        f"Process PID {proc['pid']} exited on {proc['backend']}:{proc['target']}",
                        f"Watched PID {proc['pid']} (GPU {proc['gpu_index']}, {cmd_desc}) is no longer running.",
                        now_ts,
                        {
                            "process_id": proc_id,
                            "pid": int(proc["pid"]),
                            "gpu_index": int(proc["gpu_index"]),
                            "cmd": cmd_desc,
                        },
                    )
                )


def _alive_watched_targets(cfg: dict[str, Any], state: dict[str, Any], backend: str) -> set[str]:
    pstates = state.get("process_states") or {}
    targets: set[str] = set()
    for proc in cfg.get("watched_processes") or []:
        if proc.get("backend") != backend:
            continue
        pst = pstates.get(proc.get("id"))
        is_alive = bool(pst.get("alive", True)) if isinstance(pst, dict) else bool(proc.get("alive", True))
        if is_alive and proc.get("target"):
            targets.add(str(proc["target"]))
    return targets


def _normalize_ssh_snap_map(ssh_snaps: Any) -> dict[str, dict[str, Any]]:
    if isinstance(ssh_snaps, dict):
        return {str(k): v for k, v in ssh_snaps.items() if isinstance(v, dict)}
    if isinstance(ssh_snaps, list):
        out: dict[str, dict[str, Any]] = {}
        for item in ssh_snaps:
            if isinstance(item, dict):
                alias = str(item.get("alias") or item.get("host") or "").strip()
                if alias:
                    out[alias] = item
        return out
    return {}


def _evaluate_ssh_snapshots(
    cfg: dict[str, Any],
    next_state: dict[str, Any],
    raw_ssh: dict[str, dict[str, Any]],
    new_alerts: list[dict[str, Any]],
    now_ts: float,
    cooldown_sec: float,
) -> dict[str, dict[str, Any]]:
    enriched_ssh: dict[str, dict[str, Any]] = {}
    for alias in _enabled_ssh_aliases(cfg):
        if alias in raw_ssh:
            enriched_ssh[alias] = _eval_ssh_host(
                alias, raw_ssh[alias], cfg, next_state, new_alerts, now_ts, cooldown_sec
            )
    watched_targets = _alive_watched_targets(cfg, next_state, "ssh")
    for alias in watched_targets:
        if alias in raw_ssh and alias not in enriched_ssh:
            copied = copy.deepcopy(raw_ssh[alias])
            copied.setdefault("alias", alias)
            copied["polled_at"] = _iso_utc(now_ts)
            enriched_ssh[alias] = copied
    return enriched_ssh


def evaluate_poll(
    config: dict[str, Any],
    state: dict[str, Any],
    colab_snap: dict[str, Any] | None,
    ssh_snaps: dict[str, dict[str, Any]] | list[dict[str, Any]] | None,
    now_ts: float,
) -> dict[str, Any]:
    """Pure deterministic evaluation of one monitoring poll across Colab + SSH hosts."""
    cfg = normalize_config(config)
    next_state = normalize_state(state)
    cooldown_sec = float(cfg["cooldown_minutes"]) * 60.0
    new_alerts: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []

    enriched_colab = copy.deepcopy(colab_snap) if isinstance(colab_snap, dict) else None
    if enriched_colab is not None:
        enriched_colab["polled_at"] = _iso_utc(now_ts)
        if enriched_colab.get("ok") is True and enriched_colab.get("logged_in") is True:
            _eval_colab_availability(cfg, next_state, enriched_colab, new_alerts, actions, now_ts, cooldown_sec)
            _eval_colab_runtime_lifecycle(cfg, next_state, enriched_colab, new_alerts, now_ts)
            _eval_colab_idle_and_health(cfg, next_state, enriched_colab, new_alerts, now_ts, cooldown_sec)

    raw_ssh = _normalize_ssh_snap_map(ssh_snaps)
    enriched_ssh = _evaluate_ssh_snapshots(cfg, next_state, raw_ssh, new_alerts, now_ts, cooldown_sec)
    _eval_watched_processes(cfg, next_state, enriched_colab, enriched_ssh, new_alerts, now_ts)

    next_state["last_poll_at"] = float(now_ts)
    if enriched_colab is not None:
        next_state["colab_snapshot"] = enriched_colab
    next_state["ssh_snapshots"] = enriched_ssh
    if new_alerts:
        next_state["alerts"] = (list(reversed(new_alerts)) + next_state["alerts"])[:MAX_ALERTS]

    return {
        "state": next_state,
        "new_alerts": new_alerts,
        "actions": actions,
        "colab_snapshot": next_state.get("colab_snapshot"),
        "ssh_snapshots": next_state.get("ssh_snapshots", {}),
    }


# ---------------------------------------------------------------------------
# SSRF-Hardened Webhook Validation, Formatting & Delivery
# ---------------------------------------------------------------------------

_FORBIDDEN_WEBHOOK_HOSTS = frozenset(
    {"localhost", "metadata.google.internal", "metadata", "instance-data"}
)
_NAT64_NETWORK = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_NETWORK = ipaddress.IPv6Network("64:ff9b:1::/48")


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            ip_obj = ip_obj.ipv4_mapped
        elif ip_obj in _NAT64_NETWORK or ip_obj in _NAT64_LOCAL_NETWORK:
            return True
    return bool(
        not ip_obj.is_global
        or ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_unspecified
        or ip_obj.is_multicast
        or ip_obj.is_reserved
    )


def _has_leading_zero_ipv4_octet(host: str) -> bool:
    parts = host.split(".")
    return len(parts) == 4 and all(p.isdigit() for p in parts) and any(len(p) > 1 and p.startswith("0") for p in parts)


def _is_numeric_host_label(part: str) -> bool:
    if not part:
        return False
    if part.isdigit():
        return True
    try:
        int(part, 0)
        return True
    except ValueError:
        return False


def _parse_canonical_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    if _has_leading_zero_ipv4_octet(host):
        return None
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _looks_like_obfuscated_ip(host: str) -> bool:
    if not host or _parse_canonical_ip(host) is not None:
        return False
    try:
        socket.inet_aton(host)
        return True
    except (OSError, ValueError):
        pass
    parts = host.split(".")
    return bool(parts) and all(_is_numeric_host_label(p) for p in parts)


def _validate_webhook_host(host: str) -> tuple[bool, str]:
    if not host:
        return False, "Webhook URL is missing a valid hostname"
    if host in _FORBIDDEN_WEBHOOK_HOSTS or host.endswith((".localhost", ".local")):
        return False, f"Webhook host '{host}' is forbidden"
    if _looks_like_obfuscated_ip(host):
        return False, f"Webhook host '{host}' is not allowed"
    ip_obj = _parse_canonical_ip(host)
    if ip_obj is None:
        return True, ""
    if _is_forbidden_ip(ip_obj):
        return False, f"Webhook IP '{host}' is in a forbidden range"
    return True, ""


def validate_webhook_url(url: str) -> tuple[bool, str]:
    clean = (url or "").strip()
    if not clean or any(ch in clean for ch in ("\r", "\n", "\x00", " ", "\t")):
        return False, "Webhook URL is empty or contains invalid characters"
    parsed = urllib.parse.urlparse(clean)
    if parsed.scheme.lower() != "https":
        return False, "Webhook URL must use https://"
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False, "Webhook URL must not contain userinfo credentials"
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    return _validate_webhook_host(host)


def format_webhook_payload(alert: dict[str, Any], channel: str = "feishu") -> dict[str, Any]:
    ch = (channel or "feishu").strip().lower()
    severity = str(alert.get("level") or alert.get("severity") or "info").lower()
    backend = str(alert.get("backend") or "system")
    target = str(alert.get("target") or "")
    title = str(alert.get("title") or "EpochDesk Monitor Alert")
    body = str(alert.get("body") or "")

    if ch == "feishu":
        color = _FEISHU_LEVEL_COLORS.get(severity, "blue")
        return {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": f"[EpochDesk] {title}"},
                    "template": color,
                },
                "elements": [
                    {
                        "tag": "div",
                        "text": {
                            "tag": "lark_md",
                            "content": f"**Severity:** `{severity.upper()}`\n**Source:** `{backend}:{target}`\n**Detail:** {body}",
                        },
                    }
                ],
            },
        }
    if ch == "slack":
        return {
            "text": f"[EpochDesk {severity.upper()}] {title} — {body}",
            "blocks": [
                {"type": "header", "text": {"type": "plain_text", "text": f"[EpochDesk] {title}"[:150]}},
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": f"*Severity:* `{severity.upper()}`  |  *Target:* `{backend}:{target}`\n{body}",
                    },
                },
            ],
        }
    return {
        "source": "epochdesk",
        "event": str(alert.get("kind") or "alert"),
        "level": severity,
        "severity": severity,
        "backend": backend,
        "target": target,
        "title": title,
        "body": body,
        "alert": alert,
    }


class _SafeWebhookRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.URLError("Webhook redirects are not allowed")


def _parse_and_check_resolved_ip(raw_ip: str, clean_host: str) -> str:
    try:
        ip_obj = ipaddress.ip_address(raw_ip)
    except ValueError as exc:
        raise urllib.error.URLError(f"Invalid resolved IP '{raw_ip}' for '{clean_host}'") from exc
    if _is_forbidden_ip(ip_obj):
        raise urllib.error.URLError(f"Resolved IP '{ip_obj}' for '{clean_host}' is forbidden")
    return str(ip_obj)


def _resolve_validated_webhook_ips(host: str, port: int) -> list[str]:
    clean_host = (host or "").strip().lower().rstrip(".")
    ok, err = _validate_webhook_host(clean_host)
    if not ok:
        raise urllib.error.URLError(err)
    try:
        infos = socket.getaddrinfo(clean_host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise urllib.error.URLError(f"DNS resolution failed for '{clean_host}': {exc}") from exc
    if not infos:
        raise urllib.error.URLError(f"DNS resolution returned no addresses for '{clean_host}'")
    validated = [_parse_and_check_resolved_ip(str(info[4][0]), clean_host) for info in infos]
    return list(dict.fromkeys(validated))


def _connect_validated_socket(ips: list[str], port: int, timeout: Any, source_address: Any) -> socket.socket:
    last_err: OSError | None = None
    for ip_str in ips:
        try:
            if source_address:
                return socket.create_connection((ip_str, port), timeout=timeout, source_address=source_address)
            return socket.create_connection((ip_str, port), timeout=timeout)
        except OSError as exc:
            last_err = exc
    raise last_err if last_err is not None else OSError("Unable to connect to resolved webhook IP")


class _SafeWebhookHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        if self._tunnel_host:
            raise urllib.error.URLError("Webhook proxy tunneling is not allowed")
        ips = _resolve_validated_webhook_ips(self.host, self.port)
        raw_sock = _connect_validated_socket(ips, self.port, self.timeout, self.source_address)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        except Exception:
            with contextlib.suppress(OSError):
                raw_sock.close()
            raise


class _SafeWebhookHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req: urllib.request.Request):
        return self.do_open(_SafeWebhookHTTPSConnection, req, context=self._context)


def _close_http_error(he: urllib.error.HTTPError) -> None:
    if getattr(he, "fp", None) is not None:
        with contextlib.suppress(Exception):
            he.fp.close()
    with contextlib.suppress(Exception):
        he.close()


def _unwrap_url_error(ue: urllib.error.URLError) -> str:
    reason: Any = ue.reason
    while isinstance(reason, urllib.error.URLError):
        reason = reason.reason
    return str(reason or ue)


_ORIG_BUILD_OPENER = urllib.request.build_opener
_ORIG_CREATE_DEFAULT_CONTEXT = ssl.create_default_context
_WEBHOOK_OPENER_LOCK = threading.Lock()
_WEBHOOK_OPENER: urllib.request.OpenerDirector | None = None


def _get_webhook_opener() -> urllib.request.OpenerDirector:
    global _WEBHOOK_OPENER
    if (
        urllib.request.build_opener is not _ORIG_BUILD_OPENER
        or ssl.create_default_context is not _ORIG_CREATE_DEFAULT_CONTEXT
    ):
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _SafeWebhookHTTPSHandler(context=ssl.create_default_context()),
            _SafeWebhookRedirectHandler(),
        )
    opener = _WEBHOOK_OPENER
    if opener is not None:
        return opener
    with _WEBHOOK_OPENER_LOCK:
        if _WEBHOOK_OPENER is None:
            _WEBHOOK_OPENER = _ORIG_BUILD_OPENER(
                urllib.request.ProxyHandler({}),
                _SafeWebhookHTTPSHandler(context=_ORIG_CREATE_DEFAULT_CONTEXT()),
                _SafeWebhookRedirectHandler(),
            )
        return _WEBHOOK_OPENER


def _default_webhook_transport(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", "User-Agent": "EpochDesk/0.1.0"},
        method="POST",
    )
    opener = _get_webhook_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            return {"ok": 200 <= status < 300, "status": status, "status_code": status}
    except urllib.error.HTTPError as he:
        status = int(getattr(he, "code", 0) or 0)
        _close_http_error(he)
        return {
            "ok": False,
            "status": status,
            "status_code": status,
            "error": f"HTTP {status}: {he.reason}" if status else str(he),
        }
    except urllib.error.URLError as ue:
        return {"ok": False, "error": _unwrap_url_error(ue)}


def send_webhook_alert(
    alert: dict[str, Any],
    url: str,
    channel: str = "feishu",
    *,
    timeout: float = 8.0,
    transport: Callable[[str, dict[str, Any], float], Any] | None = None,
) -> dict[str, Any]:
    valid, reason = validate_webhook_url(url)
    if not valid:
        return {"ok": False, "error": reason}
    payload = format_webhook_payload(alert, channel=channel)
    fn = transport or _default_webhook_transport
    try:
        res = fn(url.strip(), payload, timeout)
        if isinstance(res, dict):
            return {"ok": bool(res.get("ok", True)), **res}
        return {"ok": True, "result": res}
    except Exception as exc:  # noqa: BLE001 - webhook transport errors must never crash monitoring poll
        return {"ok": False, "error": str(exc)}


def _dispatch_webhooks(
    config: dict[str, Any],
    new_alerts: list[dict[str, Any]],
    *,
    transport: Callable[[str, dict[str, Any], float], Any] | None = None,
) -> list[dict[str, Any]]:
    notif = config.get("notifications") or {}
    if not notif.get("webhook_enabled") or not str(notif.get("webhook_url") or "").strip():
        return []
    url = str(notif["webhook_url"]).strip()
    channel = str(notif.get("webhook_channel") or "feishu")
    return [send_webhook_alert(alert, url, channel, transport=transport) for alert in new_alerts]


# ---------------------------------------------------------------------------
# Live Collectors & High-Level Operations
# ---------------------------------------------------------------------------


def _import_local_module(name: str):
    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    return __import__(name)


def _enrich_config_with_process_state(config: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(config)
    pstates = state.get("process_states") or {}
    for proc in out.get("watched_processes") or []:
        pst = pstates.get(proc.get("id"))
        if isinstance(pst, dict):
            proc["alive"] = bool(pst.get("alive", True))
            proc["last_seen_at"] = _iso_utc(_parse_ts(pst.get("last_seen_at"), default=0.0)) or proc.get("added_at", "")
            proc["alerted"] = bool(pst.get("alerted", False))
        else:
            proc.setdefault("alive", True)
            proc.setdefault("last_seen_at", proc.get("added_at", ""))
            proc.setdefault("alerted", False)
    return out


def _ordered_ssh_snapshots_list(config: dict[str, Any], state: dict[str, Any]) -> list[dict[str, Any]]:
    snap_map = state.get("ssh_snapshots") or {}
    if not isinstance(snap_map, dict):
        return []
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()
    for alias in _enabled_ssh_aliases(config):
        snap = snap_map.get(alias)
        if isinstance(snap, dict):
            item = copy.deepcopy(snap)
            item["alias"] = alias
            ordered.append(item)
            seen.add(alias)
    for alias, snap in snap_map.items():
        if alias not in seen and isinstance(snap, dict):
            item = copy.deepcopy(snap)
            item.setdefault("alias", alias)
            ordered.append(item)
    return ordered


def _build_payload(
    config: dict[str, Any],
    state: dict[str, Any],
    *,
    ok: bool = True,
    error: str = "",
    new_alerts: list[dict[str, Any]] | None = None,
    actions: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    alerts = list(state.get("alerts") or [])
    unread = sum(1 for a in alerts if not a.get("acknowledged"))
    payload: dict[str, Any] = {
        "ok": ok,
        "error": error,
        "config": _enrich_config_with_process_state(config, state),
        "colab_snapshot": state.get("colab_snapshot"),
        "ssh_snapshots": _ordered_ssh_snapshots_list(config, state),
        "alerts": alerts,
        "new_alerts": list(new_alerts or []),
        "actions": list(actions or []),
        "unread_count": unread,
        "last_poll_at": _iso_utc(_parse_ts(state.get("last_poll_at"), default=0.0)),
    }
    if extra:
        payload.update(extra)
    return payload


def _needs_colab_poll(config: dict[str, Any]) -> bool:
    colab_cfg = config["colab"]
    has_colab_proc = any(p["backend"] == "colab" for p in config["watched_processes"])
    return bool(colab_cfg.get("monitor_active_runtime") or colab_cfg.get("subscribed_gpus") or has_colab_proc)


def _has_real_colab_sessions(snap: dict[str, Any]) -> bool:
    sessions = snap.get("sessions")
    if not isinstance(sessions, list):
        return False
    if not sessions:
        return not snap.get("connected") and _safe_int(snap.get("active_assignments"), 0) == 0
    return any(
        isinstance(s, dict) and str(s.get("endpoint") or "").strip() not in ("", "connected-app")
        for s in sessions
    )


def _colab_metadata_needs_refresh(snap: dict[str, Any]) -> tuple[bool, bool]:
    raw_eligible = snap.get("eligible_gpus")
    has_real_eligible = isinstance(raw_eligible, list) and (bool(raw_eligible) or not snap.get("connected"))
    return not has_real_eligible, not _has_real_colab_sessions(snap)


def _apply_colab_metadata(
    snap: dict[str, Any], meta: dict[str, Any], *, needs_eligible: bool, needs_sessions: bool
) -> None:
    if needs_eligible and meta.get("eligible_gpus") is not None:
        snap["eligible_gpus"] = _dedupe_strings(meta.get("eligible_gpus"), upper=True)
    if needs_eligible and meta.get("eligible_tpus") is not None:
        snap["eligible_tpus"] = _dedupe_strings(meta.get("eligible_tpus"), upper=True)
    if needs_sessions and isinstance(meta.get("sessions"), list):
        snap["sessions"] = list(meta["sessions"])
        if "active_assignments" in meta:
            snap["active_assignments"] = _safe_int(meta.get("active_assignments"), 0)


def _maybe_enrich_colab_metadata(snap: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    _ = config
    if not (snap.get("ok") is True and snap.get("logged_in") is True):
        return snap
    needs_eligible, needs_sessions = _colab_metadata_needs_refresh(snap)
    if not (needs_eligible or needs_sessions):
        return snap
    try:
        cb = _import_local_module("colab_bridge")
        meta = cb.get_monitor_snapshot(include_gpu_telemetry=False, timeout=10)
        if isinstance(meta, dict) and meta.get("ok") is True and meta.get("logged_in") is True:
            _apply_colab_metadata(snap, meta, needs_eligible=needs_eligible, needs_sessions=needs_sessions)
    except Exception as exc:  # noqa: BLE001 - metadata enrichment failure must never drop connected Colab status
        snap.setdefault("meta_warning", str(exc))
    return snap


def _merge_colab_telemetry(snap: dict[str, Any], telem: dict[str, Any]) -> None:
    probed_gpus = [g for g in (telem.get("gpus") or []) if isinstance(g, dict)]
    if probed_gpus:
        snap["gpus"] = probed_gpus
        snap["util_pct"] = probed_gpus[0].get("util_pct", snap.get("util_pct", 0))
        snap["temp_c"] = probed_gpus[0].get("temp_c", snap.get("temp_c", 0))
    if _safe_float(snap.get("disk_total_gb"), 0.0) <= 0.0:
        snap["disk_free_gb"] = _safe_float(telem.get("disk_free_gb"), 0.0)
        snap["disk_total_gb"] = _safe_float(telem.get("disk_total_gb"), 0.0)


def _should_probe_colab_telemetry(
    snap: dict[str, Any],
    config: dict[str, Any],
    state: dict[str, Any] | None,
    skip_colab_telemetry: bool,
) -> bool:
    if skip_colab_telemetry or not snap.get("ok") or not snap.get("logged_in"):
        return False
    if _safe_int(snap.get("active_assignments"), 0) <= 0 and not snap.get("sessions"):
        return False
    gpus = [g for g in (snap.get("gpus") or []) if isinstance(g, dict)]
    if not gpus and config["colab"].get("monitor_active_runtime", True):
        return True
    has_alive_colab_proc = bool(_alive_watched_targets(config, state or {}, "colab"))
    return has_alive_colab_proc and not _gpus_have_processes(gpus)


def _maybe_enrich_colab_telemetry(
    snap: dict[str, Any],
    config: dict[str, Any],
    skip_colab_telemetry: bool,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not _should_probe_colab_telemetry(snap, config, state, skip_colab_telemetry):
        return snap
    try:
        cb = _import_local_module("colab_bridge")
        probe_fn = getattr(cb, "probe_active_gpu_telemetry", None)
        if callable(probe_fn):
            telem = probe_fn()
            if isinstance(telem, dict):
                _merge_colab_telemetry(snap, telem)
    except Exception as exc:  # noqa: BLE001 - telemetry failure must never break Colab snapshot
        snap.setdefault("telemetry_warning", str(exc))
    return snap


def _collect_colab_snapshot(
    config: dict[str, Any],
    colab_status: dict[str, Any] | None,
    skip_colab_telemetry: bool,
    state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if isinstance(colab_status, dict):
        snap = copy.deepcopy(colab_status)
        if "eligible_gpus" in snap and snap["eligible_gpus"] is not None:
            snap["eligible_gpus"] = _dedupe_strings(snap["eligible_gpus"], upper=True)
        snap = _maybe_enrich_colab_metadata(snap, config)
        return _maybe_enrich_colab_telemetry(snap, config, skip_colab_telemetry, state=state)
    if not _needs_colab_poll(config):
        return None
    try:
        cb = _import_local_module("colab_bridge")
        return cb.get_monitor_snapshot(include_gpu_telemetry=not skip_colab_telemetry)
    except Exception as exc:  # noqa: BLE001 - bridge import/network failures degrade gracefully
        return {"ok": False, "logged_in": False, "eligible_gpus": [], "sessions": [], "gpus": [], "error": str(exc)}


def _split_ssh_poll_aliases(config: dict[str, Any], state: dict[str, Any] | None = None) -> tuple[list[str], list[str]]:
    auto_aliases: list[str] = []
    passive_aliases: list[str] = []
    seen: set[str] = set()
    for host in config.get("ssh_hosts") or []:
        if not isinstance(host, dict) or not host.get("enabled", True):
            continue
        alias = _validate_ssh_alias(host.get("alias"))
        if alias and alias not in seen:
            seen.add(alias)
            (auto_aliases if host.get("auto_connect", False) else passive_aliases).append(alias)
    for target in sorted(_alive_watched_targets(config, state or {}, "ssh")):
        alias = _validate_ssh_alias(target)
        if alias and alias not in seen:
            seen.add(alias)
            auto_aliases.append(alias)
    return auto_aliases, passive_aliases


def _run_ssh_batch(sb: Any, aliases: list[str], *, auto_connect: bool) -> dict[str, dict[str, Any]]:
    if not aliases:
        return {}
    try:
        batch = sb.query_batch_status(aliases, auto_connect=auto_connect, timeout=15)
        results = batch.get("results") if isinstance(batch, dict) else {}
        return results if isinstance(results, dict) else {}
    except Exception as exc:  # noqa: BLE001 - SSH batch error must surface per host without crashing poll
        return {alias: {"ok": False, "host": alias, "connected": False, "error": str(exc)} for alias in aliases}


def _collect_ssh_snapshots(config: dict[str, Any], state: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    auto_aliases, passive_aliases = _split_ssh_poll_aliases(config, state)
    if not auto_aliases and not passive_aliases:
        return {}
    try:
        sb = _import_local_module("ssh_bridge")
    except Exception as exc:  # noqa: BLE001 - bridge import error surfaces per host without crashing poll
        return {
            alias: {"ok": False, "host": alias, "connected": False, "error": str(exc)}
            for alias in (auto_aliases + passive_aliases)
        }
    if auto_aliases and passive_aliases:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_auto = pool.submit(_run_ssh_batch, sb, auto_aliases, auto_connect=True)
            fut_passive = pool.submit(_run_ssh_batch, sb, passive_aliases, auto_connect=False)
            merged = fut_auto.result()
            merged.update(fut_passive.result())
            return merged
    merged = _run_ssh_batch(sb, auto_aliases, auto_connect=True)
    merged.update(_run_ssh_batch(sb, passive_aliases, auto_connect=False))
    return merged


def get_state_payload() -> dict[str, Any]:
    with _monitor_lock():
        return _build_payload(load_config(), load_state())


def save_config(raw_cfg: dict[str, Any]) -> dict[str, Any]:
    with _monitor_lock():
        cfg = write_config(raw_cfg)
        st = load_state()
        return _build_payload(cfg, st)


def set_colab_gpu(gpu: str, subscribed: bool) -> dict[str, Any]:
    norm = (gpu or "").strip().upper()
    if not norm:
        with _monitor_lock():
            return _build_payload(load_config(), load_state(), ok=False, error="gpu is required")
    with _monitor_lock():
        cfg = load_config()
        gpus = list(cfg["colab"]["subscribed_gpus"])
        if subscribed and norm not in gpus:
            gpus.append(norm)
        elif not subscribed:
            gpus = [g for g in gpus if g != norm]
        cfg["colab"]["subscribed_gpus"] = gpus
        cfg = write_config(cfg)
        return _build_payload(cfg, load_state())


def set_ssh_host(alias: str, subscribed: bool, *, auto_connect: bool | None = None) -> dict[str, Any]:
    norm = _validate_ssh_alias(alias)
    if not norm:
        with _monitor_lock():
            return _build_payload(
                load_config(),
                load_state(),
                ok=False,
                error=f"Invalid SSH host alias: {alias!r}" if (alias or "").strip() else "alias is required",
            )
    with _monitor_lock():
        cfg = load_config()
        hosts = list(cfg["ssh_hosts"])
        existing_idx = next((i for i, h in enumerate(hosts) if h["alias"] == norm), -1)
        if subscribed:
            if existing_idx >= 0:
                hosts[existing_idx]["enabled"] = True
                if auto_connect is not None:
                    hosts[existing_idx]["auto_connect"] = bool(auto_connect)
            else:
                hosts.append(
                    {"alias": norm, "enabled": True, "auto_connect": True if auto_connect is None else bool(auto_connect)}
                )
        elif existing_idx >= 0:
            hosts.pop(existing_idx)
        cfg["ssh_hosts"] = hosts
        cfg = write_config(cfg)
        st = load_state()
        if not subscribed:
            st["ssh_snapshots"].pop(norm, None)
            st["ssh_hosts"].pop(norm, None)
            st = write_state(st)
        return _build_payload(cfg, st)


def watch_process(
    backend: str,
    target: str,
    pid: int,
    *,
    gpu_index: int = 0,
    user: str = "",
    cmd: str = "",
) -> dict[str, Any]:
    now_ts = time.time()
    entry = _normalize_watched_process(
        {
            "backend": backend,
            "target": target,
            "pid": pid,
            "gpu_index": gpu_index,
            "user": user,
            "cmd": cmd,
            "added_at": now_ts,
            "last_seen_at": now_ts,
            "alive": True,
        }
    )
    if entry is None:
        with _monitor_lock():
            return _build_payload(
                load_config(), load_state(), ok=False, error="Invalid process parameters (backend, target, pid > 0)"
            )
    with _monitor_lock():
        cfg = load_config()
        procs = [p for p in cfg["watched_processes"] if p["id"] != entry["id"]]
        procs.append(entry)
        cfg["watched_processes"] = procs
        cfg = write_config(cfg)
        st = load_state()
        st["process_states"][entry["id"]] = {"alive": True, "last_seen_at": now_ts, "alerted": False}
        st = write_state(st)
        return _build_payload(cfg, st)


def unwatch_process(process_id: str) -> dict[str, Any]:
    clean_id = (process_id or "").strip()
    with _monitor_lock():
        cfg = load_config()
        cfg["watched_processes"] = [p for p in cfg["watched_processes"] if p["id"] != clean_id]
        cfg = write_config(cfg)
        st = load_state()
        st["process_states"].pop(clean_id, None)
        st = write_state(st)
        return _build_payload(cfg, st)


def ack_alerts(alert_id: str = "") -> dict[str, Any]:
    clean_id = (alert_id or "").strip()
    with _monitor_lock():
        cfg = load_config()
        st = load_state()
        for alert in st["alerts"]:
            if not clean_id or alert.get("id") == clean_id:
                alert["acknowledged"] = True
        st = write_state(st)
        return _build_payload(cfg, st)


def clear_alerts() -> dict[str, Any]:
    with _monitor_lock():
        cfg = load_config()
        st = load_state()
        st["alerts"] = []
        st = write_state(st)
        return _build_payload(cfg, st)


def mark_colab_release(grace_seconds: float = 120.0) -> dict[str, Any]:
    with _monitor_lock():
        cfg = load_config()
        st = load_state()
        st["colab_expected_release_until"] = time.time() + max(5.0, float(grace_seconds))
        st = write_state(st)
        return _build_payload(cfg, st)


def emit_alert(
    kind: str,
    level: str,
    backend: str,
    target: str,
    title: str,
    body: str,
    *,
    meta: dict[str, Any] | None = None,
    transport: Callable[[str, dict[str, Any], float], Any] | None = None,
) -> dict[str, Any]:
    eff_kind = (kind or "").strip() or "custom"
    low_level = (level or "").strip().lower()
    eff_level = low_level if low_level in VALID_ALERT_LEVELS else "info"
    low_backend = (backend or "").strip().lower()
    eff_backend = low_backend if low_backend in VALID_ALERT_BACKENDS else "system"
    eff_target = (target or "").strip()
    eff_title = (title or "").strip() or "EpochDesk Alert"
    eff_body = (body or "").strip()
    eff_meta = dict(meta) if isinstance(meta, dict) else {}

    now_ts = time.time()
    with _monitor_lock():
        cfg = load_config()
        st = load_state()
        alert = _make_alert(
            eff_kind,
            eff_level,
            eff_backend,
            eff_target,
            eff_title,
            eff_body,
            now_ts,
            eff_meta,
        )
        st["alerts"] = ([alert] + list(st.get("alerts") or []))[:MAX_ALERTS]
        saved_state = write_state(st)
    _dispatch_webhooks(cfg, [alert], transport=transport)
    return _build_payload(cfg, saved_state, new_alerts=[alert])


def run_poll(
    *,
    colab_status: dict[str, Any] | None = None,
    skip_colab_telemetry: bool = False,
    ssh_snapshots_override: dict[str, dict[str, Any]] | None = None,
    now_ts: float | None = None,
    transport: Callable[[str, dict[str, Any], float], Any] | None = None,
) -> dict[str, Any]:
    with _monitor_lock():
        cfg = load_config()
        st_before = load_state()
    need_ssh = not isinstance(ssh_snapshots_override, dict) and any(_split_ssh_poll_aliases(cfg, st_before))
    need_colab = isinstance(colab_status, dict) or _needs_colab_poll(cfg)
    if need_colab and need_ssh:
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_colab = pool.submit(_collect_colab_snapshot, cfg, colab_status, skip_colab_telemetry, st_before)
            fut_ssh = pool.submit(_collect_ssh_snapshots, cfg, st_before)
            colab_snap = fut_colab.result()
            ssh_snaps = fut_ssh.result()
    else:
        colab_snap = _collect_colab_snapshot(cfg, colab_status, skip_colab_telemetry, state=st_before)
        ssh_snaps = (
            ssh_snapshots_override
            if isinstance(ssh_snapshots_override, dict)
            else _collect_ssh_snapshots(cfg, state=st_before)
        )
    ts = float(now_ts) if now_ts is not None else time.time()
    with _monitor_lock():
        cfg_latest = load_config()
        st = load_state()
        result = evaluate_poll(cfg_latest, st, colab_snap, ssh_snaps, ts)
        saved_state = write_state(result["state"])
    _dispatch_webhooks(cfg_latest, result["new_alerts"], transport=transport)
    return _build_payload(
        cfg_latest,
        saved_state,
        new_alerts=result["new_alerts"],
        actions=result["actions"],
    )


def test_webhook(
    url: str = "",
    channel: str = "",
    *,
    transport: Callable[[str, dict[str, Any], float], Any] | None = None,
) -> dict[str, Any]:
    with _monitor_lock():
        cfg = load_config()
        st = load_state()
    eff_url = (url or cfg["notifications"].get("webhook_url") or "").strip()
    eff_channel = (channel or cfg["notifications"].get("webhook_channel") or "feishu").strip().lower()
    if not eff_url:
        return _build_payload(cfg, st, ok=False, error="Webhook URL is empty")
    sample_alert = _make_alert(
        "webhook_test",
        "info",
        "system",
        "webhook",
        "EpochDesk Machine Monitor Test",
        "Webhook notification channel is configured and reachable.",
        time.time(),
    )
    res = send_webhook_alert(sample_alert, eff_url, eff_channel, transport=transport)
    status_code = res.get("status_code") or res.get("status")
    ok = bool(res.get("ok"))
    return _build_payload(
        cfg,
        st,
        ok=ok,
        error="" if ok else str(res.get("error") or "Webhook delivery failed"),
        extra={
            "status_code": int(status_code) if isinstance(status_code, int) else None,
            "message": f"Webhook ({eff_channel}) delivered" if ok else "",
            "webhook_result": res,
        },
    )


def _parse_api_bool(body: dict[str, Any], key: str, default: bool | None) -> bool | None:
    if key not in body or body[key] is None:
        return default
    return _parse_bool(body[key])


def _handle_subscribe_ssh_host(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    try:
        subscribed = bool(_parse_api_bool(body, "subscribed", True))
        auto_connect = _parse_api_bool(body, "auto_connect", None)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}, 400
    alias = str(body.get("alias") or body.get("host") or "")
    res = set_ssh_host(alias, subscribed, auto_connect=auto_connect)
    return res, 200 if res.get("ok") else 400


def _handle_subscribe_process(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    try:
        pid_val = int(body.get("pid") or 0)
        gpu_idx = int(body.get("gpu_index") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "pid and gpu_index must be integers"}, 400
    res = watch_process(
        str(body.get("backend") or ""),
        str(body.get("target") or body.get("alias") or ""),
        pid_val,
        gpu_index=gpu_idx,
        user=str(body.get("user") or ""),
        cmd=str(body.get("cmd") or ""),
    )
    return res, 200 if res.get("ok") else 400


def _handle_subscribe_api(body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    kind = str(body.get("kind") or body.get("action") or "").strip().lower()
    if kind == "colab_gpu" or (not kind and "gpu" in body):
        try:
            subscribed = bool(_parse_api_bool(body, "subscribed", True))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, 400
        res = set_colab_gpu(str(body.get("gpu") or ""), subscribed)
        return res, 200 if res.get("ok") else 400
    if kind == "ssh_host" or (not kind and ("alias" in body or "host" in body) and "pid" not in body):
        return _handle_subscribe_ssh_host(body)
    if kind == "unwatch_process" or (kind == "process" and _coerce_bool(body.get("subscribed"), True) is False):
        proc_id = str(body.get("id") or body.get("process_id") or "").strip()
        if not proc_id:
            return {"ok": False, "error": "process_id / id is required for unwatch_process"}, 400
        return unwatch_process(proc_id), 200
    if kind in ("watch_process", "process") or (not kind and "pid" in body):
        return _handle_subscribe_process(body)
    return {
        "ok": False,
        "error": "Unsupported monitor subscribe payload; specify kind='colab_gpu'|'ssh_host'|'watch_process'|'unwatch_process'",
    }, 400


def handle_api(method: str, path: str, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    if method == "GET" and path == "/api/monitor/state":
        return get_state_payload(), 200
    if method == "POST" and path == "/api/monitor/config":
        return save_config(body), 200
    if method == "POST" and path == "/api/monitor/poll":
        colab_status = body.get("colab_status") if isinstance(body.get("colab_status"), dict) else None
        skip_telem = _coerce_bool(body.get("skip_colab_telemetry"), False)
        return run_poll(colab_status=colab_status, skip_colab_telemetry=skip_telem), 200
    if method == "POST" and path == "/api/monitor/subscribe":
        return _handle_subscribe_api(body)
    if method == "POST" and path == "/api/monitor/alerts/ack":
        if body.get("clear") is True:
            return clear_alerts(), 200
        return ack_alerts(str(body.get("id") or body.get("alert_id") or "")), 200
    if method == "POST" and path == "/api/monitor/webhook/test":
        res = test_webhook(url=str(body.get("url") or ""), channel=str(body.get("channel") or ""))
        return res, 200 if res.get("ok") else 400
    return {"ok": False, "error": f"Unknown monitor endpoint: {method} {path}"}, 404


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------


def _parse_bool(raw: str | bool) -> bool:
    if isinstance(raw, bool):
        return raw
    low = str(raw or "").strip().lower()
    if low in ("true", "1", "yes", "on"):
        return True
    if low in ("false", "0", "no", "off"):
        return False
    raise ValueError(f"Expected boolean true|false, got {raw!r}")


def _json_out(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, ensure_ascii=False), flush=True)
    return 0 if payload.get("ok") else 1


def _build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="EpochDesk Machine Auto-Monitoring & Subscription CLI")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("state")

    p_poll = sub.add_parser("poll")
    p_poll.add_argument("--colab-status-json", default="")
    p_poll.add_argument("--skip-colab-telemetry", action="store_true")

    p_save = sub.add_parser("save_config")
    p_save.add_argument("--json", required=True)

    p_gpu = sub.add_parser("set_colab_gpu")
    p_gpu.add_argument("--gpu", required=True)
    p_gpu.add_argument("--subscribed", required=True)

    p_ssh = sub.add_parser("set_ssh_host")
    p_ssh.add_argument("--alias", required=True)
    p_ssh.add_argument("--subscribed", required=True)
    p_ssh.add_argument("--auto-connect", default=None)

    p_wp = sub.add_parser("watch_process")
    p_wp.add_argument("--backend", required=True, choices=["ssh", "colab"])
    p_wp.add_argument("--target", required=True)
    p_wp.add_argument("--pid", required=True, type=int)
    p_wp.add_argument("--gpu-index", type=int, default=0)
    p_wp.add_argument("--user", default="")
    p_wp.add_argument("--cmd", default="", dest="proc_cmd")

    p_uwp = sub.add_parser("unwatch_process")
    p_uwp.add_argument("--id", required=True)

    p_ack = sub.add_parser("ack_alerts")
    p_ack.add_argument("--id", default="")

    sub.add_parser("clear_alerts")
    sub.add_parser("mark_colab_release")

    p_wh = sub.add_parser("test_webhook")
    p_wh.add_argument("--url", default="")
    p_wh.add_argument("--channel", default="")

    p_ea = sub.add_parser("emit_alert")
    p_ea.add_argument("--json", dest="alert_json", default="")
    p_ea.add_argument("--kind", default="")
    p_ea.add_argument("--level", default="info")
    p_ea.add_argument("--backend", default="system")
    p_ea.add_argument("--target", default="")
    p_ea.add_argument("--title", default="")
    p_ea.add_argument("--body", default="")

    return parser


def _cmd_poll(ns: argparse.Namespace) -> int:
    colab_obj = None
    if ns.colab_status_json:
        try:
            parsed = json.loads(ns.colab_status_json)
            if isinstance(parsed, dict):
                colab_obj = parsed
        except json.JSONDecodeError as exc:
            return _json_out(
                _build_payload(load_config(), load_state(), ok=False, error=f"Invalid --colab-status-json: {exc}")
            )
    return _json_out(run_poll(colab_status=colab_obj, skip_colab_telemetry=ns.skip_colab_telemetry))


def _cmd_save_config(ns: argparse.Namespace) -> int:
    raw_json = sys.stdin.read() if ns.json == "-" else ns.json
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return _json_out(_build_payload(load_config(), load_state(), ok=False, error=f"Invalid config JSON: {exc}"))
    if not isinstance(parsed, dict):
        return _json_out(_build_payload(load_config(), load_state(), ok=False, error="Config JSON must be an object"))
    return _json_out(save_config(parsed))


def _cmd_set_colab_gpu(ns: argparse.Namespace) -> int:
    try:
        flag = _parse_bool(ns.subscribed)
    except ValueError as exc:
        return _json_out(_build_payload(load_config(), load_state(), ok=False, error=str(exc)))
    return _json_out(set_colab_gpu(ns.gpu, flag))


def _cmd_set_ssh_host(ns: argparse.Namespace) -> int:
    try:
        flag = _parse_bool(ns.subscribed)
        auto_conn = _parse_bool(ns.auto_connect) if ns.auto_connect is not None else None
    except ValueError as exc:
        return _json_out(_build_payload(load_config(), load_state(), ok=False, error=str(exc)))
    return _json_out(set_ssh_host(ns.alias, flag, auto_connect=auto_conn))


def _cmd_test_webhook(ns: argparse.Namespace) -> int:
    eff_url = (ns.url or os.environ.get("EPOCHDESK_WEBHOOK_URL", "")).strip()
    return _json_out(test_webhook(url=eff_url, channel=ns.channel))


def _load_alert_json(raw_arg: str) -> tuple[dict[str, Any] | None, str]:
    raw_json = sys.stdin.read() if raw_arg == "-" else raw_arg
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        return None, f"Invalid alert JSON: {exc}"
    if not isinstance(parsed, dict):
        return None, "Alert JSON must be an object"
    return parsed, ""


def _cmd_emit_alert(ns: argparse.Namespace) -> int:
    data: dict[str, Any] = {}
    if ns.alert_json:
        parsed, err = _load_alert_json(ns.alert_json)
        if parsed is None:
            return _json_out(_build_payload(load_config(), load_state(), ok=False, error=err))
        data = parsed
    kind = str(data.get("kind", ns.kind) or "").strip()
    title = str(data.get("title", ns.title) or "").strip()
    if not kind or not title:
        return _json_out(
            _build_payload(load_config(), load_state(), ok=False, error="emit_alert requires non-empty kind and title")
        )
    raw_meta = data.get("meta")
    return _json_out(
        emit_alert(
            kind,
            str(data.get("level", ns.level) or "info"),
            str(data.get("backend", ns.backend) or "system"),
            str(data.get("target", ns.target) or ""),
            title,
            str(data.get("body", ns.body) or ""),
            meta=raw_meta if isinstance(raw_meta, dict) else None,
        )
    )


def main(argv: list[str] | None = None) -> int:
    ns = _build_cli_parser().parse_args(argv)
    handlers = {
        "state": lambda _a: _json_out(get_state_payload()),
        "poll": _cmd_poll,
        "save_config": _cmd_save_config,
        "set_colab_gpu": _cmd_set_colab_gpu,
        "set_ssh_host": _cmd_set_ssh_host,
        "watch_process": lambda a: _json_out(
            watch_process(a.backend, a.target, a.pid, gpu_index=a.gpu_index, user=a.user, cmd=a.proc_cmd)
        ),
        "unwatch_process": lambda a: _json_out(unwatch_process(a.id)),
        "ack_alerts": lambda a: _json_out(ack_alerts(a.id)),
        "clear_alerts": lambda _a: _json_out(clear_alerts()),
        "mark_colab_release": lambda _a: _json_out(mark_colab_release()),
        "test_webhook": _cmd_test_webhook,
        "emit_alert": _cmd_emit_alert,
    }
    return handlers[ns.subcommand](ns)


if __name__ == "__main__":
    raise SystemExit(main())
