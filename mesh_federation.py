"""
EpochDesk Distributed Federation Control Plane (`mesh_federation.py`)

Implements Layer 2 of RFC-001 (Owner-Authoritative Multi-Device Federation):
  - Atomic 0600 configuration, peer registry, state cache & local secrets store
  - One-time pairing codes (in-memory 5-min TTL, single-use) & QR/URI payloads
  - Per-peer 256-bit bearer tokens (stored as SHA-256 hashes only) + browser session cookies
  - Strict allowlist privacy redaction before any telemetry leaves the owner node
  - Multi-peer SSE snapshot publisher with instant per-peer disconnect on revocation
  - Resilient remote node subscriber with `online -> degraded -> stale -> offline/revoked`
    state machine, exponential backoff, and dynamic EasyTier DHCP IP resolution
  - Federated aggregator combining local + remote Colab, SSH, LiveProbe & alert streams
"""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import hmac
import http.client
import json
import os
import queue
import re
import secrets
import socket
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

import mesh_transport

MESH_PROTOCOL_VERSION = 1
DEFAULT_GATEWAY_PORT = 8792
DEFAULT_PAIR_TTL_SEC = 300
DEFAULT_SESSION_TTL_SEC = 7 * 86400
VALID_ROLES = ("viewer", "operator", "admin")
PHASE1_ENABLED_ROLES = frozenset({"viewer"})
VIEWER_SCOPES = ["colab:read", "ssh:read", "probe:read", "alerts:read", "research:read"]


