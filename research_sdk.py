#!/usr/bin/env python3
"""
EpochDesk Research Cockpit Python SDK & Zero-Code-Change CLI Wrapper (`research_sdk.py`)

Features:
  - Drop-in `wandb`-compatible interface (`init`, `log`, `finish`) + 4-domain helpers
    (`log_benchmark`, `log_sample`, `log_image_grid`, `log_html`)
  - Non-blocking background batch flush thread with offline JSONL spool fallback
  - Auto-captures `git commit`, `git diff`, and hardware/Python/PyTorch/CUDA fingerprint
  - Zero-code-change CLI wrapper:
      python research_sdk.py wrap --domain llm --idea IDEA-001 -- python train.py
  - Rich 4-domain demo seeder (`python research_sdk.py demo`)
"""

from __future__ import annotations

import argparse
import atexit
import base64
import gzip
import http.client
import io
import json
import math
import os
import platform
import queue
import random
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import weakref
from pathlib import Path
from typing import Any


DEFAULT_SERVER_URL = os.environ.get("EPOCHDESK_RESEARCH_URL", "http://127.0.0.1:8790").rstrip("/")
SPOOL_DIR = Path(os.path.expanduser("~/.epochdesk_lab_spool"))

_ORIG_URLOPEN = urllib.request.urlopen
_TLS_HTTP = threading.local()
_SDK_HOLDERS: weakref.WeakSet[Any] = weakref.WeakSet()
_SDK_HOLDERS_LOCK = threading.Lock()
_SSL_CTX: ssl.SSLContext | None = None


def _close_conns_dict(conns: dict[Any, http.client.HTTPConnection]) -> None:
    for conn in list(conns.values()):
        try:
            conn.close()
        except Exception:
            pass
    conns.clear()


class _ConnPoolHolder:
    def __init__(self) -> None:
        self.conns: dict[tuple[str, str, int], http.client.HTTPConnection] = {}
        weakref.finalize(self, _close_conns_dict, self.conns)


def _close_all_sdk_conns() -> None:
    with _SDK_HOLDERS_LOCK:
        holders = list(_SDK_HOLDERS)
    for holder in holders:
        _close_conns_dict(holder.conns)


atexit.register(_close_all_sdk_conns)


def _get_ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is None:
        _SSL_CTX = ssl.create_default_context()
    return _SSL_CTX


def _get_sdk_conns() -> dict[tuple[str, str, int], http.client.HTTPConnection]:
    holder: _ConnPoolHolder | None = getattr(_TLS_HTTP, "holder", None)
    if holder is None:
        holder = _ConnPoolHolder()
        _TLS_HTTP.holder = holder
        with _SDK_HOLDERS_LOCK:
            _SDK_HOLDERS.add(holder)
    return holder.conns


def _get_pooled_conn(scheme: str, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
    conns = _get_sdk_conns()
    key = (scheme, host, port)
    conn = conns.get(key)
    if conn is not None:
        conn.timeout = timeout
        if conn.sock is not None:
            try:
                conn.sock.settimeout(timeout)
            except OSError:
                conns.pop(key, None)
                try:
                    conn.close()
                except Exception:
                    pass
                conn = None
    if conn is None:
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_get_ssl_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout)
        conns[key] = conn
    return conn


