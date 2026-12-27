"""Offline security, consent-gate, supply-chain & SOCKS5 tests for `mesh_transport.py` (RFC-001 Phase 2)."""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import socket
import stat
import struct
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

import mesh_federation
import mesh_transport


class _FakeProcess:
    def __init__(self, args: list[str], stdout_lines: list[str] | None = None) -> None:
        self.args = list(args)
        self.pid = 42424
        self._terminated = False
        self.stdout = io.StringIO("\n".join(stdout_lines or []) + "\n")

    def poll(self) -> int | None:
        return 0 if self._terminated else None

    def terminate(self) -> None:
        self._terminated = True

    def kill(self) -> None:
        self._terminated = True

    def wait(self, timeout: float | None = None) -> int:
        self._terminated = True
        return 0


class ConsentGateAndTomlTests(unittest.TestCase):
    def test_community_public_relay_hard_blocked_without_consent(self) -> None:
        et_cfg = {
            "relay_mode": "community_public",
            "community_peers": ["tcp://public.easytier.top:11010"],
            "public_relay_consent": {
                "accepted": False,
                "consent_version": 1,
                "acknowledged_peers": [],
            },
        }
        with self.assertRaises(mesh_transport.ConsentRequiredError) as ctx:
            mesh_transport.build_easytier_toml(
                node_id="ednode_1234567890abcdef",
                display_name="Lab Mac",
                network_name="ed_net",
                network_secret="super_secret_token",
                rpc_portal_port=19820,
                socks5_port=19870,
                et_cfg=et_cfg,
            )
        self.assertEqual(ctx.exception.code, "CONSENT_REQUIRED")
        self.assertIn("tcp://public.easytier.top:11010", ctx.exception.peers)

    def test_community_public_relay_succeeds_after_explicit_consent(self) -> None:
        et_cfg = {
            "relay_mode": "community_public",
            "community_peers": ["tcp://public.easytier.top:11010"],
            "public_relay_consent": {
                "accepted": True,
                "consent_version": mesh_transport.CURRENT_CONSENT_VERSION,
                "acknowledged_peers": ["tcp://public.easytier.top:11010"],
            },
        }
        toml = mesh_transport.build_easytier_toml(
            node_id="ednode_1234567890abcdef",
            display_name="Lab Mac",
            network_name="ed_net",
            network_secret="secret_val_123",
            rpc_portal_port=19820,
            socks5_port=19870,
            et_cfg=et_cfg,
        )
        self.assertIn("no_tun = true", toml)
        self.assertIn("enable_exit_node = false", toml)
        self.assertIn('rpc_portal = "127.0.0.1:19820"', toml)
        self.assertIn('socks5_proxy = "socks5://127.0.0.1:19870"', toml)
        self.assertIn('uri = "tcp://public.easytier.top:11010"', toml)

    def test_lan_only_emits_no_external_peers_and_custom_validates_uri(self) -> None:
        lan_toml = mesh_transport.build_easytier_toml(
            node_id="ednode_abcdef1234567890",
            display_name="Office",
            network_name="ed_lan",
            network_secret="sec",
            rpc_portal_port=19821,
            socks5_port=19871,
            et_cfg={"relay_mode": "lan_only"},
        )
        self.assertNotIn("[[peer]]", lan_toml)

        custom_toml = mesh_transport.build_easytier_toml(
            node_id="ednode_abcdef1234567890",
            display_name="Office",
            network_name="ed_custom",
            network_secret="sec",
            rpc_portal_port=19822,
            socks5_port=19872,
            et_cfg={"relay_mode": "custom_self_hosted", "custom_peers": ["wss://relay.my-lab.edu:11012"]},
        )
        self.assertIn('uri = "wss://relay.my-lab.edu:11012"', custom_toml)

        with self.assertRaises(ValueError):
            mesh_transport.normalize_peer_uri("http://bad-scheme.example:11010")

    def test_api_config_enforces_consent_gate_409_and_accepts_confirmed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = mesh_federation.MeshFederationManager(base_dir=Path(td), auto_start=False)
            payload, status = mgr.handle_local_api(
                "POST",
                "/api/mesh/config",
                {},
                {
                    "enabled": True,
                    "transport": {
                        "mode": "easytier",
                        "easytier": {"relay_mode": "community_public"},
                    },
                },
            )
            self.assertEqual(status, 409)
            self.assertEqual(payload["code"], "CONSENT_REQUIRED")

            # Confirming consent saves cleanly (auto_start=False so no real binary needed)
            payload2, status2 = mgr.handle_local_api(
                "POST",
                "/api/mesh/config",
                {},
                {
                    "enabled": True,
                    "consent_confirmed": True,
                    "acknowledged_peers": list(mesh_transport.DEFAULT_COMMUNITY_PEERS),
                    "transport": {
                        "mode": "easytier",
                        "easytier": {"relay_mode": "community_public"},
                    },
                },
            )
            self.assertEqual(status2, 200)
            self.assertTrue(payload2["config"]["transport"]["easytier"]["public_relay_consent"]["accepted"])


