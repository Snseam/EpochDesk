"""
EpochDesk Pluggable Mesh Transport Layer (`mesh_transport.py`)

Implements Layer 1 of RFC-001 (Distributed Multi-Device Federation & EasyTier Mesh):
  - Pure-stdlib RFC 1928 SOCKS5 TCP/HTTP(S) connector (zero PyPI dependencies)
  - Self-signed ECDSA P-256 TLS certificate manager + X.509 DER SHA-256 pinning
  - LAN IPv4 & existing overlay VPN (Tailscale / ZeroTier / EasyTier) auto-detection
  - macOS Bonjour/mDNS LAN discovery & service advertisement via built-in `dns-sd`
  - Managed EasyTier (`easytier-core` / `easytier-cli`) on-demand binary downloader
    with pinned release versions, mandatory SHA-256 verification & Zip-Slip protection
  - Privilegeless `--no-tun` EasyTier sidecar driver with `0600` TOML config,
    hard Consent Gate for default community public signaling/relay nodes,
    live topology/RTT polling (`easytier-cli -o json`), and sleep/wake recovery
"""

from __future__ import annotations

import atexit
import collections
import contextlib
import hashlib
import http.client
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Pinned EasyTier Release Manifest (Official GitHub Release)
# ---------------------------------------------------------------------------

EASYTIER_VERSION = "v2.7.2"
CURRENT_CONSENT_VERSION = 1

DEFAULT_COMMUNITY_PEERS: tuple[str, ...] = (
    "tcp://public.easytier.top:11010",
)

EASYTIER_RELEASE_MANIFEST: dict[str, dict[str, Any]] = {
    "arm64": {
        "version": EASYTIER_VERSION,
        "filename": f"easytier-macos-aarch64-{EASYTIER_VERSION}.zip",
        "sha256": "03f862277038030a58b875c2d091a3933727669bc1ad1ec77dda90bd15ccf9ab",
        "size_bytes": 39071391,
        "url": f"https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-macos-aarch64-{EASYTIER_VERSION}.zip",
    },
    "x86_64": {
        "version": EASYTIER_VERSION,
        "filename": f"easytier-macos-x86_64-{EASYTIER_VERSION}.zip",
        "sha256": "e9b7faff2c159d5a50d4a14c276f9115931d368df1950e717bca9895276f4797",
        "size_bytes": 43180991,
        "url": f"https://github.com/EasyTier/EasyTier/releases/download/{EASYTIER_VERSION}/easytier-macos-x86_64-{EASYTIER_VERSION}.zip",
    },
}

VALID_TRANSPORT_MODES = ("lan_direct", "external_vpn", "easytier")
VALID_RELAY_MODES = ("lan_only", "community_public", "custom_self_hosted")
VALID_PEER_URI_SCHEMES = ("tcp", "udp", "wg", "ws", "wss", "quic", "txt", "srv")

MDNS_SERVICE_TYPE = "_epochdesk._tcp"

DEFAULT_APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "EpochDesk"


class ConsentRequiredError(RuntimeError):
    """Raised when community public signaling/relay mode is requested without explicit user consent."""

    code = "CONSENT_REQUIRED"

    def __init__(self, message: str, peers: list[str] | None = None) -> None:
        super().__init__(message)
        self.peers = list(peers or [])


class TransportError(RuntimeError):
    """Generic mesh transport error."""

    def __init__(self, message: str, code: str = "TRANSPORT_ERROR") -> None:
        super().__init__(message)
        self.code = code


