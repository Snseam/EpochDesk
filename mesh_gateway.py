#!/usr/bin/env python3
"""
EpochDesk Dedicated Mesh HTTP/TLS Gateway (`mesh_gateway.py`)

Runs on a separate port (default `:8792`) from the loopback-only Research Server (`:8790`),
serving authenticated read-only federation endpoints (`/mesh/v1/*`) and the responsive
mobile/web observer UI (`/mesh/`, `/mesh/login`).

Security boundaries:
  - Strictly isolated from `:8790` write/sync/local-file routes
  - Native peers authenticate via per-peer 256-bit Bearer token + `X-EpochDesk-Peer-Id`
  - Web/mobile browsers exchange one-time pairing codes for `HttpOnly; SameSite=Strict` cookies
  - Phase 3 `/mesh/v1/rpc` is reserved and returns `403 role_not_enabled` in Phase 1-2
"""

from __future__ import annotations

import contextlib
import gzip
import http.cookies
import http.server
import json
import mimetypes
import queue
import ssl
import threading
import urllib.parse
from pathlib import Path
from typing import Any

import mesh_federation

SESSION_COOKIE_NAME = "epochdesk_mesh_session"
ALLOWED_MESH_STATIC_FILES = frozenset(
    {
        "mesh.html",
        "mesh.js",
        "mesh.css",
        "charts.js",
        "utils.js",
        "i18n.js",
        "favicon.svg",
    }
)


