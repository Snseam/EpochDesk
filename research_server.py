#!/usr/bin/env python3
"""
EpochDesk Local-First Research Cockpit Server (`research_server.py`)

Zero-dependency (Python stdlib + SQLite) local HTTP + SSE server (default 127.0.0.1:8790)
hosting the Research Cockpit HTML UI and managing local-first research workspaces:
  - SQLite (`lab.sqlite`): runs, high-frequency metrics, eval benchmarks, multimodal samples,
    HTML reports, hardware telemetry ticks, and alerts
  - Auto-synced `results.tsv` ledger (autoresearch-style Git-friendly flat table)
  - Plain Markdown + YAML front-matter `ideas/*.md` (Obsidian & Git native)
  - LTTB downsampling for 100k+ step curves & RL multi-seed Mean/Std/IQM band aggregation
  - Changed-only Hyperparameter & Environment Fingerprint Diff + `git.diff` viewer
  - Publication-ready `booktabs` LaTeX table exporter (`\\textbf` best / `\\underline` 2nd)
  - Stdout regex metric sniffer + OOM/NaN/crash alerting + heuristic GPU/IO bottleneck hints
  - Importer for CSV / TSV / JSONL / TensorBoard `tfevents` (pure Python, no TF dependency)
"""

from __future__ import annotations

import argparse
import atexit
import base64
import bisect
from collections import OrderedDict
import csv
import gzip
import io
import json
import math
import mimetypes
import os
import queue
import re
import shutil
import signal
import sqlite3
import statistics
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import weakref
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_WORKSPACE_ROOT = Path(
    os.environ.get("EPOCHDESK_RESEARCH_ROOT", os.path.expanduser("~/EpochDeskWorkspaces"))
)
UI_DIR = Path(os.environ.get("EPOCHDESK_RESEARCH_UI_DIR", str(SCRIPT_DIR / "research_ui")))

LOWER_IS_BETTER_HINTS = (
    "loss",
    "bpb",
    "ppl",
    "perplexity",
    "fid",
    "lpips",
    "latency",
    "p50",
    "p90",
    "p95",
    "p99",
    "err",
    "error",
    "mse",
    "mae",
    "rmse",
    "wer",
    "cer",
    "cost",
    "vram",
    "memory",
    "time",
)


def _now() -> float:
    return time.time()


def _iso_date(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts or _now()))


_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_name(name: str, fallback: str = "default") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip("._-")
    return cleaned or fallback


def _is_lower_better(metric_name: str) -> bool:
    low = metric_name.lower()
    return any(tok in low for tok in LOWER_IS_BETTER_HINTS)


# ---------------------------------------------------------------------------
# LTTB Downsampling & RL Multi-Seed Aggregation
# ---------------------------------------------------------------------------

def downsample_lttb(points: list[tuple[float, float]], threshold: int) -> list[tuple[float, float]]:
    """Largest-Triangle-Three-Buckets downsampling preserving visual extrema."""
    n = len(points)
    if threshold <= 0 or n <= threshold or threshold < 3:
        return points

    sampled: list[tuple[float, float]] = [points[0]]
    bucket_size = (n - 2) / float(threshold - 2)
    a = 0
    limit = threshold - 2
    n_minus_1 = n - 1

    for i in range(limit):
        avg_range_start = int((i + 1) * bucket_size) + 1
        avg_range_end = int((i + 2) * bucket_size) + 1
        if avg_range_end > n:
            avg_range_end = n

        avg_x = 0.0
        avg_y = 0.0
        avg_len = avg_range_end - avg_range_start
        if avg_len > 0:
            for j in range(avg_range_start, avg_range_end):
                px, py = points[j]
                avg_x += px
                avg_y += py
            inv_len = 1.0 / avg_len
            avg_x *= inv_len
            avg_y *= inv_len

        range_offs = int(i * bucket_size) + 1
        range_to = avg_range_start
        if range_to > n_minus_1:
            range_to = n_minus_1

        point_ax, point_ay = points[a]
        ax_minus_avg_x = point_ax - avg_x
        avg_y_minus_ay = avg_y - point_ay
        max_area = -1.0
        next_a = range_offs

        for j in range(range_offs, range_to):
            px, py = points[j]
            area = ax_minus_avg_x * (py - point_ay) - (point_ax - px) * avg_y_minus_ay
            if area < 0.0:
                area = -area
            if area > max_area:
                max_area = area
                next_a = j

        sampled.append(points[next_a])
        a = next_a

    sampled.append(points[n_minus_1])
    return sampled


def _is_sorted_x(pts: list[tuple[float, float]]) -> bool:
    for i in range(1, len(pts)):
        if pts[i][0] < pts[i - 1][0]:
            return False
    return True


def _interp_series(
    pts: list[tuple[float, float]],
    grid_x: list[float],
    *,
    presorted: bool = False,
) -> list[float | None]:
    if not pts:
        return [None] * len(grid_x)
    pts_sorted = pts if (presorted or _is_sorted_x(pts)) else sorted(pts, key=lambda p: p[0])
    n = len(pts_sorted)
    xs = [p[0] for p in pts_sorted]
    ys = [p[1] for p in pts_sorted]
    x_first = xs[0]
    x_last = xs[-1]
    bisect_right = bisect.bisect_right
    out: list[float | None] = []
    append = out.append
    n_minus_1 = n - 1
    for gx in grid_x:
        if gx < x_first or gx > x_last:
            append(None)
            continue
        pos = bisect_right(xs, gx)
        idx = pos - 1
        if idx < 0:
            idx = 0
        x0 = xs[idx]
        y0 = ys[idx]
        if x0 == gx or idx >= n_minus_1:
            append(y0)
        else:
            x1 = xs[idx + 1]
            if x1 == x0:
                append(y0)
            else:
                append(y0 + ((gx - x0) / (x1 - x0)) * (ys[idx + 1] - y0))
    return out


def _fast_mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _fast_stdev(values: list[float], mean_v: float) -> float:
    n = len(values)
    if n <= 1:
        return 0.0
    return math.sqrt(sum((v - mean_v) ** 2 for v in values) / (n - 1))


def _iqm(values: list[float]) -> float:
    n = len(values)
    if not n:
        return 0.0
    if n < 4:
        return sum(values) / n
    s = sorted(values)
    k = max(1, n // 4)
    trimmed = s[k:-k]
    return (sum(trimmed) / len(trimmed)) if trimmed else (sum(s) / n)


API_INDEX: dict[str, Any] = {
    "workspace_routing": (
        "Send header 'X-EpochDesk-Workspace: <name>' (or ?workspace=<name>) on any /api call to read or write "
        "that workspace without changing the one the human is looking at."
    ),
    "ui_deep_link": "/#/<view>?ws=<workspace>[&run=<run_id>][&idea=<idea_id>]; view = live|runs|ideas|llm|cv|rl|sys|reports",
    "run_statuses": ["running", "done", "baseline", "keep", "discard", "crash"],
    "idea_statuses": ["backlog", "testing", "confirmed", "falsified"],
    "routes": [
        "GET    /api/workspaces",
        "POST   /api/workspaces {name, select=false}",
        "POST   /api/workspaces/select {name}  (changes the human's view)",
        "GET    /api/runs?domain=&status=&group_id=&idea_id=&q=",
        "GET    /api/runs/<id>",
        "POST   /api/runs {id?, name, group_id, domain, idea_id, config, tags}",
        "PATCH  /api/runs/<id> {status, summary, summary_metrics}",
        "DELETE /api/runs/<id>",
        "POST   /api/runs/<id>/metrics {metrics:{key:value}, step, epoch, env_step} or {items:[...]}",
        "POST   /api/runs/<id>/benchmarks {suite, scores:{metric:score}}",
        "POST   /api/runs/<id>/samples {sample_key, modality, prompt, output_text, score, step}",
        "POST   /api/runs/<id>/reports {title, filename, html}",
        "GET    /api/metrics?run_ids=a,b&keys=&x_axis=step|epoch|env_step|wall_time|cu_spent&group_by=group_id&agg=mean_std|iqm|ci95",
        "GET    /api/benchmarks | /api/samples | /api/reports | /api/alerts | /api/telemetry?limit=",
        "PATCH  /api/alerts/<id>  (acknowledge)",
        "PATCH  /api/samples/<id> {note, tags, score}",
        "GET    /api/diff?run_ids=a,b",
        "GET    /api/ideas  (linked_run_details includes runs tagged with idea_id)",
        "POST   /api/ideas {title, status, domain, kill_test, body}",
        "PUT    /api/ideas/<id> {...}",
        "POST   /api/export/latex {run_ids, metrics, higher_is_better:{key:bool}, group_by:'group_id' (mean ± std per group)}",
        "GET    /api/results_tsv",
        "POST   /api/import {format: csv|tsv|jsonl|tfevents, content | content_base64, run_name, domain}",
        "GET    /api/sync/list  (bindings from <workspace>/sync_bindings.json)",
        "POST   /api/sync/preview {binding_id}  (read-only diff for Overleaf / Feishu Bitable / Notion)",
        "POST   /api/sync/push {binding_id, expected_hash, force?}",
        "GET    /api/monitor/state  (machine monitoring config, snapshots & alerts)",
        "POST   /api/monitor/config {enabled, poll_interval_sec, rules, notifications, colab, ssh_hosts, ...}",
        "POST   /api/monitor/poll {colab_status?, skip_colab_telemetry?}",
        "POST   /api/monitor/subscribe {kind: colab_gpu|ssh_host|watch_process|unwatch_process, ...}",
        "POST   /api/monitor/alerts/ack {id?, clear?}",
        "POST   /api/monitor/webhook/test {url?, channel?}",
        "GET    /api/probe/status  (discovered remote GPU jobs + active zero-code watchers)",
        "POST   /api/probe/scan {host?}  (actively probe connected SSH hosts for training logs)",
        "POST   /api/probe/attach {host, pid?, remote_path?, artifact_kind?, run_name?}",
        "POST   /api/probe/detach {watcher_id, mark_done?}",
        "POST   /api/probe/poll {watcher_id}",
        "POST   /api/probe/ignore {host, pid?, remote_path?, unignore?}",
        "POST   /api/probe/config {auto_track?, poll_interval_sec?}",
    ],
}

_T_CRIT_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447, 7: 2.365, 8: 2.306, 9: 2.262,
    10: 2.228, 12: 2.179, 15: 2.131, 20: 2.086, 25: 2.060, 30: 2.042, 40: 2.021, 60: 2.000, 120: 1.980,
}
_T_CRIT_95_KEYS = tuple(_T_CRIT_95)
_T_CRIT_95_VALS = tuple(_T_CRIT_95.values())


def t_crit_95(df: int) -> float:
    """Two-sided 95% Student-t critical value; rounds df down so the interval never gets narrower."""
    if df < 1:
        return float("nan")
    if df > 120:
        return 1.960
    return _T_CRIT_95_VALS[bisect.bisect_right(_T_CRIT_95_KEYS, df) - 1]


def aggregate_multiseed(
    seed_series: list[list[tuple[float, float]]],
    *,
    num_points: int = 200,
    mode: str = "mean_std",
    presorted: bool = False,
) -> list[dict[str, Any]]:
    valid = [s for s in seed_series if s]
    if not valid:
        return []
    prepared = [s if (presorted or _is_sorted_x(s)) else sorted(s, key=lambda p: p[0]) for s in valid]
    min_x = min(s[0][0] for s in prepared)
    max_x = max(s[-1][0] for s in prepared)
    span = max_x - min_x
    steps = max(10, min(num_points, 400))
    grid_x = [min_x] if not span else [min_x + span * i / (steps - 1) for i in range(steps)]
    interpolated = [_interp_series(s, grid_x, presorted=True) for s in prepared]

    result: list[dict[str, Any]] = []
    append = result.append
    is_iqm = mode == "iqm"
    is_ci95 = mode == "ci95"
    for i, gx in enumerate(grid_x):
        vals = [row[i] for row in interpolated if row[i] is not None]
        n_vals = len(vals)
        if not n_vals:
            continue
        s_vals = sorted(vals)
        mean_v = sum(s_vals) / n_vals
        if n_vals < 4:
            iqm_v = mean_v
        else:
            k = n_vals >> 2
            trimmed = s_vals[k:-k]
            iqm_v = (sum(trimmed) / len(trimmed)) if trimmed else mean_v
        std_v = _fast_stdev(s_vals, mean_v)
        center = iqm_v if is_iqm else mean_v
        if is_ci95:
            spread = (t_crit_95(n_vals - 1) * std_v / math.sqrt(n_vals)) if n_vals > 1 else 0.0
        else:
            spread = std_v
        append(
            {
                "x": round(gx, 4),
                "center": round(center, 6),
                "mean": round(mean_v, 6),
                "iqm": round(iqm_v, 6),
                "iqm_fallback": n_vals < 4,
                "std": round(std_v, 6),
                "low": round(center - spread, 6),
                "high": round(center + spread, 6),
                "min": round(s_vals[0], 6),
                "max": round(s_vals[-1], 6),
                "n": n_vals,
            }
        )
    return result


# ---------------------------------------------------------------------------
# Minimal Pure-Python TensorBoard tfevents Scalar Reader
# ---------------------------------------------------------------------------

_UNPACK_Q = struct.Struct("<Q").unpack_from
_UNPACK_D = struct.Struct("<d").unpack_from
_UNPACK_F = struct.Struct("<f").unpack_from


def _read_varint(buf: bytes | memoryview, pos: int, end: int | None = None) -> tuple[int, int]:
    limit = len(buf) if end is None else end
    if pos >= limit:
        raise ValueError("Truncated varint")
    b = buf[pos]
    pos += 1
    if not (b & 0x80):
        return b, pos
    val = b & 0x7F
    shift = 7
    while pos < limit:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated varint")


def _parse_proto_fields(buf: bytes | memoryview) -> list[tuple[int, int, Any]]:
    pos = 0
    fields: list[tuple[int, int, Any]] = []
    n = len(buf)
    while pos < n:
        tag, pos = _read_varint(buf, pos, n)
        field_num = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _read_varint(buf, pos, n)
            fields.append((field_num, wire_type, val))
        elif wire_type == 1:
            if pos + 8 > n:
                break
            fields.append((field_num, wire_type, buf[pos : pos + 8]))
            pos += 8
        elif wire_type == 2:
            length, pos = _read_varint(buf, pos, n)
            if pos + length > n:
                break
            fields.append((field_num, wire_type, buf[pos : pos + length]))
            pos += length
        elif wire_type == 5:
            if pos + 4 > n:
                break
            fields.append((field_num, wire_type, buf[pos : pos + 4]))
            pos += 4
        else:
            break
    return fields


def parse_tfevents_scalars(raw: bytes) -> list[dict[str, Any]]:
    """Extract scalar (step, wall_time, tag, value) entries from a TensorBoard tfevents file."""
    mv = memoryview(raw)
    pos = 0
    n = len(mv)
    out: list[dict[str, Any]] = []
    append = out.append
    unpack_q = _UNPACK_Q
    unpack_d = _UNPACK_D
    unpack_f = _UNPACK_F
    isfinite = math.isfinite

    while pos + 12 <= n:
        length = unpack_q(mv, pos)[0]
        pos += 12  # length (8) + masked_crc (4)
        rec_end = pos + length
        if rec_end + 4 > n:
            break

        wall_time = 0.0
        step = 0
        summary_ranges: list[tuple[int, int]] = []
        epos = pos
        while epos < rec_end:
            b = mv[epos]
            epos += 1
            if b & 0x80:
                tag = b & 0x7F
                shift = 7
                while epos < rec_end:
                    b = mv[epos]
                    epos += 1
                    tag |= (b & 0x7F) << shift
                    if not (b & 0x80):
                        break
                    shift += 7
                if b & 0x80:
                    break
            else:
                tag = b
            fnum = tag >> 3
            wtype = tag & 0x07
            if wtype == 0:
                val, epos = _read_varint(mv, epos, rec_end)
                if fnum == 2:
                    step = val
            elif wtype == 1:
                if epos + 8 > rec_end:
                    break
                if fnum == 1:
                    wall_time = unpack_d(mv, epos)[0]
                epos += 8
            elif wtype == 2:
                flen, epos = _read_varint(mv, epos, rec_end)
                fend = epos + flen
                if fend > rec_end:
                    break
                if fnum == 5:
                    summary_ranges.append((epos, fend))
                epos = fend
            elif wtype == 5:
                if epos + 4 > rec_end:
                    break
                epos += 4
            else:
                break

        for s_start, s_end in summary_ranges:
            spos = s_start
            while spos < s_end:
                stag, spos = _read_varint(mv, spos, s_end)
                sfnum = stag >> 3
                swtype = stag & 0x07
                if swtype == 0:
                    _, spos = _read_varint(mv, spos, s_end)
                elif swtype == 1:
                    spos += 8
                elif swtype == 5:
                    spos += 4
                elif swtype == 2:
                    vlen, spos = _read_varint(mv, spos, s_end)
                    vend = spos + vlen
                    if vend > s_end:
                        break
                    if sfnum == 1:  # Summary.Value
                        vpos = spos
                        tag_name = ""
                        simple_val: float | None = None
                        while vpos < vend:
                            vtag, vpos = _read_varint(mv, vpos, vend)
                            vfnum = vtag >> 3
                            vwtype = vtag & 0x07
                            if vwtype == 0:
                                _, vpos = _read_varint(mv, vpos, vend)
                            elif vwtype == 1:
                                vpos += 8
                            elif vwtype == 5:
                                if vpos + 4 > vend:
                                    break
                                if vfnum == 2:
                                    simple_val = unpack_f(mv, vpos)[0]
                                vpos += 4
                            elif vwtype == 2:
                                dlen, vpos = _read_varint(mv, vpos, vend)
                                dend = vpos + dlen
                                if dend > vend:
                                    break
                                if vfnum == 1:
                                    tag_name = raw[vpos:dend].decode("utf-8", errors="ignore")
                                vpos = dend
                            else:
                                break
                        if tag_name and simple_val is not None and isfinite(simple_val):
                            append(
                                {
                                    "key": tag_name,
                                    "step": step,
                                    "wall_time": wall_time,
                                    "value": simple_val,
                                }
                            )
                    spos = vend
                else:
                    break

        pos = rec_end + 4  # footer_crc
    return out


# ---------------------------------------------------------------------------
# Markdown + YAML Front-matter Idea Helpers (Zero PyYAML Dependency)
# ---------------------------------------------------------------------------