class BinaryManagerSupplyChainTests(unittest.TestCase):
    def _make_zip_bytes(self, entries: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for name, content in entries.items():
                zf.writestr(name, content)
        return buf.getvalue()

    def test_checksum_mismatch_rejected_and_temp_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bm = mesh_transport.MeshBinaryManager(managed_root=Path(td) / "bin", bundled_dir=Path(td) / "none", arch="arm64")
            bad_zip = self._make_zip_bytes({"easytier-core": b"bad", "easytier-cli": b"bad"})

            def _fake_fetch(_url: str, dst: Path, cb) -> None:
                dst.write_bytes(bad_zip)
                cb(len(bad_zip), len(bad_zip))

            res = bm.download_and_install(fetcher=_fake_fetch, verify_exec=False)
            self.assertFalse(res["ok"])
            self.assertEqual(res["code"], "CHECKSUM_MISMATCH")
            # Ensure temp download dir was cleaned up
            leftovers = list((Path(td) / "bin").glob("easytier-dl-*"))
            self.assertEqual(leftovers, [])

    def test_zip_slip_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            zp = Path(td) / "evil.zip"
            zp.write_bytes(self._make_zip_bytes({"../../etc/passwd": b"evil", "easytier-core": b"a", "easytier-cli": b"b"}))
            with self.assertRaises(mesh_transport.TransportError) as ctx:
                mesh_transport.MeshBinaryManager.safe_extract_easytier_zip(zp, Path(td) / "out")
            self.assertEqual(ctx.exception.code, "UNSAFE_ARCHIVE")

    def test_verified_download_installs_executable_pair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            valid_zip = self._make_zip_bytes(
                {
                    "easytier-macos-aarch64/easytier-core": b"#!/bin/sh\necho easytier 2.7.2\n",
                    "easytier-macos-aarch64/easytier-cli": b"#!/bin/sh\necho []\n",
                }
            )
            digest = hashlib.sha256(valid_zip).hexdigest()
            bm = mesh_transport.MeshBinaryManager(managed_root=Path(td) / "bin", bundled_dir=Path(td) / "none", arch="arm64")
            orig_manifest = bm.manifest_entry
            bm.manifest_entry = lambda: {**orig_manifest(), "sha256": digest, "size_bytes": len(valid_zip)}  # type: ignore[method-assign]

            def _fake_fetch(_url: str, dst: Path, cb) -> None:
                dst.write_bytes(valid_zip)
                cb(len(valid_zip), len(valid_zip))

            res = bm.download_and_install(fetcher=_fake_fetch, verify_exec=True)
            self.assertTrue(res["ok"], msg=res)
            self.assertTrue(res["installed"])
            self.assertTrue(os.access(res["core_path"], os.X_OK))
            self.assertTrue(os.access(res["cli_path"], os.X_OK))


class EasyTierDriverAndSocks5Tests(unittest.TestCase):
    def test_driver_uses_0600_toml_hides_secret_from_argv_and_parses_peers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = root / "fake_bin"
            bin_dir.mkdir()
            for name in ("easytier-core", "easytier-cli"):
                p = bin_dir / name
                p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                os.chmod(p, 0o755)

            bm = mesh_transport.MeshBinaryManager(managed_root=root / "managed", bundled_dir=bin_dir)
            launched: list[_FakeProcess] = []
            secret = "my_top_secret_256bit_key"

            def _fake_popen(args: list[str], **_kwargs):
                fp = _FakeProcess(args, stdout_lines=[f"booted with {secret} ok"])
                launched.append(fp)
                return fp

            peer_json = json.dumps(
                [
                    {"ipv4": "10.144.144.1/24", "hostname": "ed-1122334455-home", "cost": "Local", "nat_type": "FullCone"},
                    {"ipv4": "10.144.144.2/24", "hostname": "ed-aabbccddee-office", "cost": "p2p", "lat_ms": 14.2, "loss_rate": 0.0, "tunnel_proto": "udp"},
                    {"ipv4": "10.144.144.3/24", "hostname": "ed-9988776655-lab", "cost": "2", "lat_ms": 62.5, "loss_rate": 0.01, "tunnel_proto": "tcp"},
                ]
            )

            def _fake_cli(args: list[str], _timeout: float) -> tuple[int, str, str]:
                if args[-1] == "node":
                    return 0, json.dumps({"ipv4_addr": "10.144.144.1/24", "hostname": "ed-1122334455-home", "nat_type": "FullCone"}), ""
                if args[-1] == "peer":
                    return 0, peer_json, ""
                return 1, "", "unknown"

            drv = mesh_transport.EasyTierDriver(bm, runtime_dir=root / "rt", popen_factory=_fake_popen, cli_runner=_fake_cli)
            try:
                drv.start(
                    node_id="ednode_1122334455",
                    display_name="Home",
                    network_name="ed_mesh_1",
                    network_secret=secret,
                    et_cfg={"relay_mode": "lan_only"},
                )
                self.assertEqual(len(launched), 1)
                # Secret must NEVER appear in process argv
                self.assertNotIn(secret, " ".join(launched[0].args))
                toml_path = root / "rt" / "easytier.toml"
                self.assertTrue(toml_path.is_file())
                self.assertEqual(stat.S_IMODE(toml_path.stat().st_mode), 0o600)

                topo = drv.poll_topology()
                self.assertEqual(topo["virtual_ip"], "10.144.144.1")
                self.assertEqual(drv.resolve_peer_virtual_ip("ednode_aabbccddee"), "10.144.144.2")
                office = drv.find_peer_metrics("ednode_aabbccddee")
                assert office is not None
                self.assertEqual(office["connection_type"], "p2p")
                self.assertEqual(office["lat_ms"], 14.2)

                lab = drv.find_peer_metrics("ednode_9988776655")
                assert lab is not None
                self.assertEqual(lab["connection_type"], "relay")

                # Verify log redaction scrubbed the secret
                st = drv.get_status()
                for line in st["recent_logs"]:
                    self.assertNotIn(secret, line)
            finally:
                drv.stop()
                self.assertFalse((root / "rt" / "easytier.toml").exists())

    def test_pure_python_socks5_http_connection(self) -> None:
        # 1. Start minimal target HTTP server on loopback
        class _TargetHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                body = b'{"ok":true,"via":"socks5"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        target_srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _TargetHandler)
        target_port = target_srv.server_port
        threading.Thread(target=target_srv.serve_forever, daemon=True).start()

        # 2. Start minimal RFC 1928 SOCKS5 proxy on loopback
        proxy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        proxy_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        proxy_sock.bind(("127.0.0.1", 0))
        proxy_port = proxy_sock.getsockname()[1]
        proxy_sock.listen(4)
        stop_ev = threading.Event()

        def _relay(src: socket.socket, dst: socket.socket) -> None:
            try:
                while True:
                    chunk = src.recv(4096)
                    if not chunk:
                        break
                    dst.sendall(chunk)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                try:
                    src.close()
                except OSError:
                    pass

        def _serve_socks5() -> None:
            proxy_sock.settimeout(0.5)
            while not stop_ev.is_set():
                try:
                    client, _ = proxy_sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                # Handshake
                hdr = client.recv(3)
                if len(hdr) < 2 or hdr[0] != 5:
                    client.close()
                    continue
                client.sendall(b"\x05\x00")
                req = client.recv(4)
                atyp = req[3]
                if atyp == 1:
                    ip = socket.inet_ntoa(client.recv(4))
                else:
                    client.close()
                    continue
                dport = struct.unpack("!H", client.recv(2))[0]
                upstream = socket.create_connection((ip, dport), timeout=5.0)
                client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                threading.Thread(target=_relay, args=(client, upstream), daemon=True).start()
                threading.Thread(target=_relay, args=(upstream, client), daemon=True).start()

        threading.Thread(target=_serve_socks5, daemon=True).start()
        try:
            conn = mesh_transport.Socks5HTTPConnection(
                "127.0.0.1",
                port=target_port,
                timeout=5.0,
                socks5_proxy=("127.0.0.1", proxy_port),
            )
            conn.request("GET", "/hello")
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            conn.close()
            self.assertEqual(resp.status, 200)
            self.assertEqual(data["via"], "socks5")
        finally:
            stop_ev.set()
            proxy_sock.close()
            target_srv.shutdown()
            target_srv.server_close()


if __name__ == "__main__":
    unittest.main()
