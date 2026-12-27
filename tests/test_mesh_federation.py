"""Comprehensive offline tests for EpochDesk Mesh Federation & Gateway (RFC-001 Phase 1)."""

from __future__ import annotations

import http.client
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import epochdesk_mcp
import mesh_federation
import research_server


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class PrivacyRedactionTests(unittest.TestCase):
    def test_colab_redaction_masks_email_and_strips_secrets(self) -> None:
        raw = {
            "ok": True,
            "logged_in": True,
            "email": "alice.researcher@gmail.com",
            "paid_balance": 88.5,
            "burn_rate_hourly": 2.4,
            "active_assignments": 1,
            "eligible_gpus": ["A100", "T4"],
            "webhook_url": "https://secret.webhook.example/hook",
            "admin_password": "super-secret-password",
            "oauth_token": "ya29.secret",
            "error": "Failed reading /Users/alice/private/key",
        }
        redacted = mesh_federation.redact_colab_snapshot(
            raw,
            {"share_colab": True, "mask_colab_email": True},
        )
        assert redacted is not None
        self.assertEqual(redacted["email"], "al***@g***.com")
        self.assertNotIn("webhook_url", redacted)
        self.assertNotIn("admin_password", redacted)
        self.assertNotIn("oauth_token", redacted)
        self.assertNotIn("/Users/alice", redacted["error"])
        self.assertIn("~", redacted["error"])

    def test_ssh_redaction_masks_hostname_and_respects_disable(self) -> None:
        snaps = [
            {
                "alias": "lab-a100",
                "ok": True,
                "connected": True,
                "hostname": "10.22.33.44",
                "identity_file": "/Users/alice/.ssh/id_ed25519",
                "gpus": [{"index": 0, "name": "A100", "util_pct": 95.0, "vram_used_mb": 32000, "vram_total_mb": 81920}],
            }
        ]
        masked = mesh_federation.redact_ssh_snapshots(
            snaps, {"share_ssh": True, "mask_ssh_hostname_ip": True}
        )
        self.assertEqual(len(masked), 1)
        self.assertTrue(masked[0]["hostname"].startswith("ssh-host#"))
        self.assertNotIn("identity_file", masked[0])

        disabled = mesh_federation.redact_ssh_snapshots(snaps, {"share_ssh": False})
        self.assertEqual(disabled, [])


class PairingGatewayAndFederationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.host_dir = self.root / "host_a"
        self.client_dir = self.root / "client_b"
        self.ws_dir = self.root / "workspaces"

        self.host_port = _free_port()
        self.client_port = _free_port()
        self.host_mgr = mesh_federation.MeshFederationManager(base_dir=self.host_dir, auto_start=False)
        self.client_mgr = mesh_federation.MeshFederationManager(base_dir=self.client_dir, auto_start=False)
        self.client_mgr.store.save_config(
            {
                "enabled": False,
                "display_name": "Home-Mac-B",
                "gateway": {"port": self.client_port, "lan_expose": False, "tls_enabled": True},
                "transport": {"mode": "lan_direct", "lan_mdns_enabled": False},
            }
        )
        self.client_mgr._resolve_gateway_bind_host = lambda _cfg: "127.0.0.1"  # type: ignore[method-assign]

        # Configure Host A in LAN TLS mode on ephemeral port
        self.host_mgr.store.save_config(
            {
                "enabled": True,
                "display_name": "Office-Mac-A",
                "gateway": {"port": self.host_port, "lan_expose": False, "tls_enabled": True},
                "transport": {"mode": "lan_direct", "lan_mdns_enabled": False},
            }
        )
        # Bind strictly to 127.0.0.1 in tests
        self.host_mgr._resolve_gateway_bind_host = lambda _cfg: "127.0.0.1"  # type: ignore[method-assign]
        self.host_mgr._advertisable_endpoints = lambda _cfg: [  # type: ignore[method-assign]
            {"kind": "lan", "host": "127.0.0.1", "port": self.host_port}
        ]
        self.host_mgr.start()

    def tearDown(self) -> None:
        self.client_mgr.stop()
        self.host_mgr.stop()
        self.tmp.cleanup()

    def _connect_host(self, pin: str = "") -> http.client.HTTPConnection:
        cfg = self.host_mgr.store.load_config()
        use_tls = bool(cfg["gateway"].get("tls_enabled")) and bool(cfg["gateway"].get("tls_cert_sha256"))
        return self.client_mgr.transport.open_http_connection(
            host="127.0.0.1",
            port=self.host_port,
            use_tls=use_tls,
            tls_cert_sha256=pin or cfg["gateway"].get("tls_cert_sha256", ""),
            transport_kind="lan",
            timeout=5.0,
        )

    def test_unauthenticated_access_blocked_and_ping_minimal(self) -> None:
        conn = self._connect_host()
        try:
            conn.request("GET", "/mesh/v1/ping")
            resp = conn.getresponse()
            ping = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual(ping["display_name"], "Office-Mac-A")
            self.assertNotIn("colab_snapshot", ping)

            conn.request("GET", "/mesh/v1/snapshot")
            resp2 = conn.getresponse()
            resp2.read()
            self.assertEqual(resp2.status, 401)
        finally:
            conn.close()

    def test_single_use_pairing_browser_cookie_and_instant_revocation(self) -> None:
        inv = self.host_mgr.create_invite(role="viewer", ttl_sec=120, label="Phone")
        self.assertTrue(inv["ok"])
        pair_code = inv["pair_code"]

        # Exchange one-time code for browser HttpOnly cookie
        conn = self._connect_host()
        try:
            body = json.dumps({"code": pair_code}).encode("utf-8")
            conn.request(
                "POST",
                "/mesh/v1/session/exchange",
                body=body,
                headers={"Content-Type": "application/json", "User-Agent": "Mozilla/5.0 (iPhone)"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            set_cookie = resp.getheader("Set-Cookie") or ""
            self.assertEqual(resp.status, 200)
            self.assertTrue(data["ok"])
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Strict", set_cookie)
            cookie_pair = set_cookie.split(";", 1)[0]
            peer_id = data["peer_id"]

            # Replaying the same one-time code must fail with 403
            conn.request("POST", "/mesh/v1/session/exchange", body=body, headers={"Content-Type": "application/json"})
            resp_replay = conn.getresponse()
            resp_replay.read()
            self.assertEqual(resp_replay.status, 403)

            # Authenticated snapshot succeeds with cookie
            conn.request("GET", "/mesh/v1/snapshot", headers={"Cookie": cookie_pair})
            resp_snap = conn.getresponse()
            snap = json.loads(resp_snap.read().decode("utf-8"))
            self.assertEqual(resp_snap.status, 200)
            self.assertEqual(snap["node"]["display_name"], "Office-Mac-A")

            # Phase 3 RPC returns 403 ROLE_NOT_ENABLED
            conn.request("POST", "/mesh/v1/rpc", body=b"{}", headers={"Cookie": cookie_pair, "Content-Type": "application/json"})
            resp_rpc = conn.getresponse()
            rpc_data = json.loads(resp_rpc.read().decode("utf-8"))
            self.assertEqual(resp_rpc.status, 403)
            self.assertEqual(rpc_data["code"], "ROLE_NOT_ENABLED")

            # Start SSE stream in background and verify revocation cuts it off quickly
            sse_closed = threading.Event()

            def _watch_sse() -> None:
                c2 = self._connect_host()
                try:
                    c2.request("GET", "/mesh/v1/stream", headers={"Cookie": cookie_pair})
                    r2 = c2.getresponse()
                    r2.fp.readline()  # read initial snapshot frame
                    while True:
                        chunk = r2.fp.readline()
                        if not chunk:
                            break
                except Exception:
                    pass
                finally:
                    sse_closed.set()
                    c2.close()

            t = threading.Thread(target=_watch_sse, daemon=True)
            t.start()
            time.sleep(0.25)

            rev = self.host_mgr.revoke_inbound_peer(peer_id)
            self.assertTrue(rev["ok"])
            self.assertGreaterEqual(rev["disconnected_streams"], 1)
            self.assertTrue(sse_closed.wait(timeout=2.0), "SSE stream should close immediately on peer revoke")

            # Cookie must now be rejected with 401
            conn.request("GET", "/mesh/v1/snapshot", headers={"Cookie": cookie_pair})
            resp_after = conn.getresponse()
            resp_after.read()
            self.assertEqual(resp_after.status, 401)
        finally:
            conn.close()

    def test_end_to_end_two_node_federation_and_duplicate_alias_isolation(self) -> None:
        fake_host_monitor = {
            "ok": True,
            "config": {"watched_processes": []},
            "colab_snapshot": {
                "ok": True,
                "logged_in": True,
                "email": "host.owner@gmail.com",
                "paid_balance": 120.0,
                "burn_rate_hourly": 1.9,
                "active_assignments": 1,
                "eligible_gpus": ["H100", "A100"],
            },
            "ssh_snapshots": [
                {"alias": "gpu1", "ok": True, "connected": True, "hostname": "10.0.0.8", "gpus": [{"index": 0, "name": "H100", "util_pct": 88.0, "vram_used_mb": 40960, "vram_total_mb": 81920}]}
            ],
            "alerts": [
                {"id": "alt-1", "rule": "temp", "level": "warning", "backend": "ssh", "target": "gpu1", "title": "GPU Warm", "message": "86C", "created_at": "2026-12-27T12:00:00Z", "acknowledged": False}
            ],
            "last_poll_at": "2026-12-27T12:00:00Z",
        }
        with mock.patch("machine_monitor.get_state_payload", return_value=fake_host_monitor):
            self.host_mgr.update_local_colab_queue({"active": True, "gpu": "H100", "attempt": 4, "status": "retrying"})
            inv = self.host_mgr.create_invite(role="viewer")
            join_res = self.client_mgr.join_with_pair_uri(pair_uri=inv["pair_uri"])
            self.assertTrue(join_res["ok"], msg=join_res)

            # Verify raw peer_token is NOT stored on host's mesh_peers.json
            host_peers_raw = self.host_mgr.store.peers_path.read_text(encoding="utf-8")
            client_tok = self.client_mgr.store.get_secret(f"host_token:{self.host_mgr.store.load_config()['node_id']}")
            self.assertTrue(client_tok.startswith("edtok_"))
            self.assertNotIn(client_tok, host_peers_raw)

            # Wait for client subscriber to receive snapshot from host
            deadline = time.time() + 4.0
            fed = {}
            while time.time() < deadline:
                fed = self.client_mgr.get_federated_payload()
                remotes = [n for n in fed["nodes"] if not n["node"]["is_local"]]
                if remotes and remotes[0]["node"]["status"] == "online" and remotes[0]["colab_snapshot"]:
                    break
                time.sleep(0.1)

            remotes = [n for n in fed["nodes"] if not n["node"]["is_local"]]
            self.assertEqual(len(remotes), 1)
            rem = remotes[0]
            self.assertEqual(rem["node"]["status"], "online")
            self.assertEqual(rem["colab_snapshot"]["email"], "ho***@g***.com")
            self.assertEqual(rem["colab_queue"]["gpu"], "H100")
            self.assertEqual(rem["colab_queue"]["attempt"], 4)
            # Both local and remote had alert `alt-1` on `gpu1`, composite_id must keep them distinct
            comp_ids = [a["composite_id"] for a in fed["alerts"]]
            self.assertEqual(len(comp_ids), len(set(comp_ids)))
            self.assertGreaterEqual(len(comp_ids), 2)

    def test_research_server_mounts_mesh_api_and_mcp_tools(self) -> None:
        port = _free_port()
        with mock.patch.dict(os.environ, {"EPOCHDESK_MESH_DIR": str(self.root / "srv_mesh")}):
            httpd, store = research_server.create_server(
                host="127.0.0.1",
                port=port,
                workspace_root=self.ws_dir,
                start_probe=False,
            )
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                conn.request("GET", "/api/mesh/status")
                r = conn.getresponse()
                data = json.loads(r.read().decode("utf-8"))
                self.assertEqual(r.status, 200)
                self.assertTrue(data["ok"])

                # Cross-origin blocked on local-only /api/mesh/*
                conn.request("GET", "/api/mesh/status", headers={"Origin": "https://evil.example"})
                r_cors = conn.getresponse()
                r_cors.read()
                self.assertEqual(r_cors.status, 403)
                conn.close()

                # MCP tools wired cleanly
                with mock.patch.object(epochdesk_mcp, "RESEARCH_URL", f"http://127.0.0.1:{port}"):
                    mp = epochdesk_mcp.call_tool("mesh_peers", {})
                    self.assertTrue(mp["ok"])
                    ms = epochdesk_mcp.call_tool("monitor_status", {"node": "all"})
                    self.assertTrue(ms["ok"])
                    self.assertIn("nodes", ms)
                    cs = epochdesk_mcp.call_tool("colab_status", {"node": "all"})
                    self.assertTrue(cs["ok"])
                    sh = epochdesk_mcp.call_tool("ssh_hosts", {"node": "all"})
                    self.assertTrue(sh["ok"])
            finally:
                httpd.shutdown()
                httpd.server_close()


if __name__ == "__main__":
    unittest.main()