def parse_idea_markdown(text: str, fallback_id: str) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "id": fallback_id,
        "title": fallback_id,
        "status": "backlog",
        "domain": "general",
        "priority": "medium",
        "papers": [],
        "kill_test": "",
        "linked_runs": [],
        "created_at": _iso_date()[:10],
    }
    body = text
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, flags=re.DOTALL)
    if m:
        fm_text, body = m.group(1), m.group(2)
        for line in fm_text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            k, v = line.split(":", 1)
            key = k.strip()
            val = v.strip()
            if val.startswith("[") and val.endswith("]"):
                try:
                    meta[key] = json.loads(val)
                except Exception:
                    inner = val[1:-1].strip()
                    meta[key] = [
                        item.strip().strip('"').strip("'")
                        for item in inner.split(",")
                        if item.strip()
                    ]
            elif (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                meta[key] = val[1:-1]
            else:
                meta[key] = val

    # Also auto-discover @run_id mentions in body
    mentioned = re.findall(r"@([A-Za-z0-9_-]{3,64})", body)
    linked = list(meta.get("linked_runs") or [])
    for rid in mentioned:
        if rid not in linked:
            linked.append(rid)
    meta["linked_runs"] = linked
    meta["body"] = body.strip()
    return meta


def render_idea_markdown(idea: dict[str, Any]) -> str:
    lines = ["---"]
    ordered_keys = [
        "id",
        "title",
        "status",
        "domain",
        "priority",
        "kill_test",
        "papers",
        "linked_runs",
        "created_at",
    ]
    for key in ordered_keys:
        val = idea.get(key, "")
        if isinstance(val, list):
            lines.append(f"{key}: {json.dumps(val, ensure_ascii=False)}")
        else:
            s = str(val or "").replace("\n", " ").replace('"', '\\"')
            lines.append(f'{key}: "{s}"')
    lines.append("---")
    lines.append("")
    lines.append(str(idea.get("body", "") or "").rstrip())
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stdout Regex Metric Sniffer
# ---------------------------------------------------------------------------

DEFAULT_STDOUT_PATTERNS = [
    # Generic key=value / key: value pairs
    re.compile(
        r"\b(loss|train_loss|val_loss|eval_loss|lr|learning_rate|acc|accuracy|val_acc|grad_norm|"
        r"reward|reward_total|kl|kl_div|bpb|val_bpb|ppl|perplexity|fid|clip|lpips|tokens_per_sec|"
        r"tok_s|mfu|throughput|latency_ms)\s*[:=]\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)",
        re.IGNORECASE,
    ),
]
STEP_RE = re.compile(r"\b(?:step|iter|iteration|global_step)\s*[:=/]?\s*(\d+)", re.IGNORECASE)
EPOCH_RE = re.compile(r"\bepoch\s*[:=/]?\s*([-+]?\d*\.?\d+)", re.IGNORECASE)
ALERT_OOM_RE = re.compile(r"(CUDA out of memory|OutOfMemoryError|RuntimeError:.*memory)", re.IGNORECASE)
ALERT_NAN_RE = re.compile(r"\b(?:loss|grad_norm)\s*[:=]\s*(nan|inf|-inf)\b", re.IGNORECASE)


def parse_stdout_metrics(line: str) -> tuple[dict[str, float], int | None, float | None, str | None]:
    metrics: dict[str, float] = {}
    for pat in DEFAULT_STDOUT_PATTERNS:
        for m in pat.finditer(line):
            k = m.group(1).lower()
            try:
                v = float(m.group(2))
                if math.isfinite(v):
                    metrics[k] = v
            except ValueError:
                pass
    step_m = STEP_RE.search(line)
    step = int(step_m.group(1)) if step_m else None
    ep_m = EPOCH_RE.search(line)
    epoch = float(ep_m.group(1)) if ep_m else None

    alert_kind = None
    if ALERT_OOM_RE.search(line):
        alert_kind = "oom"
    elif ALERT_NAN_RE.search(line):
        alert_kind = "nan"
    return metrics, step, epoch, alert_kind


# ---------------------------------------------------------------------------
# LaTeX Table Exporter
# ---------------------------------------------------------------------------

_LATEX_SPECIALS: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_SPECIAL_RE = re.compile("|".join(re.escape(k) for k in _LATEX_SPECIALS))


def _latex_escape(text: str) -> str:
    cleaned = re.sub(r"[\r\n]+", " ", str(text or ""))
    return _LATEX_SPECIAL_RE.sub(lambda m: _LATEX_SPECIALS[m.group(0)], cleaned)


def generate_latex_table(
    runs: list[dict[str, Any]],
    metric_keys: list[str],
    *,
    higher_is_better: dict[str, bool] | None = None,
    caption: str = "Ablation and experiment comparison.",
    label: str = "tab:experiments",
) -> str:
    hib = higher_is_better or {}
    if not metric_keys:
        # Infer union of summary_metrics keys
        keys_seen: list[str] = []
        for r in runs:
            sm = r.get("summary_metrics") or {}
            for k in sm.keys():
                if k not in keys_seen:
                    keys_seen.append(k)
        metric_keys = keys_seen[:8]

    # Compute best & second-best per metric column
    best_val: dict[str, float] = {}
    second_val: dict[str, float] = {}
    for k in metric_keys:
        vals: list[float] = []
        for r in runs:
            v = (r.get("summary_metrics") or {}).get(k)
            if isinstance(v, (int, float)) and math.isfinite(v):
                vals.append(float(v))
        if not vals:
            continue
        is_higher = hib.get(k, not _is_lower_better(k))
        uniq = sorted(set(vals), reverse=is_higher)
        best_val[k] = uniq[0]
        if len(uniq) > 1:
            second_val[k] = uniq[1]

    col_spec = "l" + "c" * len(metric_keys)
    up_arrow = r"$\uparrow$"
    down_arrow = r"$\downarrow$"
    headers = ["Method / Run"] + [
        f"{_latex_escape(k)} ({up_arrow if hib.get(k, not _is_lower_better(k)) else down_arrow})"
        for k in metric_keys
    ]

    safe_label = re.sub(r"[^A-Za-z0-9:._-]+", "_", str(label or "tab:experiments")).strip("_") or "tab:experiments"
    lines = [
        r"\begin{table}[t]",
        r"\centering",
        f"\\caption{{{_latex_escape(caption)}}}",
        f"\\label{{{safe_label}}}",
        f"\\begin{{tabular}}{{{col_spec}}}",
        r"\toprule",
        " & ".join(headers) + r" \\",
        r"\midrule",
    ]
    for r in runs:
        row_cells = [_latex_escape(r.get("name") or r.get("id"))]
        sm = r.get("summary_metrics") or {}
        std_map = r.get("summary_std") or {}
        for k in metric_keys:
            row_cells.append(_latex_cell(sm.get(k), std_map.get(k), best_val.get(k), second_val.get(k)))
        lines.append(" & ".join(row_cells) + r" \\")

    lines.extend([r"\bottomrule", r"\end{tabular}", r"\end{table}"])
    return "\n".join(lines)


def _latex_number(v: float) -> str:
    return f"{v:.4f}" if abs(v) < 10 else f"{v:.2f}"


def _is_finite_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _latex_cell(v: Any, std: Any, best: float | None, second: float | None) -> str:
    if not _is_finite_number(v):
        return "--"
    formatted = _latex_number(v)
    if best is not None and abs(v - best) < 1e-12:
        formatted = f"\\textbf{{{formatted}}}"
    elif second is not None and abs(v - second) < 1e-12:
        formatted = f"\\underline{{{formatted}}}"
    if _is_finite_number(std):
        formatted += f" $\\pm$ {_latex_number(std)}"
    return formatted


def _merge_benchmark_scores(runs: list[dict[str, Any]], benchmarks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {r["id"]: r for r in runs}
    for b in benchmarks:
        run = by_id.get(b.get("run_id"))
        if run is not None:
            key = f"{b['suite']}/{b['metric_name']}"
            run["summary_metrics"] = {**(run.get("summary_metrics") or {}), key: b["score"]}
    return runs


def _aggregate_runs_by_group(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        groups.setdefault(r.get("group_id") or r["id"], []).append(r)
    out: list[dict[str, Any]] = []
    for gid, members in groups.items():
        if len(members) == 1:
            out.append(members[0])
            continue
        keys = {k for m in members for k in (m.get("summary_metrics") or {})}
        means: dict[str, float] = {}
        stds: dict[str, float] = {}
        for k in keys:
            vals = [float(v) for m in members if _is_finite_number(v := (m.get("summary_metrics") or {}).get(k))]
            if vals:
                means[k] = statistics.mean(vals)
            if len(vals) > 1:
                stds[k] = statistics.stdev(vals)
        out.append({"id": gid, "name": f"{gid} (n={len(members)})", "summary_metrics": means, "summary_std": stds})
    return out


# ---------------------------------------------------------------------------
# Workspace & SQLite Store
# ---------------------------------------------------------------------------

class SSEHub:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[queue.Queue[bytes | None]] = []

    def subscribe(self) -> queue.Queue[bytes | None]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=256)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[bytes | None]) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)

    def close(self) -> None:
        with self._lock:
            subs = list(self._subs)
            self._subs.clear()
        for q in subs:
            try:
                q.put_nowait(None)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass

    def broadcast(self, event: str, data: dict[str, Any]) -> None:
        with self._lock:
            if not self._subs:
                return
            subs = list(self._subs)
        payload = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n".encode(
            "utf-8"
        )
        for q in subs:
            try:
                q.put_nowait(payload)
            except queue.Full:
                # Evict oldest queued event so slow subscribers receive fresh updates instead of going silent.
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass


def _public_run_config(config: dict[str, Any]) -> dict[str, Any]:
    if isinstance(config, dict) and "probe_path" in config and "probe_host" in config:
        return {k: v for k, v in config.items() if k != "command"}
    return config


def _public_tick(tick: dict[str, Any]) -> dict[str, Any]:
    if tick["source"] == "colab":
        tick["host"] = "colab"
        if tick["gpu_util"] == 0:
            tick["gpu_util"] = None
    return tick


_LIVE_STORES: weakref.WeakSet[ResearchStore] = weakref.WeakSet()


def _close_live_stores() -> None:
    for st in list(_LIVE_STORES):
        try:
            st.close()
        except Exception:
            pass


atexit.register(_close_live_stores)