def mesh_base_dir() -> Path:
    env_dir = os.environ.get("EPOCHDESK_MESH_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    env_mon = os.environ.get("EPOCHDESK_MONITOR_DIR", "").strip()
    if env_mon:
        return Path(env_mon).expanduser().parent
    return DEFAULT_APP_SUPPORT_DIR


def host_arch() -> str:
    m = platform.machine().lower()
    if m in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


def _pick_free_loopback_port(preferred: int = 0, low: int = 19800, high: int = 19999) -> int:
    if preferred and 1024 <= preferred <= 65535:
        with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", preferred))
                return preferred
            except OSError:
                pass
    for candidate in range(low, high + 1):
        with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def normalize_peer_uri(raw: str) -> str:
    uri = str(raw or "").strip()
    if not uri:
        return ""
    parsed = urllib.parse.urlparse(uri)
    scheme = (parsed.scheme or "").lower()
    if scheme not in VALID_PEER_URI_SCHEMES:
        raise ValueError(f"Unsupported EasyTier peer URI scheme: {scheme!r} (expected one of {VALID_PEER_URI_SCHEMES})")
    if not parsed.hostname:
        raise ValueError(f"EasyTier peer URI missing host: {uri!r}")
    if any(ch in uri for ch in ("\n", "\r", '"', "'", "\x00")):
        raise ValueError("EasyTier peer URI contains illegal characters")
    return uri


def validate_relay_consent(et_cfg: dict[str, Any]) -> None:
    """Enforce explicit user consent before using default community public signaling/relay nodes."""
    relay_mode = str(et_cfg.get("relay_mode") or "lan_only").strip().lower()
    if relay_mode != "community_public":
        return
    consent = et_cfg.get("public_relay_consent")
    if not isinstance(consent, dict):
        consent = {}
    accepted = bool(consent.get("accepted"))
    version = int(consent.get("consent_version") or 0)
    peers = [str(p).strip() for p in (et_cfg.get("community_peers") or DEFAULT_COMMUNITY_PEERS) if str(p).strip()]
    ack_peers = {str(p).strip() for p in (consent.get("acknowledged_peers") or []) if str(p).strip()}
    if not accepted or version < CURRENT_CONSENT_VERSION:
        raise ConsentRequiredError(
            "Using default community public signaling/relay nodes requires explicit user confirmation.",
            peers=peers,
        )
    if peers and not set(peers).issubset(ack_peers):
        raise ConsentRequiredError(
            "Community public signaling/relay peer list changed; please review and confirm again.",
            peers=peers,
        )


def _toml_escape(value: str) -> str:
    return (
        str(value)
        .replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _sanitize_hostname(node_id: str, display_name: str = "") -> str:
    """Produce a deterministic EasyTier hostname encoding short node_id for DHCP IP resolution."""
    short_id = re.sub(r"[^a-zA-Z0-9]", "", node_id)[-10:].lower() or "node"
    slug = re.sub(r"[^a-zA-Z0-9-]+", "-", (display_name or "").lower()).strip("-")[:18]
    if slug:
        return f"ed-{short_id}-{slug}"
    return f"ed-{short_id}"


def extract_node_short_id_from_hostname(hostname: str) -> str:
    m = re.match(r"^ed-([a-z0-9]{6,12})(?:-|$)", (hostname or "").strip().lower())
    return m.group(1) if m else ""


# ---------------------------------------------------------------------------
# Pure-Python RFC 1928 SOCKS5 TCP & HTTP(S) Client (Zero External Deps)
# ---------------------------------------------------------------------------


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise OSError("Unexpected EOF during SOCKS5 handshake")
        buf.extend(chunk)
    return bytes(buf)


def socks5_connect(
    proxy_host: str,
    proxy_port: int,
    dst_host: str,
    dst_port: int,
    timeout: float = 10.0,
) -> socket.socket:
    """Open a TCP socket to (dst_host, dst_port) through an unauthenticated local SOCKS5 proxy."""
    sock = socket.create_connection((proxy_host, int(proxy_port)), timeout=timeout)
    try:
        sock.settimeout(timeout)
        # Greeting: VER=5, NMETHODS=1, METHOD=0 (No authentication)
        sock.sendall(b"\x05\x01\x00")
        resp = _recv_exact(sock, 2)
        if resp[0] != 0x05 or resp[1] != 0x00:
            raise OSError(f"SOCKS5 handshake rejected: {resp!r}")

        # Build CONNECT request
        addr_bytes: bytes
        try:
            ip_obj = ipaddress.ip_address(dst_host)
            if isinstance(ip_obj, ipaddress.IPv4Address):
                atyp = 0x01
                addr_bytes = ip_obj.packed
            else:
                atyp = 0x04
                addr_bytes = ip_obj.packed
        except ValueError:
            host_encoded = dst_host.encode("idna")
            if len(host_encoded) > 255:
                raise ValueError("SOCKS5 target hostname exceeds 255 bytes")
            atyp = 0x03
            addr_bytes = bytes([len(host_encoded)]) + host_encoded

        req = b"\x05\x01\x00" + bytes([atyp]) + addr_bytes + struct.pack("!H", int(dst_port))
        sock.sendall(req)

        hdr = _recv_exact(sock, 4)
        if hdr[0] != 0x05:
            raise OSError(f"Invalid SOCKS5 reply version: {hdr[0]}")
        if hdr[1] != 0x00:
            raise OSError(f"SOCKS5 connect failed with reply code 0x{hdr[1]:02x}")
        rep_atyp = hdr[3]
        if rep_atyp == 0x01:
            _recv_exact(sock, 4 + 2)
        elif rep_atyp == 0x04:
            _recv_exact(sock, 16 + 2)
        elif rep_atyp == 0x03:
            dlen = _recv_exact(sock, 1)[0]
            _recv_exact(sock, dlen + 2)
        else:
            raise OSError(f"Unknown SOCKS5 reply ATYP: {rep_atyp}")
        return sock
    except Exception:
        with contextlib.suppress(OSError):
            sock.close()
        raise


def normalize_cert_fingerprint(raw: str) -> str:
    txt = str(raw or "").strip().lower().removeprefix("sha256:")
    return txt.replace(":", "")


def verify_ssl_cert_pin(ssl_sock: ssl.SSLSocket, expected_sha256: str) -> None:
    expected = normalize_cert_fingerprint(expected_sha256)
    if not expected:
        return
    der = ssl_sock.getpeercert(binary_form=True)
    if not der:
        raise ssl.SSLError("Peer presented no TLS certificate for fingerprint verification")
    actual = hashlib.sha256(der).hexdigest().lower()
    if actual != expected:
        raise ssl.SSLError(
            f"TLS certificate fingerprint mismatch: expected sha256:{expected[:16]}..., got sha256:{actual[:16]}..."
        )


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection verifying peer leaf X.509 DER SHA-256 fingerprint (for self-signed LAN TLS)."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        timeout: float = 10.0,
        expected_cert_sha256: str = "",
        socks5_proxy: tuple[str, int] | None = None,
    ) -> None:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        super().__init__(host, port=port, timeout=timeout, context=ctx)
        self._expected_cert_sha256 = normalize_cert_fingerprint(expected_cert_sha256)
        self._socks5_proxy = socks5_proxy

    def connect(self) -> None:
        if self._socks5_proxy is not None:
            raw_sock = socks5_connect(
                self._socks5_proxy[0],
                self._socks5_proxy[1],
                self.host,
                self.port or 443,
                timeout=float(self.timeout or 10.0),
            )
        else:
            raw_sock = socket.create_connection((self.host, self.port or 443), self.timeout)
        ssl_sock = self._context.wrap_socket(raw_sock, server_hostname=self.host)
        try:
            verify_ssl_cert_pin(ssl_sock, self._expected_cert_sha256)
        except Exception:
            with contextlib.suppress(OSError):
                ssl_sock.close()
            raise
        self.sock = ssl_sock


class Socks5HTTPConnection(http.client.HTTPConnection):
    """HTTPConnection routed through local EasyTier `--no-tun` SOCKS5 proxy."""

    def __init__(
        self,
        host: str,
        port: int | None = None,
        *,
        timeout: float = 10.0,
        socks5_proxy: tuple[str, int],
    ) -> None:
        super().__init__(host, port=port, timeout=timeout)
        self._socks5_proxy = socks5_proxy

    def connect(self) -> None:
        self.sock = socks5_connect(
            self._socks5_proxy[0],
            self._socks5_proxy[1],
            self.host,
            self.port or 80,
            timeout=float(self.timeout or 10.0),
        )


# ---------------------------------------------------------------------------
# Network Interface, Existing VPN & TLS Certificate Management
# ---------------------------------------------------------------------------


def detect_network_interfaces() -> dict[str, Any]:
    """Detect local LAN IPv4 addresses and existing overlay VPN interfaces (Tailscale/ZeroTier/EasyTier)."""
    lan_ips: list[str] = []
    vpn_interfaces: list[dict[str, str]] = []
    primary_ip = ""

    # Quick outbound UDP socket trick for primary LAN IP (no packets sent)
    try:
        with contextlib.closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as s:
            s.connect(("192.0.2.1", 80))
            cand = s.getsockname()[0]
            if cand and not cand.startswith("127."):
                primary_ip = cand
    except OSError:
        pass

    # Parse `ifconfig` on macOS/BSD or `ip -4 addr` on Linux
    ifconfig = shutil.which("ifconfig")
    if ifconfig:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            proc = subprocess.run([ifconfig], check=False, capture_output=True, text=True, timeout=3)
            cur_iface = ""
            for line in proc.stdout.splitlines():
                m_if = re.match(r"^([a-zA-Z0-9_.:-]+):\s+flags=", line)
                if m_if:
                    cur_iface = m_if.group(1)
                    continue
                m_ip = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)\b", line)
                if not m_ip or not cur_iface:
                    continue
                ip_str = m_ip.group(1)
                try:
                    ip_obj = ipaddress.IPv4Address(ip_str)
                except ValueError:
                    continue
                if ip_obj.is_loopback or ip_obj.is_link_local:
                    continue
                # Classify overlay VPN vs LAN
                if ip_obj in ipaddress.IPv4Network("100.64.0.0/10"):
                    vpn_interfaces.append({"kind": "tailscale", "interface": cur_iface, "ip": ip_str})
                elif cur_iface.startswith(("utun", "tun", "wg", "zt", "feth")) and ip_obj.is_private:
                    kind = "zerotier" if cur_iface.startswith(("zt", "feth")) else (
                        "easytier" if ip_str.startswith(("10.144.", "10.126.")) else "vpn"
                    )
                    vpn_interfaces.append({"kind": kind, "interface": cur_iface, "ip": ip_str})
                elif ip_obj.is_private and ip_str not in lan_ips:
                    lan_ips.append(ip_str)

    if primary_ip and primary_ip not in lan_ips:
        try:
            p_obj = ipaddress.IPv4Address(primary_ip)
            if p_obj.is_private and not p_obj.is_loopback and not p_obj.is_link_local:
                lan_ips.insert(0, primary_ip)
        except ValueError:
            pass

    return {
        "primary_lan_ip": lan_ips[0] if lan_ips else primary_ip,
        "lan_ips": lan_ips,
        "vpn_interfaces": vpn_interfaces,
        "hostname": socket.gethostname(),
    }


