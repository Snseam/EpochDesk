#!/usr/bin/env python3
"""
EpochDesk Local On-Demand API & ComfyUI Zero-GPU-Idle Gateway

Features:
  1. LLM API On-Demand Proxy (default http://127.0.0.1:8787):
     - OpenAI (/v1/chat/completions, /v1/models, /v1/images/generations) &
       Anthropic (/v1/messages, /v1/messages/count_tokens) compatible with SSE streaming.
     - Singleflight cold-start wake via colab_bridge.py (supports GPU fallback chain,
       queue retries, multi-account selection, and remote runtime-side Cost Guard).
  2. ComfyUI Zero-GPU-Idle On-Demand Gateway (default http://127.0.0.1:8188):
     - While sleeping, browser visits show a sleek Wake-on-Demand landing page with live
       logs and 1-click (or ?autowake=1) GPU + ComfyUI bootstrap, auto-reloading when ready.
     - Programmatic ComfyUI API requests (POST /prompt, etc.) automatically wake Colab + ComfyUI.
     - Full HTTP + WebSocket (/ws) reverse proxy to active ComfyUI backend (supports both
       authenticated Cloudflare HTTPS ingress and direct local SSH port-forward loopback).
  3. Queue-Aware Idle Auto-Release:
     - Checks ComfyUI queue (/minimax_api/comfyui/status) before releasing so active renders
       are never interrupted; once truly idle, runs colab_bridge.py stop_all (0.00 CU/h).
"""

import argparse
import base64
import html
import http.cookiejar
import json
import os
import secrets
import select
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import requests
from requests.adapters import HTTPAdapter


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
_WS_SSL_CTX: ssl.SSLContext | None = None


def _get_ws_ssl_ctx() -> ssl.SSLContext:
    global _WS_SSL_CTX
    if _WS_SSL_CTX is None:
        _WS_SSL_CTX = ssl.create_default_context()
    return _WS_SSL_CTX


def _build_pooled_session() -> requests.Session:
    sess = requests.Session()
    sess.cookies.set_policy(http.cookiejar.DefaultCookiePolicy(allowed_domains=[]))
    adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
    sess.mount("http://", adapter)
    sess.mount("https://", adapter)
    return sess


class _SessionHolder:
    def __init__(self) -> None:
        self.session = _build_pooled_session()
        self._finalizer = weakref.finalize(self, self.session.close)

    def close(self) -> None:
        self._finalizer()