class ResearchStore:
    _METRICS_CACHE_MAX = 32

    def __init__(self, workspace_root: Path, active_workspace: str = "default") -> None:
        self.workspace_root = workspace_root.expanduser().resolve()
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        self.registry_file = self.workspace_root / "_workspaces.json"
        self._lock = threading.RLock()
        self._ws_locks: dict[str, threading.RLock] = {}
        self._conns: dict[str, sqlite3.Connection] = {}
        self._registry_cache: dict[str, dict[str, Any]] | None = None
        self._registry_stat: tuple[int, int] | None = None
        self._ws_dir_cache: dict[str, Path] = {}
        self._metrics_cache: OrderedDict[tuple[Any, ...], tuple[dict[str, Any], bytes | None, bytes | None]] = (
            OrderedDict()
        )
        self._metrics_cache_lock = threading.Lock()
        self._metric_keys_watermark: dict[str, int] = {}
        self._metric_keys_data_version: dict[str, int] = {}
        self._telemetry_inserts: dict[str, int] = {}
        self._stdout_step_counter: dict[str, int] = {}
        self.sse = SSEHub()
        self.webhook_url = os.environ.get("EPOCHDESK_ALERT_WEBHOOK", "").strip()
        self.probe_manager: Any = None
        self.mesh_manager: Any = None

        self.active_workspace = _safe_name(active_workspace, "default")
        self.ensure_workspace(self.active_workspace)
        _LIVE_STORES.add(self)
        weakref.finalize(self, ResearchStore._close_conns_map, self._conns)

    @staticmethod
    def _close_conns_map(conns: dict[str, sqlite3.Connection]) -> None:
        for conn in list(conns.values()):
            try:
                conn.close()
            except Exception:
                pass
        conns.clear()

    def _ws_lock(self, ws_name: str | None = None) -> threading.RLock:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        lock = self._ws_locks.get(ws)
        if lock is not None:
            return lock
        with self._lock:
            lock = self._ws_locks.get(ws)
            if lock is None:
                lock = threading.RLock()
                self._ws_locks[ws] = lock
            return lock

    def close(self) -> None:
        self.stop_probe()
        self.sse.close()
        with self._lock:
            ws_names = sorted(self._conns.keys())
        for ws in ws_names:
            with self._ws_lock(ws):
                with self._lock:
                    conn = self._conns.pop(ws, None)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

    def get_probe_manager(self) -> Any:
        with self._lock:
            if self.probe_manager is None:
                import live_probe

                self.probe_manager = live_probe.LiveProbeManager(self, auto_start=False)
            return self.probe_manager

    def stop_probe(self) -> None:
        mgr = self.probe_manager
        if mgr is not None:
            mgr.stop()

    def get_mesh_manager(self) -> Any:
        with self._lock:
            if self.mesh_manager is None:
                import mesh_federation

                self.mesh_manager = mesh_federation.MeshFederationManager(
                    research_store=self,
                    ui_dir=UI_DIR,
                    auto_start=False,
                )
            return self.mesh_manager

    def stop_mesh(self) -> None:
        mgr = self.mesh_manager
        if mgr is not None:
            mgr.stop()

    def _load_registry(self) -> dict[str, dict[str, Any]]:
        try:
            st = self.registry_file.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._registry_cache = {}
            self._registry_stat = None
            return {}
        if self._registry_cache is not None and self._registry_stat == sig:
            return dict(self._registry_cache)
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._registry_cache = data
                self._registry_stat = sig
                self._ws_dir_cache.clear()
                return dict(data)
        except Exception:
            pass
        return {}

    def _save_registry(self, reg: dict[str, dict[str, Any]]) -> None:
        tmp_path = self.registry_file.parent / f".{self.registry_file.name}.{uuid.uuid4().hex[:8]}.tmp"
        tmp_path.write_text(json.dumps(reg, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_path.replace(self.registry_file)
        try:
            st = self.registry_file.stat()
            self._registry_stat = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._registry_stat = None
        self._registry_cache = dict(reg)
        self._ws_dir_cache.clear()

    def workspace_dir(self, name: str | None = None) -> Path:
        ws = _safe_name(name or self.active_workspace, "default")
        with self._lock:
            cached = self._ws_dir_cache.get(ws)
            if cached is not None:
                try:
                    st = self.registry_file.stat()
                    if self._registry_stat == (st.st_mtime_ns, st.st_size):
                        return cached
                except OSError:
                    if self._registry_stat is None:
                        return cached
            reg = self._load_registry()
            if ws in reg and reg[ws].get("path"):
                resolved = Path(reg[ws]["path"]).expanduser().resolve()
            else:
                resolved = self.workspace_root / ws
            self._ws_dir_cache[ws] = resolved
            return resolved

    def ensure_workspace(
        self,
        name: str,
        *,
        custom_path: str = "",
        default_domain: str = "general",
        git_repo: str = "",
    ) -> dict[str, Any]:
        with self._lock:
            ws = _safe_name(name, "default")
            reg = self._load_registry()
            if custom_path:
                wdir = Path(custom_path).expanduser().resolve()
            elif ws in reg and reg[ws].get("path"):
                wdir = Path(reg[ws]["path"]).expanduser().resolve()
            else:
                wdir = self.workspace_root / ws

            wdir.mkdir(parents=True, exist_ok=True)
            (wdir / "ideas").mkdir(parents=True, exist_ok=True)
            (wdir / "artifacts").mkdir(parents=True, exist_ok=True)

            meta_file = wdir / "workspace.json"
            if meta_file.is_file():
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    meta = {}
            else:
                meta = {}

            meta.setdefault("name", ws)
            meta.setdefault("default_domain", default_domain)
            meta.setdefault("git_repo", git_repo)
            meta.setdefault("created_at", _iso_date())
            meta["path"] = str(wdir)
            meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

            entry = {"name": ws, "path": str(wdir), "default_domain": meta["default_domain"]}
            if reg.get(ws) != entry:
                reg[ws] = entry
                self._save_registry(reg)
            self._ws_dir_cache[ws] = wdir
            self._get_conn(ws)
            return meta

    def list_workspaces(self) -> list[dict[str, Any]]:
        with self._lock:
            reg = self._load_registry()
            dirty = False
            # Also scan subdirectories with lab.sqlite or workspace.json
            for child in sorted(self.workspace_root.iterdir()):
                if child.is_dir() and not child.name.startswith("_"):
                    if child.name not in reg and (
                        (child / "lab.sqlite").exists() or (child / "workspace.json").exists()
                    ):
                        reg[child.name] = {"name": child.name, "path": str(child), "default_domain": "general"}
                        dirty = True
            if dirty:
                self._save_registry(reg)
            items = []
            for name, info in sorted(reg.items()):
                items.append(
                    {
                        "name": name,
                        "path": info.get("path", str(self.workspace_root / name)),
                        "default_domain": info.get("default_domain", "general"),
                        "active": name == self.active_workspace,
                    }
                )
            return items

    def select_workspace(self, name: str) -> dict[str, Any]:
        with self._lock:
            meta = self.ensure_workspace(name)
            self.active_workspace = meta["name"]
            payload = {"workspace": self.active_workspace, "path": meta["path"]}
        self.sse.broadcast("workspace_changed", payload)
        return meta

    def resolve_workspace(self, name: str) -> str | None:
        """Per-request workspace (header/query) without touching the globally selected one."""
        ws = _safe_name(name, "") if name else ""
        if not ws:
            return None
        if ws not in self._conns:
            self.ensure_workspace(ws)
        return ws

    def resolve_existing_workspace(self, name: str) -> str:
        """Look up a workspace without creating a ghost directory/DB if it does not exist."""
        raw = (name or "").strip()
        if not raw:
            return self.active_workspace
        ws = _safe_name(raw, "")
        if not ws or ws != raw:
            return self.active_workspace
        with self._lock:
            if ws in self._conns:
                return ws
            reg = self._load_registry()
            if ws in reg:
                return ws
        if (self.workspace_root / ws / "lab.sqlite").is_file():
            return ws
        return self.active_workspace

    def _emit(self, event: str, data: dict[str, Any], ws: str | None) -> None:
        self.sse.broadcast(event, {**data, "workspace": _safe_name(ws or self.active_workspace, "default")})

    def _get_conn(self, ws_name: str | None = None) -> sqlite3.Connection:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        conn = self._conns.get(ws)
        if conn is not None:
            return conn
        with self._lock:
            conn = self._conns.get(ws)
            if conn is not None:
                return conn
            wdir = self.workspace_dir(ws)
            wdir.mkdir(parents=True, exist_ok=True)
            db_path = wdir / "lab.sqlite"
            conn = sqlite3.connect(str(db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=15000;")
            conn.execute("PRAGMA cache_size=-32768;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute("PRAGMA mmap_size=134217728;")
            conn.execute("PRAGMA journal_size_limit=67108864;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    group_id TEXT DEFAULT '',
                    domain TEXT DEFAULT 'general',
                    status TEXT DEFAULT 'running',
                    idea_id TEXT DEFAULT '',
                    git_commit TEXT DEFAULT '',
                    git_dirty INTEGER DEFAULT 0,
                    gpu_type TEXT DEFAULT '',
                    compute_source TEXT DEFAULT 'local',
                    host TEXT DEFAULT '',
                    cu_cost REAL DEFAULT 0.0,
                    money_cost REAL DEFAULT 0.0,
                    currency TEXT DEFAULT 'CU',
                    duration_sec REAL DEFAULT 0.0,
                    summary TEXT DEFAULT '',
                    config_json TEXT DEFAULT '{}',
                    summary_metrics_json TEXT DEFAULT '{}',
                    env_json TEXT DEFAULT '{}',
                    tags_json TEXT DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_runs_created ON runs(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_runs_group ON runs(group_id);
                CREATE INDEX IF NOT EXISTS idx_runs_idea ON runs(idea_id);
                CREATE TABLE IF NOT EXISTS metrics (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    step REAL NOT NULL,
                    epoch REAL DEFAULT 0.0,
                    env_step REAL DEFAULT 0.0,
                    wall_time REAL NOT NULL,
                    cu_spent REAL DEFAULT 0.0,
                    value REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_metrics_run_key_step_val ON metrics(run_id, key, step, value);
                DROP INDEX IF EXISTS idx_metrics_run_key_step;
                CREATE TABLE IF NOT EXISTS run_metric_keys (
                    run_id TEXT NOT NULL,
                    key TEXT NOT NULL,
                    PRIMARY KEY (run_id, key)
                ) WITHOUT ROWID;
                CREATE TABLE IF NOT EXISTS eval_benchmarks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT NOT NULL,
                    suite TEXT NOT NULL,
                    metric_name TEXT NOT NULL,
                    score REAL NOT NULL,
                    meta_json TEXT DEFAULT '{}',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_bench_run ON eval_benchmarks(run_id, suite, metric_name);
                CREATE TABLE IF NOT EXISTS samples (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    step REAL DEFAULT 0,
                    sample_key TEXT NOT NULL,
                    modality TEXT DEFAULT 'text',
                    prompt TEXT DEFAULT '',
                    output_text TEXT DEFAULT '',
                    file_path TEXT DEFAULT '',
                    score REAL,
                    tags_json TEXT DEFAULT '[]',
                    note TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_samples_run_key ON samples(run_id, sample_key);
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY,
                    run_id TEXT DEFAULT '',
                    title TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_reports_run ON reports(run_id);
                CREATE INDEX IF NOT EXISTS idx_reports_created ON reports(created_at DESC);
                CREATE TABLE IF NOT EXISTS hardware_ticks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT DEFAULT '',
                    source TEXT DEFAULT 'colab',
                    host TEXT DEFAULT '',
                    gpu_name TEXT DEFAULT '',
                    gpu_util REAL DEFAULT 0.0,
                    vram_used_gb REAL DEFAULT 0.0,
                    vram_total_gb REAL DEFAULT 0.0,
                    ram_used_gb REAL DEFAULT 0.0,
                    disk_free_gb REAL DEFAULT 0.0,
                    cu_rate REAL DEFAULT 0.0,
                    session_cu REAL DEFAULT 0.0,
                    hourly_cost REAL DEFAULT 0.0,
                    currency TEXT DEFAULT 'CU',
                    temp_c REAL DEFAULT 0.0,
                    power_w REAL DEFAULT 0.0,
                    ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_hardware_ticks_ts_id ON hardware_ticks(ts DESC, id DESC);
                DROP INDEX IF EXISTS idx_hardware_ticks_ts;
                CREATE TABLE IF NOT EXISTS alerts (
                    id TEXT PRIMARY KEY,
                    level TEXT DEFAULT 'warning',
                    kind TEXT DEFAULT 'general',
                    title TEXT NOT NULL,
                    body TEXT DEFAULT '',
                    run_id TEXT DEFAULT '',
                    acknowledged INTEGER DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_alerts_created ON alerts(created_at DESC);
                """
            )
            # Idempotent schema migration for pre-existing workspaces missing temp_c / power_w
            hw_cols = {r[1] for r in conn.execute("PRAGMA table_info(hardware_ticks)").fetchall()}
            if "temp_c" not in hw_cols:
                conn.execute("ALTER TABLE hardware_ticks ADD COLUMN temp_c REAL DEFAULT 0.0")
            if "power_w" not in hw_cols:
                conn.execute("ALTER TABLE hardware_ticks ADD COLUMN power_w REAL DEFAULT 0.0")
            conn.commit()
            self._conns[ws] = conn
            self._metric_keys_watermark[ws] = 0
            dv_row = conn.execute("PRAGMA data_version").fetchone()
            self._metric_keys_data_version[ws] = int(dv_row[0]) if dv_row else 0
            return conn

    def _sync_metric_keys_table(self, conn: sqlite3.Connection, ws: str) -> None:
        """Keep `run_metric_keys` synced even if rows were inserted/deleted directly in SQLite."""
        dv_row = conn.execute("PRAGMA data_version").fetchone()
        dv = int(dv_row[0]) if dv_row else 0
        if dv != self._metric_keys_data_version.get(ws, -1):
            conn.execute("DELETE FROM run_metric_keys")
            conn.execute("INSERT OR IGNORE INTO run_metric_keys (run_id, key) SELECT DISTINCT run_id, key FROM metrics")
            conn.commit()
            row = conn.execute("SELECT MAX(id) FROM metrics").fetchone()
            self._metric_keys_watermark[ws] = int(row[0] or 0) if row else 0
            self._metric_keys_data_version[ws] = dv
            return
        row = conn.execute("SELECT MAX(id) FROM metrics").fetchone()
        max_id = int(row[0] or 0) if row else 0
        watermark = self._metric_keys_watermark.get(ws, 0)
        if max_id > watermark:
            conn.execute(
                "INSERT OR IGNORE INTO run_metric_keys (run_id, key) "
                "SELECT DISTINCT run_id, key FROM metrics WHERE id > ?",
                (watermark,),
            )
            conn.commit()
            self._metric_keys_watermark[ws] = max_id

    @staticmethod
    def _has_git_diff(artifacts_dir: Path, run_id: str) -> bool:
        try:
            st = os.stat(artifacts_dir / run_id / "git.diff")
            return st.st_size > 0
        except OSError:
            return False

    def _row_to_run(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "group_id": row["group_id"],
            "domain": row["domain"],
            "status": row["status"],
            "idea_id": row["idea_id"],
            "git_commit": row["git_commit"],
            "git_dirty": bool(row["git_dirty"]),
            "gpu_type": row["gpu_type"],
            "compute_source": row["compute_source"],
            "host": row["host"],
            "cu_cost": float(row["cu_cost"] or 0.0),
            "money_cost": float(row["money_cost"] or 0.0),
            "currency": row["currency"] or "CU",
            "duration_sec": float(row["duration_sec"] or 0.0),
            "summary": row["summary"] or "",
            "config": _public_run_config(json.loads(row["config_json"] or "{}")),
            "summary_metrics": json.loads(row["summary_metrics_json"] or "{}"),
            "env": json.loads(row["env_json"] or "{}"),
            "tags": json.loads(row["tags_json"] or "[]"),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def sync_results_tsv(self, ws_name: str | None = None) -> Path:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            cur = conn.cursor()
            cur.row_factory = None
            rows = cur.execute(
                "SELECT id, name, domain, group_id, status, idea_id, git_commit, gpu_type, "
                "cu_cost, duration_sec, summary_metrics_json, summary FROM runs ORDER BY created_at DESC"
            ).fetchall()
            wdir = self.workspace_dir(ws)
            tsv_path = wdir / "results.tsv"
            tmp_path = wdir / f".results.{uuid.uuid4().hex[:8]}.tsv.tmp"
            with tmp_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f, delimiter="\t")
                writer.writerow(
                    [
                        "run_id",
                        "name",
                        "domain",
                        "group_id",
                        "status",
                        "idea_id",
                        "git_commit",
                        "gpu_type",
                        "cu_cost",
                        "duration_sec",
                        "primary_metric",
                        "summary",
                    ]
                )
                for (
                    rid,
                    name,
                    domain,
                    group_id,
                    status,
                    idea_id,
                    git_commit,
                    gpu_type,
                    cu_cost,
                    duration_sec,
                    sm_json,
                    summary,
                ) in rows:
                    primary = ""
                    if sm_json and sm_json != "{}":
                        try:
                            sm = json.loads(sm_json)
                            if sm:
                                k0 = next(iter(sm))
                                primary = f"{k0}={sm[k0]}"
                        except Exception:
                            pass
                    writer.writerow(
                        [
                            rid,
                            name,
                            domain,
                            group_id,
                            status,
                            idea_id,
                            git_commit,
                            gpu_type,
                            f"{float(cu_cost or 0.0):.3f}",
                            f"{float(duration_sec or 0.0):.1f}",
                            primary,
                            (summary or "").replace("\t", " ").replace("\n", " "),
                        ]
                    )
            tmp_path.replace(tsv_path)
            return tsv_path

    # ---- Runs CRUD ----

    def create_run(self, payload: dict[str, Any], ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            now = _now()
            run_id = _safe_name(str(payload.get("id") or ""), "") or f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
            name = str(payload.get("name") or run_id)
            config = payload.get("config") or {}
            env = payload.get("env") or {}
            summary_metrics = payload.get("summary_metrics") or payload.get("metrics") or {}
            tags = payload.get("tags") or []
            group_val = str(payload.get("group_id") or payload.get("group") or "")
            summary_val = str(payload.get("summary") or payload.get("notes") or "")

            conn.execute(
                """
                INSERT INTO runs (
                    id, name, group_id, domain, status, idea_id, git_commit, git_dirty,
                    gpu_type, compute_source, host, cu_cost, money_cost, currency,
                    duration_sec, summary, config_json, summary_metrics_json, env_json,
                    tags_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    name,
                    group_val,
                    str(payload.get("domain") or "general"),
                    str(payload.get("status") or "running"),
                    str(payload.get("idea_id") or ""),
                    str(payload.get("git_commit") or ""),
                    1 if payload.get("git_dirty") else 0,
                    str(payload.get("gpu_type") or ""),
                    str(payload.get("compute_source") or "local"),
                    str(payload.get("host") or ""),
                    float(payload.get("cu_cost") or 0.0),
                    float(payload.get("money_cost") or 0.0),
                    str(payload.get("currency") or "CU"),
                    float(payload.get("duration_sec") or 0.0),
                    summary_val,
                    json.dumps(config, ensure_ascii=False),
                    json.dumps(summary_metrics, ensure_ascii=False),
                    json.dumps(env, ensure_ascii=False),
                    json.dumps(tags, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            conn.commit()

            art_dir = self.workspace_dir(ws) / "artifacts" / run_id
            (art_dir / "samples").mkdir(parents=True, exist_ok=True)
            (art_dir / "reports").mkdir(parents=True, exist_ok=True)
            (art_dir / "config.json").write_text(
                json.dumps({"config": config, "env": env}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            git_diff = payload.get("git_diff")
            has_diff = isinstance(git_diff, str) and bool(git_diff.strip())
            if has_diff:
                (art_dir / "git.diff").write_text(git_diff, encoding="utf-8")

            run = {
                "id": run_id,
                "name": name,
                "group_id": group_val,
                "domain": str(payload.get("domain") or "general"),
                "status": str(payload.get("status") or "running"),
                "idea_id": str(payload.get("idea_id") or ""),
                "git_commit": str(payload.get("git_commit") or ""),
                "git_dirty": bool(payload.get("git_dirty")),
                "gpu_type": str(payload.get("gpu_type") or ""),
                "compute_source": str(payload.get("compute_source") or "local"),
                "host": str(payload.get("host") or ""),
                "cu_cost": float(payload.get("cu_cost") or 0.0),
                "money_cost": float(payload.get("money_cost") or 0.0),
                "currency": str(payload.get("currency") or "CU"),
                "duration_sec": float(payload.get("duration_sec") or 0.0),
                "summary": summary_val,
                "config": _public_run_config(config),
                "summary_metrics": summary_metrics,
                "env": env,
                "tags": tags,
                "created_at": now,
                "updated_at": now,
                "has_git_diff": has_diff,
            }
            self.sync_results_tsv(ws)
        self._emit("run_updated", {"run": run}, ws)
        return run

    def get_run(self, run_id: str, ws_name: str | None = None) -> dict[str, Any] | None:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if not row:
                return None
            run = self._row_to_run(row)
            artifacts_dir = self.workspace_dir(ws) / "artifacts"
            run["has_git_diff"] = self._has_git_diff(artifacts_dir, run_id)
            return run

    def get_runs_by_ids(self, run_ids: list[str], ws_name: str | None = None) -> list[dict[str, Any]]:
        if not run_ids:
            return []
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            ph = ",".join("?" for _ in run_ids)
            rows = conn.execute(f"SELECT * FROM runs WHERE id IN ({ph})", run_ids).fetchall()
            artifacts_dir = self.workspace_dir(ws) / "artifacts"
            by_id: dict[str, dict[str, Any]] = {}
            for row in rows:
                r = self._row_to_run(row)
                r["has_git_diff"] = self._has_git_diff(artifacts_dir, r["id"])
                by_id[r["id"]] = r
            return [by_id[rid] for rid in run_ids if rid in by_id]

    def list_runs(
        self,
        *,
        domain: str = "",
        status: str = "",
        group_id: str = "",
        idea_id: str = "",
        q: str = "",
        limit: int | None = None,
        ws_name: str | None = None,
    ) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            clauses: list[str] = []
            params: list[Any] = []
            if domain and domain != "all":
                clauses.append("domain = ?")
                params.append(domain)
            if status and status != "all":
                clauses.append("status = ?")
                params.append(status)
            if group_id:
                clauses.append("group_id = ?")
                params.append(group_id)
            if idea_id:
                clauses.append("idea_id = ?")
                params.append(idea_id)
            if q:
                clauses.append("(name LIKE ? OR id LIKE ? OR summary LIKE ? OR git_commit LIKE ?)")
                like = f"%{q}%"
                params.extend([like, like, like, like])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            limit_sql = ""
            if limit is not None and limit > 0:
                limit_sql = " LIMIT ?"
                params.append(int(limit))
            rows = conn.execute(f"SELECT * FROM runs {where} ORDER BY created_at DESC{limit_sql}", params).fetchall()
            artifacts_dir = self.workspace_dir(ws) / "artifacts"
            has_git_diff = self._has_git_diff
            row_to_run = self._row_to_run
            out: list[dict[str, Any]] = []
            append = out.append
            for row in rows:
                r = row_to_run(row)
                r["has_git_diff"] = has_git_diff(artifacts_dir, r["id"])
                append(r)
            return out

    def update_run(self, run_id: str, patch: dict[str, Any], ws_name: str | None = None) -> dict[str, Any] | None:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        crash_alert: tuple[str, str] | None = None
        with self._ws_lock(ws):
            existing = self.get_run(run_id, ws_name=ws)
            if not existing:
                return None
            conn = self._get_conn(ws)
            fields: list[str] = []
            vals: list[Any] = []

            scalar_cols = (
                "name",
                "group_id",
                "domain",
                "status",
                "idea_id",
                "git_commit",
                "gpu_type",
                "compute_source",
                "host",
                "cu_cost",
                "money_cost",
                "currency",
                "duration_sec",
                "summary",
            )
            if "group" in patch and "group_id" not in patch:
                patch = dict(patch, group_id=patch["group"])
            if "notes" in patch and "summary" not in patch:
                patch = dict(patch, summary=patch["notes"])
            if "metrics" in patch and "summary_metrics" not in patch and isinstance(patch["metrics"], dict):
                patch = dict(patch, summary_metrics=patch["metrics"])

            for col in scalar_cols:
                if col in patch:
                    fields.append(f"{col} = ?")
                    vals.append(patch[col])
            if "git_dirty" in patch:
                fields.append("git_dirty = ?")
                vals.append(1 if patch["git_dirty"] else 0)
            if "config" in patch and isinstance(patch["config"], dict):
                merged = dict(existing["config"])
                merged.update(patch["config"])
                fields.append("config_json = ?")
                vals.append(json.dumps(merged, ensure_ascii=False))
            if "summary_metrics" in patch and isinstance(patch["summary_metrics"], dict):
                merged_sm = dict(existing["summary_metrics"])
                merged_sm.update(patch["summary_metrics"])
                fields.append("summary_metrics_json = ?")
                vals.append(json.dumps(merged_sm, ensure_ascii=False))
            if "env" in patch and isinstance(patch["env"], dict):
                merged_env = dict(existing["env"])
                merged_env.update(patch["env"])
                fields.append("env_json = ?")
                vals.append(json.dumps(merged_env, ensure_ascii=False))
            if "tags" in patch and isinstance(patch["tags"], list):
                fields.append("tags_json = ?")
                vals.append(json.dumps(patch["tags"], ensure_ascii=False))

            fields.append("updated_at = ?")
            vals.append(_now())
            vals.append(run_id)
            conn.execute(f"UPDATE runs SET {', '.join(fields)} WHERE id = ?", vals)
            conn.commit()

            if isinstance(patch.get("git_diff"), str) and patch["git_diff"].strip():
                art_dir = self.workspace_dir(ws) / "artifacts" / run_id
                art_dir.mkdir(parents=True, exist_ok=True)
                (art_dir / "git.diff").write_text(patch["git_diff"], encoding="utf-8")

            updated = self.get_run(run_id, ws_name=ws)
            self.sync_results_tsv(ws)
            if patch.get("status") == "crash":
                crash_alert = (
                    f"Run crashed: {updated['name'] if updated else run_id}",
                    str(patch.get("summary") or "Process exited abnormally"),
                )
        self._emit("run_updated", {"run": updated}, ws)
        if crash_alert is not None:
            self.create_alert(
                level="error",
                kind="crash",
                title=crash_alert[0],
                body=crash_alert[1],
                run_id=run_id,
                ws_name=ws,
            )
        return updated

    def delete_run(self, run_id: str, ws_name: str | None = None) -> bool:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            conn.execute("DELETE FROM metrics WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM run_metric_keys WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM eval_benchmarks WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM samples WHERE run_id = ?", (run_id,))
            conn.execute("DELETE FROM reports WHERE run_id = ?", (run_id,))
            conn.commit()
            art_dir = self.workspace_dir(ws) / "artifacts" / run_id
            if art_dir.is_dir():
                shutil.rmtree(art_dir, ignore_errors=True)
            self.sync_results_tsv(ws)
            deleted = cur.rowcount > 0
        if deleted and self.probe_manager is not None:
            self.probe_manager.run_deleted(run_id, ws)
        return deleted

    def commit_probe(
        self, run_id: str, items: list[dict[str, Any]], alerts: list[dict[str, str]], *, ws_name: str, status: str | None
    ) -> int | None:
        # Lock order is probe -> store. Never notify the probe inside this critical section.
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            row = conn.execute("SELECT name FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                return None
            run_name = row[0]
            count = self.log_metrics(run_id, items, ws_name=ws) if items else 0
            for alert in alerts:
                if alert["kind"] in ("oom", "nan"):
                    self.create_alert(
                        level="error", kind=alert["kind"], title=f"{alert['kind'].upper()} detected in {run_name}",
                        body=alert["line"], run_id=run_id, ws_name=ws,
                    )
            if status:
                self.update_run(run_id, {"status": status}, ws_name=ws)
            return count

    # ---- Metrics ----

    def log_metrics(self, run_id: str, items: list[dict[str, Any]], ws_name: str | None = None) -> int:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        now = _now()
        rows_to_insert: list[tuple[Any, ...]] = []
        latest_summary: dict[str, float] = {}
        nan_keys: list[str] = []
        isfinite = math.isfinite
        append_row = rows_to_insert.append

        for item in items:
            step = float(item.get("step", 0))
            epoch = float(item.get("epoch", 0))
            env_step = float(item.get("env_step", step))
            wall_time = float(item.get("wall_time", now))
            cu_spent = float(item.get("cu_spent", 0.0))

            if "metrics" in item and isinstance(item["metrics"], dict):
                kv = item["metrics"]
            elif "key" in item and "value" in item:
                kv = {item["key"]: item["value"]}
            else:
                kv = {
                    k: v
                    for k, v in item.items()
                    if k not in ("step", "epoch", "env_step", "wall_time", "cu_spent")
                    and isinstance(v, (int, float))
                }

            for k, v in kv.items():
                try:
                    fv = float(v)
                except (TypeError, ValueError):
                    continue
                sk = str(k)
                if not isfinite(fv):
                    nan_keys.append(sk)
                    continue
                append_row((run_id, sk, step, epoch, env_step, wall_time, cu_spent, fv))
                latest_summary[sk] = fv

        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            row = conn.execute("SELECT summary_metrics_json, created_at FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                self.create_run({"id": run_id, "name": run_id}, ws_name=ws)
                row = conn.execute("SELECT summary_metrics_json, created_at FROM runs WHERE id = ?", (run_id,)).fetchone()

            if rows_to_insert:
                conn.executemany(
                    "INSERT INTO metrics (run_id, key, step, epoch, env_step, wall_time, cu_spent, value) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows_to_insert,
                )
                if latest_summary:
                    conn.executemany(
                        "INSERT OR IGNORE INTO run_metric_keys (run_id, key) VALUES (?, ?)",
                        [(run_id, k) for k in latest_summary],
                    )
                sm = json.loads(row[0] or "{}") if row else {}
                sm.update(latest_summary)
                dur = max(0.0, now - float(row[1])) if row else 0.0
                conn.execute(
                    "UPDATE runs SET summary_metrics_json = ?, duration_sec = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(sm, ensure_ascii=False), dur, now, run_id),
                )
                conn.commit()
                # Advance watermark only if nothing else inserted out-of-band ahead of us
                last_row = conn.execute("SELECT MAX(id) FROM metrics").fetchone()
                if last_row and last_row[0]:
                    cur_wm = self._metric_keys_watermark.get(ws, 0)
                    if int(last_row[0]) - len(rows_to_insert) <= cur_wm:
                        self._metric_keys_watermark[ws] = int(last_row[0])

        if rows_to_insert:
            self._emit("metric", {"run_id": run_id, "latest": latest_summary, "count": len(rows_to_insert)}, ws)

        if nan_keys:
            self.create_alert(
                level="error",
                kind="nan",
                title=f"NaN/Inf detected in {run_id}",
                body=f"Non-finite values observed for: {', '.join(sorted(set(nan_keys)))}",
                run_id=run_id,
                ws_name=ws,
            )
        return len(rows_to_insert)

    def _query_metrics_cached(
        self,
        *,
        run_ids: list[str] | None = None,
        keys: list[str] | None = None,
        x_axis: str = "step",
        max_points: int = 1500,
        group_by: str = "",
        agg: str = "mean_std",
        ws_name: str | None = None,
    ) -> tuple[tuple[Any, ...], dict[str, Any], bytes | None, bytes | None]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        valid_x = {"step", "epoch", "env_step", "wall_time", "cu_spent"}
        x_col = x_axis if x_axis in valid_x else "step"
        rids_key = tuple(run_ids) if run_ids else None
        keys_key = tuple(keys) if keys else None

        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            dv_row = conn.execute("PRAGMA data_version").fetchone()
            data_ver = int(dv_row[0]) if dv_row else 0
            cache_key = (ws, conn.total_changes, data_ver, rids_key, keys_key, x_col, max_points, group_by, agg)
            with self._metrics_cache_lock:
                cached = self._metrics_cache.get(cache_key)
                if cached is not None:
                    self._metrics_cache.move_to_end(cache_key)
                    return cache_key, cached[0], cached[1], cached[2]

            clauses: list[str] = []
            params: list[Any] = []
            if run_ids:
                placeholders = ",".join("?" for _ in run_ids)
                clauses.append(f"run_id IN ({placeholders})")
                params.extend(run_ids)
            if keys:
                placeholders = ",".join("?" for _ in keys)
                clauses.append(f"key IN ({placeholders})")
                params.extend(keys)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

            cur = conn.cursor()
            cur.row_factory = None
            cur.execute(
                f"SELECT run_id, key, {x_col}, value FROM metrics {where} ORDER BY run_id ASC, key ASC, step ASC",
                params,
            )

            by_run_key: dict[tuple[str, str], list[tuple[float, float]]] = {}
            prev_rid: str | None = None
            prev_key: str | None = None
            cur_pts: list[tuple[float, float]] = []
            append_pt = cur_pts.append
            while True:
                chunk = cur.fetchmany(16384)
                if not chunk:
                    break
                for rid, mkey, x_val, val in chunk:
                    if rid != prev_rid or mkey != prev_key:
                        prev_rid = rid
                        prev_key = mkey
                        pair = (rid, mkey)
                        cur_pts = by_run_key.get(pair)
                        if cur_pts is None:
                            cur_pts = []
                            by_run_key[pair] = cur_pts
                        append_pt = cur_pts.append
                    append_pt((x_val, val))

            # Fast available_keys via run_metric_keys table when keys filter is active
            if keys:
                self._sync_metric_keys_table(conn, ws)
                if run_ids:
                    placeholders = ",".join("?" for _ in run_ids)
                    cur.execute(
                        f"SELECT DISTINCT key FROM run_metric_keys WHERE run_id IN ({placeholders}) ORDER BY key ASC",
                        run_ids,
                    )
                else:
                    cur.execute("SELECT DISTINCT key FROM run_metric_keys ORDER BY key ASC")
                available_keys = [row[0] for row in cur.fetchall()]
            else:
                available_keys = sorted({mkey for _, mkey in by_run_key})

            # Lightweight run metadata lookup (only requested runs when specified)
            if run_ids:
                placeholders = ",".join("?" for _ in run_ids)
                cur.execute(f"SELECT id, name, group_id FROM runs WHERE id IN ({placeholders})", run_ids)
            else:
                cur.execute("SELECT id, name, group_id FROM runs")
            run_map = {r_id: (r_name, r_gid) for r_id, r_name, r_gid in cur.fetchall()}

        # CPU-heavy sorting, LTTB downsampling & multi-seed aggregation run OUTSIDE the workspace lock
        if x_col != "step":
            for pts_list in by_run_key.values():
                if not _is_sorted_x(pts_list):
                    pts_list.sort(key=lambda p: p[0])

        series: list[dict[str, Any]] = []
        append_series = series.append
        for (rid, mkey), pts in by_run_key.items():
            ds = downsample_lttb(pts, max_points)
            rmeta = run_map.get(rid)
            append_series(
                {
                    "run_id": rid,
                    "run_name": rmeta[0] if rmeta else rid,
                    "group_id": rmeta[1] if rmeta else "",
                    "key": mkey,
                    "total_points": len(pts),
                    "points": ds,
                }
            )

        grouped: list[dict[str, Any]] = []
        if group_by == "group_id":
            bucket: dict[tuple[str, str], list[list[tuple[float, float]]]] = {}
            for (rid, mkey), pts in by_run_key.items():
                rmeta = run_map.get(rid)
                gid = (rmeta[1] if rmeta else "") or rid
                bucket.setdefault((gid, mkey), []).append(pts)
            for (gid, mkey), seed_lists in sorted(bucket.items()):
                band = aggregate_multiseed(
                    seed_lists,
                    num_points=min(max_points, 250),
                    mode=agg,
                    presorted=True,
                )
                grouped.append(
                    {
                        "group_id": gid,
                        "key": mkey,
                        "n_seeds": len(seed_lists),
                        "mode": agg,
                        "band": band,
                    }
                )

        result = {
            "ok": True,
            "x_axis": x_col,
            "available_keys": available_keys,
            "series": series,
            "grouped": grouped,
        }
        with self._metrics_cache_lock:
            self._metrics_cache[cache_key] = (result, None, None)
            self._metrics_cache.move_to_end(cache_key)
            while len(self._metrics_cache) > self._METRICS_CACHE_MAX:
                self._metrics_cache.popitem(last=False)
        return cache_key, result, None, None

    def query_metrics_encoded(
        self,
        *,
        run_ids: list[str] | None = None,
        keys: list[str] | None = None,
        x_axis: str = "step",
        max_points: int = 1500,
        group_by: str = "",
        agg: str = "mean_std",
        ws_name: str | None = None,
        accept_gzip: bool = False,
    ) -> tuple[bytes, bool]:
        cache_key, result, raw_bytes, gz_bytes = self._query_metrics_cached(
            run_ids=run_ids,
            keys=keys,
            x_axis=x_axis,
            max_points=max_points,
            group_by=group_by,
            agg=agg,
            ws_name=ws_name,
        )
        if raw_bytes is None:
            raw_bytes = json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        use_gzip = accept_gzip and len(raw_bytes) >= 2048
        if use_gzip and gz_bytes is None:
            gz_bytes = gzip.compress(raw_bytes, compresslevel=1)
        with self._metrics_cache_lock:
            if cache_key in self._metrics_cache:
                self._metrics_cache[cache_key] = (result, raw_bytes, gz_bytes)
        if use_gzip and gz_bytes is not None:
            return gz_bytes, True
        return raw_bytes, False

    def query_metrics(
        self,
        *,
        run_ids: list[str] | None = None,
        keys: list[str] | None = None,
        x_axis: str = "step",
        max_points: int = 1500,
        group_by: str = "",
        agg: str = "mean_std",
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        _, result, _, _ = self._query_metrics_cached(
            run_ids=run_ids,
            keys=keys,
            x_axis=x_axis,
            max_points=max_points,
            group_by=group_by,
            agg=agg,
            ws_name=ws_name,
        )
        return result

    # ---- Eval Benchmarks ----

    def log_benchmarks(self, run_id: str, suite: str, scores: dict[str, Any], meta: dict[str, Any] | None = None, ws_name: str | None = None) -> int:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        sm_patch: dict[str, float] = {}
        count = 0
        with self._ws_lock(ws):
            if not self.get_run(run_id, ws_name=ws):
                self.create_run({"id": run_id, "name": run_id}, ws_name=ws)
            conn = self._get_conn(ws)
            now = _now()
            for mname, val in scores.items():
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if not math.isfinite(fv):
                    continue
                conn.execute(
                    "DELETE FROM eval_benchmarks WHERE run_id = ? AND suite = ? AND metric_name = ?",
                    (run_id, suite, mname),
                )
                conn.execute(
                    "INSERT INTO eval_benchmarks (run_id, suite, metric_name, score, meta_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (run_id, suite, mname, fv, json.dumps(meta or {}, ensure_ascii=False), now),
                )
                sm_patch[f"{suite}/{mname}"] = fv
                count += 1
            conn.commit()
        if sm_patch:
            self.update_run(run_id, {"summary_metrics": sm_patch}, ws_name=ws)
        return count

    def query_benchmarks(self, run_ids: list[str] | None = None, ws_name: str | None = None) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            if run_ids:
                ph = ",".join("?" for _ in run_ids)
                rows = conn.execute(
                    f"SELECT * FROM eval_benchmarks WHERE run_id IN ({ph}) ORDER BY suite, metric_name",
                    run_ids,
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM eval_benchmarks ORDER BY suite, metric_name").fetchall()
            return [
                {
                    "id": r["id"],
                    "run_id": r["run_id"],
                    "suite": r["suite"],
                    "metric_name": r["metric_name"],
                    "score": float(r["score"]),
                    "meta": json.loads(r["meta_json"] or "{}"),
                    "created_at": float(r["created_at"]),
                }
                for r in rows
            ]

    # ---- Multimodal Samples ----

    def log_sample(self, run_id: str, payload: dict[str, Any], ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            if not self.get_run(run_id, ws_name=ws):
                self.create_run({"id": run_id, "name": run_id}, ws_name=ws)
            conn = self._get_conn(ws)
            sid = f"smp_{uuid.uuid4().hex[:10]}"
            sample_key = str(payload.get("sample_key") or sid)
            modality = str(payload.get("modality") or "text")
            step = float(payload.get("step", 0))
            prompt = str(payload.get("prompt") or "")
            output_text = str(payload.get("output_text") or payload.get("output") or "")
            file_rel = str(payload.get("file_path") or "")

            # Optional inline base64 image/media upload
            if payload.get("file_base64") and payload.get("filename"):
                fname = _safe_name(str(payload["filename"]), f"{sid}.bin")
                dest = self.workspace_dir(ws) / "artifacts" / run_id / "samples" / fname
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(base64.b64decode(str(payload["file_base64"])))
                file_rel = f"samples/{fname}"
            elif file_rel and os.path.isabs(file_rel) and os.path.isfile(file_rel):
                src = Path(file_rel)
                dest = self.workspace_dir(ws) / "artifacts" / run_id / "samples" / f"{int(step)}_{src.name}"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dest)
                file_rel = f"samples/{dest.name}"

            score = payload.get("score")
            score_val = float(score) if score is not None and str(score) != "" else None
            tags = payload.get("tags") or []
            note = str(payload.get("note") or "")
            now = _now()

            conn.execute(
                """
                INSERT INTO samples (id, run_id, step, sample_key, modality, prompt, output_text, file_path, score, tags_json, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sid,
                    run_id,
                    step,
                    sample_key,
                    modality,
                    prompt,
                    output_text,
                    file_rel,
                    score_val,
                    json.dumps(tags, ensure_ascii=False),
                    note,
                    now,
                ),
            )
            conn.commit()
            return {
                "id": sid,
                "run_id": run_id,
                "step": step,
                "sample_key": sample_key,
                "modality": modality,
                "prompt": prompt,
                "output_text": output_text,
                "file_path": file_rel,
                "file_url": f"/artifacts/{ws}/{run_id}/{file_rel}" if file_rel else "",
                "score": score_val,
                "tags": tags,
                "note": note,
                "created_at": now,
            }

    def query_samples(
        self,
        *,
        run_ids: list[str] | None = None,
        modality: str = "",
        sample_key: str = "",
        ws_name: str | None = None,
    ) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            clauses: list[str] = []
            params: list[Any] = []
            if run_ids:
                ph = ",".join("?" for _ in run_ids)
                clauses.append(f"run_id IN ({ph})")
                params.extend(run_ids)
            if modality and modality != "all":
                clauses.append("modality = ?")
                params.append(modality)
            if sample_key:
                clauses.append("sample_key = ?")
                params.append(sample_key)
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = conn.execute(
                f"SELECT * FROM samples {where} ORDER BY sample_key ASC, step ASC, created_at ASC",
                params,
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "run_id": r["run_id"],
                    "step": float(r["step"]),
                    "sample_key": r["sample_key"],
                    "modality": r["modality"],
                    "prompt": r["prompt"],
                    "output_text": r["output_text"],
                    "file_path": r["file_path"],
                    "file_url": f"/artifacts/{ws}/{r['run_id']}/{r['file_path']}" if r["file_path"] else "",
                    "score": r["score"],
                    "tags": json.loads(r["tags_json"] or "[]"),
                    "note": r["note"],
                    "created_at": float(r["created_at"]),
                }
                for r in rows
            ]

    def update_sample(self, sample_id: str, patch: dict[str, Any], ws_name: str | None = None) -> bool:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            fields: list[str] = []
            vals: list[Any] = []
            if "tags" in patch:
                fields.append("tags_json = ?")
                vals.append(json.dumps(patch["tags"], ensure_ascii=False))
            if "note" in patch:
                fields.append("note = ?")
                vals.append(str(patch["note"]))
            if "score" in patch:
                fields.append("score = ?")
                vals.append(patch["score"])
            if not fields:
                return False
            vals.append(sample_id)
            cur = conn.execute(f"UPDATE samples SET {', '.join(fields)} WHERE id = ?", vals)
            conn.commit()
            return cur.rowcount > 0

    # ---- HTML Reports ----

    def save_report(
        self,
        *,
        title: str,
        filename: str,
        html_content: str,
        run_id: str = "",
        base_url: str = "http://127.0.0.1:8790",
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            bucket = _safe_name(run_id, "_global")
            fname = _safe_name(filename, f"report_{uuid.uuid4().hex[:6]}.html")
            if not fname.endswith(".html"):
                fname += ".html"
            rel_path = f"reports/{fname}"
            dest = self.workspace_dir(ws) / "artifacts" / bucket / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(html_content, encoding="utf-8")

            conn = self._get_conn(ws)
            rid = f"rep_{uuid.uuid4().hex[:10]}"
            now = _now()
            conn.execute(
                "INSERT INTO reports (id, run_id, title, filename, rel_path, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (rid, bucket, title or fname, fname, rel_path, now),
            )
            conn.commit()

            url = f"{base_url.rstrip('/')}/artifacts/{ws}/{bucket}/{rel_path}"
            entry = {
                "id": rid,
                "run_id": run_id,
                "bucket": bucket,
                "title": title or fname,
                "filename": fname,
                "url": url,
                "path": str(dest),
                "created_at": now,
            }
        self._emit("open_report", entry, ws)
        return entry

    def list_reports(self, base_url: str = "http://127.0.0.1:8790", ws_name: str | None = None) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            rows = conn.execute("SELECT * FROM reports ORDER BY created_at DESC").fetchall()
            out = []
            for r in rows:
                out.append(
                    {
                        "id": r["id"],
                        "run_id": "" if r["run_id"] == "_global" else r["run_id"],
                        "title": r["title"],
                        "filename": r["filename"],
                        "url": f"{base_url.rstrip('/')}/artifacts/{ws}/{r['run_id']}/{r['rel_path']}",
                        "created_at": float(r["created_at"]),
                    }
                )
            return out

    # ---- Diff Engine ----

    def diff_runs(self, run_ids: list[str], ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        runs = self.get_runs_by_ids(run_ids, ws_name=ws)
        if not runs:
            return {"ok": True, "runs": [], "changed_config": {}, "common_config": {}, "changed_env": {}, "git_diffs": {}}

        all_cfg_keys: set[str] = set()
        all_env_keys: set[str] = set()
        for r in runs:
            all_cfg_keys.update((r.get("config") or {}).keys())
            all_env_keys.update((r.get("env") or {}).keys())

        changed_cfg: dict[str, dict[str, Any]] = {}
        common_cfg: dict[str, Any] = {}
        for k in sorted(all_cfg_keys):
            per_run = {r["id"]: (r.get("config") or {}).get(k, None) for r in runs}
            vals_iter = iter(per_run.values())
            first_v = next(vals_iter)
            if all(v == first_v and type(v) is type(first_v) for v in vals_iter):
                common_cfg[k] = first_v
            else:
                changed_cfg[k] = per_run

        changed_env: dict[str, dict[str, Any]] = {}
        for k in sorted(all_env_keys):
            per_run = {r["id"]: (r.get("env") or {}).get(k, None) for r in runs}
            vals_iter = iter(per_run.values())
            first_v = next(vals_iter)
            if not all(v == first_v and type(v) is type(first_v) for v in vals_iter):
                changed_env[k] = per_run

        artifacts_dir = self.workspace_dir(ws) / "artifacts"
        git_diffs: dict[str, str] = {}
        for r in runs:
            df = artifacts_dir / r["id"] / "git.diff"
            git_diffs[r["id"]] = df.read_text(encoding="utf-8", errors="ignore") if df.is_file() else ""

        return {
            "ok": True,
            "runs": runs,
            "changed_config": changed_cfg,
            "common_config": common_cfg,
            "changed_env": changed_env,
            "git_diffs": git_diffs,
        }

    # ---- Ideas Markdown CRUD ----

    def _idea_run_lookup(self, ws: str) -> tuple[dict[str, dict[str, Any]], dict[str, list[str]]]:
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            cur = conn.cursor()
            cur.row_factory = None
            rows = cur.execute(
                "SELECT id, name, group_id, status, idea_id, summary_metrics_json, cu_cost FROM runs ORDER BY created_at DESC"
            ).fetchall()
        run_map: dict[str, dict[str, Any]] = {}
        by_idea: dict[str, list[str]] = {}
        for rid, name, group_id, status, idea_id, sm_json, cu_cost in rows:
            run_map[rid] = {
                "id": rid,
                "name": name,
                "group_id": group_id,
                "status": status,
                "summary_metrics": json.loads(sm_json or "{}"),
                "cu_cost": float(cu_cost or 0.0),
            }
            if idea_id:
                by_idea.setdefault(idea_id, []).append(rid)
        return run_map, by_idea

    def list_ideas(self, ws_name: str | None = None) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        ideas_dir = self.workspace_dir(ws) / "ideas"
        ideas_dir.mkdir(parents=True, exist_ok=True)
        run_map, by_idea = self._idea_run_lookup(ws)
        items = []
        for p in sorted(ideas_dir.glob("*.md")):
            idea = parse_idea_markdown(p.read_text(encoding="utf-8", errors="ignore"), p.stem)
            idea["file_path"] = str(p)
            tagged = by_idea.get(idea["id"], ())
            evidence_ids = list(dict.fromkeys([*idea.get("linked_runs", []), *tagged]))
            idea["linked_run_details"] = [run_map[rid] for rid in evidence_ids if rid in run_map]
            items.append(idea)
        return items

    def get_idea(self, idea_id: str, ws_name: str | None = None) -> dict[str, Any] | None:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        ideas_dir = self.workspace_dir(ws) / "ideas"
        if not ideas_dir.is_dir():
            return None
        safe_id = _safe_name(idea_id, "")
        idea: dict[str, Any] | None = None
        if safe_id:
            fast_path = ideas_dir / f"{safe_id}.md"
            if fast_path.is_file():
                cand = parse_idea_markdown(fast_path.read_text(encoding="utf-8", errors="ignore"), fast_path.stem)
                if cand.get("id") == idea_id:
                    cand["file_path"] = str(fast_path)
                    idea = cand
        if idea is None:
            for p in sorted(ideas_dir.glob("*.md")):
                cand = parse_idea_markdown(p.read_text(encoding="utf-8", errors="ignore"), p.stem)
                if cand.get("id") == idea_id:
                    cand["file_path"] = str(p)
                    idea = cand
                    break
        if idea is None:
            return None
        run_map, by_idea = self._idea_run_lookup(ws)
        tagged = by_idea.get(idea["id"], ())
        evidence_ids = list(dict.fromkeys([*idea.get("linked_runs", []), *tagged]))
        idea["linked_run_details"] = [run_map[rid] for rid in evidence_ids if rid in run_map]
        return idea

    def save_idea(self, payload: dict[str, Any], ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            ideas_dir = self.workspace_dir(ws) / "ideas"
            ideas_dir.mkdir(parents=True, exist_ok=True)
            idea_id = _safe_name(str(payload.get("id") or ""), "")
            if not idea_id:
                existing_nums = []
                for p in ideas_dir.glob("IDEA-*.md"):
                    m = re.match(r"IDEA-(\d+)", p.stem)
                    if m:
                        existing_nums.append(int(m.group(1)))
                next_num = (max(existing_nums) + 1) if existing_nums else 1
                idea_id = f"IDEA-{next_num:03d}"

            path = ideas_dir / f"{idea_id}.md"
            existing_idea: dict[str, Any] = {}
            if path.is_file():
                try:
                    existing_idea = parse_idea_markdown(path.read_text(encoding="utf-8"), idea_id)
                except Exception:
                    existing_idea = {}

            raw_body = payload.get("body") if "body" in payload else payload.get("content")
            raw_linked = payload.get("linked_runs") if "linked_runs" in payload else payload.get("linked_run_ids")

            idea = {
                "id": idea_id,
                "title": str(payload.get("title") if "title" in payload else existing_idea.get("title") or idea_id),
                "status": str(payload.get("status") if "status" in payload else existing_idea.get("status") or "backlog"),
                "domain": str(payload.get("domain") if "domain" in payload else existing_idea.get("domain") or "general"),
                "priority": str(payload.get("priority") if "priority" in payload else existing_idea.get("priority") or "medium"),
                "kill_test": str(payload.get("kill_test") if "kill_test" in payload else existing_idea.get("kill_test") or ""),
                "papers": payload.get("papers") if isinstance(payload.get("papers"), list) else existing_idea.get("papers", []),
                "linked_runs": raw_linked if isinstance(raw_linked, list) else existing_idea.get("linked_runs", []),
                "created_at": str(payload.get("created_at") or existing_idea.get("created_at") or _iso_date()[:10]),
                "body": str(raw_body if raw_body is not None else existing_idea.get("body", "")),
            }
            rendered = render_idea_markdown(idea)
            path.write_text(rendered, encoding="utf-8")
            parsed = parse_idea_markdown(rendered, idea_id)
            parsed["file_path"] = str(path)
        self._emit("idea_updated", {"idea": parsed}, ws)
        return parsed

    def delete_idea(self, idea_id: str, ws_name: str | None = None) -> bool:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            p = self.workspace_dir(ws) / "ideas" / f"{_safe_name(idea_id)}.md"
            if p.is_file():
                p.unlink()
                deleted = True
            else:
                deleted = False
        if deleted:
            self._emit("idea_updated", {"deleted": idea_id}, ws)
        return deleted

    def get_overview(self) -> list[dict[str, Any]]:
        """Lightweight single-call summary of every workspace (avoids N*3 full queries)."""
        workspaces = self.list_workspaces()
        rows_out: list[dict[str, Any]] = []
        for ws_info in workspaces:
            ws_name = str(ws_info["name"])
            wdir = Path(ws_info["path"])
            run_counts: dict[str, int] = {}
            open_alerts = 0
            db_path = wdir / "lab.sqlite"
            with self._lock:
                open_conn = self._conns.get(ws_name)
            if open_conn is not None:
                with self._ws_lock(ws_name):
                    conn = self._get_conn(ws_name)
                    cur = conn.cursor()
                    cur.row_factory = None
                    for st, cnt in cur.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall():
                        run_counts[str(st or "")] = int(cnt)
                    al_row = cur.execute("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0").fetchone()
                    open_alerts = int(al_row[0] or 0) if al_row else 0
            elif db_path.is_file():
                tmp_conn: sqlite3.Connection | None = None
                try:
                    tmp_conn = sqlite3.connect(f"file:{urllib.parse.quote(str(db_path))}?mode=ro", uri=True, timeout=2.0)
                    for st, cnt in tmp_conn.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall():
                        run_counts[str(st or "")] = int(cnt)
                    al_row = tmp_conn.execute("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0").fetchone()
                    open_alerts = int(al_row[0] or 0) if al_row else 0
                except sqlite3.Error:
                    pass
                finally:
                    if tmp_conn is not None:
                        try:
                            tmp_conn.close()
                        except Exception:
                            pass
            idea_counts: dict[str, int] = {}
            ideas_dir = wdir / "ideas"
            if ideas_dir.is_dir():
                for p in ideas_dir.glob("*.md"):
                    try:
                        head = p.read_text(encoding="utf-8", errors="ignore")[:2048]
                        st_val = "backlog"
                        if head.startswith("---"):
                            end_idx = head.find("\n---", 3)
                            fm = head[3:end_idx] if end_idx != -1 else head[3:]
                            m = re.search(r"^status\s*:\s*([^\n#]+)", fm, re.MULTILINE)
                            if m:
                                st_val = m.group(1).strip().strip('"').strip("'").strip() or "backlog"
                        idea_counts[st_val] = idea_counts.get(st_val, 0) + 1
                    except OSError:
                        pass
            rows_out.append(
                {
                    "workspace": ws_name,
                    "open_in_ui": bool(ws_info.get("active")),
                    "runs": run_counts,
                    "ideas": idea_counts,
                    "open_alerts": open_alerts,
                }
            )
        return rows_out

    # ---- Telemetry & Heuristic Bottleneck Diagnosis ----

    def record_telemetry(self, payload: dict[str, Any], ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        now = _now()
        tick = {
            "run_id": str(payload.get("run_id") or ""),
            "source": str(payload.get("source") or "colab"),
            "host": str(payload.get("host") or ""),
            "gpu_name": str(payload.get("gpu_name") or ""),
            "gpu_util": float(payload["gpu_util"]) if payload.get("gpu_util") is not None else None,
            "vram_used_gb": float(payload.get("vram_used_gb") or 0.0),
            "vram_total_gb": float(payload.get("vram_total_gb") or 0.0),
            "ram_used_gb": float(payload.get("ram_used_gb") or 0.0),
            "disk_free_gb": float(payload.get("disk_free_gb") or 0.0),
            "cu_rate": float(payload.get("cu_rate") or 0.0),
            "session_cu": float(payload.get("session_cu") or 0.0),
            "hourly_cost": float(payload.get("hourly_cost") or 0.0),
            "currency": str(payload.get("currency") or "CU"),
            "temp_c": float(payload.get("temp_c") or 0.0),
            "power_w": float(payload.get("power_w") or 0.0),
            "ts": now,
        }
        _public_tick(tick)
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            conn.execute(
                """
                INSERT INTO hardware_ticks (
                    run_id, source, host, gpu_name, gpu_util, vram_used_gb, vram_total_gb,
                    ram_used_gb, disk_free_gb, cu_rate, session_cu, hourly_cost, currency,
                    temp_c, power_w, ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tick["run_id"],
                    tick["source"],
                    tick["host"],
                    tick["gpu_name"],
                    tick["gpu_util"],
                    tick["vram_used_gb"],
                    tick["vram_total_gb"],
                    tick["ram_used_gb"],
                    tick["disk_free_gb"],
                    tick["cu_rate"],
                    tick["session_cu"],
                    tick["hourly_cost"],
                    tick["currency"],
                    tick["temp_c"],
                    tick["power_w"],
                    tick["ts"],
                ),
            )
            conn.commit()
            # Keep hardware_ticks bounded (~2000 latest rows per workspace) using indexed cutoff
            self._telemetry_inserts[ws] = self._telemetry_inserts.get(ws, 0) + 1
            if self._telemetry_inserts[ws] >= 200:
                self._telemetry_inserts[ws] = 0
                cutoff = conn.execute(
                    "SELECT id FROM hardware_ticks ORDER BY ts DESC, id DESC LIMIT 1 OFFSET 2000"
                ).fetchone()
                if cutoff is not None:
                    conn.execute("DELETE FROM hardware_ticks WHERE id <= ?", (cutoff[0],))
                    conn.commit()

            recent = self._recent_ticks(conn, 60)
        tick["diagnosis"] = self._diagnose_bottleneck(recent)
        self._emit("telemetry", tick, ws)
        if tick["source"] == "ssh" and tick["host"] and self.probe_manager is not None:
            self.probe_manager.note_active_host(tick["host"], ws)
        return tick

    _HW_COLS = (
        "id", "run_id", "source", "host", "gpu_name", "gpu_util",
        "vram_used_gb", "vram_total_gb", "ram_used_gb", "disk_free_gb",
        "cu_rate", "session_cu", "hourly_cost", "currency", "temp_c", "power_w", "ts",
    )

    @classmethod
    def _recent_ticks(cls, conn: sqlite3.Connection, limit: int) -> list[dict[str, Any]]:
        cur = conn.cursor()
        cur.row_factory = None
        rows = cur.execute(
            "SELECT id, run_id, source, host, gpu_name, gpu_util, vram_used_gb, vram_total_gb, "
            "ram_used_gb, disk_free_gb, cu_rate, session_cu, hourly_cost, currency, temp_c, power_w, ts "
            "FROM hardware_ticks ORDER BY ts DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        cols = cls._HW_COLS
        return [_public_tick(dict(zip(cols, row, strict=False))) for row in reversed(rows)]

    @staticmethod
    def _diagnose_bottleneck(ticks: list[dict[str, Any]]) -> dict[str, Any]:
        if not ticks:
            return {"status": "ok"}
        latest = ticks[-1]
        l_src, l_host, l_gpu = latest["source"], latest["host"], latest["gpu_name"]
        recent = [
            t for t in ticks if t["source"] == l_src and t["host"] == l_host and t["gpu_name"] == l_gpu
        ][-10:]
        if len(recent) < 4:
            return {"status": "ok"}
        utils = [t["gpu_util"] for t in recent if t["gpu_util"] is not None]
        ratios = [t["vram_used_gb"] / t["vram_total_gb"] for t in recent if t["vram_total_gb"] > 0]
        avg_vram = _fast_mean(ratios)
        result = {"status": "healthy", "vram_pct": round(avg_vram * 100)}
        if len(utils) >= 4:
            avg = _fast_mean(utils)
            std = _fast_stdev(utils, avg)
            result.update(avg_util=round(avg), std_util=round(std))
            if avg_vram > 0.35 and avg < 35:
                return {**result, "status": "io_bottleneck"}
            if avg_vram > 0.30 and std > 28:
                return {**result, "status": "sawtooth"}
        if avg_vram > 0.92:
            result["status"] = "vram_high"
        return result

    def get_recent_telemetry(self, limit: int = 80, ws_name: str | None = None) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            limit = max(0, limit)
            ticks = self._recent_ticks(self._get_conn(ws), max(limit, 60))
        return {"ok": True, "ticks": ticks[-limit:] if limit else [], "diagnosis": self._diagnose_bottleneck(ticks[-60:])}

    # ---- Alerts ----

    def create_alert(
        self,
        *,
        level: str = "warning",
        kind: str = "general",
        title: str,
        body: str = "",
        run_id: str = "",
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            aid = f"alt_{uuid.uuid4().hex[:10]}"
            now = _now()
            conn.execute(
                "INSERT INTO alerts (id, level, kind, title, body, run_id, acknowledged, created_at) VALUES (?, ?, ?, ?, ?, ?, 0, ?)",
                (aid, level, kind, title, body, run_id, now),
            )
            conn.commit()
            alert = {
                "id": aid,
                "level": level,
                "kind": kind,
                "title": title,
                "body": body,
                "run_id": run_id,
                "acknowledged": False,
                "created_at": now,
            }
        self._emit("alert", alert, ws)
        if self.webhook_url:
            threading.Thread(target=self._send_webhook, args=(alert,), daemon=True).start()
        return alert

    def _send_webhook(self, alert: dict[str, Any]) -> None:
        try:
            payload = json.dumps(
                {
                    "msg_type": "text",
                    "content": {"text": f"[EpochDesk {alert['level'].upper()}] {alert['title']}\n{alert['body']}"},
                    "text": f"[EpochDesk {alert['level'].upper()}] {alert['title']}: {alert['body']}",
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                self.webhook_url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            urllib.request.urlopen(req, timeout=5)
        except Exception:
            pass

    def list_alerts(self, limit: int = 50, ws_name: str | None = None) -> list[dict[str, Any]]:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            rows = conn.execute("SELECT * FROM alerts ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
            return [
                {
                    "id": r["id"],
                    "level": r["level"],
                    "kind": r["kind"],
                    "title": r["title"],
                    "body": r["body"],
                    "run_id": r["run_id"],
                    "acknowledged": bool(r["acknowledged"]),
                    "created_at": float(r["created_at"]),
                }
                for r in rows
            ]

    def acknowledge_alert(self, alert_id: str, ws_name: str | None = None) -> bool:
        ws = _safe_name(ws_name or self.active_workspace, "default")
        with self._ws_lock(ws):
            conn = self._get_conn(ws)
            cur = conn.execute("UPDATE alerts SET acknowledged = 1 WHERE id = ?", (alert_id,))
            conn.commit()
            return cur.rowcount > 0

    # ---- Stdout Ingestion ----

    def ingest_stdout_line(self, run_id: str, line: str, ws_name: str | None = None) -> dict[str, Any]:
        metrics, step, epoch, alert_kind = parse_stdout_metrics(line)
        ws = ws_name or self.active_workspace
        if alert_kind:
            self.create_alert(
                level="error",
                kind=alert_kind,
                title=f"{alert_kind.upper()} detected in {run_id}",
                body=line.strip()[:300],
                run_id=run_id,
                ws_name=ws,
            )
        if not metrics:
            return {"ok": True, "ingested": 0, "alert": alert_kind}
        if step is None:
            cur = self._stdout_step_counter.get(run_id, 0) + 1
            self._stdout_step_counter[run_id] = cur
            step = cur
        else:
            self._stdout_step_counter[run_id] = step
        count = self.log_metrics(
            run_id,
            [{"step": step, "epoch": epoch or 0.0, "metrics": metrics}],
            ws_name=ws,
        )
        return {"ok": True, "ingested": count, "step": step, "metrics": metrics, "alert": alert_kind}

    # ---- Historical Log Importer (CSV / TSV / JSONL / tfevents) ----

    def import_log_data(
        self,
        *,
        fmt: str,
        content_bytes: bytes,
        run_name: str = "",
        domain: str = "general",
        group_id: str = "",
        ws_name: str | None = None,
    ) -> dict[str, Any]:
        ws = ws_name or self.active_workspace
        items: list[dict[str, Any]] = []
        fmt_low = fmt.lower()

        if fmt_low == "tfevents":
            scalars = parse_tfevents_scalars(content_bytes)
            for s in scalars:
                items.append({"key": s["key"], "step": s["step"], "wall_time": s["wall_time"], "value": s["value"]})
        elif fmt_low == "jsonl":
            for idx, line in enumerate(content_bytes.decode("utf-8", errors="ignore").splitlines()):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict):
                    step = obj.get("step", obj.get("iter", idx))
                    kv = {k: v for k, v in obj.items() if isinstance(v, (int, float)) and k not in ("step", "iter", "epoch")}
                    if kv:
                        items.append({"step": step, "epoch": obj.get("epoch", 0), "metrics": kv})
        elif fmt_low in ("csv", "tsv"):
            delim = "\t" if fmt_low == "tsv" else ","
            reader = csv.DictReader(io.StringIO(content_bytes.decode("utf-8", errors="ignore")), delimiter=delim)
            for idx, row in enumerate(reader):
                step_raw = row.get("step") or row.get("iter") or row.get("epoch") or idx
                try:
                    step = float(step_raw)
                except Exception:
                    step = float(idx)
                kv: dict[str, float] = {}
                for k, v in row.items():
                    if not k or k.lower() in ("step", "iter", "wall_time", "timestamp"):
                        continue
                    try:
                        fv = float(v)
                        if math.isfinite(fv):
                            kv[k] = fv
                    except Exception:
                        pass
                if kv:
                    items.append({"step": step, "metrics": kv})

        wall_times = [float(i["wall_time"]) for i in items if i.get("wall_time")]
        span = (max(wall_times) - min(wall_times)) if wall_times else 0.0
        run = self.create_run(
            {
                "name": run_name or f"imported_{fmt}_{time.strftime('%H%M%S')}",
                "domain": domain,
                "group_id": group_id,
                "status": "done",
                "summary": f"Imported from {fmt}",
                "compute_source": "import",
            },
            ws_name=ws,
        )
        ingested = self.log_metrics(run["id"], items, ws_name=ws) if items else 0
        # log_metrics stamps duration as "now - created_at"; for an import that is the ingest time,
        # so keep the logged wall-time span instead (a sub-second span means the scalars were
        # written in one burst and the real duration is unknown).
        self.update_run(run["id"], {"duration_sec": span if span >= 1.0 else 0.0}, ws_name=ws)
        return {"ok": True, "run": self.get_run(run["id"], ws_name=ws), "ingested_points": ingested}


def _truncate_at_word(text: str, limit: int) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    cut = text.rfind(" ", 0, limit + 1)
    head = text[:cut] if cut >= limit // 2 and text[:cut].strip() else text[:limit]
    return head.rstrip() + "…"


def fetch_arxiv_metadata(url_or_id: str) -> dict[str, Any]:
    m = re.search(r"(\d{4}\.\d{4,5}(?:v\d+)?)", url_or_id or "")
    if not m:
        return {"ok": False, "error": "Could not extract arXiv ID (e.g. 2401.12345)"}
    arxiv_id = m.group(1)
    api_url = f"https://export.arxiv.org/api/query?id_list={urllib.parse.quote(arxiv_id)}"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": "EpochDesk/0.1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            xml_data = resp.read()
        root = ET.fromstring(xml_data)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            return {"ok": False, "error": "arXiv entry not found"}
        title = re.sub(r"\s+", " ", (entry.findtext("atom:title", "", ns) or "")).strip()
        summary = re.sub(r"\s+", " ", (entry.findtext("atom:summary", "", ns) or "")).strip()
        published = (entry.findtext("atom:published", "", ns) or "")[:10]
        authors = [a.findtext("atom:name", "", ns) for a in entry.findall("atom:author", ns)]
        return {
            "ok": True,
            "arxiv_id": arxiv_id,
            "url": f"https://arxiv.org/abs/{arxiv_id}",
            "title": title,
            "authors": [a for a in authors if a][:8],
            "published": published,
            "summary": _truncate_at_word(summary, 600),
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------------------
# Phase B: Local-First Reader (PDF / Markdown / Annotations / arXiv)
# ---------------------------------------------------------------------------

READER_ALLOWED_DIRS = frozenset({"papers", "ideas", "notes"})
READER_TREE_EXTS = frozenset({".pdf", ".md"})
ARXIV_ALLOWED_HOSTS = frozenset({"arxiv.org", "export.arxiv.org"})
ARXIV_MAX_BYTES = 100 * 1024 * 1024
ARXIV_TIMEOUT_SEC = 60
ARXIV_ID_RE = re.compile(r"(\d{4}\.\d{4,5}(?:v\d+)?)")
BYTE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


class ReaderError(Exception):
    """Structured error raised by Reader helpers with an HTTP status code."""

    def __init__(self, message: str, status: int = 400, extra: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.extra = extra or {}


def _utc_iso_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _is_within_dir(root_real: str, candidate_real: str) -> bool:
    try:
        return os.path.commonpath([root_real, candidate_real]) == root_real
    except ValueError:
        return False


def _resolve_workspace_path(workspace_dir: Path, rel_path: str) -> tuple[Path, str]:
    """Validate and resolve a workspace-relative path against traversal and symlink escapes."""
    raw = (rel_path or "").strip()
    if not raw or "\x00" in raw:
        raise ReaderError("Missing or empty path parameter. Pass a relative path inside the workspace.", 400)
    normalized = raw.replace("\\", "/")
    if normalized.startswith("/") or os.path.isabs(raw) or Path(raw).is_absolute():
        raise ReaderError("Absolute paths are forbidden. Pass a path relative to the workspace root.", 403)
    parts = [p for p in normalized.split("/") if p and p != "."]
    if not parts or any(p == ".." for p in parts):
        raise ReaderError("Path traversal ('..') is forbidden. Pass a path strictly inside the workspace.", 403)
    ws_real = os.path.realpath(str(workspace_dir))
    target_real = os.path.realpath(os.path.join(ws_real, *parts))
    if not _is_within_dir(ws_real, target_real):
        raise ReaderError("Resolved path escapes the workspace directory (blocked symlink or traversal).", 403)
    return Path(target_real), "/".join(parts)


def _guess_reader_content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return "application/pdf"
    if suffix == ".md":
        return "text/markdown; charset=utf-8"
    ctype, _ = mimetypes.guess_type(str(path))
    ctype = ctype or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
        return f"{ctype}; charset=utf-8"
    return ctype


def _parse_single_byte_range(range_header: str, total_size: int) -> tuple[int, int]:
    """Parse a single RFC 7233 byte range; raises ReaderError(416) if unsatisfiable."""
    m = BYTE_RANGE_RE.match((range_header or "").strip())
    if not m or total_size <= 0:
        raise ReaderError(
            f"Unsatisfiable Range header '{range_header}' for {total_size}-byte file. Use a single 'bytes=start-end' range.",
            416,
        )
    start_s, end_s = m.group(1), m.group(2)
    if not start_s and not end_s:
        raise ReaderError("Invalid empty byte range. Specify start, end, or suffix bytes.", 416)
    if not start_s:
        suffix = int(end_s)
        if suffix <= 0:
            raise ReaderError("Suffix byte length must be positive.", 416)
        return max(0, total_size - suffix), total_size - 1
    start = int(start_s)
    end = int(end_s) if end_s else total_size - 1
    if start >= total_size or start > end:
        raise ReaderError(f"Requested byte range {start}-{end} is outside file size {total_size}.", 416)
    return start, min(end, total_size - 1)


def _scan_tree_dir(
    ws_real: str,
    base_dir: Path,
    rel_prefix: str,
    entries: list[dict[str, Any]],
    visited: set[str],
    *,
    include_annotations: bool = False,
) -> None:
    # A symlink pointing back at an ancestor would otherwise recurse forever.
    if not base_dir.is_dir() or str(base_dir) in visited:
        return
    visited.add(str(base_dir))
    for child in sorted(base_dir.iterdir(), key=lambda p: p.name.lower()):
        child_real = os.path.realpath(str(child))
        if not _is_within_dir(ws_real, child_real):
            continue
        rel = f"{rel_prefix}/{child.name}"
        try:
            st = os.stat(child_real)
        except OSError:
            continue
        if os.path.isdir(child_real):
            entries.append({"path": rel, "name": child.name, "type": "dir", "size": 0, "mtime": st.st_mtime})
            _scan_tree_dir(ws_real, Path(child_real), rel, entries, visited, include_annotations=include_annotations)
        elif child.suffix.lower() in READER_TREE_EXTS:
            entry: dict[str, Any] = {
                "path": rel,
                "name": child.name,
                "type": "file",
                "size": st.st_size,
                "mtime": st.st_mtime,
            }
            if include_annotations and child.suffix.lower() == ".pdf":
                ann_real = os.path.realpath(os.path.join(ws_real, *rel.split("/")) + ".annotations.json")
                ann_count = 0
                if _is_within_dir(ws_real, ann_real) and os.path.isfile(ann_real):
                    try:
                        ann_data = json.loads(Path(ann_real).read_text(encoding="utf-8"))
                        if isinstance(ann_data, dict) and isinstance(ann_data.get("items"), list):
                            ann_count = len(ann_data["items"])
                    except Exception:
                        pass
                entry["annotation_count"] = ann_count
            entries.append(entry)


def list_reader_tree(workspace_dir: Path, dir_name: str, *, include_annotations: bool = False) -> dict[str, Any]:
    clean = (dir_name or "papers").strip().lower()
    if clean not in READER_ALLOWED_DIRS:
        allowed = ", ".join(sorted(READER_ALLOWED_DIRS))
        raise ReaderError(f"Invalid dir '{dir_name}'. Allowed directories: {allowed}.", 400)
    ws_real = os.path.realpath(str(workspace_dir))
    target_dir = Path(os.path.realpath(os.path.join(ws_real, clean)))
    if not _is_within_dir(ws_real, str(target_dir)):
        raise ReaderError("Target directory escapes workspace root.", 403)
    entries: list[dict[str, Any]] = []
    _scan_tree_dir(ws_real, target_dir, clean, entries, set(), include_annotations=include_annotations)
    return {"ok": True, "dir": clean, "entries": entries}


def _require_extension(path: Path, ext: str, endpoint: str) -> None:
    if path.suffix.lower() != ext:
        raise ReaderError(f"Only {ext} files are allowed on {endpoint}. Pass a path ending with {ext}.", 400)


def read_markdown_file(workspace_dir: Path, rel_path: str) -> dict[str, Any]:
    target, clean_rel = _resolve_workspace_path(workspace_dir, rel_path)
    _require_extension(target, ".md", "/api/files/md")
    if not target.is_file():
        raise ReaderError(f"Markdown file not found: '{clean_rel}'. Use PUT /api/files/md to create it.", 404)
    st = target.stat()
    content = target.read_text(encoding="utf-8", errors="replace")
    return {"ok": True, "path": clean_rel, "content": content, "mtime": st.st_mtime}


def _check_md_conflict(target: Path, base_mtime: Any) -> None:
    if not target.is_file():
        return
    cur_mtime = target.stat().st_mtime
    try:
        expected = float(base_mtime) if base_mtime is not None else None
    except (TypeError, ValueError):
        expected = None
    if expected is None or abs(expected - cur_mtime) > 1e-4:
        raise ReaderError(
            "Markdown file changed on disk since last read. Reload the latest content and retry with current_mtime.",
            409,
            {"current_mtime": cur_mtime},
        )


def write_markdown_file(workspace_dir: Path, rel_path: str, content: Any, base_mtime: Any) -> dict[str, Any]:
    target, clean_rel = _resolve_workspace_path(workspace_dir, rel_path)
    _require_extension(target, ".md", "/api/files/md")
    if not isinstance(content, str):
        raise ReaderError("Request body must include string field 'content'.", 400)
    _check_md_conflict(target, base_mtime)
    target.parent.mkdir(parents=True, exist_ok=True)
    ws_real = os.path.realpath(str(workspace_dir))
    if not _is_within_dir(ws_real, os.path.realpath(str(target.parent))):
        raise ReaderError("Target parent directory escapes the workspace root.", 403)
    tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)
    return {"ok": True, "path": clean_rel, "mtime": target.stat().st_mtime}


def _normalize_rect(raw_rect: Any) -> list[float]:
    if not isinstance(raw_rect, list) or len(raw_rect) != 4:
        raise ReaderError("Each annotation rect must be a 4-element list [x, y, w, h].", 400)
    coords: list[float] = []
    for val in raw_rect:
        try:
            fval = float(val)
        except (TypeError, ValueError) as exc:
            raise ReaderError("Annotation rect coordinates must be finite numbers in [0, 1].", 400) from exc
        if not math.isfinite(fval) or fval < 0.0 or fval > 1.0:
            raise ReaderError("Annotation rect coordinates must be normalized within [0, 1].", 400)
        coords.append(round(fval, 6))
    return coords


def _normalize_annotation_item(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ReaderError("Each annotation item must be a JSON object.", 400)
    kind = str(raw.get("kind") or "highlight").strip().lower()
    if kind not in ("highlight", "note"):
        raise ReaderError(f"Invalid annotation kind '{kind}'. Use 'highlight' or 'note'.", 400)
    try:
        page = int(raw.get("page", 0))
    except (TypeError, ValueError) as exc:
        raise ReaderError("Annotation 'page' must be a 1-based integer.", 400) from exc
    if page < 1:
        raise ReaderError("Annotation 'page' must be >= 1.", 400)
    raw_rects = raw.get("rects")
    rects = [_normalize_rect(r) for r in raw_rects] if isinstance(raw_rects, list) else []
    return {
        "id": str(raw.get("id") or f"ann_{uuid.uuid4().hex[:10]}"),
        "page": page,
        "kind": kind,
        "rects": rects,
        "text": str(raw.get("text") or ""),
        "note": str(raw.get("note") or ""),
        "color": str(raw.get("color") or "#fde047"),
        "created_at": str(raw.get("created_at") or _utc_iso_now()),
    }


def _annotation_file_for_pdf(workspace_dir: Path, rel_path: str) -> tuple[Path, str]:
    pdf_target, clean_rel = _resolve_workspace_path(workspace_dir, rel_path)
    _require_extension(pdf_target, ".pdf", "/api/papers/annotations")
    ann_target, _ = _resolve_workspace_path(workspace_dir, f"{clean_rel}.annotations.json")
    return ann_target, clean_rel


def read_paper_annotations(workspace_dir: Path, rel_path: str) -> dict[str, Any]:
    ann_target, clean_rel = _annotation_file_for_pdf(workspace_dir, rel_path)
    if not ann_target.is_file():
        return {"ok": True, "version": 1, "pdf": clean_rel, "items": []}
    try:
        data = json.loads(ann_target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ReaderError(f"Failed to parse annotations JSON for '{clean_rel}': {exc}", 500) from exc
    items = data.get("items", []) if isinstance(data, dict) else []
    return {"ok": True, "version": 1, "pdf": clean_rel, "items": items}


def write_paper_annotations(workspace_dir: Path, rel_path: str, raw_items: Any) -> dict[str, Any]:
    ann_target, clean_rel = _annotation_file_for_pdf(workspace_dir, rel_path)
    if not isinstance(raw_items, list):
        raise ReaderError("Request body must include list field 'items'.", 400)
    items = [_normalize_annotation_item(item) for item in raw_items]
    ann_target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"version": 1, "pdf": clean_rel, "items": items}
    tmp = ann_target.parent / f".{ann_target.name}.{uuid.uuid4().hex[:8]}.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(ann_target)
    return {"ok": True, **payload}


def _extract_arxiv_id_checked(raw_id: str, raw_url: str) -> str:
    url_str = (raw_url or "").strip()
    if url_str:
        parsed = urllib.parse.urlparse(url_str)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or host not in ARXIV_ALLOWED_HOSTS:
            raise ReaderError(
                f"Disallowed host '{host or url_str}'. Only arxiv.org and export.arxiv.org URLs are permitted.",
                400,
            )
    source = url_str or (raw_id or "").strip()
    m = ARXIV_ID_RE.search(source)
    if not m:
        raise ReaderError(
            "Could not extract an arXiv ID (expected format like '2402.03300' or 'https://arxiv.org/abs/2402.03300').",
            400,
        )
    return m.group(1)


class _ArxivOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Block redirects that leave arxiv.org / export.arxiv.org."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlparse(newurl)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in ("http", "https") or host not in ARXIV_ALLOWED_HOSTS:
            raise ReaderError(f"Blocked redirect to disallowed host '{host}'. Only arxiv.org is permitted.", 400)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _download_arxiv_pdf(arxiv_id: str, dest_path: Path) -> None:
    pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
    opener = urllib.request.build_opener(_ArxivOnlyRedirectHandler())
    req = urllib.request.Request(pdf_url, headers={"User-Agent": "EpochDesk/0.1.0"})
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest_path.parent / f".{dest_path.name}.{uuid.uuid4().hex[:8]}.tmp"
    total = 0
    try:
        with opener.open(req, timeout=ARXIV_TIMEOUT_SEC) as resp, tmp.open("wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > ARXIV_MAX_BYTES:
                    raise ReaderError("Downloaded arXiv PDF exceeds the 100 MB safety limit.", 413)
                out.write(chunk)
        tmp.replace(dest_path)
    except ReaderError:
        tmp.unlink(missing_ok=True)
        raise
    except (OSError, urllib.error.URLError) as exc:
        tmp.unlink(missing_ok=True)
        raise ReaderError(f"Failed to download arXiv PDF '{arxiv_id}': {exc}. Verify connectivity and ID.", 502) from exc


def _render_paper_note_skeleton(arxiv_id: str, meta: dict[str, Any]) -> str:
    title = str(meta.get("title") or arxiv_id)
    authors = ", ".join(meta.get("authors") or []) or "Unknown"
    published = str(meta.get("published") or "")
    url = str(meta.get("url") or f"https://arxiv.org/abs/{arxiv_id}")
    summary = str(meta.get("summary") or "").strip()
    lines = [
        f"# {title}",
        "",
        f"- **arXiv**: [{arxiv_id}]({url})",
        f"- **Authors**: {authors}",
    ]
    if published:
        lines.append(f"- **Published**: {published}")
    lines.extend(["", "## Abstract", "", summary or "_No abstract fetched._", "", "## Notes", ""])
    return "\n".join(lines)


def _extract_md_title(md_path: Path, fallback: str) -> str:
    if not md_path.is_file():
        return fallback
    for line in md_path.read_text(encoding="utf-8", errors="replace").splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip() or fallback
    return fallback


def download_arxiv_paper(workspace_dir: Path, body: dict[str, Any]) -> dict[str, Any]:
    arxiv_id = _extract_arxiv_id_checked(str(body.get("id") or ""), str(body.get("url") or ""))
    pdf_path, pdf_rel = _resolve_workspace_path(workspace_dir, f"papers/{arxiv_id}.pdf")
    md_path, md_rel = _resolve_workspace_path(workspace_dir, f"papers/{arxiv_id}.md")

    if not pdf_path.is_file():
        _download_arxiv_pdf(arxiv_id, pdf_path)

    if md_path.is_file():
        title = _extract_md_title(md_path, arxiv_id)
    else:
        meta = fetch_arxiv_metadata(arxiv_id)
        if not meta.get("ok"):
            meta = {"arxiv_id": arxiv_id, "title": arxiv_id, "url": f"https://arxiv.org/abs/{arxiv_id}"}
        title = str(meta.get("title") or arxiv_id)
        md_path.parent.mkdir(parents=True, exist_ok=True)
        md_path.write_text(_render_paper_note_skeleton(arxiv_id, meta), encoding="utf-8")

    return {"ok": True, "path": pdf_rel, "md_path": md_rel, "title": title}


# ---------------------------------------------------------------------------
# HTTP Request Handler
# ---------------------------------------------------------------------------

def _is_loopback_origin(origin: str) -> bool:
    if not origin or "\r" in origin or "\n" in origin:
        return False
    parsed = urllib.parse.urlparse(origin)
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    return (parsed.hostname or "").lower() in ("127.0.0.1", "localhost", "::1")


class _StaticAssetCache:
    """Bounded in-memory cache of static UI files + pre-compressed gzip bytes keyed by (path, mtime_ns, size)."""

    _MAX_BYTES = 24 * 1024 * 1024  # 24 MiB total RAM ceiling

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: OrderedDict[str, tuple[int, int, str, str, bool, bytes, bytes | None]] = OrderedDict()
        self._total_bytes = 0

    def get(self, path: Path, *, want_gzip: bool) -> tuple[str, str, bytes, bool] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        if not os.path.isfile(path) or st.st_size > 8 * 1024 * 1024:
            return None
        key = str(path)
        mtime_ns, size = st.st_mtime_ns, st.st_size
        etag = f'"{mtime_ns:x}-{size:x}"'
        gz_etag = f'"{mtime_ns:x}-{size:x}-gz"'

        with self._lock:
            cached = self._items.get(key)
            if cached is not None and cached[0] == mtime_ns and cached[1] == size:
                self._items.move_to_end(key)
                _, _, c_etag, ctype, compressible, raw_bytes, gz_bytes = cached
                if want_gzip and compressible and len(raw_bytes) >= 2048:
                    if gz_bytes is not None:
                        return f'{c_etag[:-1]}-gz"', ctype, gz_bytes, True
                else:
                    return c_etag, ctype, raw_bytes, False

        ctype, _ = mimetypes.guess_type(key)
        ctype = ctype or "application/octet-stream"
        compressible = ctype.startswith("text/") or ctype in (
            "application/javascript",
            "text/javascript",
            "application/json",
            "image/svg+xml",
            "application/wasm",
        )
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            if "charset=" not in ctype:
                ctype += "; charset=utf-8"

        if cached is not None and cached[0] == mtime_ns and cached[1] == size:
            raw_bytes = cached[5]
            gz_bytes = cached[6]
        else:
            raw_bytes = path.read_bytes()
            gz_bytes = None

        use_gzip = want_gzip and compressible and len(raw_bytes) >= 2048
        if use_gzip and gz_bytes is None:
            gz_bytes = gzip.compress(raw_bytes, compresslevel=5)

        entry_size = len(raw_bytes) + (len(gz_bytes) if gz_bytes is not None else 0)
        with self._lock:
            prev = self._items.pop(key, None)
            if prev is not None:
                self._total_bytes -= len(prev[5]) + (len(prev[6]) if prev[6] is not None else 0)
            while self._total_bytes + entry_size > self._MAX_BYTES and self._items:
                _, evicted = self._items.popitem(last=False)
                self._total_bytes -= len(evicted[5]) + (len(evicted[6]) if evicted[6] is not None else 0)
            if entry_size <= self._MAX_BYTES:
                self._items[key] = (mtime_ns, size, etag, ctype, compressible, raw_bytes, gz_bytes)
                self._total_bytes += entry_size

        if use_gzip and gz_bytes is not None:
            return gz_etag, ctype, gz_bytes, True
        return etag, ctype, raw_bytes, False


def make_handler(store: ResearchStore, ui_dir: Path, port: int, token: str = "") -> type[BaseHTTPRequestHandler]:
    ui_root = ui_dir.resolve()
    ui_root_str = str(ui_root)
    ui_vendor_prefix = str(ui_root / "vendor") + os.sep
    static_cache = _StaticAssetCache()

    class ResearchHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True
        timeout = 60.0
        _ws: str | None = None
        _req_path: str | None = None

        def _base_url(self) -> str:
            actual_port = getattr(self.server, "server_port", port) or port
            return f"http://127.0.0.1:{actual_port}"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep stdout quiet except errors
            pass

        def parse_request(self) -> bool:
            self._req_path = None
            self._ws = None
            return super().parse_request()

        def _current_path(self) -> str:
            if self._req_path is not None:
                return self._req_path
            path = urllib.parse.unquote(urllib.parse.urlparse(self.path).path)
            self._req_path = path
            return path

        def _check_auth(self) -> bool:
            if not token:
                return True
            auth = self.headers.get("Authorization", "")
            if auth == f"Bearer {token}":
                return True
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("token", [""])[0] == token:
                return True
            self._send_json({"ok": False, "error": "Unauthorized"}, 401, close=True)
            return False

        def _request_workspace(self, qs: dict[str, list[str]]) -> str | None:
            name = (
                self.headers.get("X-EpochDesk-Workspace", "")
                or qs.get("workspace", [""])[0]
            )
            return store.resolve_workspace(name)

        def _read_json(self) -> dict[str, Any] | None:
            if self.headers.get("Transfer-Encoding"):
                self._send_json({"ok": False, "error": "Transfer-Encoding is not supported"}, 501, close=True)
                return None
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError:
                self._send_json({"ok": False, "error": "Invalid Content-Length"}, 400, close=True)
                return None
            if length < 0:
                self._send_json({"ok": False, "error": "Invalid Content-Length"}, 400, close=True)
                return None
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {"items": data}
            except Exception:
                return {}

        def _is_sync_path(self, path: str | None = None) -> bool:
            raw = path if path is not None else self._current_path()
            return raw == "/api/sync" or raw.startswith("/api/sync/")

        def _is_monitor_path(self, path: str | None = None) -> bool:
            raw = path if path is not None else self._current_path()
            return raw == "/api/monitor" or raw.startswith("/api/monitor/")

        def _is_probe_path(self, path: str | None = None) -> bool:
            raw = path if path is not None else self._current_path()
            return raw == "/api/probe" or raw.startswith("/api/probe/")

        def _is_mesh_path(self, path: str | None = None) -> bool:
            raw = path if path is not None else self._current_path()
            return raw == "/api/mesh" or raw.startswith("/api/mesh/")

        def _is_local_only_path(self, path: str | None = None) -> bool:
            raw = path if path is not None else self._current_path()
            return (
                raw == "/api/bootstrap"
                or raw == "/api/sync"
                or raw.startswith("/api/sync/")
                or raw == "/api/monitor"
                or raw.startswith("/api/monitor/")
                or raw == "/api/probe"
                or raw.startswith("/api/probe/")
                or raw == "/api/mesh"
                or raw.startswith("/api/mesh/")
            )

        def _check_sync_origin(self) -> bool:
            origin = self.headers.get("Origin", "").strip()
            if origin and not _is_loopback_origin(origin):
                self._send_json(
                    {"ok": False, "error": "Cross-origin requests to local-only endpoints are only allowed from loopback origins."},
                    403,
                    close=True,
                )
                return False
            return True

        def _accepts_gzip(self) -> bool:
            enc = self.headers.get("Accept-Encoding", "")
            return "gzip" in enc.lower()

        def _send_json_bytes(
            self, body: bytes, status: int = 200, *, is_gzipped: bool = False, close: bool = False
        ) -> None:
            if close:
                self.close_connection = True
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if close:
                self.send_header("Connection", "close")
            if is_gzipped:
                self.send_header("Content-Encoding", "gzip")
            vary_parts: list[str] = []
            if self._is_local_only_path():
                origin = self.headers.get("Origin", "").strip()
                if _is_loopback_origin(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                vary_parts.append("Origin")
            else:
                self.send_header("Access-Control-Allow-Origin", "*")
            if is_gzipped:
                vary_parts.append("Accept-Encoding")
            if vary_parts:
                self.send_header("Vary", ", ".join(vary_parts))
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-EpochDesk-Workspace")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, obj: Any, status: int = 200, *, close: bool = False) -> None:
            body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            use_gzip = len(body) >= 2048 and self._accepts_gzip()
            if use_gzip:
                body = gzip.compress(body, compresslevel=1)
            self._send_json_bytes(body, status, is_gzipped=use_gzip, close=close)

        def _send_file(self, path: Path, *, immutable: bool = False) -> None:
            if not path.is_file():
                self._send_json({"ok": False, "error": "Not found"}, 404)
                return
            want_gzip = self._accepts_gzip()
            cached = static_cache.get(path, want_gzip=want_gzip)
            if cached is not None:
                etag, ctype, data, use_gzip = cached
                if self.headers.get("If-None-Match", "").strip() == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    if use_gzip:
                        self.send_header("Vary", "Accept-Encoding")
                    self.send_header(
                        "Cache-Control",
                        "public, max-age=31536000, immutable" if immutable else "no-cache",
                    )
                    self.send_header("Access-Control-Allow-Origin", "*")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", etag)
                if use_gzip:
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Vary", "Accept-Encoding")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header(
                    "Cache-Control",
                    "public, max-age=31536000, immutable" if immutable else "no-cache",
                )
                self.end_headers()
                self.wfile.write(data)
                return

            # Fallback streaming path for large (>8 MiB) artifacts
            st = path.stat()
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if self.headers.get("If-None-Match", "").strip() == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                return
            ctype, _ = mimetypes.guess_type(str(path))
            ctype = ctype or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
                ctype += "; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(st.st_size))
            self.send_header("ETag", etag)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self._stream_file_slice(path, 0, st.st_size)

        def do_OPTIONS(self) -> None:
            if self._is_local_only_path():
                if not self._check_sync_origin():
                    return
                origin = self.headers.get("Origin", "").strip()
                self.send_response(204)
                if _is_loopback_origin(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-EpochDesk-Workspace")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-EpochDesk-Workspace, Range")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, PUT, PATCH, DELETE, OPTIONS")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _send_reader_error(
            self,
            exc: ReaderError,
            *,
            head_only: bool = False,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            payload = {"ok": False, "error": exc.message, **exc.extra}
            body = json.dumps(payload, ensure_ascii=False).encode()
            self.send_response(exc.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "no-store")
            for hk, hv in (extra_headers or {}).items():
                self.send_header(hk, hv)
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _stream_file_slice(self, target: Path, start: int, length: int) -> None:
            remaining = length
            with target.open("rb") as fh:
                fh.seek(start)
                while remaining > 0:
                    chunk = fh.read(min(65536, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _resolve_raw_slice(self, target: Path) -> tuple[int, int, int, int]:
            total_size = target.stat().st_size
            range_hdr = self.headers.get("Range", "").strip()
            if not range_hdr:
                length = total_size
                return 200, 0, max(0, total_size - 1), length
            start, end = _parse_single_byte_range(range_hdr, total_size)
            return 206, start, end, end - start + 1

        def _send_raw_file_response(self, rel_path: str, *, head_only: bool) -> None:
            ws_dir = store.workspace_dir(self._ws)
            try:
                target, clean_rel = _resolve_workspace_path(ws_dir, rel_path)
                if not target.is_file():
                    raise ReaderError(
                        f"File not found: '{clean_rel}'. Verify the workspace-relative path exists.",
                        404,
                    )
                status, start, end, length = self._resolve_raw_slice(target)
            except ReaderError as exc:
                extra = {"Content-Range": f"bytes */{target.stat().st_size}", "Accept-Ranges": "bytes"} if exc.status == 416 else None
                self._send_reader_error(exc, head_only=head_only, extra_headers=extra)
                return
            total_size = target.stat().st_size
            self.send_response(status)
            self.send_header("Content-Type", _guess_reader_content_type(target))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges, Content-Length")
            self.send_header("Cache-Control", "no-cache")
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{total_size}")
            self.end_headers()
            if not head_only and length > 0:
                self._stream_file_slice(target, start, length)

        def _handle_reader_get(self, path: str, qs: dict[str, list[str]]) -> bool:
            ws_dir = store.workspace_dir(self._ws)
            if path == "/api/files/raw":
                self._send_raw_file_response(qs.get("path", [""])[0], head_only=False)
                return True
            try:
                if path == "/api/files/tree":
                    inc_ann = qs.get("include_annotations", [""])[0] in ("1", "true", "yes")
                    self._send_json(list_reader_tree(ws_dir, qs.get("dir", ["papers"])[0], include_annotations=inc_ann))
                    return True
                if path == "/api/files/md":
                    self._send_json(read_markdown_file(ws_dir, qs.get("path", [""])[0]))
                    return True
                if path == "/api/papers/annotations":
                    self._send_json(read_paper_annotations(ws_dir, qs.get("path", [""])[0]))
                    return True
            except ReaderError as exc:
                self._send_reader_error(exc)
                return True
            return False

        def _handle_reader_put(self, path: str, qs: dict[str, list[str]], body: dict[str, Any]) -> bool:
            ws_dir = store.workspace_dir(self._ws)
            rel_path = qs.get("path", [""])[0] or str(body.get("path") or "")
            try:
                if path == "/api/files/md":
                    self._send_json(write_markdown_file(ws_dir, rel_path, body.get("content"), body.get("base_mtime")))
                    return True
                if path == "/api/papers/annotations":
                    self._send_json(write_paper_annotations(ws_dir, rel_path, body.get("items")))
                    return True
            except ReaderError as exc:
                self._send_reader_error(exc)
                return True
            return False

        def _handle_reader_post(self, path: str, body: dict[str, Any]) -> bool:
            if path != "/api/papers/download_arxiv":
                return False
            try:
                self._send_json(download_arxiv_paper(store.workspace_dir(self._ws), body))
            except ReaderError as exc:
                self._send_reader_error(exc)
            return True

        def do_HEAD(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            qs = urllib.parse.parse_qs(parsed.query)
            self._ws = self._request_workspace(qs)
            if path == "/api/files/raw":
                self._send_raw_file_response(qs.get("path", [""])[0], head_only=True)
                return
            self._send_reader_error(ReaderError(f"Unknown HEAD endpoint: {path}", 404), head_only=True)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            self._req_path = path
            qs = urllib.parse.parse_qs(parsed.query)

            if path == "/health":
                self._send_json(
                    {
                        "ok": True,
                        "port": getattr(self.server, "server_port", port) or port,
                        "active_workspace": store.active_workspace,
                        "workspace_path": str(store.workspace_dir()),
                        "version": "1.0.0",
                    }
                )
                return

            if path == "/api/mesh/events":
                if not self._check_auth() or not self._check_sync_origin():
                    return
                self.close_connection = True
                try:
                    self.connection.settimeout(30.0)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                origin = self.headers.get("Origin", "").strip()
                if _is_loopback_origin(origin):
                    self.send_header("Access-Control-Allow-Origin", origin)
                self.end_headers()
                mgr = store.get_mesh_manager()
                q = mgr.local_sse.subscribe("local_ui")
                try:
                    self.wfile.write(
                        f"event: connected\ndata: {json.dumps({'ok': True})}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            if msg is None:
                                break
                            self.wfile.write(msg)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    pass
                finally:
                    mgr.local_sse.unsubscribe(q)
                return

            if path == "/api/events":
                if not self._check_auth():
                    return
                self.close_connection = True
                try:
                    self.connection.settimeout(30.0)
                except OSError:
                    pass
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                q = store.sse.subscribe()
                try:
                    self.wfile.write(
                        f"event: connected\ndata: {json.dumps({'workspace': store.active_workspace})}\n\n".encode("utf-8")
                    )
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            if msg is None:
                                break
                            self.wfile.write(msg)
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                    pass
                finally:
                    store.sse.unsubscribe(q)
                return

            if path in ("/api", "/api/"):
                self._send_json({"ok": True, **API_INDEX})
                return

            if path.startswith("/api/"):
                if not self._check_auth():
                    return
                if path not in ("/api/workspaces", "/api/bootstrap", "/api/overview"):
                    self._ws = self._request_workspace(qs)
                self._handle_api_get(path, qs)
                return

            # Serve artifacts: /artifacts/<ws>/<bucket>/<relpath>
            if path.startswith("/artifacts/"):
                parts = path[len("/artifacts/") :].split("/", 2)
                if len(parts) == 3:
                    ws_name, bucket, rel = parts
                    art_root = (store.workspace_dir(ws_name) / "artifacts").resolve()
                    target = (art_root / bucket / rel).resolve()
                    if _is_within_dir(str(art_root), str(target)):
                        if target.name == "config.json" and target.is_file() and target.parent.parent == art_root:
                            try:
                                doc = json.loads(target.read_text(encoding="utf-8"))
                            except (OSError, ValueError):
                                self._send_json({"ok": False, "error": "Cannot read config.json. Check the artifact."}, 422)
                                return
                            if isinstance(doc, dict) and "config" in doc:
                                doc["config"] = _public_run_config(doc["config"])
                                self._send_json(doc)
                                return
                        self._send_file(target)
                        return
                self._send_json({"ok": False, "error": "Artifact not found"}, 404)
                return

            # Serve static Research Cockpit UI
            rel_ui = "index.html" if path in ("", "/") else path.lstrip("/")
            target_ui = (ui_root / rel_ui).resolve()
            target_str = str(target_ui)
            if _is_within_dir(ui_root_str, target_str) and target_ui.is_file():
                self._send_file(target_ui, immutable=target_str.startswith(ui_vendor_prefix))
            else:
                self._send_file(ui_root / "index.html")

        def _handle_api_get(self, path: str, qs: dict[str, list[str]]) -> None:
            if path == "/api/workspaces":
                self._send_json(
                    {
                        "ok": True,
                        "active": store.active_workspace,
                        "active_path": str(store.workspace_dir()),
                        "workspaces": store.list_workspaces(),
                    }
                )
                return

            if path == "/api/overview":
                self._send_json({"ok": True, "workspaces": store.get_overview()})
                return

            if path == "/api/bootstrap":
                if not self._check_sync_origin():
                    return
                req_ws = self.headers.get("X-EpochDesk-Workspace", "") or qs.get("workspace", [""])[0]
                ws_list = store.list_workspaces()
                ws_name = store.resolve_existing_workspace(req_ws)
                tel = store.get_recent_telemetry(limit=60, ws_name=ws_name)
                probe_data: dict[str, Any]
                try:
                    probe_data = store.get_probe_manager().get_status(ws_name=ws_name)
                except Exception:
                    probe_data = {
                        "ok": True,
                        "auto_track": True,
                        "poll_interval_sec": 5,
                        "hosts": [],
                        "candidates": [],
                        "watchers": [],
                        "ignored": [],
                    }
                self._send_json(
                    {
                        "ok": True,
                        "workspace": ws_name,
                        "active": store.active_workspace,
                        "active_path": str(store.workspace_dir()),
                        "workspaces": ws_list,
                        "runs": store.list_runs(ws_name=ws_name),
                        "ideas": store.list_ideas(ws_name=ws_name),
                        "benchmarks": store.query_benchmarks(ws_name=ws_name),
                        "samples": store.query_samples(ws_name=ws_name),
                        "reports": store.list_reports(base_url=self._base_url(), ws_name=ws_name),
                        "telemetry": {"ticks": tel.get("ticks") or [], "diagnosis": tel.get("diagnosis")},
                        "alerts": store.list_alerts(ws_name=ws_name),
                        "probe": probe_data,
                    }
                )
                return

            if path == "/api/runs":
                limit_raw = qs.get("limit", [""])[0]
                limit_val = int(limit_raw) if limit_raw.isdigit() else None
                runs = store.list_runs(
                    domain=qs.get("domain", [""])[0],
                    status=qs.get("status", [""])[0],
                    group_id=qs.get("group_id", [""])[0],
                    idea_id=qs.get("idea_id", [""])[0],
                    q=qs.get("q", [""])[0],
                    limit=limit_val,
                    ws_name=self._ws,
                )
                self._send_json({"ok": True, "runs": runs})
                return

            if path.startswith("/api/runs/"):
                rid = path[len("/api/runs/") :].strip("/")
                run = store.get_run(rid, ws_name=self._ws)
                if not run:
                    self._send_json({"ok": False, "error": "Run not found"}, 404)
                    return
                self._send_json({"ok": True, "run": run})
                return

            if path == "/api/metrics":
                run_ids_raw = qs.get("run_ids", [""])[0]
                run_ids = [x for x in run_ids_raw.split(",") if x] if run_ids_raw else None
                keys_raw = qs.get("keys", [""])[0]
                keys = [x for x in keys_raw.split(",") if x] if keys_raw else None
                x_axis = qs.get("x_axis", ["step"])[0]
                max_pts = int(qs.get("max_points", ["1500"])[0] or 1500)
                group_by = qs.get("group_by", [""])[0]
                agg = qs.get("agg", ["mean_std"])[0]
                body, is_gz = store.query_metrics_encoded(
                    run_ids=run_ids,
                    keys=keys,
                    x_axis=x_axis,
                    max_points=max_pts,
                    group_by=group_by,
                    agg=agg,
                    ws_name=self._ws,
                    accept_gzip=self._accepts_gzip(),
                )
                self._send_json_bytes(body, 200, is_gzipped=is_gz)
                return

            if path == "/api/benchmarks":
                run_ids_raw = qs.get("run_ids", [""])[0]
                run_ids = [x for x in run_ids_raw.split(",") if x] if run_ids_raw else None
                self._send_json({"ok": True, "benchmarks": store.query_benchmarks(run_ids, ws_name=self._ws)})
                return

            if path == "/api/samples":
                run_ids_raw = qs.get("run_ids", [""])[0]
                run_ids = [x for x in run_ids_raw.split(",") if x] if run_ids_raw else None
                modality = qs.get("modality", [""])[0]
                sample_key = qs.get("sample_key", [""])[0]
                self._send_json(
                    {"ok": True, "samples": store.query_samples(run_ids=run_ids, modality=modality, sample_key=sample_key, ws_name=self._ws)}
                )
                return

            if path == "/api/reports":
                self._send_json({"ok": True, "reports": store.list_reports(base_url=self._base_url(), ws_name=self._ws)})
                return

            if path == "/api/diff":
                run_ids_raw = qs.get("run_ids", [""])[0]
                run_ids = [x for x in run_ids_raw.split(",") if x]
                self._send_json(store.diff_runs(run_ids, ws_name=self._ws))
                return

            if path == "/api/ideas":
                self._send_json({"ok": True, "ideas": store.list_ideas(ws_name=self._ws)})
                return

            if path.startswith("/api/ideas/"):
                iid = path[len("/api/ideas/") :].strip("/")
                found = store.get_idea(iid, ws_name=self._ws)
                if not found:
                    self._send_json({"ok": False, "error": "Idea not found"}, 404)
                    return
                self._send_json({"ok": True, "idea": found})
                return

            if path == "/api/telemetry":
                limit = int(qs.get("limit", ["80"])[0] or 80)
                self._send_json(store.get_recent_telemetry(limit=limit, ws_name=self._ws))
                return

            if path == "/api/alerts":
                self._send_json({"ok": True, "alerts": store.list_alerts(ws_name=self._ws)})
                return

            if path == "/api/results_tsv":
                tsv_path = store.sync_results_tsv(self._ws)
                self._send_json({"ok": True, "path": str(tsv_path), "content": tsv_path.read_text(encoding="utf-8")})
                return

            if self._is_sync_path(path):
                self._handle_sync("GET", path, {})
                return

            if self._is_monitor_path(path):
                self._handle_monitor("GET", path, {})
                return

            if self._is_probe_path(path):
                self._handle_probe("GET", path, {})
                return

            if self._is_mesh_path(path):
                self._handle_mesh("GET", path, qs, {})
                return

            if self._handle_reader_get(path, qs):
                return

            self._send_json({"ok": False, "error": f"Unknown GET endpoint: {path}"}, 404)

        def _handle_sync(self, method: str, path: str, body: dict[str, Any]) -> None:
            if not self._check_sync_origin():
                return
            import research_sync

            payload, status = research_sync.handle_api(store, self._ws, method, path, body)
            self._send_json(payload, status)

        def _handle_monitor(self, method: str, path: str, body: dict[str, Any]) -> None:
            if not self._check_sync_origin():
                return
            import machine_monitor

            payload, status = machine_monitor.handle_api(method, path, body)
            if method == "POST" and status == 200 and store.mesh_manager is not None:
                try:
                    store.mesh_manager.publish_local_update(reason=path)
                except Exception:
                    pass
            self._send_json(payload, status)

        def _handle_probe(self, method: str, path: str, body: dict[str, Any]) -> None:
            if not self._check_sync_origin():
                return
            import live_probe

            payload, status = live_probe.handle_api(store.get_probe_manager(), self._ws, method, path, body)
            if method == "POST" and status in (200, 201) and store.mesh_manager is not None:
                try:
                    store.mesh_manager.publish_local_update(reason=path)
                except Exception:
                    pass
            self._send_json(payload, status)

        def _handle_mesh(self, method: str, path: str, qs: dict[str, list[str]], body: dict[str, Any]) -> None:
            if not self._check_sync_origin():
                return
            mgr = store.get_mesh_manager()
            payload, status = mgr.handle_local_api(method, path, qs, body)
            self._send_json(payload, status)

        def do_POST(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            body = self._read_json()
            if body is None:
                return
            self._ws = self._request_workspace(urllib.parse.parse_qs(parsed.query))

            if path == "/api/workspaces":
                meta = store.ensure_workspace(
                    str(body.get("name") or "default"),
                    custom_path=str(body.get("path") or ""),
                    default_domain=str(body.get("default_domain") or "general"),
                    git_repo=str(body.get("git_repo") or ""),
                )
                if body.get("select", True):
                    store.select_workspace(meta["name"])
                self._send_json({"ok": True, "workspace": meta})
                return

            if path == "/api/workspaces/select":
                meta = store.select_workspace(str(body.get("name") or "default"))
                self._send_json({"ok": True, "workspace": meta})
                return

            if path == "/api/runs":
                run = store.create_run(body, ws_name=self._ws)
                self._send_json({"ok": True, "run": run}, 201)
                return

            m_metrics = re.match(r"^/api/runs/([^/]+)/metrics$", path)
            if m_metrics:
                rid = m_metrics.group(1)
                items = body.get("items") if isinstance(body.get("items"), list) else [body]
                cnt = store.log_metrics(rid, items, ws_name=self._ws)
                self._send_json({"ok": True, "logged": cnt})
                return

            m_bench = re.match(r"^/api/runs/([^/]+)/benchmarks$", path)
            if m_bench:
                rid = m_bench.group(1)
                suite = str(body.get("suite") or "default")
                scores = body.get("scores") or {}
                cnt = store.log_benchmarks(rid, suite, scores, meta=body.get("meta"), ws_name=self._ws)
                self._send_json({"ok": True, "logged": cnt})
                return

            m_smp = re.match(r"^/api/runs/([^/]+)/samples$", path)
            if m_smp:
                rid = m_smp.group(1)
                sample = store.log_sample(rid, body, ws_name=self._ws)
                self._send_json({"ok": True, "sample": sample}, 201)
                return

            m_rep = re.match(r"^/api/runs/([^/]+)/reports$", path)
            if m_rep or path == "/api/reports":
                rid = m_rep.group(1) if m_rep else str(body.get("run_id") or "")
                rep = store.save_report(
                    title=str(body.get("title") or body.get("filename") or "Research Report"),
                    filename=str(body.get("filename") or "report.html"),
                    html_content=str(body.get("html") or ""),
                    run_id=rid,
                    base_url=self._base_url(),
                    ws_name=self._ws,
                )
                self._send_json({"ok": True, "report": rep, "url": rep["url"]}, 201)
                return

            if path == "/api/telemetry":
                tick = store.record_telemetry(body, ws_name=self._ws)
                self._send_json({"ok": True, "tick": tick})
                return

            if path == "/api/ingest/stdout":
                rid = str(body.get("run_id") or "live_stdout")
                line = str(body.get("line") or "")
                self._send_json(store.ingest_stdout_line(rid, line, ws_name=self._ws))
                return

            if path == "/api/export/latex":
                run_ids = body.get("run_ids") or []
                runs = [r for rid in run_ids if (r := store.get_run(rid, ws_name=self._ws)) is not None] if run_ids else store.list_runs(ws_name=self._ws)[:10]
                runs = _merge_benchmark_scores(runs, store.query_benchmarks([r["id"] for r in runs], ws_name=self._ws))
                if body.get("group_by") == "group_id":
                    runs = _aggregate_runs_by_group(runs)
                latex = generate_latex_table(
                    runs,
                    body.get("metrics") or [],
                    higher_is_better=body.get("higher_is_better"),
                    caption=str(body.get("caption") or "Experiment comparison."),
                    label=str(body.get("label") or "tab:experiments"),
                )
                self._send_json({"ok": True, "latex": latex})
                return

            if path == "/api/ideas":
                idea = store.save_idea(body, ws_name=self._ws)
                self._send_json({"ok": True, "idea": idea}, 201)
                return

            if path == "/api/ideas/fetch_arxiv":
                self._send_json(fetch_arxiv_metadata(str(body.get("url") or body.get("arxiv_id") or "")))
                return

            if path == "/api/import":
                fmt = str(body.get("format") or "csv")
                if body.get("content_base64"):
                    raw_bytes = base64.b64decode(str(body["content_base64"]))
                else:
                    raw_bytes = str(body.get("content") or "").encode("utf-8")
                res = store.import_log_data(
                    fmt=fmt,
                    content_bytes=raw_bytes,
                    run_name=str(body.get("run_name") or ""),
                    domain=str(body.get("domain") or "general"),
                    group_id=str(body.get("group_id") or ""),
                    ws_name=self._ws,
                )
                self._send_json(res, 201)
                return

            if path == "/api/alerts":
                alt = store.create_alert(
                    level=str(body.get("level") or "info"),
                    kind=str(body.get("kind") or "manual"),
                    title=str(body.get("title") or "Alert"),
                    body=str(body.get("body") or ""),
                    run_id=str(body.get("run_id") or ""),
                    ws_name=self._ws,
                )
                self._send_json({"ok": True, "alert": alt}, 201)
                return

            if path == "/api/demo":
                try:
                    import research_sdk

                    summary = research_sdk.seed_demo_data(self._base_url())
                    self._send_json({"ok": True, "demo": summary})
                except Exception as exc:
                    self._send_json({"ok": False, "error": str(exc)}, 500)
                return

            if self._is_sync_path(path):
                self._handle_sync("POST", path, body)
                return

            if self._is_monitor_path(path):
                self._handle_monitor("POST", path, body)
                return

            if self._is_probe_path(path):
                self._handle_probe("POST", path, body)
                return

            if self._is_mesh_path(path):
                self._handle_mesh("POST", path, urllib.parse.parse_qs(parsed.query), body)
                return

            if self._handle_reader_post(path, body):
                return

            self._send_json({"ok": False, "error": f"Unknown POST endpoint: {path}"}, 404)

        def do_PATCH(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if self._is_local_only_path(path) and not self._check_sync_origin():
                return
            body = self._read_json()
            if body is None:
                return
            self._ws = self._request_workspace(urllib.parse.parse_qs(parsed.query))

            if path.startswith("/api/runs/"):
                rid = path[len("/api/runs/") :].strip("/")
                updated = store.update_run(rid, body, ws_name=self._ws)
                if not updated:
                    self._send_json({"ok": False, "error": "Run not found"}, 404)
                    return
                self._send_json({"ok": True, "run": updated})
                return

            if path.startswith("/api/samples/"):
                sid = path[len("/api/samples/") :].strip("/")
                ok = store.update_sample(sid, body, ws_name=self._ws)
                self._send_json({"ok": ok})
                return

            if path.startswith("/api/alerts/"):
                aid = path[len("/api/alerts/") :].strip("/")
                ok = store.acknowledge_alert(aid, ws_name=self._ws)
                self._send_json({"ok": ok} if ok else {"ok": False, "error": f"Alert {aid} not found in workspace"}, 200 if ok else 404)
                return

            self._send_json({"ok": False, "error": f"Unknown PATCH endpoint: {path}"}, 404)

        def do_PUT(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if self._is_local_only_path(path) and not self._check_sync_origin():
                return
            body = self._read_json()
            if body is None:
                return
            qs = urllib.parse.parse_qs(parsed.query)
            self._ws = self._request_workspace(qs)

            if self._handle_reader_put(path, qs, body):
                return

            if path.startswith("/api/ideas/"):
                iid = path[len("/api/ideas/") :].strip("/")
                body["id"] = iid
                idea = store.save_idea(body, ws_name=self._ws)
                self._send_json({"ok": True, "idea": idea})
                return

            self._send_json({"ok": False, "error": f"Unknown PUT endpoint: {path}"}, 404)

        def do_DELETE(self) -> None:
            if not self._check_auth():
                return
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            if self._is_local_only_path(path) and not self._check_sync_origin():
                return
            self._ws = self._request_workspace(urllib.parse.parse_qs(parsed.query))

            if self._is_mesh_path(path):
                self._handle_mesh("DELETE", path, urllib.parse.parse_qs(parsed.query), {})
                return

            if path.startswith("/api/runs/"):
                rid = path[len("/api/runs/") :].strip("/")
                self._send_json({"ok": store.delete_run(rid, ws_name=self._ws)})
                return

            if path.startswith("/api/ideas/"):
                iid = path[len("/api/ideas/") :].strip("/")
                self._send_json({"ok": store.delete_idea(iid, ws_name=self._ws)})
                return

            self._send_json({"ok": False, "error": f"Unknown DELETE endpoint: {path}"}, 404)

    return ResearchHTTPHandler


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
    workspace_root: Path | None = None,
    active_workspace: str = "default",
    ui_dir: Path | None = None,
    token: str = "",
    start_probe: bool = False,
) -> tuple[ThreadingHTTPServer, ResearchStore]:
    store = ResearchStore(workspace_root or DEFAULT_WORKSPACE_ROOT, active_workspace=active_workspace)
    if start_probe:
        store.get_probe_manager().start()
        try:
            store.get_mesh_manager().start()
        except Exception:
            pass
    handler_cls = make_handler(store, ui_dir or UI_DIR, port, token=token)

    class ReusableHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            # Browsers and WKWebView drop keep-alive/SSE sockets all the time; that is not a server error.
            if isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, TimeoutError)):
                return
            super().handle_error(request, client_address)

        def server_close(self) -> None:
            try:
                store.stop_mesh()
                store.close()
            finally:
                super().server_close()

    httpd = ReusableHTTPServer((host, port), handler_cls)
    return httpd, store


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EpochDesk Local-First Research Cockpit Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("EPOCHDESK_RESEARCH_PORT", "8790")))
    parser.add_argument("--workspace-root", default=str(DEFAULT_WORKSPACE_ROOT))
    parser.add_argument("--workspace", default=os.environ.get("EPOCHDESK_RESEARCH_WORKSPACE", "default"))
    parser.add_argument("--ui-dir", default=str(UI_DIR))
    parser.add_argument("--token", default=os.environ.get("EPOCHDESK_RESEARCH_TOKEN", ""))
    ns = parser.parse_args(argv)

    httpd, store = create_server(
        host=ns.host,
        port=ns.port,
        workspace_root=Path(ns.workspace_root),
        active_workspace=ns.workspace,
        ui_dir=Path(ns.ui_dir),
        token=ns.token,
        start_probe=True,
    )

    def _shutdown(_signum: int, _frame: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)
    print(f"RESEARCH_SERVER_READY http://{ns.host}:{ns.port} workspace={ns.workspace}", flush=True)
    try:
        httpd.serve_forever()
    finally:
        store.stop_probe()
        store.stop_mesh()
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