def _drop_pooled_conn(scheme: str, host: str, port: int) -> None:
    holder: _ConnPoolHolder | None = getattr(_TLS_HTTP, "holder", None)
    if holder is not None:
        conn = holder.conns.pop((scheme, host, port), None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass


def _http_json_urllib(url: str, method: str, data: bytes | None, headers: dict[str, str], timeout: float) -> dict[str, Any]:
    req_headers = {k: v for k, v in headers.items() if k.lower() != "connection"}
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if (resp.headers.get("Content-Encoding") or "").lower() == "gzip" and raw:
            raw = gzip.decompress(raw)
        return json.loads(raw.decode("utf-8"))


def _http_json(
    url: str,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    token: str = "",
    timeout: float = 8.0,
    *,
    workspace: str = "",
) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if payload is not None else None
    headers = {
        "Content-Type": "application/json",
        "Accept-Encoding": "gzip",
        "Connection": "keep-alive",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if workspace:
        headers["X-EpochDesk-Workspace"] = workspace

    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "http").lower()
    upper_method = method.upper()
    if urllib.request.urlopen is not _ORIG_URLOPEN or scheme not in ("http", "https") or urllib.request.getproxies():
        return _http_json_urllib(url, upper_method, data, headers, timeout)

    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if scheme == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"

    last_exc: Exception | None = None
    for attempt in range(2):
        conn = _get_pooled_conn(scheme, host, port, timeout)
        reused = conn.sock is not None
        try:
            conn.request(upper_method, target, body=data, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
            status = resp.status
            enc = (resp.getheader("Content-Encoding") or "").lower()
            if enc == "gzip" and raw:
                raw = gzip.decompress(raw)
            if (resp.getheader("Connection") or "").lower() == "close":
                _drop_pooled_conn(scheme, host, port)
            if status in (301, 302, 303, 307, 308):
                return _http_json_urllib(url, upper_method, data, headers, timeout)
            if status >= 400:
                _drop_pooled_conn(scheme, host, port)
                raise urllib.error.HTTPError(url, status, resp.reason, resp.headers, io.BytesIO(raw))
            return json.loads(raw.decode("utf-8"))
        except (
            http.client.RemoteDisconnected,
            http.client.BadStatusLine,
            http.client.CannotSendRequest,
            BrokenPipeError,
            ConnectionResetError,
        ) as exc:
            _drop_pooled_conn(scheme, host, port)
            last_exc = exc
            if attempt == 0 and (reused or upper_method in ("GET", "HEAD", "OPTIONS")):
                continue
            raise
        except urllib.error.HTTPError:
            raise
        except Exception:
            _drop_pooled_conn(scheme, host, port)
            raise
    assert last_exc is not None
    raise last_exc


def capture_git_info(cwd: str | None = None) -> dict[str, Any]:
    info: dict[str, Any] = {"git_commit": "", "git_dirty": False, "git_diff": ""}
    try:
        commit = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        info["git_commit"] = commit
        status = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=cwd,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=3,
        ).strip()
        info["git_dirty"] = bool(status)
        if status:
            diff = subprocess.check_output(
                ["git", "diff", "HEAD"],
                cwd=cwd,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            info["git_diff"] = diff[:120000]
    except Exception:
        pass
    return info


def capture_env_fingerprint() -> dict[str, Any]:
    env: dict[str, Any] = {
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
        "hostname": socket.gethostname(),
    }
    # Only inspect torch when already loaded by the training script to avoid 1-3s cold import & 300MB+ RAM.
    torch = sys.modules.get("torch")
    if torch is not None:
        try:
            env["pytorch"] = getattr(torch, "__version__", "")
            env["cuda"] = getattr(getattr(torch, "version", None), "cuda", "") or ""
            if torch.cuda.is_available():
                env["gpu_name"] = torch.cuda.get_device_name(0)
                env["gpu_count"] = torch.cuda.device_count()
        except Exception:
            pass
    return env


_GUARD_FILE = "/content/.epochdesk_guard.json"


def sample_system_metrics(source: str) -> dict[str, Any] | None:
    """One nvidia-smi + disk reading in /api/telemetry shape; None when no NVIDIA GPU is visible."""
    try:
        out = subprocess.check_output(
            [
                "nvidia-smi",
                "--query-gpu=name,utilization.gpu,memory.used,memory.total",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        )
    except Exception:
        return None
    first = out.strip().splitlines()[0].split(", ") if out.strip() else []
    if len(first) < 4:
        return None
    tick: dict[str, Any] = {
        "source": source,
        "host": socket.gethostname(),
        "gpu_name": first[0],
        "gpu_util": float(first[1]),
        "vram_used_gb": float(first[2]) / 1024.0,
        "vram_total_gb": float(first[3]) / 1024.0,
    }
    try:
        st = os.statvfs("/content" if os.path.isdir("/content") else "/")
        tick["disk_free_gb"] = st.f_bavail * st.f_frsize / 1e9
    except OSError:
        pass
    try:
        guard = json.loads(Path(_GUARD_FILE).read_text(encoding="utf-8"))
        tick["cu_rate"] = float(guard.get("rate_cu_h") or 0.0)
        tick["session_cu"] = float(guard.get("used_cu") or 0.0)
    except (OSError, ValueError):
        pass
    return tick


class Run:
    def __init__(
        self,
        *,
        project: str = "",
        name: str = "",
        domain: str = "general",
        group: str = "",
        idea_id: str = "",
        config: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        server_url: str = "",
        token: str = "",
        capture_git: bool = True,
        compute_source: str = "",
        host: str = "",
        gpu_type: str = "",
        run_id: str = "",
        system_metrics_interval: float = 10.0,
    ) -> None:
        self.server_url = (server_url or DEFAULT_SERVER_URL).rstrip("/")
        self.token = token or os.environ.get("EPOCHDESK_RESEARCH_TOKEN", "")
        self.project = project or os.environ.get("EPOCHDESK_RESEARCH_WORKSPACE", "") or "default"
        self.config = dict(config or {})
        self.domain = domain or "general"
        self.group = group or ""
        self.idea_id = idea_id or ""
        self.start_ts = time.time()
        self._step = 0
        self._closed = False
        self._queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=4096)
        self._spool_lock = threading.Lock()
        self._stop_evt = threading.Event()
        self.offline = False
        self._offline_until = 0.0
        self._crash_reason = ""

        git_info = capture_git_info() if capture_git else {"git_commit": "", "git_dirty": False, "git_diff": ""}
        env_info = capture_env_fingerprint()
        inferred_gpu = gpu_type or env_info.get("gpu_name", "")
        inferred_source = compute_source or ("colab" if os.path.exists("/content") else "local")
        inferred_host = host or env_info.get("hostname", "")

        self.id = run_id or f"run_{time.strftime('%Y%m%d_%H%M%S')}_{os.getpid()}"
        create_payload = {
            "id": self.id,
            "name": name or f"{domain}_{time.strftime('%m%d_%H%M%S')}",
            "group_id": self.group,
            "domain": self.domain,
            "status": "running",
            "idea_id": self.idea_id,
            "git_commit": git_info["git_commit"],
            "git_dirty": git_info["git_dirty"],
            "git_diff": git_info["git_diff"],
            "gpu_type": inferred_gpu,
            "compute_source": inferred_source,
            "host": inferred_host,
            "config": self.config,
            "env": env_info,
            "tags": list(tags or []),
        }

        try:
            # Never select: the cockpit view belongs to the human; data is routed per request.
            self._request(
                "/api/workspaces",
                "POST",
                {"name": self.project, "default_domain": self.domain, "select": False},
            )
            res = self._request("/api/runs", "POST", create_payload)
            if res.get("ok") and res.get("run", {}).get("id"):
                self.id = res["run"]["id"]
        except Exception:
            self.offline = True
            self._spool({"op": "create_run", "payload": create_payload})

        self._worker = threading.Thread(target=self._flush_loop, daemon=True)
        self._worker.start()
        self.compute_source = inferred_source
        if system_metrics_interval > 0:
            threading.Thread(target=self._system_metrics_loop, args=(system_metrics_interval,), daemon=True).start()
        self._install_crash_hook()
        atexit.register(self._atexit_flush)

    def _request(self, path: str, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any]:
        return _http_json(
            f"{self.server_url}{path}",
            method=method,
            payload=payload,
            token=self.token,
            timeout=timeout,
            workspace=self.project,
        )

    def _system_metrics_loop(self, interval: float) -> None:
        while not self._stop_evt.wait(interval):
            tick = sample_system_metrics(self.compute_source)
            if tick is None:
                return
            try:
                self._request("/api/telemetry", "POST", {**tick, "run_id": self.id}, timeout=3.0)
            except Exception:
                pass

    def _install_crash_hook(self) -> None:
        prev_hook = sys.excepthook

        def _hook(exc_type: Any, exc: BaseException, tb: Any) -> None:
            self._crash_reason = f"{exc_type.__name__}: {exc}"[:240]
            prev_hook(exc_type, exc, tb)

        sys.excepthook = _hook

    def _spool(self, record: dict[str, Any]) -> None:
        try:
            with self._spool_lock:
                SPOOL_DIR.mkdir(parents=True, exist_ok=True)
                p = SPOOL_DIR / f"{self.id}.jsonl"
                with p.open("a", encoding="utf-8") as f:
                    f.write(json.dumps({**record, "workspace": self.project}, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def _flush_loop(self) -> None:
        batch: list[dict[str, Any]] = []
        last_flush = time.monotonic()
        while not self._stop_evt.is_set() or not self._queue.empty() or batch:
            stopping = self._stop_evt.is_set()
            if stopping:
                while len(batch) < 256:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
            else:
                timeout = 0.5 if not batch else max(0.05, 0.6 - (time.monotonic() - last_flush))
                try:
                    item = self._queue.get(timeout=timeout)
                    batch.append(item)
                    # Drain any immediately buffered items into the same HTTP batch (fixes 1-item-per-POST shutdown drain).
                    while len(batch) < 256:
                        try:
                            batch.append(self._queue.get_nowait())
                        except queue.Empty:
                            break
                except queue.Empty:
                    pass
            now = time.monotonic()
            if batch and (len(batch) >= 64 or (now - last_flush) >= 0.6 or stopping or self._stop_evt.is_set()):
                self._send_metrics_batch(batch)
                batch = []
                last_flush = now

    def _send_metrics_batch(self, batch: list[dict[str, Any]]) -> None:
        now = time.monotonic()
        if self.offline and now < self._offline_until:
            self._spool({"op": "metrics", "run_id": self.id, "items": batch})
            return
        try:
            req_timeout = 2.0 if self._stop_evt.is_set() else 6.0
            self._request(f"/api/runs/{self.id}/metrics", "POST", {"items": batch}, timeout=req_timeout)
            self.offline = False
            self._offline_until = 0.0
        except Exception:
            self.offline = True
            self._offline_until = now + 5.0
            self._spool({"op": "metrics", "run_id": self.id, "items": batch})

    def log(
        self,
        metrics: dict[str, Any],
        *,
        step: int | float | None = None,
        epoch: float = 0.0,
        env_step: float | None = None,
        cu_spent: float = 0.0,
    ) -> None:
        if step is None:
            self._step += 1
            step_val: float = float(self._step)
        else:
            step_val = float(step)
            self._step = int(step_val)
        item = {
            "step": step_val,
            "epoch": float(epoch),
            "env_step": float(env_step if env_step is not None else step_val),
            "wall_time": time.time(),
            "cu_spent": float(cu_spent),
            "metrics": metrics,
        }
        try:
            self._queue.put_nowait(item)
        except queue.Full:
            self._spool({"op": "metrics", "run_id": self.id, "items": [item]})

    def log_benchmark(self, suite: str, scores: dict[str, Any], meta: dict[str, Any] | None = None) -> None:
        payload = {"suite": suite, "scores": scores, "meta": meta or {}}
        try:
            self._request(f"/api/runs/{self.id}/benchmarks", "POST", payload)
        except Exception:
            self._spool({"op": "benchmarks", "run_id": self.id, "payload": payload})

    def log_sample(
        self,
        *,
        sample_key: str,
        modality: str = "text",
        prompt: str = "",
        output: str = "",
        file_path: str = "",
        score: float | None = None,
        step: int | float = 0,
        tags: list[str] | None = None,
        note: str = "",
    ) -> None:
        payload: dict[str, Any] = {
            "sample_key": sample_key,
            "modality": modality,
            "prompt": prompt,
            "output_text": output,
            "score": score,
            "step": step,
            "tags": tags or [],
            "note": note,
        }
        if file_path and os.path.isfile(file_path):
            p = Path(file_path)
            payload["filename"] = p.name
            payload["file_base64"] = base64.b64encode(p.read_bytes()).decode("ascii")
        elif file_path:
            payload["file_path"] = file_path

        try:
            self._request(f"/api/runs/{self.id}/samples", "POST", payload, timeout=15.0)
        except Exception:
            self._spool({"op": "sample", "run_id": self.id, "payload": payload})

    def log_image_grid(
        self,
        sample_key: str,
        image_path: str,
        *,
        step: int | float = 0,
        prompt: str = "",
        score: float | None = None,
    ) -> None:
        self.log_sample(
            sample_key=sample_key,
            modality="image",
            prompt=prompt,
            file_path=image_path,
            score=score,
            step=step,
        )

    def log_html(self, filename: str, html_content: str, *, title: str = "") -> str:
        payload = {"filename": filename, "title": title or filename, "html": html_content, "run_id": self.id}
        try:
            res = self._request(f"/api/runs/{self.id}/reports", "POST", payload, timeout=15.0)
            return str(res.get("url") or "")
        except Exception:
            self._spool({"op": "report", "run_id": self.id, "payload": payload})
            return ""

    def finish(
        self,
        *,
        status: str = "done",
        summary: str = "",
        cu_cost: float | None = None,
        money_cost: float | None = None,
    ) -> None:
        if self._closed:
            return
        self._closed = True
        atexit.unregister(self._atexit_flush)
        self._stop_evt.set()
        self._worker.join(timeout=5.0)
        patch: dict[str, Any] = {
            "status": status,
            "duration_sec": round(time.time() - self.start_ts, 2),
        }
        if summary:
            patch["summary"] = summary
        if cu_cost is not None:
            patch["cu_cost"] = float(cu_cost)
        if money_cost is not None:
            patch["money_cost"] = float(money_cost)
        try:
            self._request(f"/api/runs/{self.id}", "PATCH", patch)
        except Exception:
            self._spool({"op": "patch_run", "run_id": self.id, "payload": patch})

    def _atexit_flush(self) -> None:
        # A script that exits without finish() must not stay "running" forever.
        if self._closed:
            return
        if self._crash_reason:
            self.finish(status="crash", summary=self._crash_reason)
        else:
            self.finish(status="done", summary="Process exited without calling finish()")


_ACTIVE_RUN: Run | None = None


def init(**kwargs: Any) -> Run:
    global _ACTIVE_RUN
    _ACTIVE_RUN = Run(**kwargs)
    return _ACTIVE_RUN


def log(metrics: dict[str, Any], **kwargs: Any) -> None:
    global _ACTIVE_RUN
    if _ACTIVE_RUN is None:
        _ACTIVE_RUN = Run()
    _ACTIVE_RUN.log(metrics, **kwargs)


def log_benchmark(suite: str, scores: dict[str, Any], meta: dict[str, Any] | None = None) -> None:
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN.log_benchmark(suite, scores, meta=meta)


def log_sample(**kwargs: Any) -> None:
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN.log_sample(**kwargs)


def log_image_grid(sample_key: str, image_path: str, **kwargs: Any) -> None:
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN.log_image_grid(sample_key, image_path, **kwargs)


def log_html(filename: str, html_content: str, title: str = "") -> str:
    if _ACTIVE_RUN is not None:
        return _ACTIVE_RUN.log_html(filename, html_content, title=title)
    return ""


def finish(**kwargs: Any) -> None:
    global _ACTIVE_RUN
    if _ACTIVE_RUN is not None:
        _ACTIVE_RUN.finish(**kwargs)
        _ACTIVE_RUN = None


# ---------------------------------------------------------------------------
# Zero-Code-Change Wrapper (`python research_sdk.py wrap -- python train.py`)
# ---------------------------------------------------------------------------

_WRAP_METRIC_RE = re.compile(
    r"\b(loss|train_loss|val_loss|eval_loss|lr|learning_rate|acc|accuracy|val_acc|grad_norm|"
    r"reward|reward_total|kl|kl_div|bpb|val_bpb|ppl|perplexity|fid|clip|lpips|tokens_per_sec|"
    r"tok_s|mfu|throughput|latency_ms)\s*[:=]\s*([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)",
    re.IGNORECASE,
)
_WRAP_STEP_RE = re.compile(r"\b(?:step|iter|iteration|global_step)\s*[:=/]?\s*(\d+)", re.IGNORECASE)
_WRAP_EPOCH_RE = re.compile(r"\bepoch\s*[:=/]?\s*([-+]?\d*\.?\d+)", re.IGNORECASE)
_WRAP_OOM_RE = re.compile(r"(CUDA out of memory|OutOfMemoryError|RuntimeError:.*memory)", re.IGNORECASE)
_WRAP_NAN_RE = re.compile(r"\b(?:loss|grad_norm)\s*[:=]\s*(nan|inf|-inf)\b", re.IGNORECASE)


def _parse_wrap_line(line: str) -> tuple[dict[str, float], int | None, float | None, str | None]:
    metrics: dict[str, float] = {}
    for m in _WRAP_METRIC_RE.finditer(line):
        try:
            v = float(m.group(2))
            if math.isfinite(v):
                metrics[m.group(1).lower()] = v
        except ValueError:
            pass
    step_m = _WRAP_STEP_RE.search(line)
    step = int(step_m.group(1)) if step_m else None
    ep_m = _WRAP_EPOCH_RE.search(line)
    epoch = float(ep_m.group(1)) if ep_m else None
    alert_kind = None
    if _WRAP_OOM_RE.search(line):
        alert_kind = "oom"
    elif _WRAP_NAN_RE.search(line):
        alert_kind = "nan"
    return metrics, step, epoch, alert_kind


def wrap_command(
    cmd: list[str],
    *,
    project: str = "",
    name: str = "",
    domain: str = "general",
    group: str = "",
    idea_id: str = "",
    server_url: str = DEFAULT_SERVER_URL,
) -> int:
    run = init(
        project=project,
        name=name or f"wrap_{Path(cmd[0]).name}_{time.strftime('%H%M%S')}",
        domain=domain,
        group=group,
        idea_id=idea_id,
        config={"command": " ".join(cmd)},
        server_url=server_url,
        capture_git=True,
    )
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    last_lines: list[str] = []
    auto_step = 0
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        last_lines.append(line.rstrip())
        if len(last_lines) > 20:
            last_lines = last_lines[-20:]
        # Parse locally & enqueue into async batcher so high-rate stdout never blocks training.
        metrics, step, epoch, alert_kind = _parse_wrap_line(line)
        if alert_kind:
            try:
                run._request(
                    "/api/alerts",
                    "POST",
                    {
                        "level": "error",
                        "kind": alert_kind,
                        "title": f"{alert_kind.upper()} detected in {run.id}",
                        "body": line.strip()[:300],
                        "run_id": run.id,
                    },
                    timeout=2.0,
                )
            except Exception:
                pass
        if metrics:
            if step is None:
                auto_step += 1
                step = auto_step
            else:
                auto_step = step
            run.log(metrics, step=step, epoch=epoch or 0.0)
    rc = proc.wait()
    if rc == 0:
        run.finish(status="done", summary=f"Wrapped command exited 0: {' '.join(cmd)[:80]}")
    else:
        tail = " | ".join(last_lines[-3:])[:240]
        run.finish(status="crash", summary=f"Exit code {rc}: {tail}")
    return rc


# ---------------------------------------------------------------------------
# Rich 4-Domain Demo Seeder (LLM + CV + RL Multi-Seed + Systems)
# ---------------------------------------------------------------------------

def _make_svg_sample(label: str, accent: str, quality: float) -> str:
    noise = int((1.0 - quality) * 18)
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200" viewBox="0 0 320 200">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#141824"/>
      <stop offset="100%" stop-color="{accent}"/>
    </linearGradient>
  </defs>
  <rect width="320" height="200" rx="12" fill="url(#bg)"/>
  <circle cx="{95 + noise}" cy="{95 - noise//2}" r="{44 + int(quality*16)}" fill="rgba(255,255,255,0.22)"/>
  <circle cx="{210 - noise}" cy="{105 + noise//2}" r="{34 + int(quality*12)}" fill="rgba(255,255,255,0.16)"/>
  <rect x="16" y="144" width="288" height="40" rx="8" fill="rgba(0,0,0,0.48)"/>
  <text x="28" y="169" fill="#ffffff" font-family="-apple-system,sans-serif" font-size="13" font-weight="600">{label}</text>
</svg>"""
    return base64.b64encode(svg.encode("utf-8")).decode("ascii")


def seed_demo_data(server_url: str = DEFAULT_SERVER_URL) -> dict[str, Any]:
    url = server_url.rstrip("/")
    rng = random.Random(42)

    # 1. Ideas
    _http_json(
        f"{url}/api/ideas",
        method="POST",
        payload={
            "id": "IDEA-001",
            "title": "Cosine Decay + KL Warmup 抑制 Qwen-7B GRPO 后半程坍塌",
            "status": "confirmed",
            "domain": "llm",
            "priority": "high",
            "kill_test": "GSM8K pass@1 >= 0.80 且 val_loss < 1.25",
            "papers": ["https://arxiv.org/abs/2402.03300"],
            "linked_runs": ["llm_sft_baseline", "llm_grpo_cosine"],
            "body": "## 假设与动机\nGRPO 在步数超过 400 后常见 KL 飙升与输出重复；采用分段 Cosine LR + 动态 $\\beta_{KL}$ 预热：\n\n$$\\mathcal{L}_{GRPO} = -\\mathbb{E}[\\min(r_t A_t, \\text{clip}(r_t, 1-\\epsilon, 1+\\epsilon) A_t)] + \\beta(t) D_{KL}(\\pi_\\theta \\| \\pi_{ref})$$\n\n## 实验结论\n- @llm_grpo_cosine 相比 @llm_sft_baseline 在 GSM8K 提升 **+4.6%**，且长度稳定。",
        },
    )
    _http_json(
        f"{url}/api/ideas",
        method="POST",
        payload={
            "id": "IDEA-002",
            "title": "大 Batch 无 Warmup 直接升 LR 至 5e-4（负结果留档）",
            "status": "falsified",
            "domain": "llm",
            "priority": "medium",
            "kill_test": "300 步内无 grad_norm spike",
            "linked_runs": ["llm_high_lr_crash"],
            "body": "## 失败原因（Negative Result）\n- @llm_high_lr_crash 在 step 140 发生 `grad_norm > 40` 后 loss 飙升至 NaN。\n- 结论：无 warmup 下超过 `2e-4` 不稳定，后续避免重复尝试。",
        },
    )
    _http_json(
        f"{url}/api/ideas",
        method="POST",
        payload={
            "id": "IDEA-003",
            "title": "FlashAttention-3 + FP8 KV Cache 推理吞吐 Pareto 优化",
            "status": "testing",
            "domain": "sys",
            "priority": "high",
            "kill_test": "P99 延迟 < 35ms 且吞吐 > 4200 tok/s",
            "linked_runs": ["sys_bf16_base", "sys_fp8_fa3"],
            "body": "## 思路\n对比 BF16 Baseline (@sys_bf16_base) 与 FP8 + FA3 (@sys_fp8_fa3) 在 H100/G4 上的延迟-吞吐 Pareto 前沿。",
        },
    )

    # 2. LLM runs + benchmarks + side-by-side text samples
    llm_runs = [
        ("llm_sft_baseline", "Qwen2.5-7B SFT Baseline", "baseline", 1e-5, 0.01, 1.48, 0.768, 0.692, 0.645, 3.2, "colab", "G4"),
        ("llm_grpo_cosine", "Qwen2.5-7B GRPO + Cosine KL", "keep", 5e-6, 0.04, 1.19, 0.814, 0.721, 0.682, 5.8, "ssh", "NVIDIA A100-80GB"),
        ("llm_high_lr_crash", "Qwen2.5-7B LR=5e-4 No Warmup", "crash", 5e-4, 0.01, 2.85, 0.510, 0.580, 0.420, 1.1, "colab", "G4"),
    ]
    for rid, rname, st, lr, kl_b, end_loss, gsm, mmlu, heval, cu, src, gpu in llm_runs:
        _http_json(
            f"{url}/api/runs",
            method="POST",
            payload={
                "id": rid,
                "name": rname,
                "domain": "llm",
                "status": st,
                "idea_id": "IDEA-002" if st == "crash" else "IDEA-001",
                "git_commit": "a1b2c3d" if st == "baseline" else ("e4f5a6b" if st == "keep" else "9c8d7e6"),
                "git_dirty": st != "baseline",
                "git_diff": "" if st == "baseline" else f"--- a/train_grpo.py\n+++ b/train_grpo.py\n@@ -42,2 +42,3 @@\n-lr = 1e-5\n-kl_beta = 0.01\n+lr = {lr}\n+kl_beta = {kl_b}\n+scheduler = 'cosine_warmup'\n",
                "gpu_type": gpu,
                "compute_source": src,
                "host": "colab-g4" if src == "colab" else "lab-8xa100",
                "cu_cost": cu,
                "duration_sec": 1840 if st == "keep" else 1120,
                "config": {"model": "Qwen2.5-7B", "lr": lr, "kl_beta": kl_b, "batch_size": 64, "lora_r": 32, "max_len": 4096},
                "env": {"pytorch": "2.6.0", "cuda": "12.4", "gpu_name": gpu},
                "summary": "SFT baseline" if st == "baseline" else ("GSM8K +4.6%, KL stable" if st == "keep" else "Grad explosion at step 140"),
            },
        )
        pts = []
        steps = 150 if st == "crash" else 500
        for s in range(0, steps + 1, 10):
            prog = s / 500.0
            loss = end_loss + (2.3 - end_loss) * math.exp(-3.5 * prog) + rng.uniform(-0.025, 0.025)
            if st == "crash" and s >= 120:
                loss += (s - 110) * 0.06
            pts.append(
                {
                    "step": s,
                    "epoch": round(prog * 3, 2),
                    "cu_spent": round(cu * prog, 3),
                    "metrics": {
                        "loss": round(loss, 4),
                        "val_loss": round(loss + 0.06, 4),
                        "grad_norm": round((0.9 if st != "crash" else 1.5 + (s / 25.0)) + rng.uniform(-0.1, 0.1), 3),
                        "tokens_per_sec": round(1850 + rng.uniform(-60, 60), 1),
                    },
                }
            )
        _http_json(f"{url}/api/runs/{rid}/metrics", method="POST", payload={"items": pts})
        _http_json(
            f"{url}/api/runs/{rid}/benchmarks",
            method="POST",
            payload={"suite": "llm_eval", "scores": {"gsm8k": gsm, "mmlu": mmlu, "humaneval": heval}},
        )

    # Side-by-side LLM generation samples
    _http_json(
        f"{url}/api/runs/llm_sft_baseline/samples",
        method="POST",
        payload={
            "sample_key": "gsm8k_042",
            "modality": "text",
            "step": 500,
            "prompt": "A cluster has 8 GPUs. Each trains 120 samples/s. After 15% communication overhead, how many samples finish in 10 minutes?",
            "output_text": "Total rate = 8 * 120 = 960 samples/s. Subtract 15: 945 samples/s. In 10 minutes (600s): 945 * 600 = 567,000 samples.",
            "score": 0.0,
            "tags": ["arithmetic_error"],
            "note": "Mistook 15% overhead as subtracting 15",
        },
    )
    _http_json(
        f"{url}/api/runs/llm_grpo_cosine/samples",
        method="POST",
        payload={
            "sample_key": "gsm8k_042",
            "modality": "text",
            "step": 500,
            "prompt": "A cluster has 8 GPUs. Each trains 120 samples/s. After 15% communication overhead, how many samples finish in 10 minutes?",
            "output_text": "Raw throughput = 8 * 120 = 960 samples/s. With 15% overhead, effective rate = 960 * (1 - 0.15) = 816 samples/s. Over 10 minutes (600s): 816 * 600 = 489,600 samples.",
            "score": 1.0,
            "tags": ["verified"],
            "note": "Exact step-by-step reasoning",
        },
    )

    # 3. CV / Multimodal run + image samples across steps
    _http_json(
        f"{url}/api/runs",
        method="POST",
        payload={
            "id": "cv_dit_lora_v2",
            "name": "DiT-XL LoRA Rank=64",
            "domain": "cv",
            "status": "keep",
            "gpu_type": "G4",
            "compute_source": "colab",
            "cu_cost": 4.5,
            "duration_sec": 2100,
            "config": {"backbone": "DiT-XL", "lora_r": 64, "cfg": 7.5, "resolution": 1024},
            "env": {"pytorch": "2.6.0", "cuda": "12.4", "gpu_name": "G4"},
            "summary": "FID dropped from 18.4 to 11.2 at step 400",
        },
    )
    cv_pts = []
    for s in (100, 200, 300, 400):
        q = s / 400.0
        cv_pts.append({"step": s, "metrics": {"fid": round(20.0 - 8.8 * q, 2), "clip_score": round(0.24 + 0.08 * q, 3)}})
        for k, col in [("prompt_cyber_city", "#3b82f6"), ("prompt_alpine_lake", "#10b981")]:
            _http_json(
                f"{url}/api/runs/cv_dit_lora_v2/samples",
                method="POST",
                payload={
                    "sample_key": k,
                    "modality": "image",
                    "step": s,
                    "prompt": f"{k.replace('_', ' ')} cinematic 4k lighting",
                    "filename": f"{k}_step{s}.svg",
                    "file_base64": _make_svg_sample(f"{k} @ step {s} (FID {20.0 - 8.8 * q:.1f})", col, q),
                    "score": round(0.24 + 0.08 * q, 3),
                },
            )
    _http_json(f"{url}/api/runs/cv_dit_lora_v2/metrics", method="POST", payload={"items": cv_pts})

    # 4. RL multi-seed groups (PPO baseline vs GRPO shaped reward, 3 seeds each)
    for grp, base_ret, slope, status in [("ppo_baseline", 120.0, 210.0, "baseline"), ("grpo_shaped", 130.0, 310.0, "keep")]:
        for seed in (1, 2, 3):
            rid = f"rl_{grp}_s{seed}"
            _http_json(
                f"{url}/api/runs",
                method="POST",
                payload={
                    "id": rid,
                    "name": f"{grp} (seed={seed})",
                    "group_id": grp,
                    "domain": "rl",
                    "status": status,
                    "gpu_type": "L4",
                    "compute_source": "ssh",
                    "host": "lab-8xa100",
                    "cu_cost": 0.0,
                    "money_cost": 1.8,
                    "currency": "CNY",
                    "config": {"algo": grp, "seed": seed, "gamma": 0.99, "clip_eps": 0.2},
                    "summary": f"Seed {seed} converged smoothly",
                },
            )
            rl_pts = []
            for s in range(0, 200001, 10000):
                p = s / 200000.0
                r_task = base_ret + slope * (1.0 - math.exp(-3.2 * p)) + rng.uniform(-18, 18) + (seed - 2) * 14
                r_kl = -8.0 * (0.4 + 0.6 * p) + rng.uniform(-2, 2)
                r_fmt = 25.0 * min(1.0, p * 2.5) + rng.uniform(-3, 3)
                rl_pts.append(
                    {
                        "step": s // 1000,
                        "env_step": s,
                        "metrics": {
                            "reward/total": round(r_task + r_kl + r_fmt, 2),
                            "reward/task": round(r_task, 2),
                            "reward/kl": round(r_kl, 2),
                            "reward/format": round(r_fmt, 2),
                        },
                    }
                )
            _http_json(f"{url}/api/runs/{rid}/metrics", method="POST", payload={"items": rl_pts})

    # 5. Systems / Benchmark runs (Pareto Frontier + Latency P50/P95/P99 + Flamegraph HTML)
    sys_configs = [
        ("sys_bf16_base", "vLLM BF16 bs=16", "baseline", 48.2, 62.5, 74.1, 1920, 42.0, "CUDA 12.1"),
        ("sys_int8_w8a8", "vLLM W8A8 bs=32", "keep", 31.4, 41.0, 49.8, 3250, 26.5, "CUDA 12.4"),
        ("sys_fp8_fa3", "vLLM FP8+FA3 bs=64", "keep", 21.8, 28.4, 33.2, 4680, 24.1, "CUDA 12.4"),
        ("sys_fp8_bs128", "vLLM FP8+FA3 bs=128", "discard", 44.0, 68.2, 92.5, 5120, 38.9, "CUDA 12.4"),
    ]
    for rid, rname, st, p50, p95, p99, thr, vram, cuda_v in sys_configs:
        _http_json(
            f"{url}/api/runs",
            method="POST",
            payload={
                "id": rid,
                "name": rname,
                "domain": "sys",
                "status": st,
                "idea_id": "IDEA-003",
                "gpu_type": "H100-80GB",
                "compute_source": "colab",
                "cu_cost": 1.2,
                "config": {"engine": "vLLM", "quant": rname.split()[1], "batch_size": int(rname.split("bs=")[1])},
                "env": {"pytorch": "2.6.0", "cuda": cuda_v, "triton": "3.2.0", "gpu_name": "H100-80GB"},
                "summary_metrics": {"latency_p50": p50, "latency_p95": p95, "latency_p99": p99, "throughput": thr, "vram_gb": vram},
                "summary": f"Throughput {thr} tok/s @ P99={p99}ms",
            },
        )
        _http_json(
            f"{url}/api/runs/{rid}/benchmarks",
            method="POST",
            payload={"suite": "perf", "scores": {"latency_p50": p50, "latency_p95": p95, "latency_p99": p99, "throughput": thr, "vram_gb": vram}},
        )

    flame_html = """<!doctype html><html><head><meta charset="utf-8"><style>
    body{font-family:-apple-system,sans-serif;background:#0f172a;color:#e2e8f0;padding:24px;margin:0}
    .bar{height:28px;line-height:28px;padding:0 10px;border-radius:6px;margin:6px 0;font-size:12px;font-weight:600;color:#fff}
    </style></head><body>
    <h2>PyTorch Profiler Flamegraph Snapshot — sys_fp8_fa3</h2>
    <p style="color:#94a3b8">Total Step Time: 21.8 ms (CUDA Kernel 84.2% · Comm 9.1% · CPU Dispatch 6.7%)</p>
    <div class="bar" style="width:100%;background:#334155">forward_step (21.8 ms · 100%)</div>
    <div class="bar" style="width:84%;background:#2563eb">flash_attn_fp8_fwd_kernel (11.4 ms · 52.3%)</div>
    <div class="bar" style="width:52%;background:#7c3aed">cutlass_fp8_gemm_mlp (7.0 ms · 32.1%)</div>
    <div class="bar" style="width:18%;background:#059669">ncclAllReduce (2.0 ms · 9.1%)</div>
    <div class="bar" style="width:12%;background:#d97706">dataloader_prefetch (1.4 ms · 6.5%)</div>
    </body></html>"""
    _http_json(
        f"{url}/api/runs/sys_fp8_fa3/reports",
        method="POST",
        payload={"title": "FP8+FA3 Flamegraph Snapshot", "filename": "flamegraph_fp8.html", "html": flame_html},
    )

    return {"ideas": 3, "llm_runs": 3, "cv_runs": 1, "rl_runs": 6, "sys_runs": 4, "reports": 1}


# ---------------------------------------------------------------------------
# Offline spool replay (`python research_sdk.py sync`)
# ---------------------------------------------------------------------------

_SPOOL_ROUTES = {
    "create_run": ("POST", "/api/runs"),
    "metrics": ("POST", "/api/runs/{run_id}/metrics"),
    "benchmarks": ("POST", "/api/runs/{run_id}/benchmarks"),
    "sample": ("POST", "/api/runs/{run_id}/samples"),
    "report": ("POST", "/api/runs/{run_id}/reports"),
    "patch_run": ("PATCH", "/api/runs/{run_id}"),
}


def _replay_spool_record(server_url: str, token: str, rec: dict[str, Any], fallback_run_id: str) -> None:
    op = str(rec.get("op") or "")
    if op not in _SPOOL_ROUTES:
        return
    method, tmpl = _SPOOL_ROUTES[op]
    run_id = str(rec.get("run_id") or fallback_run_id)
    payload = {"items": rec.get("items") or []} if op == "metrics" else dict(rec.get("payload") or {})
    if op == "create_run":
        payload.setdefault("id", run_id)
    _http_json(
        f"{server_url}{tmpl.format(run_id=run_id)}",
        method=method,
        payload=payload,
        token=token,
        timeout=15.0,
        workspace=str(rec.get("workspace") or ""),
    )


def sync_spool(server_url: str = DEFAULT_SERVER_URL, token: str = "") -> dict[str, Any]:
    """Replay offline-spooled records. Replayed lines are removed, so a retry never duplicates points."""
    token = token or os.environ.get("EPOCHDESK_RESEARCH_TOKEN", "")
    files = sorted(SPOOL_DIR.glob("*.jsonl")) if SPOOL_DIR.is_dir() else []
    replayed = 0
    pending: dict[str, str] = {}
    base = server_url.rstrip("/")
    for path in files:
        lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        done = 0
        try:
            i = 0
            n_lines = len(lines)
            while i < n_lines:
                rec = json.loads(lines[i])
                if rec.get("op") == "metrics":
                    # Coalesce consecutive metrics records for the same (workspace, run_id)
                    ws = str(rec.get("workspace") or "")
                    rid = str(rec.get("run_id") or path.stem)
                    merged_items = list(rec.get("items") or [])
                    j = i + 1
                    while j < n_lines and len(merged_items) < 512:
                        try:
                            nxt = json.loads(lines[j])
                        except json.JSONDecodeError:
                            break
                        if (
                            nxt.get("op") == "metrics"
                            and str(nxt.get("workspace") or "") == ws
                            and str(nxt.get("run_id") or path.stem) == rid
                        ):
                            merged_items.extend(nxt.get("items") or [])
                            j += 1
                        else:
                            break
                    _replay_spool_record(base, token, {"op": "metrics", "run_id": rid, "workspace": ws, "items": merged_items}, path.stem)
                    done = j
                    i = j
                else:
                    _replay_spool_record(base, token, rec, path.stem)
                    done = i + 1
                    i += 1
        except Exception as exc:
            pending[path.name] = f"{type(exc).__name__}: {exc}"
        replayed += done
        rest = lines[done:]
        if rest:
            path.write_text("\n".join(rest) + "\n", encoding="utf-8")
        else:
            path.unlink()
    result: dict[str, Any] = {"ok": not pending, "replayed": replayed, "files": len(files), "pending": pending}
    if pending:
        result["hint"] = f"Server unreachable at {server_url}? Start it (python research_server.py) or pass --server, then rerun sync."
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EpochDesk Research SDK CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_wrap = sub.add_parser("wrap", help="Zero-code-change wrapper for any training command")
    p_wrap.add_argument("--project", default="", help="Workspace name (default: $EPOCHDESK_RESEARCH_WORKSPACE or 'default')")
    p_wrap.add_argument("--name", default="")
    p_wrap.add_argument("--domain", default="general", choices=["general", "llm", "cv", "rl", "sys"])
    p_wrap.add_argument("--group", default="")
    p_wrap.add_argument("--idea", default="")
    p_wrap.add_argument("--server", default=DEFAULT_SERVER_URL)
    p_wrap.add_argument("command", nargs=argparse.REMAINDER)

    p_demo = sub.add_parser("demo", help="Seed 4-domain demo data into running research_server")
    p_demo.add_argument("--server", default=DEFAULT_SERVER_URL)

    p_sync = sub.add_parser("sync", help=f"Replay runs spooled offline in {SPOOL_DIR}")
    p_sync.add_argument("--server", default=DEFAULT_SERVER_URL)

    ns = parser.parse_args(argv)
    if ns.cmd == "wrap":
        cmd = list(ns.command)
        if cmd and cmd[0] == "--":
            cmd = cmd[1:]
        if not cmd:
            print("Usage: research_sdk.py wrap [options] -- <command...>", file=sys.stderr)
            return 2
        return wrap_command(
            cmd,
            project=ns.project,
            name=ns.name,
            domain=ns.domain,
            group=ns.group,
            idea_id=ns.idea,
            server_url=ns.server,
        )

    if ns.cmd == "sync":
        res = sync_spool(ns.server)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res["ok"] else 1

    if ns.cmd == "demo":
        res = seed_demo_data(ns.server)
        print(json.dumps({"ok": True, "seeded": res}, ensure_ascii=False))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