def _iso_utc(ts: float | None = None) -> str:
    val = time.time() if ts is None else float(ts)
    if val <= 0:
        return ""
    return datetime.fromtimestamp(val, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_hex(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        os.write(fd, data)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.replace(tmp_name, path)
        with contextlib.suppress(OSError):
            os.chmod(path, mode)
    finally:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def mask_email_address(email: str) -> str:
    raw = str(email or "").strip()
    if not raw or "@" not in raw:
        return raw
    local, domain = raw.split("@", 1)
    local_prefix = local[:2] if len(local) >= 2 else local[:1]
    dom_parts = domain.split(".")
    if len(dom_parts) >= 2:
        dom_masked = f"{dom_parts[0][:1]}***.{dom_parts[-1]}"
    else:
        dom_masked = f"{domain[:1]}***"
    return f"{local_prefix}***@{dom_masked}"


def mask_hostname_value(hostname: str, alias: str = "") -> str:
    raw = str(hostname or "").strip()
    if not raw:
        return ""
    digest = hashlib.sha256(f"{alias}:{raw}".encode()).hexdigest()[:4]
    return f"ssh-host#{digest}"


def _scrub_home_path(text: str) -> str:
    if not text:
        return ""
    home = str(Path.home())
    if home and home in text:
        text = text.replace(home, "~")
    return re.sub(r"/(?:Users|home)/[^/\s]+", "~", text)


# ---------------------------------------------------------------------------
# Strict Allowlist Privacy Redaction (No Secrets Ever Leave Owner Node)
# ---------------------------------------------------------------------------


def redact_colab_snapshot(snap: dict[str, Any] | None, privacy: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(snap, dict) or not privacy.get("share_colab", True):
        return None
    mask_email = bool(privacy.get("mask_colab_email", True))
    raw_email = str(snap.get("email") or "")
    email = mask_email_address(raw_email) if (mask_email and raw_email) else raw_email

    sessions: list[dict[str, Any]] = []
    for sess in snap.get("sessions") or []:
        if not isinstance(sess, dict):
            continue
        sessions.append(
            {
                "endpoint": str(sess.get("endpoint") or "")[:16],
                "accelerator": str(sess.get("accelerator") or ""),
                "variant": str(sess.get("variant") or ""),
                "shape": str(sess.get("shape") or ""),
                "runtime_label": str(sess.get("runtime_label") or ""),
            }
        )

    gpus = _redact_gpu_list(snap.get("gpus"))
    return {
        "ok": bool(snap.get("ok")),
        "logged_in": bool(snap.get("logged_in")),
        "email": email or None,
        "paid_balance": snap.get("paid_balance"),
        "burn_rate_hourly": snap.get("burn_rate_hourly"),
        "active_assignments": snap.get("active_assignments"),
        "eligible_gpus": list(snap.get("eligible_gpus") or []),
        "eligible_tpus": list(snap.get("eligible_tpus") or []),
        "sessions": sessions,
        "gpus": gpus,
        "disk_free_gb": snap.get("disk_free_gb"),
        "disk_total_gb": snap.get("disk_total_gb"),
        "idle_seconds": snap.get("idle_seconds"),
        "polled_at": snap.get("polled_at"),
        "error": _scrub_home_path(str(snap.get("error") or "")) or None,
    }


def _redact_gpu_list(gpus: Any) -> list[dict[str, Any]]:
    if not isinstance(gpus, list):
        return []
    out: list[dict[str, Any]] = []
    for g in gpus:
        if not isinstance(g, dict):
            continue
        procs: list[dict[str, Any]] = []
        for p in g.get("processes") or []:
            if not isinstance(p, dict):
                continue
            procs.append(
                {
                    "pid": p.get("pid"),
                    "user": str(p.get("user") or ""),
                    "name": str(p.get("name") or p.get("process_name") or ""),
                    "vram_mb": p.get("vram_mb") if "vram_mb" in p else p.get("used_memory_mb"),
                }
            )
        out.append(
            {
                "index": g.get("index"),
                "name": str(g.get("name") or ""),
                "util_pct": g.get("util_pct"),
                "vram_used_mb": g.get("vram_used_mb"),
                "vram_total_mb": g.get("vram_total_mb"),
                "temp_c": g.get("temp_c"),
                "power_w": g.get("power_w"),
                "power_limit_w": g.get("power_limit_w"),
                "processes": procs,
            }
        )
    return out


def redact_ssh_snapshots(snaps: Any, privacy: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(snaps, list) or not privacy.get("share_ssh", True):
        return []
    mask_host = bool(privacy.get("mask_ssh_hostname_ip", False))
    out: list[dict[str, Any]] = []
    for item in snaps:
        if not isinstance(item, dict):
            continue
        alias = str(item.get("alias") or item.get("host") or "")
        hostname = str(item.get("hostname") or "")
        if mask_host and hostname:
            hostname = mask_hostname_value(hostname, alias)
        out.append(
            {
                "alias": alias,
                "ok": bool(item.get("ok")),
                "connected": bool(item.get("connected")),
                "hostname": hostname or None,
                "gpus": _redact_gpu_list(item.get("gpus")),
                "ram_used_gb": item.get("ram_used_gb"),
                "ram_total_gb": item.get("ram_total_gb"),
                "disk_free_gb": item.get("disk_free_gb"),
                "disk_total_gb": item.get("disk_total_gb"),
                "hourly_cost": item.get("hourly_cost"),
                "currency": item.get("currency"),
                "idle_seconds": item.get("idle_seconds"),
                "idle_gpu_count": item.get("idle_gpu_count"),
                "consecutive_failures": item.get("consecutive_failures"),
                "polled_at": item.get("polled_at"),
                "error": _scrub_home_path(str(item.get("error") or "")) or None,
            }
        )
    return out


def redact_watched_processes(items: Any, privacy: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for wp in items:
        if not isinstance(wp, dict):
            continue
        backend = str(wp.get("backend") or "")
        if backend == "colab" and not privacy.get("share_colab", True):
            continue
        if backend == "ssh" and not privacy.get("share_ssh", True):
            continue
        out.append(
            {
                "id": str(wp.get("id") or ""),
                "backend": backend,
                "target": str(wp.get("target") or ""),
                "pid": wp.get("pid"),
                "gpu_index": wp.get("gpu_index"),
                "user": str(wp.get("user") or ""),
                "cmd": _scrub_home_path(str(wp.get("cmd") or ""))[:140],
                "alive": bool(wp.get("alive")),
                "added_at": wp.get("added_at"),
                "last_seen_at": wp.get("last_seen_at"),
            }
        )
    return out


def redact_alerts(alerts: Any, privacy: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(alerts, list) or not privacy.get("share_alerts", True):
        return []
    out: list[dict[str, Any]] = []
    for alt in alerts[:80]:
        if not isinstance(alt, dict):
            continue
        backend = str(alt.get("backend") or "")
        if backend == "colab" and not privacy.get("share_colab", True):
            continue
        if backend == "ssh" and not privacy.get("share_ssh", True):
            continue
        out.append(
            {
                "id": str(alt.get("id") or ""),
                "rule": str(alt.get("rule") or ""),
                "level": str(alt.get("level") or "info"),
                "backend": backend,
                "target": str(alt.get("target") or ""),
                "title": _scrub_home_path(str(alt.get("title") or "")),
                "message": _scrub_home_path(str(alt.get("message") or "")),
                "created_at": alt.get("created_at"),
                "acknowledged": bool(alt.get("acknowledged")),
            }
        )
    return out


def redact_colab_queue(queue_payload: dict[str, Any] | None, privacy: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(queue_payload, dict) or not privacy.get("share_colab", True):
        return None
    if not queue_payload.get("active") and not queue_payload.get("status"):
        return None
    return {
        "active": bool(queue_payload.get("active")),
        "gpu": str(queue_payload.get("gpu") or ""),
        "status": str(queue_payload.get("status") or ""),
        "attempt": queue_payload.get("attempt"),
        "max_attempts": queue_payload.get("max_attempts"),
        "elapsed_seconds": queue_payload.get("elapsed_seconds"),
        "next_retry_seconds": queue_payload.get("next_retry_seconds"),
        "message": _scrub_home_path(str(queue_payload.get("message") or ""))[:200],
        "updated_at": queue_payload.get("updated_at") or _iso_utc(),
    }


def redact_live_probe_summary(probe_status: dict[str, Any] | None, privacy: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(probe_status, dict) or not privacy.get("share_live_probe", True):
        return {"active_targets": []}
    watchers = probe_status.get("watchers") or probe_status.get("active_watchers") or []
    targets: list[dict[str, Any]] = []
    if isinstance(watchers, list):
        for w in watchers:
            if not isinstance(w, dict):
                continue
            targets.append(
                {
                    "watcher_id": str(w.get("id") or w.get("watcher_id") or ""),
                    "host": str(w.get("host") or ""),
                    "pid": w.get("pid"),
                    "run_id": str(w.get("run_id") or ""),
                    "run_name": str(w.get("run_name") or ""),
                    "source_type": str(w.get("artifact_kind") or w.get("source_type") or ""),
                    "status": str(w.get("status") or "active"),
                    "latest_step": w.get("latest_step"),
                    "latest_metrics": w.get("latest_metrics") if isinstance(w.get("latest_metrics"), dict) else {},
                    "updated_at": w.get("updated_at") or w.get("last_poll_at") or "",
                }
            )
    return {"active_targets": targets}


# ---------------------------------------------------------------------------
# Config, Peers & Secrets Store
# ---------------------------------------------------------------------------


def default_mesh_config(node_id: str | None = None, display_name: str | None = None) -> dict[str, Any]:
    nid = node_id or f"ednode_{secrets.token_hex(8)}"
    raw_host = display_name or socket.gethostname().removesuffix(".local") or "EpochDesk-Mac"
    return {
        "version": 1,
        "enabled": False,
        "node_id": nid,
        "display_name": raw_host,
        "role_default_for_invites": "viewer",
        "gateway": {
            "port": DEFAULT_GATEWAY_PORT,
            "lan_expose": False,
            "tls_enabled": True,
            "tls_cert_sha256": "",
        },
        "privacy": {
            "mask_colab_email": True,
            "mask_ssh_hostname_ip": False,
            "share_colab": True,
            "share_ssh": True,
            "share_live_probe": True,
            "share_alerts": True,
            "share_research_overview": True,
        },
        "transport": {
            "mode": "lan_direct",
            "lan_mdns_enabled": True,
            "external_vpn_interface": "auto",
            "easytier": {
                "network_name": "",
                "virtual_ip_mode": "dhcp",
                "static_virtual_ip": "",
                "no_tun": True,
                "socks5_port": 0,
                "rpc_portal_port": 0,
                "relay_mode": "lan_only",
                "public_relay_consent": {
                    "accepted": False,
                    "accepted_at": None,
                    "consent_version": mesh_transport.CURRENT_CONSENT_VERSION,
                    "acknowledged_peers": [],
                },
                "community_peers": list(mesh_transport.DEFAULT_COMMUNITY_PEERS),
                "custom_peers": [],
                "binary_source": "auto",
                "custom_binary_dir": "",
                "download_mirror_base": "",
            },
        },
    }


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = _deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


class MeshConfigStore:
    """Thread-safe, atomic 0600 storage for mesh config, peers, secrets, and cached snapshots."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = base_dir or mesh_transport.mesh_base_dir()
        self.config_dir = self.base_dir / "config"
        self.config_path = self.config_dir / "mesh_config.json"
        self.peers_path = self.config_dir / "mesh_peers.json"
        self.state_path = self.config_dir / "mesh_state.json"
        self.secrets_path = self.config_dir / "mesh_secrets.json"
        self.lock_path = self.config_dir / "mesh.lock"
        self._lock = threading.RLock()
        self._lock_tls = threading.local()

    @contextlib.contextmanager
    def _file_lock(self):
        self.config_dir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            depth = getattr(self._lock_tls, "depth", 0)
            if depth > 0 or fcntl is None:
                self._lock_tls.depth = depth + 1
                try:
                    yield
                finally:
                    self._lock_tls.depth = depth
                return
            fh = self.lock_path.open("a+")
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                self._lock_tls.depth = 1
                yield
            finally:
                self._lock_tls.depth = 0
                with contextlib.suppress(OSError):
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                fh.close()

    def load_config(self) -> dict[str, Any]:
        with self._file_lock():
            raw = _read_json_file(self.config_path)
            if not raw or not raw.get("node_id"):
                cfg = default_mesh_config()
                if raw:
                    cfg = _deep_merge(cfg, raw)
                _atomic_write_json(self.config_path, cfg, 0o600)
                return cfg
            merged = _deep_merge(default_mesh_config(node_id=str(raw["node_id"])), raw)
            return merged

    def save_config(self, cfg: dict[str, Any]) -> dict[str, Any]:
        with self._file_lock():
            existing = self.load_config()
            merged = _deep_merge(existing, cfg)
            # Validate enum bounds
            mode = str(merged["transport"].get("mode") or "lan_direct").strip().lower()
            if mode not in mesh_transport.VALID_TRANSPORT_MODES:
                raise ValueError(f"Unsupported transport mode: {mode!r}")
            merged["transport"]["mode"] = mode
            et = merged["transport"]["easytier"]
            rmode = str(et.get("relay_mode") or "lan_only").strip().lower()
            if rmode not in mesh_transport.VALID_RELAY_MODES:
                raise ValueError(f"Unsupported relay mode: {rmode!r}")
            et["relay_mode"] = rmode
            et["no_tun"] = True  # Phase 1+2 invariant: always user-space --no-tun
            # Validate custom peer URIs if provided
            if isinstance(et.get("custom_peers"), list):
                et["custom_peers"] = [mesh_transport.normalize_peer_uri(p) for p in et["custom_peers"] if str(p).strip()]
            if isinstance(et.get("community_peers"), list) and et["community_peers"]:
                et["community_peers"] = [mesh_transport.normalize_peer_uri(p) for p in et["community_peers"] if str(p).strip()]
            else:
                et["community_peers"] = list(mesh_transport.DEFAULT_COMMUNITY_PEERS)

            gw_port = int(merged["gateway"].get("port") or DEFAULT_GATEWAY_PORT)
            if not (1024 <= gw_port <= 65535):
                raise ValueError("Gateway port must be between 1024 and 65535")
            merged["gateway"]["port"] = gw_port
            _atomic_write_json(self.config_path, merged, 0o600)
            return merged

    def load_peers(self) -> dict[str, Any]:
        with self._file_lock():
            raw = _read_json_file(self.peers_path)
            return {
                "version": 1,
                "inbound_clients": list(raw.get("inbound_clients") or []),
                "outbound_hosts": list(raw.get("outbound_hosts") or []),
            }

    def save_peers(self, peers: dict[str, Any]) -> dict[str, Any]:
        with self._file_lock():
            clean = {
                "version": 1,
                "inbound_clients": list(peers.get("inbound_clients") or []),
                "outbound_hosts": list(peers.get("outbound_hosts") or []),
            }
            _atomic_write_json(self.peers_path, clean, 0o600)
            return clean

    def load_state(self) -> dict[str, Any]:
        with self._file_lock():
            raw = _read_json_file(self.state_path)
            return {"version": 1, "remote_nodes": dict(raw.get("remote_nodes") or {})}

    def save_state(self, state: dict[str, Any]) -> None:
        with self._file_lock():
            _atomic_write_json(self.state_path, {"version": 1, "remote_nodes": dict(state.get("remote_nodes") or {})}, 0o600)

    def get_secret(self, key: str) -> str:
        with self._file_lock():
            data = _read_json_file(self.secrets_path)
            return str(data.get(key) or "")

    def set_secret(self, key: str, value: str) -> None:
        with self._file_lock():
            data = _read_json_file(self.secrets_path)
            if value:
                data[key] = value
            else:
                data.pop(key, None)
            _atomic_write_json(self.secrets_path, data, 0o600)

    def ensure_easytier_identity(self) -> tuple[str, str]:
        with self._file_lock():
            cfg = self.load_config()
            et = cfg["transport"]["easytier"]
            net_name = str(et.get("network_name") or "").strip()
            net_secret = self.get_secret("easytier_network_secret").strip()
            changed = False
            if not net_name:
                net_name = f"ed_{secrets.token_hex(6)}"
                et["network_name"] = net_name
                changed = True
            if not net_secret:
                net_secret = secrets.token_urlsafe(32)
                self.set_secret("easytier_network_secret", net_secret)
            if changed:
                _atomic_write_json(self.config_path, cfg, 0o600)
            return net_name, net_secret


# ---------------------------------------------------------------------------
# Mesh SSE Hub (Supports Per-Peer Revocation Cutoff)
# ---------------------------------------------------------------------------


class MeshSSEHub:
    """Broadcasts SSE messages to authenticated remote peers and allows instant per-peer disconnect."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subs: list[tuple[str, queue.Queue[bytes | None]]] = []

    def subscribe(self, peer_id: str) -> queue.Queue[bytes | None]:
        q: queue.Queue[bytes | None] = queue.Queue(maxsize=128)
        with self._lock:
            self._subs.append((peer_id, q))
        return q

    def unsubscribe(self, q: queue.Queue[bytes | None]) -> None:
        with self._lock:
            self._subs = [(pid, item) for pid, item in self._subs if item is not q]

    def disconnect_peer(self, peer_id: str) -> int:
        closed = 0
        with self._lock:
            remaining: list[tuple[str, queue.Queue[bytes | None]]] = []
            to_close: list[queue.Queue[bytes | None]] = []
            for pid, q in self._subs:
                if pid == peer_id:
                    to_close.append(q)
                    closed += 1
                else:
                    remaining.append((pid, q))
            self._subs = remaining
        for q in to_close:
            self._push_sentinel(q)
        return closed

    def close_all(self) -> None:
        with self._lock:
            queues = [q for _, q in self._subs]
            self._subs.clear()
        for q in queues:
            self._push_sentinel(q)

    @staticmethod
    def _push_sentinel(q: queue.Queue[bytes | None]) -> None:
        try:
            q.put_nowait(None)
        except queue.Full:
            with contextlib.suppress(queue.Empty):
                q.get_nowait()
            with contextlib.suppress(queue.Full):
                q.put_nowait(None)

    def broadcast(self, event: str, data: dict[str, Any], *, event_id: str = "") -> None:
        with self._lock:
            if not self._subs:
                return
            targets = [q for _, q in self._subs]
        parts = []
        if event_id:
            parts.append(f"id: {event_id}")
        parts.append(f"event: {event}")
        parts.append(f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}")
        payload = ("\n".join(parts) + "\n\n").encode("utf-8")
        for q in targets:
            try:
                q.put_nowait(payload)
            except queue.Full:
                with contextlib.suppress(queue.Empty):
                    q.get_nowait()
                with contextlib.suppress(queue.Full):
                    q.put_nowait(payload)


# ---------------------------------------------------------------------------
# Pairing & Browser Session Management
# ---------------------------------------------------------------------------


class PairingManager:
    """In-memory single-use pairing codes (5-minute TTL) and revocable browser sessions."""

    def __init__(self, store: MeshConfigStore) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._pending_codes: dict[str, dict[str, Any]] = {}
        self._sessions: dict[str, dict[str, Any]] = {}  # sha256(cookie_token) -> {peer_id, role, expires_at}

    def _prune_locked(self, now: float) -> None:
        self._pending_codes = {k: v for k, v in self._pending_codes.items() if float(v.get("expires_at") or 0) > now}
        self._sessions = {k: v for k, v in self._sessions.items() if float(v.get("expires_at") or 0) > now}

    def create_invite(
        self,
        *,
        role: str = "viewer",
        ttl_sec: int = DEFAULT_PAIR_TTL_SEC,
        label: str = "",
        endpoints: list[dict[str, Any]],
        tls_cert_sha256: str = "",
        tls_enabled: bool = True,
        easytier_invite: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eff_role = str(role or "viewer").strip().lower()
        if eff_role not in PHASE1_ENABLED_ROLES:
            raise ValueError(f"Role {eff_role!r} is not enabled in Phase 1-2 (allowed: {sorted(PHASE1_ENABLED_ROLES)})")
        ttl = max(30, min(int(ttl_sec or DEFAULT_PAIR_TTL_SEC), 1800))
        now = time.time()
        expires_at = int(now + ttl)
        pair_code = f"pt_{secrets.token_urlsafe(24)}"
        cfg = self.store.load_config()

        with self._lock:
            self._prune_locked(now)
            self._pending_codes[pair_code] = {
                "role": eff_role,
                "label": str(label or "").strip(),
                "created_at": now,
                "expires_at": float(expires_at),
            }

        payload: dict[str, Any] = {
            "v": MESH_PROTOCOL_VERSION,
            "node_id": cfg["node_id"],
            "name": cfg["display_name"],
            "role": eff_role,
            "pair_code": pair_code,
            "expires_at": expires_at,
            "tls": bool(tls_enabled),
            "spki": mesh_transport.normalize_cert_fingerprint(tls_cert_sha256),
            "endpoints": endpoints,
        }
        if easytier_invite:
            payload["easytier"] = easytier_invite

        encoded = base64.urlsafe_b64encode(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).decode("ascii").rstrip("=")
        pair_uri = f"epochdesk-pair://v1/{encoded}"

        web_urls: list[dict[str, str]] = []
        scheme = "https" if tls_enabled else "http"
        for ep in endpoints:
            host = str(ep.get("host") or "").strip()
            port = int(ep.get("port") or DEFAULT_GATEWAY_PORT)
            if host:
                web_urls.append(
                    {
                        "kind": str(ep.get("kind") or "lan"),
                        "url": f"{scheme}://{host}:{port}/mesh/login?code={urllib.parse.quote(pair_code)}",
                    }
                )

        return {
            "ok": True,
            "pair_uri": pair_uri,
            "pair_code": pair_code,
            "role": eff_role,
            "expires_at": _iso_utc(expires_at),
            "ttl_sec": ttl,
            "endpoints": endpoints,
            "web_urls": web_urls,
        }

    @staticmethod
    def parse_pair_uri(uri: str) -> dict[str, Any]:
        raw = str(uri or "").strip()
        prefix = "epochdesk-pair://v1/"
        if not raw.startswith(prefix):
            raise ValueError("Invalid pairing URI format (expected epochdesk-pair://v1/...)")
        b64 = raw[len(prefix) :].strip()
        pad = "=" * ((4 - len(b64) % 4) % 4)
        try:
            decoded = base64.urlsafe_b64decode(b64 + pad)
            obj = json.loads(decoded.decode("utf-8"))
        except Exception as exc:
            raise ValueError(f"Malformed pairing URI payload: {exc}") from exc
        if not isinstance(obj, dict) or not obj.get("node_id") or not obj.get("pair_code"):
            raise ValueError("Pairing URI missing required node_id or pair_code")
        return obj

    def claim_pair_code(
        self,
        *,
        pair_code: str,
        client_label: str = "",
        device_kind: str = "macos_app",
        client_node_id: str = "",
    ) -> dict[str, Any]:
        code = str(pair_code or "").strip()
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            rec = self._pending_codes.pop(code, None)
        if rec is None:
            return {"ok": False, "error": "Pairing code is invalid, expired, or already used", "status": 403}

        role = str(rec.get("role") or "viewer")
        peer_id = f"edpeer_{secrets.token_hex(6)}"
        peer_token = f"edtok_{secrets.token_urlsafe(32)}"
        label = (client_label or rec.get("label") or ("Web Browser" if device_kind == "web_browser" else "EpochDesk Peer")).strip()[:64]

        entry = {
            "peer_id": peer_id,
            "client_node_id": str(client_node_id or "").strip(),
            "label": label,
            "device_kind": str(device_kind or "macos_app"),
            "role": role,
            "token_sha256": _sha256_hex(peer_token),
            "scopes": list(VIEWER_SCOPES),
            "created_at": _iso_utc(now),
            "last_seen_at": _iso_utc(now),
            "revoked": False,
        }
        peers = self.store.load_peers()
        peers["inbound_clients"].append(entry)
        self.store.save_peers(peers)

        cfg = self.store.load_config()
        return {
            "ok": True,
            "peer_id": peer_id,
            "peer_token": peer_token,
            "role": role,
            "scopes": list(VIEWER_SCOPES),
            "host_node": {
                "node_id": cfg["node_id"],
                "display_name": cfg["display_name"],
            },
        }

    def verify_bearer(self, peer_id: str, token: str) -> dict[str, Any] | None:
        tok = str(token or "").strip()
        if not tok:
            return None
        tok_hash = _sha256_hex(tok)
        peers = self.store.load_peers()
        now_iso = _iso_utc()
        for client in peers["inbound_clients"]:
            if client.get("revoked"):
                continue
            if peer_id and client.get("peer_id") != peer_id:
                continue
            stored = str(client.get("token_sha256") or "")
            if stored and hmac.compare_digest(stored, tok_hash):
                client["last_seen_at"] = now_iso
                with contextlib.suppress(Exception):
                    self.store.save_peers(peers)
                return dict(client)
        return None

    def exchange_web_session(
        self,
        *,
        pair_code: str = "",
        peer_token: str = "",
        peer_id: str = "",
        user_agent: str = "",
    ) -> dict[str, Any]:
        client: dict[str, Any] | None = None
        if pair_code.strip():
            claimed = self.claim_pair_code(
                pair_code=pair_code,
                client_label=_label_from_user_agent(user_agent),
                device_kind="web_browser",
            )
            if not claimed.get("ok"):
                return claimed
            client = {"peer_id": claimed["peer_id"], "role": claimed["role"], "scopes": claimed["scopes"]}
        elif peer_token.strip():
            client = self.verify_bearer(peer_id, peer_token)
            if client is None:
                return {"ok": False, "error": "Invalid or revoked peer token", "status": 401}
        else:
            return {"ok": False, "error": "pair_code or peer_token is required", "status": 400}

        cookie_val = f"edsess_{secrets.token_urlsafe(32)}"
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            self._sessions[_sha256_hex(cookie_val)] = {
                "peer_id": client["peer_id"],
                "role": client["role"],
                "expires_at": now + DEFAULT_SESSION_TTL_SEC,
            }
        return {
            "ok": True,
            "peer_id": client["peer_id"],
            "role": client["role"],
            "session_cookie": cookie_val,
            "max_age": DEFAULT_SESSION_TTL_SEC,
        }

    def verify_session_cookie(self, cookie_val: str) -> dict[str, Any] | None:
        raw = str(cookie_val or "").strip()
        if not raw:
            return None
        now = time.time()
        with self._lock:
            self._prune_locked(now)
            sess = self._sessions.get(_sha256_hex(raw))
        if sess is None:
            return None
        # Re-check revocation against peer registry
        peers = self.store.load_peers()
        for client in peers["inbound_clients"]:
            if client.get("peer_id") == sess["peer_id"] and not client.get("revoked"):
                return dict(client)
        return None

    def revoke_peer(self, peer_id: str) -> bool:
        pid = str(peer_id or "").strip()
        if not pid:
            return False
        peers = self.store.load_peers()
        found = False
        for client in peers["inbound_clients"]:
            if client.get("peer_id") == pid:
                client["revoked"] = True
                client["revoked_at"] = _iso_utc()
                found = True
        if found:
            self.store.save_peers(peers)
        with self._lock:
            self._sessions = {k: v for k, v in self._sessions.items() if v.get("peer_id") != pid}
        return found


def _label_from_user_agent(ua: str) -> str:
    low = (ua or "").lower()
    if "iphone" in low:
        return "iPhone Browser"
    if "ipad" in low:
        return "iPad Browser"
    if "android" in low:
        return "Android Browser"
    if "macintosh" in low:
        return "Mac Browser"
    if "windows" in low:
        return "Windows Browser"
    return "Web Browser"


# ---------------------------------------------------------------------------
# Remote Node Subscriber (Resilient SSE Client + Stale State Machine)
# ---------------------------------------------------------------------------


class RemoteNodeSubscriber:
    """Maintains SSE subscription to one remote owner node with automatic backoff and stale tracking."""

    def __init__(
        self,
        host_entry: dict[str, Any],
        *,
        peer_token: str,
        transport_mgr: mesh_transport.MeshTransportManager,
        on_update: Callable[[str, dict[str, Any]], None],
    ) -> None:
        self.host_entry = copy.deepcopy(host_entry)
        self.node_id = str(host_entry.get("node_id") or "")
        self.peer_id = str(host_entry.get("peer_id") or "")
        self.peer_token = peer_token
        self.transport_mgr = transport_mgr
        self.on_update = on_update
        self._stop = threading.Event()
        self._wakeup = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._active_conn: Any = None
        self._status = "connecting"
        self._last_heartbeat_ts: float = 0.0
        self._last_error: str = ""
        self._active_transport: str = ""
        self._rtt_ms: float | None = None
        self._consecutive_failures: int = 0
        self._revoked: bool = False
        self._last_envelope: dict[str, Any] | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"mesh-sub-{self.node_id[:10]}", daemon=True)
        self._thread.start()

    def reconnect_now(self) -> None:
        with self._lock:
            self._revoked = False
            conn = self._active_conn
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()
        self._wakeup.set()

    def stop(self) -> None:
        self._stop.set()
        self._wakeup.set()
        with self._lock:
            conn = self._active_conn
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()

    def get_snapshot_state(self) -> dict[str, Any]:
        with self._lock:
            now = time.time()
            eff_status = self._status
            if self._revoked:
                eff_status = "revoked"
            elif self._last_heartbeat_ts > 0:
                age = now - self._last_heartbeat_ts
                if eff_status == "online" and age > 60:
                    eff_status = "stale"
                elif eff_status == "online" and age > 25:
                    eff_status = "degraded"
            env = copy.deepcopy(self._last_envelope) if isinstance(self._last_envelope, dict) else None
            rtt = self._rtt_ms
            transport = self._active_transport or str(self.host_entry.get("transport_hint") or "lan")

            # Enrich with live EasyTier P2P vs Relay topology metrics if connected via EasyTier
            et_peer = self.transport_mgr.easytier.find_peer_metrics(self.node_id)
            loss_rate = None
            virtual_ip = ""
            if et_peer:
                virtual_ip = str(et_peer.get("ipv4") or "")
                loss_rate = et_peer.get("loss_rate")
                if transport.startswith("easytier"):
                    transport = "easytier_p2p" if et_peer.get("connection_type") == "p2p" else "easytier_relay"
                    if et_peer.get("lat_ms") is not None:
                        rtt = et_peer["lat_ms"]

            node_meta = {
                "node_id": self.node_id,
                "display_name": (env.get("node", {}).get("display_name") if env else None)
                or str(self.host_entry.get("display_name") or self.node_id),
                "is_local": False,
                "role": str(self.host_entry.get("role") or "viewer"),
                "status": eff_status,
                "transport": transport,
                "rtt_ms": round(rtt, 1) if isinstance(rtt, (int, float)) else None,
                "loss_rate": loss_rate,
                "virtual_ip": virtual_ip,
                "last_heartbeat_at": _iso_utc(self._last_heartbeat_ts) if self._last_heartbeat_ts else "",
                "last_error": self._last_error,
                "epochdesk_version": str((env or {}).get("node", {}).get("epochdesk_version") or ""),
            }
            if env is None:
                env = {
                    "schema_version": MESH_PROTOCOL_VERSION,
                    "node": node_meta,
                    "seq": 0,
                    "generated_at": "",
                    "colab_snapshot": None,
                    "colab_queue": None,
                    "ssh_snapshots": [],
                    "watched_processes": [],
                    "alerts": [],
                    "live_probe_summary": {"active_targets": []},
                }
            else:
                env["node"] = node_meta
            return env

    def _ordered_endpoints(self) -> list[dict[str, Any]]:
        eps = list(self.host_entry.get("endpoints") or [])
        # Dynamically inject resolved EasyTier DHCP virtual IP if available
        dyn_vip = self.transport_mgr.easytier.resolve_peer_virtual_ip(self.node_id)
        if dyn_vip:
            gw_port = DEFAULT_GATEWAY_PORT
            for ep in eps:
                if ep.get("port"):
                    gw_port = int(ep["port"])
                    break
            eps = [ep for ep in eps if not (ep.get("kind") == "easytier" and ep.get("host") == dyn_vip)]
            eps.append({"kind": "easytier", "host": dyn_vip, "port": gw_port})

        priority = {"lan": 0, "external_vpn": 1, "easytier": 2}
        return sorted(eps, key=lambda e: priority.get(str(e.get("kind") or "lan"), 9))

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.peer_token}",
            "X-EpochDesk-Peer-Id": self.peer_id,
            "Accept": "application/json",
        }

    def _run(self) -> None:
        backoffs = (1.0, 2.0, 5.0, 15.0, 30.0)
        attempt = 0
        while not self._stop.is_set():
            if self._revoked:
                self._wakeup.wait(timeout=30.0)
                self._wakeup.clear()
                continue

            connected = False
            for ep in self._ordered_endpoints():
                if self._stop.is_set():
                    break
                kind = str(ep.get("kind") or "lan")
                host = str(ep.get("host") or "").strip()
                port = int(ep.get("port") or DEFAULT_GATEWAY_PORT)
                if not host:
                    continue
                if kind == "easytier" and self.transport_mgr.easytier.get_socks5_proxy() is None:
                    continue

                use_tls = bool(self.host_entry.get("tls_enabled", True))
                cert_pin = str(self.host_entry.get("tls_cert_sha256") or "")

                try:
                    t0 = time.monotonic()
                    conn = self.transport_mgr.open_http_connection(
                        host=host,
                        port=port,
                        use_tls=use_tls,
                        tls_cert_sha256=cert_pin,
                        transport_kind=kind,
                        timeout=8.0,
                    )
                    with self._lock:
                        self._active_conn = conn
                    conn.request("GET", "/mesh/v1/snapshot", headers=self._headers())
                    resp = conn.getresponse()
                    raw = resp.read()
                    rtt = (time.monotonic() - t0) * 1000.0
                    conn.close()
                    if resp.status in (401, 403):
                        with self._lock:
                            self._revoked = True
                            self._status = "revoked"
                            self._last_error = "Access revoked by host node"
                        self.on_update(self.node_id, self.get_snapshot_state())
                        connected = False
                        break
                    if resp.status != 200:
                        raise OSError(f"HTTP {resp.status}")

                    snap = json.loads(raw.decode("utf-8"))
                    with self._lock:
                        self._last_envelope = snap
                        self._status = "online"
                        self._last_heartbeat_ts = time.time()
                        self._active_transport = kind
                        self._rtt_ms = rtt
                        self._consecutive_failures = 0
                        self._last_error = ""
                    self.on_update(self.node_id, self.get_snapshot_state())
                    attempt = 0
                    connected = True

                    # Consume SSE stream until broken or stopped
                    self._consume_sse(host=host, port=port, use_tls=use_tls, cert_pin=cert_pin, kind=kind)
                    break
                except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
                    with self._lock:
                        self._last_error = str(exc)

            if self._stop.is_set() or self._revoked:
                continue

            if not connected:
                with self._lock:
                    self._consecutive_failures += 1
                    if self._last_heartbeat_ts > 0 and (time.time() - self._last_heartbeat_ts) <= 60:
                        self._status = "degraded"
                    elif self._last_heartbeat_ts > 0 and self._consecutive_failures < 5:
                        self._status = "stale"
                    else:
                        self._status = "offline"
                self.on_update(self.node_id, self.get_snapshot_state())

            delay = backoffs[min(attempt, len(backoffs) - 1)]
            attempt += 1
            self._wakeup.wait(timeout=delay)
            self._wakeup.clear()

    def _consume_sse(self, *, host: str, port: int, use_tls: bool, cert_pin: str, kind: str) -> None:
        conn = self.transport_mgr.open_http_connection(
            host=host,
            port=port,
            use_tls=use_tls,
            tls_cert_sha256=cert_pin,
            transport_kind=kind,
            timeout=35.0,
        )
        with self._lock:
            self._active_conn = conn
        try:
            hdrs = self._headers()
            hdrs["Accept"] = "text/event-stream"
            conn.request("GET", "/mesh/v1/stream", headers=hdrs)
            resp = conn.getresponse()
            if resp.status in (401, 403):
                with self._lock:
                    self._revoked = True
                    self._status = "revoked"
                    self._last_error = "Access revoked by host node"
                self.on_update(self.node_id, self.get_snapshot_state())
                return
            if resp.status != 200:
                return

            event_name = "message"
            data_lines: list[str] = []
            while not self._stop.is_set():
                line_bytes = resp.fp.readline()
                if not line_bytes:
                    break
                line = line_bytes.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    if data_lines:
                        raw_data = "\n".join(data_lines)
                        self._handle_sse_event(event_name, raw_data)
                    event_name = "message"
                    data_lines = []
                    continue
                if line.startswith(":"):
                    with self._lock:
                        self._last_heartbeat_ts = time.time()
                        self._status = "online"
                    continue
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
        finally:
            with self._lock:
                if self._active_conn is conn:
                    self._active_conn = None
            with contextlib.suppress(Exception):
                conn.close()

    def _handle_sse_event(self, event_name: str, raw_data: str) -> None:
        try:
            payload = json.loads(raw_data)
        except ValueError:
            return
        now = time.time()
        if event_name in ("snapshot", "delta") and isinstance(payload, dict):
            with self._lock:
                self._last_envelope = payload
                self._last_heartbeat_ts = now
                self._status = "online"
                self._last_error = ""
            self.on_update(self.node_id, self.get_snapshot_state())
        elif event_name == "heartbeat":
            with self._lock:
                self._last_heartbeat_ts = now
                self._status = "online"


# ---------------------------------------------------------------------------
# Main Federation Manager (Orchestrates Control Plane + Gateway + Transport)
# ---------------------------------------------------------------------------


class MeshFederationManager:
    """Top-level coordinator hosted inside `research_server.py` (or standalone CLI)."""

    def __init__(
        self,
        *,
        research_store: Any = None,
        base_dir: Path | None = None,
        transport_mgr: mesh_transport.MeshTransportManager | None = None,
        ui_dir: Path | None = None,
        auto_start: bool = False,
    ) -> None:
        self.research_store = research_store
        self.base_dir = base_dir or mesh_transport.mesh_base_dir()
        self.store = MeshConfigStore(self.base_dir)
        self.transport = transport_mgr or mesh_transport.MeshTransportManager(base_dir=self.base_dir)
        self.pairing = PairingManager(self.store)
        self.remote_sse = MeshSSEHub()
        self.local_sse = MeshSSEHub()
        self.ui_dir = ui_dir or (Path(__file__).resolve().parent / "research_ui")

        self._lock = threading.RLock()
        self._seq = 0
        self._local_colab_queue: dict[str, Any] | None = None
        self._subscribers: dict[str, RemoteNodeSubscriber] = {}
        self._remote_cache: dict[str, dict[str, Any]] = {}
        self._gateway: Any = None
        self._started = False

        # Seed remote cache from disk so UI shows cached nodes immediately across restarts
        saved_state = self.store.load_state()
        for nid, env in (saved_state.get("remote_nodes") or {}).items():
            if isinstance(env, dict):
                copy_env = copy.deepcopy(env)
                if isinstance(copy_env.get("node"), dict):
                    copy_env["node"]["status"] = "stale"
                self._remote_cache[nid] = copy_env

        if auto_start:
            self.start()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> dict[str, Any]:
        cfg = self.store.load_config()
        self._started = True
        if not cfg.get("enabled"):
            return {"ok": True, "enabled": False}
        return self._apply_runtime_state(cfg)

    def stop(self) -> None:
        self._started = False
        with self._lock:
            subs = list(self._subscribers.values())
            self._subscribers.clear()
        for sub in subs:
            sub.stop()
        self.remote_sse.close_all()
        self.local_sse.close_all()
        self._stop_gateway()
        self.transport.stop_all()

    def _stop_gateway(self) -> None:
        with self._lock:
            gw = self._gateway
            self._gateway = None
        if gw is not None:
            gw.stop()

    def _resolve_gateway_bind_host(self, cfg: dict[str, Any]) -> str:
        mode = cfg["transport"]["mode"]
        lan_expose = bool(cfg["gateway"].get("lan_expose", False))
        if mode == "easytier" and not lan_expose:
            # Strict RFC-001 boundary: never bind 0.0.0.0 in EasyTier-only mode
            return "127.0.0.1"
        if mode == "external_vpn" and not lan_expose:
            net = mesh_transport.detect_network_interfaces()
            vpns = net.get("vpn_interfaces") or []
            if vpns:
                return str(vpns[0]["ip"])
            return "127.0.0.1"
        return "0.0.0.0"

    def _apply_runtime_state(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if not cfg.get("enabled"):
            self._stop_gateway()
            self.transport.stop_all()
            with self._lock:
                for sub in self._subscribers.values():
                    sub.stop()
                self._subscribers.clear()
            self.local_sse.broadcast("status", self.get_status())
            return {"ok": True, "enabled": False}

        # Ensure TLS certificate exists if TLS enabled
        tls_ctx = None
        if cfg["gateway"].get("tls_enabled", True):
            cert_info = self.transport.tls.ensure_certificate(cfg["node_id"])
            if cert_info.get("ok"):
                if cert_info["fingerprint"] != cfg["gateway"].get("tls_cert_sha256"):
                    cfg["gateway"]["tls_cert_sha256"] = cert_info["fingerprint"]
                    cfg = self.store.save_config(cfg)
                tls_ctx = self.transport.tls.build_server_ssl_context()

        # Start or stop EasyTier sidecar depending on transport mode
        mode = cfg["transport"]["mode"]
        if mode == "easytier":
            net_name, net_secret = self.store.ensure_easytier_identity()
            et_cfg = cfg["transport"]["easytier"]
            # Validate consent before starting; raises ConsentRequiredError if unaccepted
            self.transport.easytier.start(
                node_id=cfg["node_id"],
                display_name=cfg["display_name"],
                network_name=net_name,
                network_secret=net_secret,
                et_cfg=et_cfg,
            )
        else:
            self.transport.easytier.stop()

        # Start/restart Mesh Gateway on configured host/port
        import mesh_gateway

        bind_host = self._resolve_gateway_bind_host(cfg)
        bind_port = int(cfg["gateway"].get("port") or DEFAULT_GATEWAY_PORT)
        with self._lock:
            need_restart = (
                self._gateway is None
                or not self._gateway.is_running()
                or self._gateway.bind_host != bind_host
                or self._gateway.bind_port != bind_port
                or self._gateway.tls_enabled != bool(tls_ctx is not None)
            )
        if need_restart:
            self._stop_gateway()
            gw = mesh_gateway.MeshGatewayServer(
                self,
                bind_host=bind_host,
                bind_port=bind_port,
                ssl_context=tls_ctx,
                ui_dir=self.ui_dir,
            )
            gw.start()
            with self._lock:
                self._gateway = gw

        # LAN mDNS advertising when exposed on LAN
        if (mode == "lan_direct" or cfg["gateway"].get("lan_expose")) and cfg["transport"].get("lan_mdns_enabled", True):
            self.transport.mdns.start_advertising(cfg["display_name"], bind_port, cfg["node_id"])
        else:
            self.transport.mdns.stop_advertising()

        self._sync_subscribers()
        self.local_sse.broadcast("status", self.get_status())
        return {"ok": True, "enabled": True}

    def _sync_subscribers(self) -> None:
        peers = self.store.load_peers()
        desired: dict[str, dict[str, Any]] = {}
        for host in peers["outbound_hosts"]:
            nid = str(host.get("node_id") or "")
            if nid and host.get("enabled", True):
                desired[nid] = host

        with self._lock:
            for nid in list(self._subscribers.keys()):
                if nid not in desired:
                    self._subscribers.pop(nid).stop()
            for nid, host in desired.items():
                if nid not in self._subscribers:
                    token = self.store.get_secret(f"host_token:{nid}")
                    if not token:
                        continue
                    sub = RemoteNodeSubscriber(
                        host,
                        peer_token=token,
                        transport_mgr=self.transport,
                        on_update=self._on_remote_update,
                    )
                    self._subscribers[nid] = sub
                    sub.start()

    def _on_remote_update(self, node_id: str, envelope: dict[str, Any]) -> None:
        with self._lock:
            self._remote_cache[node_id] = copy.deepcopy(envelope)
            cache_copy = copy.deepcopy(self._remote_cache)
        with contextlib.suppress(Exception):
            self.store.save_state({"remote_nodes": cache_copy})
        self.local_sse.broadcast("federated", {"node_id": node_id, "node": envelope.get("node")})

    # ------------------------------------------------------------------
    # Local Snapshot Publishing (Provider Role)
    # ------------------------------------------------------------------

    def update_local_colab_queue(self, queue_payload: dict[str, Any] | None) -> None:
        with self._lock:
            self._local_colab_queue = copy.deepcopy(queue_payload) if isinstance(queue_payload, dict) else None
        self.publish_local_update(reason="colab_queue")

    def build_local_envelope(self, *, redact: bool = True) -> dict[str, Any]:
        cfg = self.store.load_config()
        privacy = cfg["privacy"] if redact else {
            "mask_colab_email": False,
            "mask_ssh_hostname_ip": False,
            "share_colab": True,
            "share_ssh": True,
            "share_live_probe": True,
            "share_alerts": True,
            "share_research_overview": True,
        }

        mon_payload: dict[str, Any] = {}
        try:
            import machine_monitor

            mon_payload = machine_monitor.get_state_payload()
        except (ImportError, OSError, ValueError, RuntimeError):
            mon_payload = {}

        probe_status: dict[str, Any] = {}
        if self.research_store is not None:
            with contextlib.suppress(Exception):
                mgr = getattr(self.research_store, "probe_manager", None)
                if mgr is not None:
                    probe_status = mgr.get_status(ws_name=self.research_store.active_workspace)

        with self._lock:
            self._seq += 1
            seq = self._seq
            queue_copy = copy.deepcopy(self._local_colab_queue)

        et_status = self.transport.easytier.get_status()
        et_vip = str(et_status.get("topology", {}).get("virtual_ip") or "")

        colab_snap = redact_colab_snapshot(mon_payload.get("colab_snapshot"), privacy)
        colab_queue = redact_colab_queue(queue_copy, privacy)
        ssh_snaps = redact_ssh_snapshots(mon_payload.get("ssh_snapshots"), privacy)
        watched = redact_watched_processes(
            (mon_payload.get("config") or {}).get("watched_processes"),
            privacy,
        )
        alerts = redact_alerts(mon_payload.get("alerts"), privacy)
        probe_sum = redact_live_probe_summary(probe_status, privacy)

        version_file = Path(__file__).resolve().parent / "VERSION"
        ed_ver = version_file.read_text(encoding="utf-8").strip() if version_file.is_file() else "0.2.0"

        return {
            "schema_version": MESH_PROTOCOL_VERSION,
            "node": {
                "node_id": cfg["node_id"],
                "display_name": cfg["display_name"],
                "is_local": True,
                "role": "owner",
                "status": "online",
                "transport": "local",
                "rtt_ms": 0.0,
                "loss_rate": 0.0,
                "virtual_ip": et_vip,
                "last_heartbeat_at": _iso_utc(),
                "epochdesk_version": ed_ver,
            },
            "seq": seq,
            "generated_at": _iso_utc(),
            "last_poll_at": mon_payload.get("last_poll_at") or "",
            "colab_snapshot": colab_snap,
            "colab_queue": colab_queue,
            "ssh_snapshots": ssh_snaps,
            "watched_processes": watched,
            "alerts": alerts,
            "live_probe_summary": probe_sum,
            "privacy_applied": {
                "email_masked": bool(privacy.get("mask_colab_email", True)),
                "hostname_masked": bool(privacy.get("mask_ssh_hostname_ip", False)),
                "share_colab": bool(privacy.get("share_colab", True)),
                "share_ssh": bool(privacy.get("share_ssh", True)),
                "share_live_probe": bool(privacy.get("share_live_probe", True)),
            },
        }

    def publish_local_update(self, *, reason: str = "monitor_poll") -> None:
        cfg = self.store.load_config()
        if not cfg.get("enabled"):
            return
        env = self.build_local_envelope(redact=True)
        self.remote_sse.broadcast("snapshot", env, event_id=str(env["seq"]))
        self.local_sse.broadcast("local_update", {"reason": reason, "seq": env["seq"]})

    # ------------------------------------------------------------------
    # Federated Aggregation (Local + All Remote Nodes)
    # ------------------------------------------------------------------

    def get_federated_payload(self, node_filter: str = "") -> dict[str, Any]:
        local_env = self.build_local_envelope(redact=False)
        nodes: list[dict[str, Any]] = [local_env]

        peers = self.store.load_peers()
        with self._lock:
            subs = dict(self._subscribers)
            cache = copy.deepcopy(self._remote_cache)

        for host in peers["outbound_hosts"]:
            nid = str(host.get("node_id") or "")
            if not nid or not host.get("enabled", True):
                continue
            if nid in subs:
                nodes.append(subs[nid].get_snapshot_state())
            elif nid in cache:
                env = cache[nid]
                if isinstance(env.get("node"), dict):
                    env["node"]["status"] = "stale"
                nodes.append(env)
            else:
                nodes.append(
                    {
                        "schema_version": MESH_PROTOCOL_VERSION,
                        "node": {
                            "node_id": nid,
                            "display_name": str(host.get("display_name") or nid),
                            "is_local": False,
                            "role": str(host.get("role") or "viewer"),
                            "status": "offline",
                            "transport": str(host.get("transport_hint") or "lan"),
                            "rtt_ms": None,
                            "loss_rate": None,
                            "virtual_ip": "",
                            "last_heartbeat_at": "",
                            "epochdesk_version": "",
                        },
                        "seq": 0,
                        "generated_at": "",
                        "colab_snapshot": None,
                        "colab_queue": None,
                        "ssh_snapshots": [],
                        "watched_processes": [],
                        "alerts": [],
                        "live_probe_summary": {"active_targets": []},
                    }
                )

        filt = str(node_filter or "").strip()
        if filt and filt.lower() != "all":
            nodes = [
                n
                for n in nodes
                if n["node"]["node_id"] == filt
                or n["node"]["display_name"].lower() == filt.lower()
                or (filt.lower() == "local" and n["node"]["is_local"])
            ]

        # Build unified alert timeline tagged with source_node metadata
        merged_alerts: list[dict[str, Any]] = []
        total_ssh = 0
        total_online_ssh = 0
        active_colab_nodes = 0
        for env in nodes:
            nmeta = env["node"]
            cs = env.get("colab_snapshot")
            if isinstance(cs, dict) and (cs.get("logged_in") or (cs.get("active_assignments") or 0) > 0):
                active_colab_nodes += 1
            for s in env.get("ssh_snapshots") or []:
                total_ssh += 1
                if s.get("ok") and s.get("connected"):
                    total_online_ssh += 1
            for alt in env.get("alerts") or []:
                a_copy = copy.deepcopy(alt)
                a_copy["source_node_id"] = nmeta["node_id"]
                a_copy["source_node_name"] = nmeta["display_name"]
                a_copy["is_local_node"] = bool(nmeta["is_local"])
                a_copy["composite_id"] = f"{nmeta['node_id']}::{a_copy.get('id', '')}"
                merged_alerts.append(a_copy)

        merged_alerts.sort(key=lambda a: str(a.get("created_at") or ""), reverse=True)
        unread_total = sum(1 for a in merged_alerts if not a.get("acknowledged"))

        return {
            "ok": True,
            "generated_at": _iso_utc(),
            "summary": {
                "total_nodes": len(nodes),
                "online_nodes": sum(1 for n in nodes if n["node"]["status"] == "online"),
                "remote_nodes": sum(1 for n in nodes if not n["node"]["is_local"]),
                "active_colab_nodes": active_colab_nodes,
                "total_ssh_hosts": total_ssh,
                "online_ssh_hosts": total_online_ssh,
                "unread_alerts": unread_total,
            },
            "nodes": nodes,
            "alerts": merged_alerts[:120],
        }

    # ------------------------------------------------------------------
    # Pairing, Join & Status Operations
    # ------------------------------------------------------------------

    def _advertisable_endpoints(self, cfg: dict[str, Any]) -> list[dict[str, Any]]:
        port = int(cfg["gateway"].get("port") or DEFAULT_GATEWAY_PORT)
        mode = cfg["transport"]["mode"]
        lan_expose = bool(cfg["gateway"].get("lan_expose", False))
        endpoints: list[dict[str, Any]] = []
        net = mesh_transport.detect_network_interfaces()

        if mode == "lan_direct" or lan_expose:
            for ip in net.get("lan_ips") or []:
                endpoints.append({"kind": "lan", "host": ip, "port": port})
        if mode == "external_vpn" or lan_expose:
            for vpn in net.get("vpn_interfaces") or []:
                if vpn.get("ip"):
                    endpoints.append({"kind": "external_vpn", "host": vpn["ip"], "port": port})
        if mode == "easytier":
            et_status = self.transport.easytier.get_status()
            vip = str(et_status.get("topology", {}).get("virtual_ip") or "")
            if not vip and cfg["transport"]["easytier"].get("virtual_ip_mode") == "static":
                vip = str(cfg["transport"]["easytier"].get("static_virtual_ip") or "").split("/")[0]
            if vip:
                endpoints.append({"kind": "easytier", "host": vip, "port": port})
        if not endpoints:
            endpoints.append({"kind": "lan", "host": "127.0.0.1", "port": port})
        return endpoints

    def create_invite(self, *, role: str = "viewer", ttl_sec: int = DEFAULT_PAIR_TTL_SEC, label: str = "") -> dict[str, Any]:
        cfg = self.store.load_config()
        if not cfg.get("enabled"):
            return {"ok": False, "error": "Enable Mesh Sharing before generating an invite code"}
        endpoints = self._advertisable_endpoints(cfg)
        et_invite: dict[str, Any] | None = None
        if cfg["transport"]["mode"] == "easytier":
            et = cfg["transport"]["easytier"]
            net_name, net_secret = self.store.ensure_easytier_identity()
            relay_mode = et.get("relay_mode", "lan_only")
            peers = (
                list(et.get("community_peers") or mesh_transport.DEFAULT_COMMUNITY_PEERS)
                if relay_mode == "community_public"
                else (list(et.get("custom_peers") or []) if relay_mode == "custom_self_hosted" else [])
            )
            et_invite = {
                "net": net_name,
                "sec": net_secret,
                "relay_mode": relay_mode,
                "peers": peers,
            }
        return self.pairing.create_invite(
            role=role,
            ttl_sec=ttl_sec,
            label=label,
            endpoints=endpoints,
            tls_cert_sha256=str(cfg["gateway"].get("tls_cert_sha256") or ""),
            tls_enabled=bool(cfg["gateway"].get("tls_enabled", True)),
            easytier_invite=et_invite,
        )

    def join_with_pair_uri(
        self,
        *,
        pair_uri: str,
        accept_public_relay_consent: bool = False,
        override_host: str = "",
    ) -> dict[str, Any]:
        parsed = self.pairing.parse_pair_uri(pair_uri)
        cfg = self.store.load_config()
        if parsed["node_id"] == cfg["node_id"]:
            return {"ok": False, "error": "Cannot pair a node with itself"}

        # If invite includes EasyTier config, enforce Consent Gate for community_public relay
        et_inv = parsed.get("easytier") if isinstance(parsed.get("easytier"), dict) else None
        if et_inv:
            relay_mode = str(et_inv.get("relay_mode") or "lan_only")
            inv_peers = [str(p) for p in (et_inv.get("peers") or []) if str(p).strip()]
            if relay_mode == "community_public":
                existing_consent = cfg["transport"]["easytier"].get("public_relay_consent") or {}
                already_ok = (
                    bool(existing_consent.get("accepted"))
                    and int(existing_consent.get("consent_version") or 0) >= mesh_transport.CURRENT_CONSENT_VERSION
                    and set(inv_peers).issubset(set(existing_consent.get("acknowledged_peers") or []))
                )
                if not already_ok and not accept_public_relay_consent:
                    return {
                        "ok": False,
                        "code": "CONSENT_REQUIRED",
                        "error": "This invite uses default community public signaling/relay nodes. Explicit confirmation is required.",
                        "peers": inv_peers,
                    }
            # Configure local EasyTier identity to match the mesh network
            self.store.set_secret("easytier_network_secret", str(et_inv.get("sec") or ""))
            et_patch: dict[str, Any] = {
                "network_name": str(et_inv.get("net") or ""),
                "relay_mode": relay_mode,
            }
            if relay_mode == "community_public":
                et_patch["community_peers"] = inv_peers or list(mesh_transport.DEFAULT_COMMUNITY_PEERS)
                et_patch["public_relay_consent"] = {
                    "accepted": True,
                    "accepted_at": _iso_utc(),
                    "consent_version": mesh_transport.CURRENT_CONSENT_VERSION,
                    "acknowledged_peers": et_patch["community_peers"],
                }
            elif relay_mode == "custom_self_hosted":
                et_patch["custom_peers"] = inv_peers
            cfg = self.store.save_config(
                {
                    "enabled": True,
                    "transport": {"mode": "easytier", "easytier": et_patch},
                }
            )
            self._apply_runtime_state(cfg)

        endpoints = list(parsed.get("endpoints") or [])
        if override_host.strip():
            port = int(endpoints[0].get("port") or DEFAULT_GATEWAY_PORT) if endpoints else DEFAULT_GATEWAY_PORT
            endpoints.insert(0, {"kind": "lan", "host": override_host.strip(), "port": port})

        use_tls = bool(parsed.get("tls", True))
        cert_pin = str(parsed.get("spki") or "")
        claim_body = json.dumps(
            {
                "pair_code": parsed["pair_code"],
                "client_label": cfg["display_name"],
                "device_kind": "macos_app",
                "client_node_id": cfg["node_id"],
            }
        ).encode("utf-8")

        claim_resp: dict[str, Any] | None = None
        last_err = "No reachable endpoints in pairing code"
        used_kind = "lan"
        for ep in endpoints:
            kind = str(ep.get("kind") or "lan")
            host = str(ep.get("host") or "").strip()
            port = int(ep.get("port") or DEFAULT_GATEWAY_PORT)
            if not host:
                continue
            if kind == "easytier" and self.transport.easytier.get_socks5_proxy() is None:
                continue
            try:
                conn = self.transport.open_http_connection(
                    host=host,
                    port=port,
                    use_tls=use_tls,
                    tls_cert_sha256=cert_pin,
                    transport_kind=kind,
                    timeout=10.0,
                )
                try:
                    conn.request("POST", "/mesh/v1/pair/claim", body=claim_body, headers={"Content-Type": "application/json"})
                    resp = conn.getresponse()
                    raw = resp.read()
                    data = json.loads(raw.decode("utf-8"))
                    if resp.status == 200 and data.get("ok"):
                        claim_resp = data
                        used_kind = kind
                        break
                    last_err = str(data.get("error") or f"HTTP {resp.status}")
                finally:
                    conn.close()
            except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
                last_err = str(exc)

        if claim_resp is None:
            return {"ok": False, "error": f"Failed to pair with {parsed.get('name', parsed['node_id'])}: {last_err}"}

        host_node_id = str(parsed["node_id"])
        self.store.set_secret(f"host_token:{host_node_id}", str(claim_resp["peer_token"]))

        peers = self.store.load_peers()
        peers["outbound_hosts"] = [h for h in peers["outbound_hosts"] if h.get("node_id") != host_node_id]
        host_entry = {
            "node_id": host_node_id,
            "peer_id": str(claim_resp["peer_id"]),
            "display_name": str(claim_resp.get("host_node", {}).get("display_name") or parsed.get("name") or host_node_id),
            "role": str(claim_resp.get("role") or "viewer"),
            "transport_hint": used_kind,
            "endpoints": endpoints,
            "tls_enabled": use_tls,
            "tls_cert_sha256": cert_pin,
            "enabled": True,
            "added_at": _iso_utc(),
        }
        peers["outbound_hosts"].append(host_entry)
        self.store.save_peers(peers)

        if not cfg.get("enabled"):
            cfg = self.store.save_config({"enabled": True})
            self._apply_runtime_state(cfg)
        else:
            self._sync_subscribers()

        self.local_sse.broadcast("status", self.get_status())
        return {"ok": True, "host": host_entry}

    def revoke_inbound_peer(self, peer_id: str) -> dict[str, Any]:
        ok = self.pairing.revoke_peer(peer_id)
        disconnected = self.remote_sse.disconnect_peer(peer_id)
        self.local_sse.broadcast("status", self.get_status())
        return {"ok": ok, "peer_id": peer_id, "disconnected_streams": disconnected}

    def remove_outbound_host(self, node_id: str) -> dict[str, Any]:
        nid = str(node_id or "").strip()
        peers = self.store.load_peers()
        before = len(peers["outbound_hosts"])
        peers["outbound_hosts"] = [h for h in peers["outbound_hosts"] if h.get("node_id") != nid]
        self.store.save_peers(peers)
        self.store.set_secret(f"host_token:{nid}", "")
        with self._lock:
            sub = self._subscribers.pop(nid, None)
            self._remote_cache.pop(nid, None)
        if sub is not None:
            sub.stop()
        self.store.save_state({"remote_nodes": self._remote_cache})
        self.local_sse.broadcast("status", self.get_status())
        return {"ok": len(peers["outbound_hosts"]) < before, "node_id": nid}

    def reconnect_all(self) -> dict[str, Any]:
        cfg = self.store.load_config()
        if cfg.get("enabled") and cfg["transport"]["mode"] == "easytier":
            with contextlib.suppress(Exception):
                self.transport.easytier.poll_topology()
        with self._lock:
            subs = list(self._subscribers.values())
        for sub in subs:
            sub.reconnect_now()
        return {"ok": True, "reconnected": len(subs)}

    def fetch_remote_probe_metrics(self, node_id: str, run_id: str = "", host: str = "") -> tuple[dict[str, Any], int]:
        peers = self.store.load_peers()
        target = next((h for h in peers["outbound_hosts"] if h.get("node_id") == node_id), None)
        if target is None:
            return {"ok": False, "error": f"Unknown remote node: {node_id}"}, 404
        token = self.store.get_secret(f"host_token:{node_id}")
        if not token:
            return {"ok": False, "error": "Missing remote host token"}, 401
        qs = urllib.parse.urlencode({k: v for k, v in (("run_id", run_id), ("host", host)) if v})
        path = f"/mesh/v1/probe/metrics?{qs}" if qs else "/mesh/v1/probe/metrics"
        last_err = "Unreachable"
        for ep in target.get("endpoints") or []:
            kind = str(ep.get("kind") or "lan")
            ep_host = str(ep.get("host") or "")
            ep_port = int(ep.get("port") or DEFAULT_GATEWAY_PORT)
            if not ep_host or (kind == "easytier" and self.transport.easytier.get_socks5_proxy() is None):
                continue
            try:
                conn = self.transport.open_http_connection(
                    host=ep_host,
                    port=ep_port,
                    use_tls=bool(target.get("tls_enabled", True)),
                    tls_cert_sha256=str(target.get("tls_cert_sha256") or ""),
                    transport_kind=kind,
                    timeout=10.0,
                )
                try:
                    conn.request(
                        "GET",
                        path,
                        headers={"Authorization": f"Bearer {token}", "X-EpochDesk-Peer-Id": str(target.get("peer_id") or "")},
                    )
                    resp = conn.getresponse()
                    data = json.loads(resp.read().decode("utf-8"))
                    return data, resp.status
                finally:
                    conn.close()
            except (OSError, http.client.HTTPException, ValueError, RuntimeError) as exc:
                last_err = str(exc)
        return {"ok": False, "error": f"Failed to fetch remote probe metrics: {last_err}"}, 502

    def get_status(self) -> dict[str, Any]:
        cfg = self.store.load_config()
        peers = self.store.load_peers()
        net = mesh_transport.detect_network_interfaces()
        with self._lock:
            gw_running = self._gateway is not None and self._gateway.is_running()
            gw_bind = f"{self._gateway.bind_host}:{self._gateway.bind_port}" if gw_running else ""
            subs_state = {nid: sub.get_snapshot_state()["node"] for nid, sub in self._subscribers.items()}

        outbound_enriched: list[dict[str, Any]] = []
        for h in peers["outbound_hosts"]:
            item = copy.deepcopy(h)
            nid = str(h.get("node_id") or "")
            if nid in subs_state:
                item["live"] = subs_state[nid]
            outbound_enriched.append(item)

        inbound_safe = [
            {k: v for k, v in c.items() if k != "token_sha256"}
            for c in peers["inbound_clients"]
            if not c.get("revoked")
        ]

        return {
            "ok": True,
            "config": cfg,
            "gateway": {
                "running": gw_running,
                "bind": gw_bind,
                "port": cfg["gateway"]["port"],
                "tls_enabled": bool(cfg["gateway"].get("tls_enabled", True)),
                "tls_cert_sha256": str(cfg["gateway"].get("tls_cert_sha256") or ""),
                "endpoints": self._advertisable_endpoints(cfg) if cfg.get("enabled") else [],
            },
            "network": net,
            "easytier": self.transport.easytier.get_status(),
            "inbound_clients": inbound_safe,
            "outbound_hosts": outbound_enriched,
            "consent_version": mesh_transport.CURRENT_CONSENT_VERSION,
            "default_community_peers": list(mesh_transport.DEFAULT_COMMUNITY_PEERS),
            "self_hosted_relay_snippet": (
                "docker run -d --name easytier-relay --restart always --network host "
                "easytier/easytier:latest --listeners tcp://0.0.0.0:11010 udp://0.0.0.0:11010 --no-tun"
            ),
        }

    # ------------------------------------------------------------------
    # Local Control-Plane HTTP API Dispatcher (`/api/mesh/*` on :8790)
    # ------------------------------------------------------------------

    def handle_local_api(
        self,
        method: str,
        path: str,
        qs: dict[str, list[str]],
        body: dict[str, Any],
    ) -> tuple[dict[str, Any], int]:
        if method == "GET":
            if path in ("/api/mesh", "/api/mesh/status"):
                return self.get_status(), 200
            if path == "/api/mesh/federated":
                node_filter = (qs.get("node") or [""])[0]
                return self.get_federated_payload(node_filter=node_filter), 200
            if path == "/api/mesh/lan/discover":
                cfg = self.store.load_config()
                found = self.transport.mdns.discover(exclude_node_id=cfg["node_id"])
                return {"ok": True, "discovered": found}, 200
            if path == "/api/mesh/easytier/download":
                return {"ok": True, "download": self.transport.binary_manager.get_download_state(), "binary": self.transport.binary_manager.resolve()}, 200
            if path == "/api/mesh/probe/metrics":
                nid = (qs.get("node") or [""])[0]
                rid = (qs.get("run_id") or [""])[0]
                host = (qs.get("host") or [""])[0]
                if not nid:
                    return {"ok": False, "error": "node parameter is required"}, 400
                return self.fetch_remote_probe_metrics(nid, run_id=rid, host=host)
            return {"ok": False, "error": f"Unknown mesh GET endpoint: {path}"}, 404

        if method == "POST":
            if path == "/api/mesh/config":
                return self._handle_update_config(body)
            if path == "/api/mesh/invite":
                try:
                    res = self.create_invite(
                        role=str(body.get("role") or "viewer"),
                        ttl_sec=int(body.get("ttl_sec") or DEFAULT_PAIR_TTL_SEC),
                        label=str(body.get("label") or ""),
                    )
                    return res, 200 if res.get("ok") else 400
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}, 400
            if path == "/api/mesh/join":
                try:
                    res = self.join_with_pair_uri(
                        pair_uri=str(body.get("pair_uri") or ""),
                        accept_public_relay_consent=bool(body.get("accept_public_relay_consent", False)),
                        override_host=str(body.get("override_host") or ""),
                    )
                    status = 200 if res.get("ok") else (409 if res.get("code") == "CONSENT_REQUIRED" else 400)
                    return res, status
                except ValueError as exc:
                    return {"ok": False, "error": str(exc)}, 400
            if path == "/api/mesh/peers/revoke":
                pid = str(body.get("peer_id") or "").strip()
                if not pid:
                    return {"ok": False, "error": "peer_id is required"}, 400
                res = self.revoke_inbound_peer(pid)
                return res, 200 if res.get("ok") else 404
            if path == "/api/mesh/reconnect":
                return self.reconnect_all(), 200
            if path == "/api/mesh/local_colab_queue":
                queue_obj = body.get("colab_queue") if isinstance(body.get("colab_queue"), dict) else body
                self.update_local_colab_queue(queue_obj if queue_obj else None)
                return {"ok": True}, 200
            if path == "/api/mesh/easytier/download":
                cfg = self.store.load_config()
                mirror = str(body.get("mirror_base") or cfg["transport"]["easytier"].get("download_mirror_base") or "")
                force = bool(body.get("force", False))
                async_mode = bool(body.get("async", False))
                if async_mode:
                    threading.Thread(
                        target=self.transport.binary_manager.download_and_install,
                        kwargs={"mirror_base": mirror, "force": force},
                        daemon=True,
                    ).start()
                    return {"ok": True, "started": True, "download": self.transport.binary_manager.get_download_state()}, 202
                res = self.transport.binary_manager.download_and_install(mirror_base=mirror, force=force)
                return res, 200 if res.get("ok") else 400
            return {"ok": False, "error": f"Unknown mesh POST endpoint: {path}"}, 404

        if method == "DELETE":
            if path.startswith("/api/mesh/hosts/"):
                nid = path[len("/api/mesh/hosts/") :].strip("/")
                res = self.remove_outbound_host(nid)
                return res, 200 if res.get("ok") else 404
            return {"ok": False, "error": f"Unknown mesh DELETE endpoint: {path}"}, 404

        return {"ok": False, "error": f"Unsupported method {method}"}, 405

    def _handle_update_config(self, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
        patch = copy.deepcopy(body)
        consent_confirmed = bool(patch.pop("consent_confirmed", False))
        acknowledged_peers = patch.pop("acknowledged_peers", None)
        # Allow explicit network secret override if user enters a custom network
        custom_secret = patch.pop("easytier_network_secret", None)

        current = self.store.load_config()
        proposed = _deep_merge(current, patch)
        et = proposed["transport"]["easytier"]

        if consent_confirmed and et.get("relay_mode") == "community_public":
            eff_peers = list(acknowledged_peers) if isinstance(acknowledged_peers, list) and acknowledged_peers else list(et.get("community_peers") or mesh_transport.DEFAULT_COMMUNITY_PEERS)
            et["public_relay_consent"] = {
                "accepted": True,
                "accepted_at": _iso_utc(),
                "consent_version": mesh_transport.CURRENT_CONSENT_VERSION,
                "acknowledged_peers": eff_peers,
            }

        # Enforce Consent Gate before saving an enabled EasyTier + community_public config
        if proposed.get("enabled") and proposed["transport"]["mode"] == "easytier":
            try:
                mesh_transport.validate_relay_consent(et)
            except mesh_transport.ConsentRequiredError as exc:
                return {"ok": False, "code": exc.code, "error": str(exc), "peers": exc.peers}, 409

        try:
            saved = self.store.save_config(proposed)
            if isinstance(custom_secret, str) and custom_secret.strip():
                self.store.set_secret("easytier_network_secret", custom_secret.strip())
            if self._started:
                self._apply_runtime_state(saved)
        except mesh_transport.ConsentRequiredError as exc:
            return {"ok": False, "code": exc.code, "error": str(exc), "peers": exc.peers}, 409
        except (ValueError, mesh_transport.TransportError) as exc:
            code = getattr(exc, "code", "INVALID_CONFIG")
            return {"ok": False, "code": code, "error": str(exc)}, 400

        return self.get_status(), 200