class GatewayState:
    def __init__(
        self,
        *,
        python_bin: str,
        bridge_script: str,
        app_py: str,
        gpu: str = "G4",
        fallback_gpus: str = "A100,L4",
        retry_rounds: int = 2,
        idle_minutes: int = 20,
        upstream_url: str = "",
        comfy_url: str = "",
        admin_password: str = "",
        api_key: str = "",
        auto_load_model: str = "",
        session_cu_cap: float = 0.0,
        balance_floor_cu: float = 0.0,
        max_uptime_minutes: int = 0,
        account: str = "",
        comfy_port: int = 0,
    ):
        self.python_bin = python_bin
        self.bridge_script = bridge_script
        self.app_py = app_py
        self.gpu = gpu or "G4"
        self.fallback_gpus = fallback_gpus or ""
        self.retry_rounds = max(1, int(retry_rounds or 1))
        self.idle_minutes = max(0, int(idle_minutes))
        self.upstream_url = (upstream_url or "").strip().rstrip("/")
        self.comfy_url = (comfy_url or "").strip().rstrip("/")
        self.admin_password = admin_password or ""
        self.api_key = api_key or ""
        self.auto_load_model = (auto_load_model or "").strip()
        self.session_cu_cap = max(0.0, float(session_cu_cap or 0.0))
        self.balance_floor_cu = max(0.0, float(balance_floor_cu or 0.0))
        self.max_uptime_minutes = max(0, int(max_uptime_minutes or 0))
        self.account = (account or "").strip()
        self.comfy_port = max(0, int(comfy_port or 0))

        self.active_gpu = ""
        self.waking = False
        self.comfy_waking = False
        self.comfy_ready = bool(self.comfy_url)
        self.comfy_queue_running = 0
        self.comfy_queue_pending = 0
        self.last_error = ""
        self.request_count = 0
        self.last_request_ts = 0.0
        self.wake_logs: list[str] = []

        self._lock = threading.RLock()
        self._wake_lock = threading.Lock()
        self._comfy_wake_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._session_tls = threading.local()
        self._session_holders: weakref.WeakSet[_SessionHolder] = weakref.WeakSet()
        self._session_holders_lock = threading.Lock()
        self._upstream_healthy_until: float = 0.0
        self._comfy_healthy_until: float = 0.0
        self._health_ttl_sec: float = 12.0

    def _get_session(self) -> requests.Session:
        holder = getattr(self._session_tls, "holder", None)
        if holder is None:
            holder = _SessionHolder()
            self._session_tls.holder = holder
            with self._session_holders_lock:
                self._session_holders.add(holder)
        return holder.session

    def _log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] {msg}"
        print(f"GATEWAY_LOG: {line}", flush=True)
        with self._lock:
            self.wake_logs.append(line)
            if len(self.wake_logs) > 80:
                self.wake_logs = self.wake_logs[-80:]

    def _admin_headers(self, target_url: str = "") -> dict[str, str]:
        with self._lock:
            pw = self.admin_password
        if not pw:
            return {}
        tok = base64.b64encode(f"epochdesk:{pw}".encode("utf-8")).decode("ascii")
        headers = {"Authorization": f"Basic {tok}"}
        if target_url:
            parsed = urllib.parse.urlparse(target_url)
            if parsed.scheme == "https" and parsed.netloc:
                headers["Origin"] = f"https://{parsed.netloc}"
        return headers

    def _bridge_base_cmd(self) -> list[str]:
        cmd = [self.python_bin, self.bridge_script]
        with self._lock:
            acct = self.account
        if acct:
            cmd += ["--account", acct]
        return cmd

    def _note_upstream_healthy(self, expected_url: str = "") -> None:
        now = time.monotonic()
        with self._lock:
            if expected_url and self.upstream_url != expected_url:
                return
            self._upstream_healthy_until = now + self._health_ttl_sec

    def _invalidate_upstream_health(self) -> None:
        with self._lock:
            self._upstream_healthy_until = 0.0

    def _note_comfy_healthy(self, expected_url: str = "") -> None:
        now = time.monotonic()
        with self._lock:
            if expected_url and self.comfy_url != expected_url:
                return
            self._comfy_healthy_until = now + self._health_ttl_sec
            self.comfy_ready = True

    def _invalidate_comfy_health(self) -> None:
        with self._lock:
            self._comfy_healthy_until = 0.0

    def _touch_request_ts(self, *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        if ts - self.last_request_ts >= 1.0:
            with self._lock:
                self.last_request_ts = ts

    def is_upstream_healthy(self, timeout: float = 4.0, *, bypass_cache: bool = False) -> bool:
        with self._lock:
            url = self.upstream_url
            healthy_until = self._upstream_healthy_until
        if not url:
            return False
        if not bypass_cache and time.monotonic() < healthy_until:
            return True
        headers = self._admin_headers(url)
        sess = self._get_session()
        try:
            if headers:
                r = sess.get(f"{url}/minimax_api/status", headers=headers, timeout=timeout)
                if r.status_code == 200:
                    self._note_upstream_healthy(url)
                    return True
            r = sess.get(f"{url}/v1/models", timeout=timeout)
            if r.status_code in (200, 401, 403):
                self._note_upstream_healthy(url)
                return True
            self._invalidate_upstream_health()
            return False
        except Exception:
            self._invalidate_upstream_health()
            return False

    def is_comfy_healthy(self, timeout: float = 4.0, *, bypass_cache: bool = False) -> bool:
        with self._lock:
            curl = self.comfy_url
            healthy_until = self._comfy_healthy_until
        if not curl:
            return False
        if not bypass_cache and time.monotonic() < healthy_until:
            return True
        headers = self._admin_headers(curl) if curl.startswith("https://") else {}
        sess = self._get_session()
        try:
            r = sess.get(f"{curl}/system_stats", headers=headers, timeout=timeout)
            if r.status_code == 200:
                self._note_comfy_healthy(curl)
                return True
            self._invalidate_comfy_health()
        except Exception:
            self._invalidate_comfy_health()
        return False

    def update_config(self, payload: dict[str, Any]):
        with self._lock:
            if "upstream_url" in payload:
                self.upstream_url = str(payload["upstream_url"] or "").strip().rstrip("/")
                self._upstream_healthy_until = 0.0
                if self.upstream_url:
                    self.last_request_ts = max(self.last_request_ts, time.time())
            if "comfy_url" in payload:
                self.comfy_url = str(payload["comfy_url"] or "").strip().rstrip("/")
                self.comfy_ready = bool(self.comfy_url)
                self._comfy_healthy_until = 0.0
                if self.comfy_url:
                    self.last_request_ts = max(self.last_request_ts, time.time())
            if "admin_password" in payload:
                self.admin_password = str(payload["admin_password"] or "")
            if "api_key" in payload:
                self.api_key = str(payload["api_key"] or "")
            if "gpu" in payload and payload["gpu"]:
                self.gpu = str(payload["gpu"]).strip()
            if "fallback_gpus" in payload:
                self.fallback_gpus = str(payload["fallback_gpus"] or "").strip()
            if "retry_rounds" in payload:
                self.retry_rounds = max(1, int(payload["retry_rounds"] or 1))
            if "idle_minutes" in payload:
                self.idle_minutes = max(0, int(payload["idle_minutes"] or 0))
            if "auto_load_model" in payload:
                self.auto_load_model = str(payload["auto_load_model"] or "").strip()
            if "session_cu_cap" in payload:
                self.session_cu_cap = max(0.0, float(payload["session_cu_cap"] or 0.0))
            if "balance_floor_cu" in payload:
                self.balance_floor_cu = max(0.0, float(payload["balance_floor_cu"] or 0.0))
            if "max_uptime_minutes" in payload:
                self.max_uptime_minutes = max(0, int(payload["max_uptime_minutes"] or 0))
            if "account" in payload:
                self.account = str(payload["account"] or "").strip()
        self._log(
            f"Config updated: gpu={self.gpu}, fallback={self.fallback_gpus or 'none'}, "
            f"idle={self.idle_minutes}m, upstream={'set' if self.upstream_url else 'cold'}, "
            f"comfy={'set' if self.comfy_url else 'cold'}"
        )

    def ensure_backend_ready(self) -> str:
        """Return live upstream URL, performing a singleflight cold-start wake if needed."""
        if self.is_upstream_healthy(timeout=3.5):
            with self._lock:
                self.last_request_ts = time.time()
                return self.upstream_url

        with self._wake_lock:
            if self.is_upstream_healthy(timeout=3.5):
                with self._lock:
                    self.last_request_ts = time.time()
                    return self.upstream_url

            with self._lock:
                self.waking = True
                self.last_error = ""
                gpu = self.gpu
                fallback = self.fallback_gpus
                rounds = self.retry_rounds
                idle_min = self.idle_minutes
                api_key = self.api_key
                auto_model = self.auto_load_model
                cu_cap = self.session_cu_cap
                bal_floor = self.balance_floor_cu
                max_up = self.max_uptime_minutes

            password = secrets.token_urlsafe(36)
            self._log(f"Cold-start triggered! Waking Colab GPU ({gpu}, fallback={fallback or 'none'}, rounds={rounds})...")

            cmd = self._bridge_base_cmd() + [
                "wake",
                "--gpu",
                gpu,
                "--fallback-gpus",
                fallback,
                "--retry-rounds",
                str(rounds),
                "--session-cu-cap",
                str(cu_cap),
                "--balance-floor-cu",
                str(bal_floor),
                "--max-uptime-minutes",
                str(max_up),
                "--app-py",
                self.app_py,
            ]
            env = os.environ.copy()
            env["EPOCHDESK_ADMIN_PASSWORD"] = password
            env["EPOCHDESK_IDLE_TIMEOUT_MINUTES"] = str(idle_min)
            env["EPOCHDESK_COST_GUARD_ENABLED"] = "1" if (cu_cap > 0 or bal_floor > 0 or max_up > 0) else "0"
            env["EPOCHDESK_SESSION_CU_CAP"] = str(cu_cap)
            env["EPOCHDESK_BALANCE_FLOOR_CU"] = str(bal_floor)
            env["EPOCHDESK_MAX_UPTIME_MINUTES"] = str(max_up)

            new_url = ""
            actual_gpu = gpu
            err_msg = ""

            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                    env=env,
                )
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    if line.startswith("WAKE_GPU:"):
                        actual_gpu = line.split(":", 1)[1].strip()
                    elif line.startswith("WAKE_URL:"):
                        new_url = line.split(":", 1)[1].strip().rstrip("/")
                    elif line.startswith("WAKE_ERROR:"):
                        err_msg = line.split(":", 1)[1].strip()
                        self._log(f"Wake error: {err_msg}")
                    elif line.startswith("WAKE_LOG:"):
                        self._log(line.split(":", 1)[1].strip())
                proc.wait(timeout=600)

                if not new_url:
                    raise RuntimeError(err_msg or "Colab wake completed without returning a public URL.")

                with self._lock:
                    self.upstream_url = new_url
                    self.admin_password = password
                    self.active_gpu = actual_gpu
                    self.last_request_ts = time.time()

                self._log(f"Colab backend online ({actual_gpu}): {new_url}")
                self._post_wake_bootstrap(new_url, password, api_key, auto_model)
                return new_url
            except Exception as e:
                with self._lock:
                    self.last_error = str(e)
                self._log(f"Cold-start failed: {e}")
                raise
            finally:
                with self._lock:
                    self.waking = False

    def ensure_comfy_ready(self) -> str:
        """Ensure Colab GPU + remote ComfyUI are both awake and return live ComfyUI URL."""
        if self.is_comfy_healthy(timeout=3.0):
            with self._lock:
                self.last_request_ts = time.time()
                return self.comfy_url

        with self._comfy_wake_lock:
            if self.is_comfy_healthy(timeout=3.0):
                with self._lock:
                    self.last_request_ts = time.time()
                    return self.comfy_url

            with self._lock:
                self.comfy_waking = True
                self.last_error = ""

            try:
                base_url = self.ensure_backend_ready()
                headers = self._admin_headers(base_url)
                headers["Content-Type"] = "application/json"

                # Check if ComfyUI is already running on the woken Colab VM
                sess = self._get_session()
                comfy_url = ""
                try:
                    st_r = sess.get(f"{base_url}/minimax_api/comfyui/status", headers=headers, timeout=8)
                    if st_r.status_code == 200:
                        cinfo = st_r.json().get("comfyui") or {}
                        if cinfo.get("is_running") and cinfo.get("public_url"):
                            comfy_url = str(cinfo["public_url"]).strip().rstrip("/")
                except Exception:
                    pass

                if not comfy_url:
                    self._log("ComfyUI on-demand wake: requesting remote ComfyUI start...")
                    sess.post(
                        f"{base_url}/minimax_api/comfyui/start",
                        headers=headers,
                        json={"unload_existing": False, "force_restart": False},
                        timeout=15,
                    )
                    deadline = time.time() + 420.0
                    while time.time() < deadline and not self._stop_event.is_set():
                        try:
                            sr = sess.get(f"{base_url}/minimax_api/comfyui/status", headers=headers, timeout=8)
                            if sr.status_code == 200:
                                cinfo = sr.json().get("comfyui") or {}
                                status_msg = str(cinfo.get("message") or "").strip()
                                if status_msg:
                                    self._log(f"ComfyUI: {status_msg}")
                                if cinfo.get("is_running") and cinfo.get("public_url"):
                                    comfy_url = str(cinfo["public_url"]).strip().rstrip("/")
                                    break
                                if not cinfo.get("is_starting") and cinfo.get("error"):
                                    raise RuntimeError(str(cinfo["error"]))
                        except RuntimeError:
                            raise
                        except Exception:
                            pass
                        time.sleep(3.0)

                if not comfy_url:
                    raise RuntimeError("ComfyUI cold-start timed out before a reachable URL was reported.")

                with self._lock:
                    self.comfy_url = comfy_url
                    self.comfy_ready = True
                    self.last_request_ts = time.time()
                self._note_comfy_healthy(comfy_url)
                self._log(f"ComfyUI online and proxied: {comfy_url}")
                return comfy_url
            except Exception as e:
                with self._lock:
                    self.last_error = str(e)
                    self.comfy_ready = False
                self._log(f"ComfyUI wake failed: {e}")
                raise
            finally:
                with self._lock:
                    self.comfy_waking = False

    def trigger_comfy_wake_async(self):
        with self._lock:
            if self.comfy_waking or self.waking or self.comfy_ready:
                return
        threading.Thread(target=self._bg_wake_comfy, name="comfy-on-demand-wake", daemon=True).start()

    def _bg_wake_comfy(self):
        try:
            self.ensure_comfy_ready()
        except Exception:
            pass

    def _post_wake_bootstrap(self, base_url: str, password: str, api_key: str, auto_model: str):
        tok = base64.b64encode(f"epochdesk:{password}".encode("utf-8")).decode("ascii")
        headers = {"Authorization": f"Basic {tok}", "Content-Type": "application/json"}
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme == "https" and parsed.netloc:
            headers["Origin"] = f"https://{parsed.netloc}"

        sess = self._get_session()
        for _ in range(15):
            try:
                r = sess.get(f"{base_url}/minimax_api/status", headers=headers, timeout=5)
                if r.status_code == 200:
                    self._note_upstream_healthy(base_url)
                    break
            except Exception:
                pass
            time.sleep(2.0)

        if api_key:
            try:
                sess.post(
                    f"{base_url}/minimax_api/config_api_key",
                    headers=headers,
                    json={"api_key": api_key, "initialize_only": False},
                    timeout=10,
                )
                self._log("Synced API key to freshly woken Colab gateway.")
            except Exception as e:
                self._log(f"Warning: failed to sync API key: {e}")

        if auto_model:
            try:
                self._log(f"Requesting remote auto-load for model: {auto_model}...")
                sess.post(
                    f"{base_url}/minimax_api/load_model",
                    headers=headers,
                    json={"model_id": auto_model},
                    timeout=15,
                )
                deadline = time.time() + 180
                while time.time() < deadline:
                    st = sess.get(f"{base_url}/minimax_api/status", headers=headers, timeout=6).json()
                    loaded = st.get("loaded_model_ids") or []
                    if auto_model in loaded:
                        self._log(f"Model {auto_model} is loaded in VRAM and ready.")
                        break
                    if not st.get("is_loading_vram") and not st.get("is_downloading"):
                        break
                    time.sleep(3.0)
            except Exception as e:
                self._log(f"Warning: auto-load model check ended with: {e}")

    def _check_comfy_queue_busy(self) -> bool:
        with self._lock:
            base_url = self.upstream_url
            curl = self.comfy_url
        sess = self._get_session()
        if base_url:
            try:
                r = sess.get(
                    f"{base_url}/minimax_api/comfyui/status",
                    headers=self._admin_headers(base_url),
                    timeout=5,
                )
                if r.status_code == 200:
                    cinfo = r.json().get("comfyui") or {}
                    qr = int(cinfo.get("queue_running") or 0)
                    qp = int(cinfo.get("queue_pending") or 0)
                    with self._lock:
                        self.comfy_queue_running = qr
                        self.comfy_queue_pending = qp
                    if qr > 0 or qp > 0 or cinfo.get("is_starting") or cinfo.get("is_downloading_weight"):
                        return True
            except Exception:
                pass
        if curl:
            try:
                hdrs = self._admin_headers(curl) if curl.startswith("https://") else {}
                r = sess.get(f"{curl}/queue", headers=hdrs, timeout=4)
                if r.status_code == 200:
                    qdata = r.json()
                    qr = len(qdata.get("queue_running") or [])
                    qp = len(qdata.get("queue_pending") or [])
                    with self._lock:
                        self.comfy_queue_running = qr
                        self.comfy_queue_pending = qp
                    if qr > 0 or qp > 0:
                        return True
            except Exception:
                pass
        return False

    def release_backend(self, reason: str = "manual") -> dict[str, Any]:
        self._log(f"Releasing all Colab VMs (reason={reason})...")
        cmd = self._bridge_base_cmd() + ["stop_all"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            out = (proc.stdout or "").strip()
            with self._lock:
                self.upstream_url = ""
                self.comfy_url = ""
                self.comfy_ready = False
                self._upstream_healthy_until = 0.0
                self._comfy_healthy_until = 0.0
                self.comfy_queue_running = 0
                self.comfy_queue_pending = 0
                self.active_gpu = ""
                self.last_request_ts = 0.0
            try:
                parsed = json.loads(out.splitlines()[-1]) if out else {"ok": proc.returncode == 0}
            except Exception:
                parsed = {"ok": proc.returncode == 0, "raw": out}
            self._log(f"Release complete: {parsed.get('message', parsed)}")
            return parsed
        except Exception as e:
            self._log(f"Release failed: {e}")
            return {"ok": False, "error": str(e)}

    def start_idle_watchdog(self):
        def _loop():
            while not self._stop_event.wait(15.0):
                with self._lock:
                    idle_min = self.idle_minutes
                    url = self.upstream_url or self.comfy_url
                    last_ts = self.last_request_ts
                    waking = self.waking or self.comfy_waking
                if idle_min <= 0 or not url or waking or last_ts <= 0:
                    continue
                idle_sec = time.time() - last_ts
                if idle_sec >= idle_min * 60:
                    if self._check_comfy_queue_busy():
                        with self._lock:
                            self.last_request_ts = time.time()
                        self._log("ComfyUI queue is still active; deferring idle auto-release.")
                        continue
                    self.release_backend(reason=f"idle_{idle_min}m")

        t = threading.Thread(target=_loop, name="gateway-idle-watchdog", daemon=True)
        t.start()

    def stop(self):
        self._stop_event.set()
        with self._session_holders_lock:
            holders = list(self._session_holders)
        for holder in holders:
            try:
                holder.close()
            except Exception:
                pass

    def status_dict(self) -> dict[str, Any]:
        with self._lock:
            idle_sec = int(max(0, time.time() - self.last_request_ts)) if self.last_request_ts > 0 else 0
            return {
                "ok": True,
                "running": True,
                "waking": self.waking,
                "comfy_waking": self.comfy_waking,
                "comfy_ready": self.comfy_ready and bool(self.comfy_url),
                "comfy_port": self.comfy_port,
                "comfy_url": self.comfy_url,
                "comfy_queue_running": self.comfy_queue_running,
                "comfy_queue_pending": self.comfy_queue_pending,
                "upstream_url": self.upstream_url,
                "active_gpu": self.active_gpu,
                "gpu": self.gpu,
                "fallback_gpus": self.fallback_gpus,
                "retry_rounds": self.retry_rounds,
                "idle_minutes": self.idle_minutes,
                "idle_seconds": idle_sec,
                "session_cu_cap": self.session_cu_cap,
                "balance_floor_cu": self.balance_floor_cu,
                "request_count": self.request_count,
                "auto_load_model": self.auto_load_model,
                "account": self.account,
                "last_error": self.last_error,
                "recent_logs": self.wake_logs[-12:],
            }


def render_comfy_wake_page(state: GatewayState) -> bytes:
    st = state.status_dict()
    gpu = html.escape(st["gpu"])
    fallback = html.escape(st["fallback_gpus"] or "None")
    idle_m = int(st["idle_minutes"])
    logs = "\n".join(html.escape(l) for l in st["recent_logs"]) or "等待唤醒指令..."
    err_html = (
        f'<div class="err">⚠️ {html.escape(st["last_error"])}</div>'
        if st["last_error"]
        else ""
    )
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>EpochDesk ComfyUI · Zero-GPU-Idle Gateway</title>
<style>
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'SF Pro Display',sans-serif; background:#0d1117; color:#e6edf3; display:flex; min-height:100vh; align-items:center; justify-content:center; }}
  .card {{ width:min(680px,92vw); background:#161b22; border:1px solid #30363d; border-radius:16px; padding:28px; box-shadow:0 20px 60px rgba(0,0,0,.45); }}
  h1 {{ margin:0 0 8px; font-size:22px; display:flex; align-items:center; gap:10px; }}
  .sub {{ color:#8b949e; font-size:13px; margin-bottom:20px; line-height:1.6; }}
  .pills {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:18px; }}
  .pill {{ background:#21262d; border:1px solid #30363d; border-radius:999px; padding:5px 12px; font-size:12px; color:#c9d1d9; }}
  .actions {{ display:flex; gap:10px; margin-bottom:16px; }}
  button {{ background:#238636; color:#fff; border:none; border-radius:10px; padding:10px 18px; font-size:14px; font-weight:600; cursor:pointer; }}
  button:hover {{ background:#2ea043; }}
  button:disabled {{ opacity:.55; cursor:wait; }}
  .err {{ background:rgba(248,81,73,.14); border:1px solid rgba(248,81,73,.4); color:#ffa198; padding:10px 12px; border-radius:8px; font-size:12.5px; margin-bottom:14px; }}
  pre {{ background:#0b0f14; border:1px solid #21262d; border-radius:10px; padding:12px; font-size:12px; color:#9ecbff; max-height:240px; overflow:auto; white-space:pre-wrap; margin:0; }}
</style>
</head>
<body>
<div class="card">
  <h1>⚡ EpochDesk ComfyUI 按需冷启动网关</h1>
  <div class="sub">Zero-GPU-Idle 模式：当前未占用任何 Colab GPU（<b>0.00 CU/h</b>）。点击下方按钮自动唤醒云端 GPU 并启动 ComfyUI，就绪后页面会自动跳转进入完整节点画布，队列空闲 <b>{idle_m} 分钟</b>后自动释放。</div>
  <div class="pills">
    <span class="pill">首选机型: {gpu}</span>
    <span class="pill">回退链: {fallback}</span>
    <span class="pill" id="statePill">状态: 休眠省额度中</span>
  </div>
  {err_html}
  <div class="actions">
    <button id="wakeBtn" onclick="triggerWake()">⚡ 立即唤醒 GPU &amp; 启动 ComfyUI</button>
  </div>
  <pre id="logBox">{logs}</pre>
</div>
<script>
async function triggerWake() {{
  const btn = document.getElementById('wakeBtn');
  btn.disabled = true;
  btn.textContent = '⏳ 正在唤醒 Colab GPU 并部署 ComfyUI...';
  await fetch('/comfy_gateway/wake', {{ method: 'POST' }});
}}
async function poll() {{
  try {{
    const r = await fetch('/comfy_gateway/status');
    const d = await r.json();
    const pill = document.getElementById('statePill');
    const btn = document.getElementById('wakeBtn');
    if (d.recent_logs && d.recent_logs.length) {{
      document.getElementById('logBox').textContent = d.recent_logs.join('\\n');
    }}
    if (d.comfy_ready) {{
      pill.textContent = '状态: ✅ ComfyUI 已就绪，正在进入画布...';
      window.location.replace('/');
      return;
    }} else if (d.comfy_waking || d.waking) {{
      pill.textContent = '状态: 🚀 正在唤醒与启动中...';
      btn.disabled = true;
      btn.textContent = '⏳ 正在唤醒 Colab GPU 并部署 ComfyUI...';
    }} else {{
      pill.textContent = '状态: 💤 休眠省额度中 (0.00 CU/h)';
      btn.disabled = false;
      btn.textContent = '⚡ 立即唤醒 GPU & 启动 ComfyUI';
    }}
  }} catch (e) {{}}
  setTimeout(poll, 2000);
}}
if (new URLSearchParams(window.location.search).get('autowake') === '1') {{
  triggerWake();
}}
poll();
</script>
</body>
</html>"""
    return page.encode("utf-8")


def _relay_websocket_upgrade(handler: BaseHTTPRequestHandler, target_base: str, state: GatewayState):
    """Bidirectional TCP/TLS WebSocket upgrade tunnel to upstream ComfyUI server."""
    parsed = urllib.parse.urlparse(target_base)
    use_tls = parsed.scheme == "https"
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if use_tls else 80)
    base_path = parsed.path.rstrip("/")
    req_path = f"{base_path}{handler.path}"

    raw_sock = socket.create_connection((host, port), timeout=15)
    try:
        raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except OSError:
        pass
    if use_tls:
        up_sock = _get_ws_ssl_ctx().wrap_socket(raw_sock, server_hostname=host)
    else:
        up_sock = raw_sock

    try:
        hdr_lines = [f"GET {req_path} HTTP/1.1", f"Host: {parsed.netloc}"]
        if use_tls:
            hdr_lines.append(f"Origin: https://{parsed.netloc}")
            auth_hdrs = state._admin_headers(target_base)
            if "Authorization" in auth_hdrs:
                hdr_lines.append(f"Authorization: {auth_hdrs['Authorization']}")
        skip = {"host", "origin", "authorization", "sec-fetch-site"}
        for k, v in handler.headers.items():
            if k.lower() in skip:
                continue
            hdr_lines.append(f"{k}: {v}")
        hdr_lines.append("\r\n")
        up_sock.sendall("\r\n".join(hdr_lines).encode("utf-8"))

        client_sock = handler.connection
        sockets = [client_sock, up_sock]
        while True:
            rlist, _, xlist = select.select(sockets, [], sockets, 30.0)
            if xlist:
                break
            if not rlist:
                continue
            for s in rlist:
                try:
                    data = s.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    return
                dst = up_sock if s is client_sock else client_sock
                dst.sendall(data)
                state._touch_request_ts()
    finally:
        try:
            up_sock.close()
        except Exception:
            pass


def make_handler(state: GatewayState):
    class ProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, format, *args):
            pass

        def _send_json(self, code: int, data: dict[str, Any]):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, x-api-key, anthropic-version")
            self.end_headers()

        def do_GET(self):
            if self.path in ("/health", "/gateway/status", "/comfy_gateway/status"):
                self._send_json(200, state.status_dict())
                return
            self._proxy_request("GET")

        def do_POST(self):
            if self.path == "/gateway/config":
                try:
                    payload = json.loads(self._read_body().decode("utf-8") or "{}")
                    state.update_config(payload)
                    self._send_json(200, state.status_dict())
                except Exception as e:
                    self._send_json(400, {"ok": False, "error": str(e)})
                return
            if self.path == "/gateway/release":
                res = state.release_backend(reason="api_request")
                self._send_json(200, res)
                return
            if self.path == "/comfy_gateway/wake":
                state.trigger_comfy_wake_async()
                self._send_json(202, state.status_dict())
                return
            self._proxy_request("POST")

        def _proxy_request(self, method: str):
            body = self._read_body()
            try:
                base_url = state.ensure_backend_ready()
            except Exception as e:
                self._send_json(
                    503,
                    {
                        "error": {
                            "message": f"EpochDesk on-demand wake failed: {e}",
                            "type": "colab_wake_error",
                        }
                    },
                )
                return

            with state._lock:
                state.request_count += 1
                state.last_request_ts = time.time()
                configured_key = state.api_key

            forward_headers: dict[str, str] = {}
            for key in ("Content-Type", "Accept", "Authorization", "x-api-key", "anthropic-version", "anthropic-beta"):
                val = self.headers.get(key)
                if val:
                    forward_headers[key] = val

            if configured_key and "Authorization" not in forward_headers and "x-api-key" not in forward_headers:
                if "/messages" in self.path:
                    forward_headers["x-api-key"] = configured_key
                else:
                    forward_headers["Authorization"] = f"Bearer {configured_key}"

            target_url = f"{base_url}{self.path}"
            headers_sent = False
            try:
                with state._get_session().request(
                    method=method,
                    url=target_url,
                    headers=forward_headers,
                    data=body if method != "GET" else None,
                    stream=True,
                    timeout=(30, 600),
                ) as resp:
                    if resp.status_code < 500:
                        state._note_upstream_healthy(base_url)
                    elif resp.status_code in (502, 503, 504, 530):
                        state._invalidate_upstream_health()
                    ctype = resp.headers.get("Content-Type", "application/json")
                    is_stream = "text/event-stream" in ctype.lower() or resp.headers.get("Transfer-Encoding", "").lower() == "chunked"
                    if is_stream:
                        self.close_connection = True
                        headers_sent = True
                        self.send_response(resp.status_code)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Cache-Control", "no-cache")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        stream_chunk = None if getattr(resp.raw, "chunked", False) else 1024
                        for chunk in resp.iter_content(chunk_size=stream_chunk):
                            if chunk:
                                try:
                                    self.wfile.write(chunk)
                                    self.wfile.flush()
                                except (BrokenPipeError, ConnectionResetError):
                                    self.close_connection = True
                                    return
                                state._touch_request_ts()
                    else:
                        clen = resp.headers.get("Content-Length")
                        if clen and clen.isdigit() and not resp.headers.get("Content-Encoding"):
                            expected_len = int(clen)
                            bytes_sent = 0
                            headers_sent = True
                            self.send_response(resp.status_code)
                            self.send_header("Content-Type", ctype)
                            self.send_header("Access-Control-Allow-Origin", "*")
                            self.send_header("Content-Length", clen)
                            self.end_headers()
                            for chunk in resp.iter_content(chunk_size=65536):
                                if chunk:
                                    try:
                                        self.wfile.write(chunk)
                                    except (BrokenPipeError, ConnectionResetError):
                                        self.close_connection = True
                                        return
                                    bytes_sent += len(chunk)
                            if bytes_sent != expected_len:
                                self.close_connection = True
                        else:
                            content = resp.content
                            headers_sent = True
                            self.send_response(resp.status_code)
                            self.send_header("Content-Type", ctype)
                            self.send_header("Access-Control-Allow-Origin", "*")
                            self.send_header("Content-Length", str(len(content)))
                            self.end_headers()
                            try:
                                self.wfile.write(content)
                            except (BrokenPipeError, ConnectionResetError):
                                self.close_connection = True
                                return
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return
            except Exception as e:
                state._invalidate_upstream_health()
                if headers_sent:
                    self.close_connection = True
                    return
                self._send_json(
                    502,
                    {
                        "error": {
                            "message": f"Upstream Colab proxy error: {e}",
                            "type": "upstream_proxy_error",
                        }
                    },
                )

    return ProxyHandler


def make_comfy_handler(state: GatewayState):
    class ComfyProxyHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        disable_nagle_algorithm = True

        def log_message(self, format, *args):
            pass

        def _send_json(self, code: int, data: dict[str, Any]):
            body = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> bytes:
            length = int(self.headers.get("Content-Length", "0") or "0")
            return self.rfile.read(length) if length > 0 else b""

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "*")
            self.end_headers()

        def do_GET(self):
            if self.path in ("/comfy_gateway/status", "/gateway/status", "/health"):
                self._send_json(200, state.status_dict())
                return
            if self.headers.get("Upgrade", "").lower() == "websocket":
                with state._lock:
                    target = state.comfy_url
                if not target:
                    self.send_response(503)
                    self.end_headers()
                    return
                _relay_websocket_upgrade(self, target, state)
                return
            self._handle_comfy_http("GET")

        def do_POST(self):
            if self.path == "/comfy_gateway/wake":
                state.trigger_comfy_wake_async()
                self._send_json(202, state.status_dict())
                return
            if self.path == "/gateway/release":
                res = state.release_backend(reason="comfy_gateway_api")
                self._send_json(200, res)
                return
            self._handle_comfy_http("POST")

        def do_PUT(self):
            self._handle_comfy_http("PUT")

        def do_DELETE(self):
            self._handle_comfy_http("DELETE")

        def _handle_comfy_http(self, method: str):
            body = self._read_body()
            parsed_req = urllib.parse.urlparse(self.path)
            is_browser_landing = (
                method == "GET"
                and parsed_req.path in ("/", "/index.html")
                and "application/json" not in (self.headers.get("Accept") or "").lower()
            )

            with state._lock:
                cur_comfy = state.comfy_url
                ready = state.comfy_ready and bool(cur_comfy)

            if not ready or not state.is_comfy_healthy(timeout=2.5):
                if is_browser_landing:
                    if urllib.parse.parse_qs(parsed_req.query).get("autowake") == ["1"]:
                        state.trigger_comfy_wake_async()
                    page = render_comfy_wake_page(state)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(page)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(page)
                    return
                try:
                    cur_comfy = state.ensure_comfy_ready()
                except Exception as e:
                    self._send_json(503, {"ok": False, "error": f"ComfyUI cold-start failed: {e}"})
                    return

            with state._lock:
                state.request_count += 1
                state.last_request_ts = time.time()

            fwd_headers: dict[str, str] = {}
            for key in ("Content-Type", "Accept", "Accept-Language", "User-Agent"):
                val = self.headers.get(key)
                if val:
                    fwd_headers[key] = val
            if cur_comfy.startswith("https://"):
                fwd_headers.update(state._admin_headers(cur_comfy))

            target_url = f"{cur_comfy}{self.path}"
            headers_sent = False
            try:
                with state._get_session().request(
                    method=method,
                    url=target_url,
                    headers=fwd_headers,
                    data=body if method not in ("GET", "HEAD") else None,
                    stream=True,
                    timeout=(20, 600),
                ) as resp:
                    if resp.status_code < 500:
                        state._note_comfy_healthy(cur_comfy)
                    elif resp.status_code in (502, 503, 504, 530):
                        state._invalidate_comfy_health()
                    clen = resp.headers.get("Content-Length")
                    if clen and clen.isdigit() and not resp.headers.get("Content-Encoding"):
                        expected_len = int(clen)
                        bytes_sent = 0
                        headers_sent = True
                        self.send_response(resp.status_code)
                        for hk in ("Content-Type", "Content-Disposition", "Cache-Control"):
                            hv = resp.headers.get(hk)
                            if hv:
                                self.send_header(hk, hv)
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Content-Length", clen)
                        self.end_headers()
                        for chunk in resp.iter_content(chunk_size=65536):
                            if chunk:
                                try:
                                    self.wfile.write(chunk)
                                except (BrokenPipeError, ConnectionResetError):
                                    self.close_connection = True
                                    return
                                bytes_sent += len(chunk)
                        if bytes_sent != expected_len:
                            self.close_connection = True
                    else:
                        content = resp.content
                        headers_sent = True
                        self.send_response(resp.status_code)
                        for hk in ("Content-Type", "Content-Disposition", "Cache-Control"):
                            hv = resp.headers.get(hk)
                            if hv:
                                self.send_header(hk, hv)
                        self.send_header("Access-Control-Allow-Origin", "*")
                        self.send_header("Content-Length", str(len(content)))
                        self.end_headers()
                        try:
                            self.wfile.write(content)
                        except (BrokenPipeError, ConnectionResetError):
                            self.close_connection = True
                            return
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return
            except Exception as e:
                state._invalidate_comfy_health()
                if headers_sent:
                    self.close_connection = True
                    return
                self._send_json(502, {"ok": False, "error": f"ComfyUI upstream proxy error: {e}"})

    return ComfyProxyHandler


def main(argv=None):
    parser = argparse.ArgumentParser(description="EpochDesk Local On-Demand API & ComfyUI Gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--comfy-port", type=int, default=8188, help="Local ComfyUI Zero-GPU-Idle gateway port (0 to disable)")
    parser.add_argument("--gpu", default="G4")
    parser.add_argument("--fallback-gpus", default="A100,L4")
    parser.add_argument("--retry-rounds", type=int, default=2)
    parser.add_argument("--idle-minutes", type=int, default=20)
    parser.add_argument("--session-cu-cap", type=float, default=0.0)
    parser.add_argument("--balance-floor-cu", type=float, default=0.0)
    parser.add_argument("--max-uptime-minutes", type=int, default=0)
    parser.add_argument("--account", default=os.environ.get("EPOCHDESK_ACCOUNT", ""))
    parser.add_argument("--upstream-url", default="")
    parser.add_argument("--comfy-url", default="")
    parser.add_argument("--admin-password", default=os.environ.get("EPOCHDESK_ADMIN_PASSWORD", ""))
    parser.add_argument("--api-key", default=os.environ.get("EPOCHDESK_API_KEY", ""))
    parser.add_argument("--auto-load-model", default="")
    parser.add_argument("--bridge-script", default=os.path.join(SCRIPT_DIR, "colab_bridge.py"))
    parser.add_argument("--app-py", default=os.path.join(SCRIPT_DIR, "app.py"))
    args = parser.parse_args(argv)

    gw = GatewayState(
        python_bin=sys.executable,
        bridge_script=args.bridge_script,
        app_py=args.app_py,
        gpu=args.gpu,
        fallback_gpus=args.fallback_gpus,
        retry_rounds=args.retry_rounds,
        idle_minutes=args.idle_minutes,
        upstream_url=args.upstream_url,
        comfy_url=args.comfy_url,
        admin_password=args.admin_password,
        api_key=args.api_key,
        auto_load_model=args.auto_load_model,
        session_cu_cap=args.session_cu_cap,
        balance_floor_cu=args.balance_floor_cu,
        max_uptime_minutes=args.max_uptime_minutes,
        account=args.account,
        comfy_port=args.comfy_port,
    )
    gw.start_idle_watchdog()

    server = ThreadingHTTPServer((args.host, args.port), make_handler(gw))
    server.daemon_threads = True

    comfy_server = None
    if args.comfy_port and args.comfy_port > 0 and args.comfy_port != args.port:
        try:
            comfy_server = ThreadingHTTPServer((args.host, args.comfy_port), make_comfy_handler(gw))
            comfy_server.daemon_threads = True
            threading.Thread(target=comfy_server.serve_forever, name="comfy-gateway-server", daemon=True).start()
            gw._log(f"ComfyUI Zero-GPU-Idle gateway listening at http://{args.host}:{args.comfy_port}")
        except OSError as e:
            gw.comfy_port = 0
            gw._log(f"Warning: could not bind ComfyUI gateway port {args.comfy_port}: {e}")

    def _shutdown(_signum, _frame):
        gw.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()
        if comfy_server is not None:
            threading.Thread(target=comfy_server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    comfy_tag = f", comfy=http://{args.host}:{gw.comfy_port}" if gw.comfy_port else ""
    print(
        f"GATEWAY_READY: http://{args.host}:{args.port} "
        f"(gpu={gw.gpu}, fallback={gw.fallback_gpus or 'none'}, idle={gw.idle_minutes}m{comfy_tag})",
        flush=True,
    )
    try:
        server.serve_forever()
    finally:
        gw.stop()
        server.server_close()
        if comfy_server is not None:
            comfy_server.server_close()


if __name__ == "__main__":
    main()