def _make_gateway_handler(
    manager: mesh_federation.MeshFederationManager,
    ui_dir: Path,
    tls_enabled: bool,
) -> type[http.server.BaseHTTPRequestHandler]:
    class MeshGatewayHandler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(
            self,
            obj: dict[str, Any],
            status: int = 200,
            *,
            extra_headers: dict[str, str] | None = None,
            close: bool = False,
        ) -> None:
            if close:
                self.close_connection = True
            body = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            use_gzip = len(body) >= 2048 and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
            if use_gzip:
                body = gzip.compress(body, compresslevel=1)
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if close:
                self.send_header("Connection", "close")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(
            self,
            data: bytes,
            ctype: str,
            status: int = 200,
            *,
            cache_control: str = "no-cache",
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", cache_control)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_json(self) -> dict[str, Any] | None:
            try:
                length = int(self.headers.get("Content-Length", "0") or "0")
            except ValueError:
                self._send_json({"ok": False, "error": "Invalid Content-Length"}, 400, close=True)
                return None
            if length < 0 or length > 2 * 1024 * 1024:
                self._send_json({"ok": False, "error": "Request body too large"}, 413, close=True)
                return None
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}
            except ValueError:
                self._send_json({"ok": False, "error": "Invalid JSON body"}, 400, close=True)
                return None

        def _authenticate(self) -> dict[str, Any] | None:
            auth = (self.headers.get("Authorization") or "").strip()
            peer_id = (self.headers.get("X-EpochDesk-Peer-Id") or "").strip()
            if auth.startswith("Bearer "):
                tok = auth[7:].strip()
                client = manager.pairing.verify_bearer(peer_id, tok)
                if client is not None:
                    return client
            raw_cookie = self.headers.get("Cookie") or ""
            if raw_cookie:
                jar = http.cookies.SimpleCookie()
                with contextlib.suppress(http.cookies.CookieError):
                    jar.load(raw_cookie)
                morsel = jar.get(SESSION_COOKIE_NAME)
                if morsel is not None and morsel.value:
                    client = manager.pairing.verify_session_cookie(morsel.value)
                    if client is not None:
                        return client
            return None

        def _require_auth(self) -> dict[str, Any] | None:
            client = self._authenticate()
            if client is None:
                self._send_json({"ok": False, "error": "Unauthorized"}, 401, close=True)
                return None
            return client

        def _serve_static(self, rel_name: str) -> None:
            clean = rel_name.lstrip("/")
            if clean not in ALLOWED_MESH_STATIC_FILES:
                self._send_json({"ok": False, "error": "Not found"}, 404)
                return
            target = (ui_dir / clean).resolve()
            if target.parent != ui_dir.resolve() or not target.is_file():
                self._send_json({"ok": False, "error": "Mesh UI asset missing"}, 404)
                return
            ctype, _ = mimetypes.guess_type(str(target))
            ctype = ctype or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                ctype += "; charset=utf-8"
            self._send_bytes(target.read_bytes(), ctype)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            qs = urllib.parse.parse_qs(parsed.query)

            # Unauthenticated minimal liveness ping (never reveals telemetry or credentials)
            if path == "/mesh/v1/ping":
                cfg = manager.store.load_config()
                self._send_json(
                    {
                        "ok": True,
                        "protocol": mesh_federation.MESH_PROTOCOL_VERSION,
                        "node_id": cfg["node_id"],
                        "display_name": cfg["display_name"],
                    }
                )
                return

            # Responsive web/mobile observer shell & allowlisted static assets
            if path in ("/", "/mesh", "/mesh/", "/mesh/login"):
                self._serve_static("mesh.html")
                return
            if path.startswith("/mesh/assets/"):
                self._serve_static(path[len("/mesh/assets/") :])
                return

            if path == "/mesh/v1/session/status":
                client = self._authenticate()
                cfg = manager.store.load_config()
                self._send_json(
                    {
                        "ok": True,
                        "authenticated": client is not None,
                        "peer_id": client.get("peer_id") if client else None,
                        "role": client.get("role") if client else None,
                        "node_name": cfg["display_name"],
                    }
                )
                return

            if path == "/mesh/v1/snapshot":
                if self._require_auth() is None:
                    return
                env = manager.build_local_envelope(redact=True)
                self._send_json(env)
                return

            if path == "/mesh/v1/federated":
                if self._require_auth() is None:
                    return
                # Browser connected to an owner node can see its redacted local view
                # (never re-broadcasting unrelated peers unless explicitly aggregated)
                env = manager.build_local_envelope(redact=True)
                self._send_json({"ok": True, "nodes": [env], "alerts": env.get("alerts") or []})
                return

            if path == "/mesh/v1/stream":
                client = self._require_auth()
                if client is None:
                    return
                self._stream_sse(str(client["peer_id"]))
                return

            if path == "/mesh/v1/probe/metrics":
                if self._require_auth() is None:
                    return
                self._handle_probe_metrics(qs)
                return

            if path == "/mesh/v1/research/overview":
                if self._require_auth() is None:
                    return
                self._handle_research_overview()
                return

            self._send_json({"ok": False, "error": f"Unknown mesh gateway endpoint: {path}"}, 404)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            path = urllib.parse.unquote(parsed.path)
            body = self._read_json()
            if body is None:
                return

            if path == "/mesh/v1/pair/claim":
                res = manager.pairing.claim_pair_code(
                    pair_code=str(body.get("pair_code") or ""),
                    client_label=str(body.get("client_label") or ""),
                    device_kind=str(body.get("device_kind") or "macos_app"),
                    client_node_id=str(body.get("client_node_id") or ""),
                )
                status = 200 if res.get("ok") else int(res.get("status") or 403)
                self._send_json(res, status)
                return

            if path == "/mesh/v1/session/exchange":
                res = manager.pairing.exchange_web_session(
                    pair_code=str(body.get("code") or body.get("pair_code") or ""),
                    peer_token=str(body.get("peer_token") or ""),
                    peer_id=str(body.get("peer_id") or ""),
                    user_agent=str(self.headers.get("User-Agent") or ""),
                )
                if not res.get("ok"):
                    self._send_json({"ok": False, "error": res.get("error") or "Exchange failed"}, int(res.get("status") or 403))
                    return
                cookie_parts = [
                    f"{SESSION_COOKIE_NAME}={res['session_cookie']}",
                    "Path=/mesh",
                    "HttpOnly",
                    "SameSite=Strict",
                    f"Max-Age={int(res['max_age'])}",
                ]
                if tls_enabled:
                    cookie_parts.append("Secure")
                self._send_json(
                    {"ok": True, "peer_id": res["peer_id"], "role": res["role"]},
                    200,
                    extra_headers={"Set-Cookie": "; ".join(cookie_parts)},
                )
                return

            if path == "/mesh/v1/session/logout":
                cookie_parts = [
                    f"{SESSION_COOKIE_NAME}=",
                    "Path=/mesh",
                    "HttpOnly",
                    "SameSite=Strict",
                    "Max-Age=0",
                ]
                if tls_enabled:
                    cookie_parts.append("Secure")
                self._send_json({"ok": True}, 200, extra_headers={"Set-Cookie": "; ".join(cookie_parts)})
                return

            if path == "/mesh/v1/rpc":
                if self._require_auth() is None:
                    return
                self._send_json(
                    {
                        "ok": False,
                        "code": "ROLE_NOT_ENABLED",
                        "error": "Remote RPC actions (operator/admin role) are reserved for Phase 3.",
                    },
                    403,
                )
                return

            self._send_json({"ok": False, "error": f"Unknown mesh POST endpoint: {path}"}, 404)

        def _stream_sse(self, peer_id: str) -> None:
            self.close_connection = True
            with contextlib.suppress(OSError):
                self.connection.settimeout(30.0)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()

            q = manager.remote_sse.subscribe(peer_id)
            try:
                initial = manager.build_local_envelope(redact=True)
                init_frame = (
                    f"id: {initial['seq']}\n"
                    f"event: snapshot\n"
                    f"data: {json.dumps(initial, ensure_ascii=False, separators=(',', ':'))}\n\n"
                ).encode("utf-8")
                self.wfile.write(init_frame)
                self.wfile.flush()

                while True:
                    try:
                        msg = q.get(timeout=15.0)
                        if msg is None:
                            break
                        self.wfile.write(msg)
                        self.wfile.flush()
                    except queue.Empty:
                        hb = f"event: heartbeat\ndata: {json.dumps({'ts': mesh_federation._iso_utc()})}\n\n".encode("utf-8")
                        self.wfile.write(hb)
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError):
                pass
            finally:
                manager.remote_sse.unsubscribe(q)

        def _handle_probe_metrics(self, qs: dict[str, list[str]]) -> None:
            cfg = manager.store.load_config()
            if not cfg["privacy"].get("share_live_probe", True):
                self._send_json({"ok": False, "error": "Live probe sharing is disabled on host"}, 403)
                return
            store = manager.research_store
            if store is None:
                self._send_json({"ok": True, "series": {}, "telemetry": []})
                return
            run_id = (qs.get("run_id") or [""])[0].strip()
            host = (qs.get("host") or [""])[0].strip()
            ws = store.active_workspace
            series: dict[str, Any] = {}
            if run_id:
                with contextlib.suppress(Exception):
                    keys = store.list_metric_keys([run_id], ws_name=ws)
                    series = store.query_metrics([run_id], keys[:12], max_points=240, ws_name=ws)
            telemetry: list[dict[str, Any]] = []
            with contextlib.suppress(Exception):
                ticks = store.list_telemetry(limit=120, ws_name=ws)
                if host:
                    ticks = [t for t in ticks if t.get("host") == host]
                telemetry = ticks
            self._send_json({"ok": True, "run_id": run_id, "host": host, "series": series, "telemetry": telemetry})

        def _handle_research_overview(self) -> None:
            cfg = manager.store.load_config()
            if not cfg["privacy"].get("share_research_overview", True):
                self._send_json({"ok": False, "error": "Research overview sharing is disabled on host"}, 403)
                return
            store = manager.research_store
            if store is None:
                self._send_json({"ok": True, "workspace": "", "runs": []})
                return
            ws = store.active_workspace
            runs = store.list_runs(ws_name=ws)[:25]
            safe_runs = [
                {
                    "id": r.get("id"),
                    "name": r.get("name"),
                    "status": r.get("status"),
                    "domain": r.get("domain"),
                    "group_id": r.get("group_id"),
                    "summary": r.get("summary"),
                    "created_at": r.get("created_at"),
                }
                for r in runs
            ]
            self._send_json({"ok": True, "workspace": ws, "runs": safe_runs})

    return MeshGatewayHandler