class MeshTLSManager:
    """Manages self-signed ECDSA P-256 TLS keypair and X.509 DER SHA-256 fingerprint using system `openssl`."""

    def __init__(self, tls_dir: Path | None = None) -> None:
        self.tls_dir = tls_dir or (mesh_base_dir() / "config" / "mesh_tls")
        self.cert_path = self.tls_dir / "node.crt"
        self.key_path = self.tls_dir / "node.key"

    def ensure_certificate(self, node_id: str, extra_ips: list[str] | None = None) -> dict[str, Any]:
        openssl = shutil.which("openssl")
        if not openssl:
            return {"ok": False, "error": "openssl binary not found", "cert_path": "", "key_path": "", "fingerprint": ""}

        self.tls_dir.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.tls_dir, 0o700)

        if not (self.cert_path.is_file() and self.key_path.is_file()):
            ips = ["127.0.0.1"]
            net = detect_network_interfaces()
            for ip in net.get("lan_ips", []):
                if ip not in ips:
                    ips.append(ip)
            for v in net.get("vpn_interfaces", []):
                if v.get("ip") and v["ip"] not in ips:
                    ips.append(v["ip"])
            for ip in extra_ips or []:
                if ip and ip not in ips:
                    ips.append(ip)

            san_entries = ["DNS:localhost", f"DNS:{socket.gethostname()}"]
            for ip in ips[:12]:
                san_entries.append(f"IP:{ip}")
            san_value = ",".join(san_entries)

            with tempfile.NamedTemporaryFile("w", suffix=".cnf", delete=False, encoding="utf-8") as cf:
                cf.write(
                    "[req]\n"
                    "distinguished_name = req_distinguished_name\n"
                    "x509_extensions = v3_req\n"
                    "prompt = no\n"
                    "[req_distinguished_name]\n"
                    f"CN = EpochDesk-{node_id[:16]}\n"
                    "[v3_req]\n"
                    "keyUsage = critical, digitalSignature, keyEncipherment\n"
                    "extendedKeyUsage = serverAuth\n"
                    f"subjectAltName = {san_value}\n"
                )
                cfg_path = cf.name

            try:
                proc = subprocess.run(
                    [
                        openssl,
                        "req",
                        "-x509",
                        "-newkey",
                        "ec",
                        "-pkeyopt",
                        "ec_paramgen_curve:prime256v1",
                        "-nodes",
                        "-keyout",
                        str(self.key_path),
                        "-out",
                        str(self.cert_path),
                        "-days",
                        "1095",
                        "-config",
                        cfg_path,
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if proc.returncode != 0:
                    return {
                        "ok": False,
                        "error": f"openssl failed: {proc.stderr.strip()}",
                        "cert_path": "",
                        "key_path": "",
                        "fingerprint": "",
                    }
                with contextlib.suppress(OSError):
                    os.chmod(self.key_path, 0o600)
                    os.chmod(self.cert_path, 0o644)
            finally:
                with contextlib.suppress(OSError):
                    os.unlink(cfg_path)

        fp = self.compute_cert_sha256()
        return {
            "ok": bool(fp),
            "cert_path": str(self.cert_path),
            "key_path": str(self.key_path),
            "fingerprint": f"sha256:{fp}" if fp else "",
        }

    def compute_cert_sha256(self) -> str:
        if not self.cert_path.is_file():
            return ""
        try:
            pem_text = self.cert_path.read_text(encoding="ascii")
            der = ssl.PEM_cert_to_DER_cert(pem_text)
            return hashlib.sha256(der).hexdigest().lower()
        except (OSError, ValueError):
            return ""

    def build_server_ssl_context(self) -> ssl.SSLContext | None:
        if not (self.cert_path.is_file() and self.key_path.is_file()):
            return None
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        return ctx


# ---------------------------------------------------------------------------
# LAN Bonjour / mDNS Discovery & Advertisement (macOS `dns-sd`, zero deps)
# ---------------------------------------------------------------------------


class LanMdnsDriver:
    """Advertises and discovers `_epochdesk._tcp` nodes on the local network using macOS `dns-sd`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._reg_proc: subprocess.Popen[bytes] | None = None
        self._registered_port: int = 0
        self._registered_name: str = ""

    def start_advertising(self, display_name: str, port: int, node_id: str, version: str = "0.2.0") -> bool:
        dns_sd = shutil.which("dns-sd")
        if not dns_sd or port <= 0:
            return False
        safe_name = re.sub(r"[\r\n\t]+", " ", (display_name or "EpochDesk").strip())[:48] or "EpochDesk"
        with self._lock:
            if self._reg_proc is not None and self._reg_proc.poll() is None:
                if self._registered_port == port and self._registered_name == safe_name:
                    return True
                self._stop_locked()
            try:
                self._reg_proc = subprocess.Popen(
                    [
                        dns_sd,
                        "-R",
                        safe_name,
                        MDNS_SERVICE_TYPE,
                        "local",
                        str(int(port)),
                        f"node_id={node_id}",
                        f"ver={version}",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._registered_port = int(port)
                self._registered_name = safe_name
                return True
            except OSError:
                self._reg_proc = None
                return False

    def _stop_locked(self) -> None:
        proc = self._reg_proc
        self._reg_proc = None
        self._registered_port = 0
        self._registered_name = ""
        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(OSError):
                    proc.kill()

    def stop_advertising(self) -> None:
        with self._lock:
            self._stop_locked()

    def discover(self, timeout_sec: float = 1.6, exclude_node_id: str = "") -> list[dict[str, Any]]:
        dns_sd = shutil.which("dns-sd")
        if not dns_sd:
            return []
        raw_lines = self._run_timed([dns_sd, "-B", MDNS_SERVICE_TYPE, "local."], timeout_sec=timeout_sec)
        instances: list[str] = []
        for line in raw_lines:
            if " Add " in line and MDNS_SERVICE_TYPE in line:
                parts = line.split(MDNS_SERVICE_TYPE, 1)
                if len(parts) == 2:
                    inst = parts[1].strip()
                    if inst and inst not in instances:
                        instances.append(inst)

        results: list[dict[str, Any]] = []
        for inst in instances[:12]:
            resolved = self._resolve_instance(dns_sd, inst, timeout_sec=1.0)
            if not resolved:
                continue
            if exclude_node_id and resolved.get("node_id") == exclude_node_id:
                continue
            results.append(resolved)
        return results

    @staticmethod
    def _run_timed(cmd: list[str], timeout_sec: float) -> list[str]:
        proc: subprocess.Popen[str] | None = None
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                out, _ = proc.communicate(timeout=timeout_sec)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    out, _ = proc.communicate(timeout=0.5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, _ = proc.communicate()
            return (out or "").splitlines()
        except OSError:
            return []

    def _resolve_instance(self, dns_sd: str, instance_name: str, timeout_sec: float = 1.0) -> dict[str, Any] | None:
        lines = self._run_timed([dns_sd, "-L", instance_name, MDNS_SERVICE_TYPE, "local."], timeout_sec=timeout_sec)
        host_target = ""
        port = 0
        txt_map: dict[str, str] = {}
        for line in lines:
            m = re.search(r"can be reached at\s+([^\s:]+):(\d+)", line)
            if m:
                host_target = m.group(1).rstrip(".")
                port = int(m.group(2))
            for k in ("node_id", "ver"):
                mt = re.search(rf"\b{k}=([^\s]+)", line)
                if mt:
                    txt_map[k] = mt.group(1)
        if not host_target or port <= 0:
            return None

        resolved_ip = ""
        try:
            resolved_ip = socket.gethostbyname(host_target)
        except OSError:
            ip_lines = self._run_timed([dns_sd, "-G", "v4", host_target], timeout_sec=0.8)
            for il in ip_lines:
                mip = re.search(r"\b(\d+\.\d+\.\d+\.\d+)\b", il)
                if mip and not mip.group(1).startswith("127."):
                    resolved_ip = mip.group(1)
                    break

        return {
            "display_name": instance_name,
            "node_id": txt_map.get("node_id", ""),
            "version": txt_map.get("ver", ""),
            "hostname": host_target,
            "ip": resolved_ip or host_target,
            "port": port,
            "transport": "lan",
        }


# ---------------------------------------------------------------------------
# EasyTier On-Demand Binary Manager (SHA-256 Verified & Zip-Slip Safe)
# ---------------------------------------------------------------------------


class MeshBinaryManager:
    """Locates, downloads on demand, SHA-256 verifies, and extracts `easytier-core` & `easytier-cli`."""

    def __init__(
        self,
        *,
        managed_root: Path | None = None,
        bundled_dir: Path | None = None,
        arch: str | None = None,
    ) -> None:
        self.managed_root = managed_root or (mesh_base_dir() / "bin" / "easytier")
        self.bundled_dir = bundled_dir
        self.arch = arch or host_arch()
        self._lock = threading.Lock()
        self._download_state: dict[str, Any] = {
            "status": "idle",  # idle | downloading | verifying | extracting | ready | error
            "progress": 0.0,
            "bytes_downloaded": 0,
            "total_bytes": 0,
            "version": EASYTIER_VERSION,
            "error": "",
        }

    def manifest_entry(self) -> dict[str, Any]:
        return dict(EASYTIER_RELEASE_MANIFEST.get(self.arch) or EASYTIER_RELEASE_MANIFEST["arm64"])

    def _candidate_dirs(self, custom_dir: str = "") -> list[tuple[str, Path]]:
        cands: list[tuple[str, Path]] = []
        env_dir = os.environ.get("EPOCHDESK_EASYTIER_DIR", "").strip()
        if env_dir:
            cands.append(("env", Path(env_dir).expanduser()))
        if self.bundled_dir is not None:
            cands.append(("bundled", self.bundled_dir))
        else:
            # Check inside .app bundle Resources/bin/easytier relative to this script
            here = Path(__file__).resolve().parent
            cands.append(("bundled", here / "bin" / "easytier"))
        cands.append(("managed", self.managed_root / EASYTIER_VERSION))
        if custom_dir.strip():
            cands.append(("custom", Path(custom_dir.strip()).expanduser()))
        return cands

    @staticmethod
    def _has_pair(directory: Path) -> bool:
        core = directory / "easytier-core"
        cli = directory / "easytier-cli"
        return core.is_file() and os.access(core, os.X_OK) and cli.is_file() and os.access(cli, os.X_OK)

    def resolve(self, custom_dir: str = "") -> dict[str, Any]:
        for source, directory in self._candidate_dirs(custom_dir=custom_dir):
            if self._has_pair(directory):
                return {
                    "installed": True,
                    "source": source,
                    "version": EASYTIER_VERSION,
                    "core_path": str(directory / "easytier-core"),
                    "cli_path": str(directory / "easytier-cli"),
                    "directory": str(directory),
                }
        # Fallback: check system PATH (e.g. Homebrew)
        sys_core = shutil.which("easytier-core")
        sys_cli = shutil.which("easytier-cli")
        if sys_core and sys_cli:
            return {
                "installed": True,
                "source": "system_path",
                "version": "system",
                "core_path": sys_core,
                "cli_path": sys_cli,
                "directory": str(Path(sys_core).parent),
            }
        entry = self.manifest_entry()
        return {
            "installed": False,
            "source": "none",
            "version": entry["version"],
            "core_path": "",
            "cli_path": "",
            "directory": str(self.managed_root / entry["version"]),
            "expected_filename": entry["filename"],
            "expected_size_bytes": entry["size_bytes"],
            "expected_sha256": entry["sha256"],
        }

    def get_download_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._download_state)

    def _set_state(self, **kwargs: Any) -> None:
        with self._lock:
            self._download_state.update(kwargs)

    @staticmethod
    def _build_download_url(entry: dict[str, Any], mirror_base: str = "") -> str:
        mirror = (mirror_base or "").strip().rstrip("/")
        if not mirror:
            return str(entry["url"])
        if "{url}" in mirror:
            return mirror.replace("{url}", str(entry["url"]))
        if "{filename}" in mirror:
            return mirror.replace("{filename}", str(entry["filename"]))
        # Support GitHub proxy prefixes like https://ghfast.top/https://github.com/... or plain base URL
        if mirror.endswith("github.com") or "gh" in mirror.lower():
            return f"{mirror}/{entry['url']}"
        return f"{mirror}/{entry['filename']}"

    @staticmethod
    def safe_extract_easytier_zip(zip_path: Path, dest_dir: Path) -> tuple[Path, Path]:
        """Extract only `easytier-core` and `easytier-cli` with strict Zip-Slip path traversal checks."""
        dest_dir.mkdir(parents=True, exist_ok=True)
        extracted: dict[str, Path] = {}
        wanted = {"easytier-core", "easytier-cli"}

        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                raw_name = info.filename
                # Reject absolute paths, drive letters, null bytes, or parent traversals
                if not raw_name or raw_name.startswith(("/", "\\")) or "\x00" in raw_name:
                    raise TransportError(f"Unsafe zip entry path rejected: {raw_name!r}", code="UNSAFE_ARCHIVE")
                parts = Path(raw_name).parts
                if any(p in ("..", "") for p in parts):
                    raise TransportError(f"Zip-Slip traversal rejected: {raw_name!r}", code="UNSAFE_ARCHIVE")
                if info.is_dir():
                    continue
                # Reject symlinks inside zip (external_attr UNIX S_IFLNK = 0o120000)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise TransportError(f"Symlink entry rejected in archive: {raw_name!r}", code="UNSAFE_ARCHIVE")
                base = parts[-1]
                if base not in wanted:
                    continue
                target = (dest_dir / base).resolve()
                if target.parent != dest_dir.resolve():
                    raise TransportError(f"Target escaped destination directory: {raw_name!r}", code="UNSAFE_ARCHIVE")
                with zf.open(info, "r") as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=65536)
                os.chmod(target, 0o755)
                extracted[base] = target

        if "easytier-core" not in extracted or "easytier-cli" not in extracted:
            raise TransportError(
                "Archive is missing easytier-core or easytier-cli executables",
                code="INCOMPLETE_ARCHIVE",
            )
        return extracted["easytier-core"], extracted["easytier-cli"]

    def download_and_install(
        self,
        *,
        mirror_base: str = "",
        force: bool = False,
        fetcher: Callable[[str, Path, Callable[[int, int], None]], None] | None = None,
        verify_exec: bool = True,
    ) -> dict[str, Any]:
        entry = self.manifest_entry()
        target_dir = self.managed_root / entry["version"]
        if not force and self._has_pair(target_dir):
            self._set_state(status="ready", progress=1.0, error="")
            return {"ok": True, **self.resolve()}

        url = self._build_download_url(entry, mirror_base=mirror_base)
        expected_sha = str(entry["sha256"]).lower()
        expected_size = int(entry.get("size_bytes") or 0)

        self.managed_root.mkdir(parents=True, exist_ok=True)
        self._set_state(
            status="downloading",
            progress=0.0,
            bytes_downloaded=0,
            total_bytes=expected_size,
            version=entry["version"],
            error="",
        )

        tmp_dir = Path(tempfile.mkdtemp(prefix="easytier-dl-", dir=str(self.managed_root)))
        zip_path = tmp_dir / entry["filename"]
        stage_dir = tmp_dir / "stage"

        def _on_progress(done: int, total: int) -> None:
            eff_total = total if total > 0 else expected_size
            prog = min(0.95, done / eff_total) if eff_total > 0 else 0.0
            self._set_state(bytes_downloaded=done, total_bytes=eff_total, progress=round(prog, 4))

        try:
            if fetcher is not None:
                fetcher(url, zip_path, _on_progress)
            else:
                req = urllib.request.Request(url, headers={"User-Agent": "EpochDesk-Mesh/0.2"})
                with urllib.request.urlopen(req, timeout=60) as resp, zip_path.open("wb") as fh:
                    total_hdr = int(resp.headers.get("Content-Length") or expected_size or 0)
                    done = 0
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        _on_progress(done, total_hdr)

            # Mandatory SHA-256 verification before extracting any file
            self._set_state(status="verifying", progress=0.96)
            hasher = hashlib.sha256()
            with zip_path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(65536), b""):
                    hasher.update(chunk)
            actual_sha = hasher.hexdigest().lower()
            if actual_sha != expected_sha:
                raise TransportError(
                    f"EasyTier SHA-256 verification failed: expected {expected_sha[:16]}..., got {actual_sha[:16]}...",
                    code="CHECKSUM_MISMATCH",
                )

            self._set_state(status="extracting", progress=0.98)
            core_bin, cli_bin = self.safe_extract_easytier_zip(zip_path, stage_dir)

            # Clear macOS quarantine attribute if present
            if sys.platform == "darwin":
                xattr = shutil.which("xattr")
                if xattr:
                    with contextlib.suppress(OSError, subprocess.SubprocessError):
                        subprocess.run(
                            [xattr, "-d", "com.apple.quarantine", str(core_bin), str(cli_bin)],
                            check=False,
                            capture_output=True,
                            timeout=5,
                        )

            if verify_exec:
                ver_proc = subprocess.run([str(core_bin), "--version"], check=False, capture_output=True, text=True, timeout=10)
                if ver_proc.returncode != 0:
                    raise TransportError(
                        f"EasyTier binary self-test failed: {ver_proc.stderr.strip() or ver_proc.stdout.strip()}",
                        code="SELF_TEST_FAILED",
                    )

            (stage_dir / "manifest.json").write_text(
                json.dumps(
                    {
                        "version": entry["version"],
                        "arch": self.arch,
                        "sha256": actual_sha,
                        "source_url": url,
                        "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            if target_dir.exists():
                shutil.rmtree(target_dir)
            os.replace(stage_dir, target_dir)

            self._set_state(status="ready", progress=1.0, error="")
            return {"ok": True, **self.resolve()}
        except (OSError, ValueError, TransportError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
            self._set_state(status="error", error=str(exc))
            code = getattr(exc, "code", "DOWNLOAD_FAILED")
            return {"ok": False, "code": code, "error": str(exc)}
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# EasyTier `--no-tun` Sidecar Driver
# ---------------------------------------------------------------------------


def build_easytier_toml(
    *,
    node_id: str,
    display_name: str,
    network_name: str,
    network_secret: str,
    rpc_portal_port: int,
    socks5_port: int,
    et_cfg: dict[str, Any],
) -> str:
    """Build a hardened `--no-tun` EasyTier TOML configuration (written with 0600 permissions)."""
    validate_relay_consent(et_cfg)
    relay_mode = str(et_cfg.get("relay_mode") or "lan_only").strip().lower()
    peers: list[str] = []
    if relay_mode == "community_public":
        raw_peers = et_cfg.get("community_peers") or list(DEFAULT_COMMUNITY_PEERS)
        peers = [normalize_peer_uri(p) for p in raw_peers if str(p).strip()]
    elif relay_mode == "custom_self_hosted":
        raw_peers = et_cfg.get("custom_peers") or []
        peers = [normalize_peer_uri(p) for p in raw_peers if str(p).strip()]

    et_hostname = _sanitize_hostname(node_id, display_name)
    virtual_ip_mode = str(et_cfg.get("virtual_ip_mode") or "dhcp").strip().lower()
    static_ip = str(et_cfg.get("static_virtual_ip") or "").strip()

    lines = [
        'instance_name = "epochdesk-mesh"',
        f'hostname = "{_toml_escape(et_hostname)}"',
    ]
    if virtual_ip_mode == "static" and static_ip:
        ipaddress.IPv4Interface(static_ip if "/" in static_ip else f"{static_ip}/24")
        lines.append(f'ipv4 = "{_toml_escape(static_ip)}"')
        lines.append("dhcp = false")
    else:
        lines.append("dhcp = true")

    lines.extend(
        [
            'listeners = ["tcp://0.0.0.0:11010", "udp://0.0.0.0:11010"]',
            f'rpc_portal = "127.0.0.1:{int(rpc_portal_port)}"',
            f'socks5_proxy = "socks5://127.0.0.1:{int(socks5_port)}"',
            "",
            "[network_identity]",
            f'network_name = "{_toml_escape(network_name)}"',
            f'network_secret = "{_toml_escape(network_secret)}"',
            "",
        ]
    )

    for uri in peers:
        lines.append("[[peer]]")
        lines.append(f'uri = "{_toml_escape(uri)}"')
        lines.append("")

    lines.extend(
        [
            "[flags]",
            "no_tun = true",
            "enable_encryption = true",
            "enable_ipv6 = true",
            "latency_first = true",
            "enable_exit_node = false",
            "no_relay_kcp = false",
            "",
        ]
    )
    return "\n".join(lines)


class EasyTierDriver:
    """Manages an unprivileged `easytier-core --no-tun` sidecar process and queries peer topology."""

    def __init__(
        self,
        binary_manager: MeshBinaryManager,
        *,
        runtime_dir: Path | None = None,
        popen_factory: Callable[..., Any] | None = None,
        cli_runner: Callable[[list[str], float], tuple[int, str, str]] | None = None,
    ) -> None:
        self.binary_manager = binary_manager
        self.runtime_dir = runtime_dir or (mesh_base_dir() / "runtime")
        self._popen_factory = popen_factory or subprocess.Popen
        self._cli_runner = cli_runner or self._default_cli_runner
        self._lock = threading.RLock()
        self._proc: Any = None
        self._toml_path: Path | None = None
        self._rpc_port: int = 0
        self._socks5_port: int = 0
        self._core_path: str = ""
        self._cli_path: str = ""
        self._started_at: float = 0.0
        self._last_error: str = ""
        self._last_config_hash: str = ""
        self._stop_event = threading.Event()
        self._poll_thread: threading.Thread | None = None
        self._log_tail: collections.deque[str] = collections.deque(maxlen=60)
        self._secret_to_redact: str = ""
        self._topology: dict[str, Any] = {
            "running": False,
            "virtual_ip": "",
            "hostname": "",
            "nat_type": "",
            "peers": [],
            "updated_at": "",
        }
        atexit.register(self.stop)

    @staticmethod
    def _default_cli_runner(args: list[str], timeout: float) -> tuple[int, str, str]:
        try:
            proc = subprocess.run(args, check=False, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, proc.stdout, proc.stderr
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, "", str(exc)

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def get_socks5_proxy(self) -> tuple[str, int] | None:
        with self._lock:
            if self._proc is not None and self._proc.poll() is None and self._socks5_port > 0:
                return ("127.0.0.1", self._socks5_port)
            return None

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {
                "running": running,
                "pid": getattr(self._proc, "pid", None) if running else None,
                "rpc_portal_port": self._rpc_port if running else 0,
                "socks5_port": self._socks5_port if running else 0,
                "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._started_at)) if running and self._started_at else "",
                "last_error": self._last_error,
                "topology": dict(self._topology),
                "binary": self.binary_manager.resolve(),
                "download": self.binary_manager.get_download_state(),
                "recent_logs": list(self._log_tail)[-12:],
            }

    def resolve_peer_virtual_ip(self, node_id: str) -> str:
        short_id = re.sub(r"[^a-zA-Z0-9]", "", node_id)[-10:].lower()
        if not short_id:
            return ""
        with self._lock:
            for peer in self._topology.get("peers") or []:
                hn = str(peer.get("hostname") or "").lower()
                if extract_node_short_id_from_hostname(hn) == short_id and peer.get("ipv4"):
                    return str(peer["ipv4"]).split("/")[0]
        return ""

    def find_peer_metrics(self, node_id: str, fallback_ip: str = "") -> dict[str, Any] | None:
        short_id = re.sub(r"[^a-zA-Z0-9]", "", node_id)[-10:].lower()
        with self._lock:
            for peer in self._topology.get("peers") or []:
                hn = str(peer.get("hostname") or "").lower()
                pip = str(peer.get("ipv4") or "").split("/")[0]
                if (short_id and extract_node_short_id_from_hostname(hn) == short_id) or (
                    fallback_ip and pip == fallback_ip
                ):
                    return dict(peer)
        return None

    def start(
        self,
        *,
        node_id: str,
        display_name: str,
        network_name: str,
        network_secret: str,
        et_cfg: dict[str, Any],
    ) -> dict[str, Any]:
        # Hard Consent Gate before touching any binary or socket
        validate_relay_consent(et_cfg)
        if not network_name.strip() or not network_secret.strip():
            raise TransportError("EasyTier network_name and network_secret are required", code="MISSING_CREDENTIALS")

        custom_dir = str(et_cfg.get("custom_binary_dir") or "")
        resolved = self.binary_manager.resolve(custom_dir=custom_dir)
        if not resolved.get("installed"):
            raise TransportError(
                "EasyTier binary is not installed yet. Download or install easytier-core first.",
                code="BINARY_NOT_INSTALLED",
            )

        with self._lock:
            rpc_port = _pick_free_loopback_port(int(et_cfg.get("rpc_portal_port") or 0), 19820, 19869)
            socks_port = _pick_free_loopback_port(int(et_cfg.get("socks5_port") or 0), 19870, 19950)
            toml_text = build_easytier_toml(
                node_id=node_id,
                display_name=display_name,
                network_name=network_name,
                network_secret=network_secret,
                rpc_portal_port=rpc_port,
                socks5_port=socks_port,
                et_cfg=et_cfg,
            )
            cfg_sig = hashlib.sha256(
                f"{node_id}|{display_name}|{network_name}|{network_secret}|{et_cfg.get('relay_mode')}|{et_cfg.get('community_peers')}|{et_cfg.get('custom_peers')}|{et_cfg.get('virtual_ip_mode')}|{et_cfg.get('static_virtual_ip')}".encode()
            ).hexdigest()
            if self._proc is not None and self._proc.poll() is None and self._last_config_hash == cfg_sig:
                return {"ok": True, **self.get_status()}

            self.stop()
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(self.runtime_dir, 0o700)

            toml_path = self.runtime_dir / "easytier.toml"
            fd = os.open(str(toml_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, toml_text.encode("utf-8"))
            finally:
                os.close(fd)
            with contextlib.suppress(OSError):
                os.chmod(toml_path, 0o600)

            self._secret_to_redact = network_secret
            self._last_error = ""
            try:
                proc = self._popen_factory(
                    [resolved["core_path"], "-c", str(toml_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
            except Exception as exc:
                with contextlib.suppress(OSError):
                    toml_path.unlink()
                self._last_error = str(exc)
                raise TransportError(f"Failed to launch easytier-core: {exc}", code="LAUNCH_FAILED") from exc

            self._proc = proc
            self._toml_path = toml_path
            self._rpc_port = rpc_port
            self._socks5_port = socks_port
            self._core_path = resolved["core_path"]
            self._cli_path = resolved["cli_path"]
            self._started_at = time.time()
            self._last_config_hash = cfg_sig
            self._stop_event.clear()

            if getattr(proc, "stdout", None) is not None:
                threading.Thread(target=self._drain_logs, args=(proc,), daemon=True).start()
            self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
            self._poll_thread.start()

            return {"ok": True, **self.get_status()}

    def _drain_logs(self, proc: Any) -> None:
        stream = getattr(proc, "stdout", None)
        if stream is None:
            return
        with contextlib.suppress(OSError, ValueError):
            for line in stream:
                cleaned = line.rstrip("\r\n")
                if self._secret_to_redact:
                    cleaned = cleaned.replace(self._secret_to_redact, "***")
                if cleaned:
                    with self._lock:
                        self._log_tail.append(cleaned)

    def _poll_loop(self) -> None:
        # Initial quick poll after sidecar warm-up, then every 10s
        if self._stop_event.wait(1.2):
            return
        while not self._stop_event.is_set():
            self.poll_topology()
            if self._stop_event.wait(10.0):
                break

    def poll_topology(self) -> dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None or not self._cli_path or self._rpc_port <= 0:
                self._topology["running"] = False
                return dict(self._topology)
            cli_path = self._cli_path
            rpc_port = self._rpc_port

        rpc_addr = f"127.0.0.1:{rpc_port}"
        rc_node, out_node, _ = self._cli_runner([cli_path, "-p", rpc_addr, "-o", "json", "node"], 4.0)
        rc_peer, out_peer, _ = self._cli_runner([cli_path, "-p", rpc_addr, "-o", "json", "peer"], 4.0)

        virtual_ip = ""
        hostname = ""
        nat_type = ""
        if rc_node == 0 and out_node.strip():
            try:
                node_obj = json.loads(out_node)
                if isinstance(node_obj, list) and node_obj:
                    node_obj = node_obj[0]
                if isinstance(node_obj, dict):
                    virtual_ip = str(
                        node_obj.get("ipv4_addr")
                        or node_obj.get("ipv4")
                        or node_obj.get("virtual_ipv4")
                        or ""
                    ).split("/")[0]
                    hostname = str(node_obj.get("hostname") or "")
                    nat_type = str(node_obj.get("nat_type") or node_obj.get("stun_info", {}).get("udp_nat_type") or "")
            except ValueError:
                pass

        peers: list[dict[str, Any]] = []
        if rc_peer == 0 and out_peer.strip():
            peers = parse_easytier_peers_json(out_peer)
            if not virtual_ip:
                for p in peers:
                    if p.get("is_local") and p.get("ipv4"):
                        virtual_ip = str(p["ipv4"]).split("/")[0]
                        hostname = hostname or str(p.get("hostname") or "")
                        nat_type = nat_type or str(p.get("nat_type") or "")

        with self._lock:
            self._topology = {
                "running": self._proc is not None and self._proc.poll() is None,
                "virtual_ip": virtual_ip or self._topology.get("virtual_ip", ""),
                "hostname": hostname or self._topology.get("hostname", ""),
                "nat_type": nat_type or self._topology.get("nat_type", ""),
                "peers": [p for p in peers if not p.get("is_local")],
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            return dict(self._topology)

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            proc = self._proc
            toml_path = self._toml_path
            self._proc = None
            self._toml_path = None
            self._rpc_port = 0
            self._socks5_port = 0
            self._last_config_hash = ""
            self._topology["running"] = False

        if proc is not None and proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.terminate()
            try:
                proc.wait(timeout=2.5)
            except (OSError, subprocess.TimeoutExpired):
                with contextlib.suppress(OSError):
                    proc.kill()
        if toml_path is not None:
            with contextlib.suppress(OSError):
                toml_path.unlink()


def parse_easytier_peers_json(raw_json: str) -> list[dict[str, Any]]:
    """Normalize `easytier-cli -o json peer` output across EasyTier v2.x field variants."""
    try:
        data = json.loads(raw_json)
    except ValueError:
        return []
    items = data if isinstance(data, list) else (data.get("peers") if isinstance(data, dict) else [])
    if not isinstance(items, list):
        return []

    parsed: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        cost_raw = str(item.get("cost") or "").strip().lower()
        is_local = cost_raw == "local"
        if cost_raw == "p2p" or cost_raw == "1":
            conn_type = "p2p"
        elif is_local:
            conn_type = "local"
        else:
            conn_type = "relay"

        def _num(val: Any) -> float | None:
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                return float(val)
            txt = str(val or "").strip().rstrip("%").replace("ms", "").strip()
            try:
                return float(txt)
            except ValueError:
                return None

        parsed.append(
            {
                "ipv4": str(item.get("ipv4") or item.get("virtual_ipv4") or "").split("/")[0],
                "hostname": str(item.get("hostname") or ""),
                "cost": cost_raw or ("local" if is_local else "relay"),
                "connection_type": conn_type,
                "is_local": is_local,
                "lat_ms": _num(item.get("lat_ms") if "lat_ms" in item else item.get("latency_ms")),
                "loss_rate": _num(item.get("loss_rate")),
                "tunnel_proto": str(item.get("tunnel_proto") or item.get("proto") or ""),
                "nat_type": str(item.get("nat_type") or ""),
                "version": str(item.get("version") or ""),
                "id": str(item.get("id") or item.get("peer_id") or ""),
            }
        )
    return parsed


# ---------------------------------------------------------------------------
# Unified Transport Manager
# ---------------------------------------------------------------------------


class MeshTransportManager:
    """Facade combining TLS, LAN mDNS, existing VPN detection, and EasyTier `--no-tun`."""

    def __init__(
        self,
        *,
        base_dir: Path | None = None,
        binary_manager: MeshBinaryManager | None = None,
        easytier_driver: EasyTierDriver | None = None,
    ) -> None:
        self.base_dir = base_dir or mesh_base_dir()
        self.tls = MeshTLSManager(self.base_dir / "config" / "mesh_tls")
        self.mdns = LanMdnsDriver()
        self.binary_manager = binary_manager or MeshBinaryManager(managed_root=self.base_dir / "bin" / "easytier")
        self.easytier = easytier_driver or EasyTierDriver(
            self.binary_manager,
            runtime_dir=self.base_dir / "runtime",
        )

    def open_http_connection(
        self,
        *,
        host: str,
        port: int,
        use_tls: bool = True,
        tls_cert_sha256: str = "",
        transport_kind: str = "lan",
        timeout: float = 10.0,
    ) -> http.client.HTTPConnection:
        socks5: tuple[str, int] | None = None
        if transport_kind == "easytier":
            socks5 = self.easytier.get_socks5_proxy()
            if socks5 is None:
                raise TransportError("EasyTier sidecar is not running", code="EASYTIER_NOT_RUNNING")
        if use_tls:
            return PinnedHTTPSConnection(
                host,
                port=int(port),
                timeout=timeout,
                expected_cert_sha256=tls_cert_sha256,
                socks5_proxy=socks5,
            )
        if socks5 is not None:
            return Socks5HTTPConnection(host, port=int(port), timeout=timeout, socks5_proxy=socks5)
        return http.client.HTTPConnection(host, port=int(port), timeout=timeout)

    def stop_all(self) -> None:
        self.mdns.stop_advertising()
        self.easytier.stop()