class _ReusableMeshHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = None
        with contextlib.suppress(Exception):
            import sys

            exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError, TimeoutError, ssl.SSLError, OSError)):
            return
        super().handle_error(request, client_address)


class MeshGatewayServer:
    """Thread-managed HTTPS/HTTP gateway server bound separately from :8790."""

    def __init__(
        self,
        manager: mesh_federation.MeshFederationManager,
        *,
        bind_host: str = "127.0.0.1",
        bind_port: int = mesh_federation.DEFAULT_GATEWAY_PORT,
        ssl_context: ssl.SSLContext | None = None,
        ui_dir: Path | None = None,
    ) -> None:
        self.manager = manager
        self.bind_host = bind_host
        self.bind_port = int(bind_port)
        self.ssl_context = ssl_context
        self.tls_enabled = ssl_context is not None
        self.ui_dir = ui_dir or (Path(__file__).resolve().parent / "research_ui")
        self._httpd: _ReusableMeshHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def is_running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    def start(self) -> int:
        handler_cls = _make_gateway_handler(self.manager, self.ui_dir, self.tls_enabled)
        httpd = _ReusableMeshHTTPServer((self.bind_host, self.bind_port), handler_cls)
        if self.ssl_context is not None:
            httpd.socket = self.ssl_context.wrap_socket(httpd.socket, server_side=True)
        self.bind_port = int(httpd.server_port)
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name=f"mesh-gw-{self.bind_port}", daemon=True)
        self._thread.start()
        return self.bind_port

    def stop(self) -> None:
        httpd = self._httpd
        self._httpd = None
        if httpd is not None:
            with contextlib.suppress(Exception):
                httpd.shutdown()
            with contextlib.suppress(Exception):
                httpd.server_close()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
