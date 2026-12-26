#!/usr/bin/env python3
"""
Local Headless Google Colab Bridge for EpochDesk macOS App.
Powered by google-colab-cli (inspired by FireTable/comfy-colab-kit).
Supports:
  - auth_status : Check OAuth login state, real CU balance, hourly burn rate, and active VMs
  - auth_url    : Generate Google OAuth2 authorization URL for 1-click browser login
  - auth_code   : Exchange Google authorization code and save ~/.config/colab-cli/token.json
  - wake        : Provision/reuse Colab GPU VM (G4/H100/A100/L4/T4), deploy app.py, and return gradio.live URL
  - keepalive   : Refresh Colab runtime proxy & kernel activity while active
  - stop_all    : Unassign and terminate all active Colab VMs on the account (verify 0 CU/hr burn)
"""
from __future__ import annotations

import os
import re
import sys
import json
import time
import uuid
import shlex
import socket
import shutil
import signal
import stat
import hashlib
import argparse
import tempfile
import threading
import contextlib
import subprocess
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib import resources

import requests
import websocket
from websocket import ABNF
from google.auth.transport.requests import AuthorizedSession, Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow


def _ensure_utf8_stdio():
    """确保 Windows / macOS 子进程管道输出始终采用 UTF-8 编码，避免 emoji 在 GBK 代码页下抛出 UnicodeEncodeError"""
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_ensure_utf8_stdio()


def _sync_macos_system_proxies_to_env():
    """
    macOS / Linux 原生 GUI 应用启动子进程时默认可能不包含终端的 HTTP_PROXY / HTTPS_PROXY 环境变量，
    而 websocket-client (Jupyter 内核 WebSocket 通道) 仅从 os.environ 读取代理配置。
    此处自动读取 macOS / Windows / Linux 系统级代理 (scutil --proxy / Internet Settings / gsettings / urllib.request.getproxies) 并注入环境变量。
    """
    try:
        proxies = urllib.request.getproxies()
        for k in ("http", "https"):
            if k in proxies and proxies[k]:
                os.environ.setdefault(f"{k}_proxy", proxies[k])
                os.environ.setdefault(f"{k.upper()}_PROXY", proxies[k])
        if sys.platform.startswith("linux") and not (os.environ.get("http_proxy") or os.environ.get("HTTP_PROXY")):
            import subprocess
            mode = subprocess.run(
                ["gsettings", "get", "org.gnome.system.proxy", "mode"],
                capture_output=True, text=True, timeout=2
            ).stdout.strip().strip("'")
            if mode == "manual":
                for k in ("http", "https"):
                    host = subprocess.run(
                        ["gsettings", "get", f"org.gnome.system.proxy.{k}", "host"],
                        capture_output=True, text=True, timeout=2
                    ).stdout.strip().strip("'")
                    port_raw = subprocess.run(
                        ["gsettings", "get", f"org.gnome.system.proxy.{k}", "port"],
                        capture_output=True, text=True, timeout=2
                    ).stdout.strip()
                    port = port_raw.split()[-1].strip("'") if port_raw else ""
                    if host and port and port.isdigit() and int(port) > 0:
                        proxy_url = f"http://{host}:{port}"
                        os.environ.setdefault(f"{k}_proxy", proxy_url)
                        os.environ.setdefault(f"{k.upper()}_PROXY", proxy_url)
    except Exception:
        pass


_sync_macos_system_proxies_to_env()
os.environ.setdefault("COLAB_CLI_REQUEST_TIMEOUT", "75")

from colab_cli import auth as _colab_auth

PUBLIC_SCOPES = _colab_auth.PUBLIC_SCOPES
REMOTE_REDIRECT_URI = _colab_auth.REMOTE_REDIRECT_URI
TOKEN_CONFIG_PATH = getattr(
    _colab_auth,
    "TOKEN_CONFIG_PATH",
    getattr(
        _colab_auth,
        "LEGACY_TOKEN_PATH",
        os.path.expanduser("~/.config/colab-cli/token.json"),
    ),
)
from colab_cli.common import state
from colab_cli import client as _colab_client
from colab_cli.client import (
    Client,
    Prod,
    Accelerator,
    Variant,
    Shape,
    resolve_assign_shape,
    PostAssignmentResponse,
    ColabRequestError,
    TooManyAssignmentsError,
)
ACCEPT_JSON_HEADER = getattr(_colab_client, "ACCEPT_JSON_HEADER", {"key": "Accept", "value": "application/json"})
COLAB_CLIENT_AGENT_HEADER = getattr(
    _colab_client,
    "COLAB_CLIENT_AGENT_HEADER",
    {"key": "X-Colab-Client-Agent", "value": "colab-cli"},
)
from colab_cli.utils import get_status_code
from colab_cli.state import SessionState
from colab_cli.runtime import ColabRuntime
from colab_cli.contents import ContentsClient


def _load_client_config() -> dict:
    cfg_path = os.path.expanduser("~/.colab-cli-oauth-config.json")
    if os.path.exists(cfg_path):
        with open(cfg_path, "r", encoding="utf-8") as f:
            return json.load(f)
    res = resources.files("colab_cli").joinpath("oauth_config.json")
    return json.loads(res.read_text(encoding="utf-8"))


def _has_valid_token() -> bool:
    if not os.path.exists(TOKEN_CONFIG_PATH):
        return False
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CONFIG_PATH, PUBLIC_SCOPES)
        if creds and creds.valid:
            return True
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
            return True
    except Exception:
        return False
    return False


PKCE_VERIFIER_PATH = os.path.expanduser("~/.config/colab-cli/pkce_verifier.txt")
PKCE_HISTORY_PATH = os.path.expanduser("~/.config/colab-cli/pkce_verifiers.json")
ACCOUNT_PROFILE_CACHE_PATH = os.path.expanduser("~/.config/colab-cli/account_profile.json")
ACCOUNTS_STORE_DIR = os.environ.get(
    "EPOCHDESK_ACCOUNTS_DIR",
    os.path.expanduser("~/Library/Application Support/EpochDesk/accounts"),
)
SSH_KEY_DIR = os.environ.get(
    "EPOCHDESK_SSH_DIR",
    os.path.expanduser("~/Library/Application Support/EpochDesk/ssh"),
)


def _accounts_index_path() -> str:
    return os.path.join(ACCOUNTS_STORE_DIR, "accounts.json")


def _account_token_filename(email: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "_", (email or "account").strip().lower()).strip("_") or "account"
    digest = hashlib.sha256((email or "").strip().lower().encode("utf-8")).hexdigest()[:10]
    return f"token_{clean[:48]}_{digest}.json"


def _load_accounts_index() -> list[dict]:
    idx_path = _accounts_index_path()
    if not os.path.exists(idx_path):
        return []
    try:
        with open(idx_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("accounts"), list):
            return [a for a in data["accounts"] if isinstance(a, dict) and a.get("email")]
        if isinstance(data, list):
            return [a for a in data if isinstance(a, dict) and a.get("email")]
    except Exception:
        pass
    return []


def _save_accounts_index(accounts: list[dict]):
    os.makedirs(ACCOUNTS_STORE_DIR, mode=0o700, exist_ok=True)
    idx_path = _accounts_index_path()
    tmp_path = idx_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"accounts": accounts}, f, ensure_ascii=False, indent=2)
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, idx_path)


def _write_secure_file(path: str, content: str):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, mode=0o700, exist_ok=True)
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(content)
    try:
        os.chmod(tmp_path, 0o600)
    except Exception:
        pass
    os.replace(tmp_path, path)


def _register_account_token(email: str, token_json: str, label: str = "") -> dict:
    clean_email = (email or "").strip().lower()
    if not clean_email or not token_json.strip():
        return {}
    os.makedirs(ACCOUNTS_STORE_DIR, mode=0o700, exist_ok=True)
    tok_file = _account_token_filename(clean_email)
    tok_path = os.path.join(ACCOUNTS_STORE_DIR, tok_file)
    token_changed = True
    if os.path.exists(tok_path) and not os.path.islink(tok_path):
        try:
            st = os.lstat(tok_path)
            if (st.st_mode & 0o777) == 0o600:
                with open(tok_path, "r", encoding="utf-8") as existing_f:
                    if existing_f.read() == token_json:
                        token_changed = False
        except Exception:
            token_changed = True
    if token_changed:
        _write_secure_file(tok_path, token_json)

    accounts = _load_accounts_index()
    clean_label = label.strip()
    entry = None
    for item in accounts:
        if str(item.get("email", "")).strip().lower() == clean_email:
            entry = item
            break
    if (
        entry is not None
        and not token_changed
        and entry.get("token_file") == tok_file
        and (not clean_label or entry.get("label") == clean_label)
    ):
        return entry
    now_iso = datetime.now(timezone.utc).isoformat()
    if entry is None:
        entry = {
            "email": clean_email,
            "label": clean_label or clean_email.split("@")[0],
            "token_file": tok_file,
            "updated_at": now_iso,
        }
        accounts.append(entry)
    else:
        entry["token_file"] = tok_file
        if clean_label:
            entry["label"] = clean_label
        entry["updated_at"] = now_iso
    _save_accounts_index(accounts)
    return entry


def _ensure_current_account_registered() -> str:
    """将当前 ~/.config/colab-cli/token.json 对应的 Google 账号自动纳入多账号列表。"""
    if not os.path.exists(TOKEN_CONFIG_PATH):
        return ""
    email = _get_account_email()
    if not email:
        return ""
    try:
        with open(TOKEN_CONFIG_PATH, "r", encoding="utf-8") as f:
            tok_txt = f.read()
        if tok_txt.strip():
            _register_account_token(email, tok_txt)
    except Exception:
        pass
    return email


def _resolve_account_entry(identifier: str) -> dict | None:
    target = (identifier or "").strip().lower()
    if not target:
        return None
    for item in _load_accounts_index():
        if str(item.get("email", "")).strip().lower() == target:
            return item
        if str(item.get("label", "")).strip().lower() == target:
            return item
    return None


def _select_runtime_account(account_id: str):
    """若指定了 --account / EPOCHDESK_ACCOUNT，临时将当前进程指向该账号的 token 文件。"""
    global TOKEN_CONFIG_PATH
    if not account_id:
        return
    entry = _resolve_account_entry(account_id)
    if not entry:
        raise RuntimeError(f"未找到已保存的 Google 账号: {account_id}")
    tok_path = os.path.join(ACCOUNTS_STORE_DIR, str(entry.get("token_file") or ""))
    if not os.path.exists(tok_path):
        raise RuntimeError(f"账号 {account_id} 的 OAuth 凭证文件缺失")
    TOKEN_CONFIG_PATH = tok_path
    try:
        _colab_auth.TOKEN_CONFIG_PATH = tok_path
    except Exception:
        pass
    if hasattr(_colab_auth, "LEGACY_TOKEN_PATH"):
        try:
            _colab_auth.LEGACY_TOKEN_PATH = tok_path
        except Exception:
            pass
    state._client = None


def _clear_local_session_store():
    """切换或退出 Google 账号时，清理本地缓存的旧账号 Colab 会话记录"""
    try:
        existing = state.store.list()
        if isinstance(existing, dict):
            for name in list(existing.keys()):
                state.store.remove(name)
    except Exception:
        pass
    state._client = None
    state._sessions = None


def _get_account_email() -> str:
    """获取当前绑定 Google 账号邮箱（按 refresh_token 指纹本地缓存，避免重复请求）"""
    if not os.path.exists(TOKEN_CONFIG_PATH):
        return ""
    try:
        creds = Credentials.from_authorized_user_file(TOKEN_CONFIG_PATH, PUBLIC_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN_CONFIG_PATH, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        tok_fp = (creds.refresh_token or creds.token or "")[-20:]
        if tok_fp and os.path.exists(ACCOUNT_PROFILE_CACHE_PATH):
            try:
                with open(ACCOUNT_PROFILE_CACHE_PATH, "r", encoding="utf-8") as cf:
                    cached = json.load(cf)
                if cached.get("fp") == tok_fp and cached.get("email"):
                    return str(cached["email"])
            except Exception:
                pass
        if creds and creds.token:
            r = requests.get(
                "https://www.googleapis.com/oauth2/v2/userinfo",
                headers={"Authorization": f"Bearer {creds.token}"},
                timeout=5,
            )
            if r.status_code == 200:
                email = str(r.json().get("email") or "").strip()
                if email and tok_fp:
                    os.makedirs(os.path.dirname(ACCOUNT_PROFILE_CACHE_PATH), exist_ok=True)
                    with open(ACCOUNT_PROFILE_CACHE_PATH, "w", encoding="utf-8") as cf:
                        json.dump({"fp": tok_fp, "email": email}, cf)
                return email
    except Exception:
        pass
    return ""


def _load_pkce_history() -> list[dict]:
    if not os.path.exists(PKCE_HISTORY_PATH):
        return []
    try:
        with open(PKCE_HISTORY_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict) and item.get("code_verifier")]
    except Exception:
        pass
    return []


def _record_pkce_verifier(code_verifier: str, state_token: str = ""):
    verifier = (code_verifier or "").strip()
    if not verifier:
        return
    _write_secure_file(PKCE_VERIFIER_PATH, verifier)
    history = _load_pkce_history()
    history.append({
        "state": (state_token or "").strip(),
        "code_verifier": verifier,
        "ts": time.time(),
    })
    history = history[-10:]
    _write_secure_file(PKCE_HISTORY_PATH, json.dumps(history))


def _resolve_pkce_verifier(state_token: str = "") -> str:
    clean_state = (state_token or "").strip()
    history = _load_pkce_history()
    if clean_state:
        for item in reversed(history):
            if str(item.get("state") or "").strip() == clean_state:
                return str(item.get("code_verifier") or "").strip()
    if os.path.exists(PKCE_VERIFIER_PATH):
        try:
            with open(PKCE_VERIFIER_PATH, "r", encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except Exception:
            pass
    if history:
        return str(history[-1].get("code_verifier") or "").strip()
    return ""


def _parse_oauth_code_input(raw: str) -> tuple[str, str]:
    """Extract (code, state) from either a raw Google auth code, a pasted callback URL, or multi-line copy output."""
    text = (raw or "").strip()
    if not text:
        return "", ""
    # Handle full callback URL (e.g. https://sdk.cloud.google.com/applicationdefaultauthcode.html?state=...&code=...)
    if "://" in text or ("code=" in text and ("?" in text or "&" in text)):
        try:
            parsed = urllib.parse.urlparse(text)
            qs = urllib.parse.parse_qs(parsed.query or text)
            code_vals = qs.get("code") or []
            state_vals = qs.get("state") or []
            if code_vals and code_vals[0].strip():
                return code_vals[0].strip(), (state_vals[0].strip() if state_vals else "")
        except Exception:
            pass
    # Handle accidentally copied landing-page text like "4/0A...\nCopy" or URL-encoded "4%2F0A..."
    normalized_text = text.replace("4%2F", "4/").replace("4%2f", "4/")
    m = re.search(r"(4/[A-Za-z0-9_\-\.]+)", normalized_text)
    if m:
        return m.group(1), ""
    first_line = normalized_text.splitlines()[0].strip()
    return first_line, ""


def cmd_auth_url():
    client_config = _load_client_config()
    flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
    flow.redirect_uri = REMOTE_REDIRECT_URI
    # 显式传入 select_account consent，强制弹出 Google 多账号选择器以支持自由切换账号
    auth_url, state_token = flow.authorization_url(prompt="select_account consent", token_usage="remote")
    if getattr(flow, "code_verifier", None):
        _record_pkce_verifier(flow.code_verifier, state_token)
    print(json.dumps({"ok": True, "auth_url": auth_url}))


def cmd_auth_code(code: str):
    try:
        clean_code, parsed_state = _parse_oauth_code_input(code)
        if not clean_code:
            print(json.dumps({"ok": False, "logged_in": False, "error": "授权码为空，请粘贴浏览器中的授权码"}, ensure_ascii=False))
            return
        # Google OAuth2 token response expands/normalizes OIDC aliases (e.g. adding
        # `email` and `profile` alongside `userinfo.email` and `userinfo.profile`).
        # Without OAUTHLIB_RELAX_TOKEN_SCOPE=1, oauthlib raises Warning("Scope has changed")
        # AFTER Google has already consumed the single-use authorization code.
        prev_relax_scope = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
        os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        try:
            client_config = _load_client_config()
            flow = InstalledAppFlow.from_client_config(client_config, PUBLIC_SCOPES)
            flow.redirect_uri = REMOTE_REDIRECT_URI
            verifier = _resolve_pkce_verifier(parsed_state)
            if verifier:
                flow.code_verifier = verifier
            flow.fetch_token(code=clean_code)
            creds = flow.credentials
        finally:
            if prev_relax_scope is None:
                os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
            else:
                os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = prev_relax_scope
        _clear_local_session_store()
        for p in (ACCOUNT_PROFILE_CACHE_PATH, PKCE_VERIFIER_PATH, PKCE_HISTORY_PATH):
            if os.path.exists(p):
                try:
                    os.remove(p)
                except Exception:
                    pass
        os.makedirs(os.path.dirname(TOKEN_CONFIG_PATH), exist_ok=True)
        tok_json = creds.to_json()
        _write_secure_file(TOKEN_CONFIG_PATH, tok_json)
        email = _get_account_email()
        if email:
            _register_account_token(email, tok_json)
        return cmd_auth_status()
    except Exception as e:
        err_msg = str(e)
        if "invalid_grant" in err_msg.lower():
            err_msg = (
                f"{err_msg}（授权码已失效、被重复使用，或与最新一次点击「绑定」打开的标签页不匹配；"
                "请重新点击「绑定」并复制最新页面中的授权码）"
            )
        print(json.dumps({"ok": False, "logged_in": False, "error": err_msg}, ensure_ascii=False))


def cmd_auth_logout():
    _clear_local_session_store()
    for p in (TOKEN_CONFIG_PATH, PKCE_VERIFIER_PATH, PKCE_HISTORY_PATH, ACCOUNT_PROFILE_CACHE_PATH):
        if os.path.exists(p):
            try:
                os.remove(p)
            except Exception:
                pass
    print(json.dumps({"ok": True, "logged_in": False, "email": ""}))


@contextlib.contextmanager
def _quiet_colab_cli():
    """将 colab_cli 内部 typer.echo (如 Pruned stale local session) 重定向至 stderr，保持 stdout 纯净 JSON 输出"""
    with contextlib.redirect_stdout(sys.stderr):
        yield


def _safe_sync_sessions():
    for attempt in range(3):
        try:
            with _quiet_colab_cli():
                # 重置 colab_cli 进程内缓存，确保每次都重新读取 sessions.json 并对比云端最新分配
                state._sessions = None
                return state.sync_sessions()
        except Exception:
            if attempt == 2:
                try:
                    with _quiet_colab_cli():
                        listed = state.store.list()
                except Exception:
                    listed = []
                if isinstance(listed, dict):
                    cached = dict(listed)
                else:
                    cached = {s.name: s for s in listed if getattr(s, "name", None)}
                return cached, []
            time.sleep(1.2)


def _normalize_accelerator_names(raw) -> list[str]:
    """Normalize eligibleGpus / eligibleTpus from Colab ccu-info into unique uppercase strings."""
    items: list[str] = []
    seen: set[str] = set()

    def _add(val) -> None:
        if isinstance(val, str):
            norm = val.strip().upper()
            if norm and norm not in seen:
                seen.add(norm)
                items.append(norm)
        elif isinstance(val, dict):
            for key in ("name", "accelerator", "type", "gpu", "tpu"):
                if isinstance(val.get(key), str):
                    _add(val[key])
                    return

    if isinstance(raw, list):
        for entry in raw:
            _add(entry)
    elif isinstance(raw, dict):
        for val in raw.values():
            if isinstance(val, list):
                for entry in val:
                    _add(entry)
            else:
                _add(val)
    elif isinstance(raw, str):
        for part in raw.split(","):
            _add(part)
    return items


def _fetch_raw_ccu_info(timeout: int = 15) -> dict:
    """Fetch raw GET /tun/m/ccu-info including eligibleGpus & eligibleTpus, with safe fallback."""
    client = state.client
    try:
        domain = getattr(client, "colab_domain", "")
        session = getattr(client, "session", None)
        strip_xssi = getattr(client, "_strip_xssi_prefix", None)
        if not domain or session is None:
            raise RuntimeError("Colab client session unavailable")
        url = urllib.parse.urljoin(str(domain).rstrip("/") + "/", "tun/m/ccu-info")
        headers = {
            ACCEPT_JSON_HEADER["key"]: ACCEPT_JSON_HEADER["value"],
            COLAB_CLIENT_AGENT_HEADER["key"]: COLAB_CLIENT_AGENT_HEADER["value"],
        }
        req_timeout = max(5, int(timeout))
        if hasattr(session, "get") and not hasattr(session, "request"):
            resp = session.get(url, headers=headers, params={"authuser": "0"}, timeout=req_timeout)
        else:
            resp = session.request("GET", url, headers=headers, params={"authuser": "0"}, timeout=req_timeout)
        if not getattr(resp, "ok", False):
            raise RuntimeError(f"GET /tun/m/ccu-info returned HTTP {getattr(resp, 'status_code', 'unknown')}")
        raw_text = str(getattr(resp, "text", "") or "")
        if callable(strip_xssi):
            body = strip_xssi(raw_text)
        else:
            body = raw_text[5:] if raw_text.startswith(")]}'\n") else raw_text
        data = json.loads(body) if body.strip() else {}
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected non-dict ccu-info payload")
        return {
            "currentBalance": float(data.get("currentBalance", 0.0) or 0.0),
            "consumptionRateHourly": float(data.get("consumptionRateHourly", 0.0) or 0.0),
            "assignmentsCount": int(data.get("assignmentsCount", 0) or 0),
            "eligibleGpus": _normalize_accelerator_names(data.get("eligibleGpus")),
            "eligibleTpus": _normalize_accelerator_names(data.get("eligibleTpus")),
        }
    except Exception:
        info = client.get_consumption_user_info()
        return {
            "currentBalance": float(info.paid_compute_units_balance),
            "consumptionRateHourly": float(info.consumption_rate_hourly),
            "assignmentsCount": int(info.assignments_count),
            "eligibleGpus": None,
            "eligibleTpus": None,
        }


_COLAB_MONITOR_PROBE_CODE = r"""
def __epochdesk_mon_probe__():
    import json
    import os
    import pwd
    import shutil
    import subprocess

    def _sf(v, d=0.0):
        s = (v or "").strip()
        if not s or s.lower() in ("n/a", "[n/a]", "[not supported]", "none"):
            return d
        try:
            return float(s)
        except ValueError:
            return d

    def _si(v, d=0):
        return int(round(_sf(v, float(d))))

    def _proc_info(pid, fallback=""):
        user = ""
        cmd = fallback
        try:
            st = os.stat(f"/proc/{pid}")
            try:
                user = pwd.getpwuid(st.st_uid).pw_name
            except KeyError:
                user = str(st.st_uid)
        except OSError:
            pass
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as fh:
                raw = fh.read().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
            if raw:
                cmd = raw[:180]
        except OSError:
            pass
        return user, cmd

    gpus = []
    by_uuid = {}
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=index,uuid,name,utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6
        )
        if r.returncode == 0:
            for line in r.stdout.splitlines():
                cols = [c.strip() for c in line.split(",")] if line.strip() else []
                if len(cols) < 6:
                    continue
                item = {
                    "index": _si(cols[0]),
                    "name": cols[2],
                    "util_pct": _si(cols[3]),
                    "vram_used_mb": _si(cols[4]),
                    "vram_total_mb": _si(cols[5]),
                    "temp_c": _si(cols[6]) if len(cols) > 6 else 0,
                    "power_w": round(_sf(cols[7]), 1) if len(cols) > 7 else 0.0,
                    "processes": [],
                }
                gpus.append(item)
                by_uuid[cols[1]] = item
    except Exception:
        pass

    try:
        rp = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=6
        )
        if rp.returncode == 0:
            for line in rp.stdout.splitlines():
                cols = [c.strip() for c in line.split(",")] if line.strip() else []
                if len(cols) < 3:
                    continue
                g = by_uuid.get(cols[0])
                if g is None:
                    continue
                pid = _si(cols[1])
                user, cmd = _proc_info(pid)
                g["processes"].append({"pid": pid, "user": user, "mem_mb": _si(cols[2]), "cmd": cmd})
    except Exception:
        pass

    disk_free_gb, disk_total_gb = 0.0, 0.0
    try:
        du = shutil.disk_usage("/content" if os.path.exists("/content") else "/")
        disk_free_gb = round(du.free / (1024 ** 3), 2)
        disk_total_gb = round(du.total / (1024 ** 3), 2)
    except Exception:
        pass

    print("__EPOCHDESK_MON_JSON__" + json.dumps({"gpus": gpus, "disk_free_gb": disk_free_gb, "disk_total_gb": disk_total_gb}, ensure_ascii=False))


try:
    __epochdesk_mon_probe__()
finally:
    del __epochdesk_mon_probe__
""".strip()


def _probe_colab_gpu_telemetry(session: SessionState, timeout: int = 12) -> dict:
    """Run a fast, zero-history GPU & disk telemetry probe inside an active Colab VM."""
    default = {"gpus": [], "disk_free_gb": 0.0, "disk_total_gb": 0.0}
    try:
        created_kernel = not bool(getattr(session, "kernel_id", None))
        with _quiet_colab_cli():
            rt = ColabRuntime(
                session.url,
                session.token,
                session_name=session.name,
                history=None,
                kernel_id=session.kernel_id,
                session_id=session.session_id,
            )
            try:
                outputs = _execute_colab_code(
                    rt,
                    _COLAB_MONITOR_PROBE_CODE,
                    store_history=False,
                    timeout=max(5, int(timeout)),
                )
            finally:
                try:
                    rt.stop(shutdown_kernel=created_kernel)
                except Exception:
                    pass
        for out in reversed(outputs or []):
            for line in (out.get("text") or "").splitlines():
                if line.startswith("__EPOCHDESK_MON_JSON__"):
                    parsed = json.loads(line[len("__EPOCHDESK_MON_JSON__"):])
                    if isinstance(parsed, dict):
                        return {
                            "gpus": list(parsed.get("gpus") or []),
                            "disk_free_gb": float(parsed.get("disk_free_gb", 0.0) or 0.0),
                            "disk_total_gb": float(parsed.get("disk_total_gb", 0.0) or 0.0),
                        }
    except Exception:
        pass
    return default


def probe_active_gpu_telemetry(timeout: int = 12) -> dict:
    """Probe GPU & disk telemetry on the currently active local Colab session, never raising."""
    default = {"gpus": [], "disk_free_gb": 0.0, "disk_total_gb": 0.0}
    if not _has_valid_token():
        return default
    try:
        local_sessions, assignments = _safe_sync_sessions()
        if not assignments or not local_sessions:
            return default
        assign_eps = {a.endpoint for a in assignments if getattr(a, "endpoint", None)}
        target_session = next(
            (s for s in local_sessions.values() if getattr(s, "endpoint", None) in assign_eps),
            next(iter(local_sessions.values()), None),
        )
        if target_session is None:
            return default
        return _probe_colab_gpu_telemetry(target_session, timeout=min(max(5, int(timeout)), 15))
    except Exception:
        return default


def get_monitor_snapshot(include_gpu_telemetry: bool = True, timeout: int = 15) -> dict:
    """Collect Colab quota, eligible GPUs/TPUs, active sessions, and optional live GPU telemetry."""
    if not _has_valid_token():
        return {
            "ok": True,
            "logged_in": False,
            "eligible_gpus": [],
            "eligible_tpus": [],
            "sessions": [],
            "gpus": [],
        }

    try:
        raw_ccu = _fetch_raw_ccu_info(timeout=timeout)
        local_sessions, assignments = _safe_sync_sessions()
        name_by_ep = {s.endpoint: s.name for s in local_sessions.values() if getattr(s, "endpoint", None)}
        sess_list = [
            {
                "name": name_by_ep.get(a.endpoint, "colab-vm"),
                "endpoint": a.endpoint,
                "accelerator": a.accelerator.value,
                "variant": a.variant.name,
                "shape": a.machine_shape.name,
            }
            for a in assignments
        ]

        gpus: list[dict] = []
        disk_free_gb = 0.0
        disk_total_gb = 0.0
        if include_gpu_telemetry and assignments and local_sessions:
            assign_eps = {a.endpoint for a in assignments if getattr(a, "endpoint", None)}
            target_session = next(
                (s for s in local_sessions.values() if getattr(s, "endpoint", None) in assign_eps),
                next(iter(local_sessions.values()), None),
            )
            if target_session is not None:
                telem = _probe_colab_gpu_telemetry(target_session, timeout=min(max(5, int(timeout)), 15))
                gpus = list(telem.get("gpus") or [])
                disk_free_gb = float(telem.get("disk_free_gb", 0.0) or 0.0)
                disk_total_gb = float(telem.get("disk_total_gb", 0.0) or 0.0)

        snap = {
            "ok": True,
            "logged_in": True,
            "email": _get_account_email(),
            "paid_balance": round(float(raw_ccu.get("currentBalance", 0.0)), 2),
            "burn_rate_hourly": round(float(raw_ccu.get("consumptionRateHourly", 0.0)), 2),
            "active_assignments": int(raw_ccu.get("assignmentsCount", 0)),
            "sessions": sess_list,
            "gpus": gpus,
            "disk_free_gb": disk_free_gb,
            "disk_total_gb": disk_total_gb,
        }
        if raw_ccu.get("eligibleGpus") is not None:
            snap["eligible_gpus"] = list(raw_ccu["eligibleGpus"])
        if raw_ccu.get("eligibleTpus") is not None:
            snap["eligible_tpus"] = list(raw_ccu["eligibleTpus"])
        return snap
    except Exception as e:
        return {
            "ok": False,
            "logged_in": True,
            "email": _get_account_email(),
            "eligible_gpus": [],
            "eligible_tpus": [],
            "sessions": [],
            "gpus": [],
            "error": str(e),
        }


def cmd_auth_status():
    if not _has_valid_token():
        print(json.dumps({"ok": True, "logged_in": False, "eligible_gpus": [], "eligible_tpus": []}))
        return

    try:
        raw_ccu = _fetch_raw_ccu_info()
        local_sessions, assignments = _safe_sync_sessions()
        name_by_ep = {s.endpoint: s.name for s in local_sessions.values()}
        sess_list = []
        for a in assignments:
            sess_list.append({
                "name": name_by_ep.get(a.endpoint, "colab-vm"),
                "endpoint": a.endpoint,
                "accelerator": a.accelerator.value,
                "variant": a.variant.name,
                "shape": a.machine_shape.name,
            })

        email = _get_account_email()
        if email and os.path.exists(TOKEN_CONFIG_PATH):
            try:
                with open(TOKEN_CONFIG_PATH, "r", encoding="utf-8") as tf:
                    _register_account_token(email, tf.read())
            except Exception:
                pass
        print(json.dumps({
            "ok": True,
            "logged_in": True,
            "email": email,
            "paid_balance": round(float(raw_ccu.get("currentBalance", 0.0)), 2),
            "burn_rate_hourly": round(float(raw_ccu.get("consumptionRateHourly", 0.0)), 2),
            "active_assignments": int(raw_ccu.get("assignmentsCount", 0)),
            "eligible_gpus": list(raw_ccu.get("eligibleGpus") or []),
            "eligible_tpus": list(raw_ccu.get("eligibleTpus") or []),
            "sessions": sess_list,
        }))
    except Exception as e:
        print(json.dumps({
            "ok": False,
            "logged_in": True,
            "email": _get_account_email(),
            "error": str(e),
        }))


ADC_PUBLIC_CLIENT_PREFIX = "764086051850-"


def _build_rclone_drive_conf(token_path: str = TOKEN_CONFIG_PATH) -> str:
    """
    当用户配置了自有 Google Cloud OAuth Client（或显式携带 quota_project_id）时，
    生成云端 rclone Google Drive 备用配置。
    注：colab-cli 内置的公共 ADC Client (764086051850-*) 未绑定 quota_project 时访问
    drive.googleapis.com 会被 Google 直接返回 403 SERVICE_DISABLED，此时跳过 rclone 配置，
    生成的成片由客户端自动拉取保存至本地电脑。
    """
    if not os.path.exists(token_path):
        return ""
    try:
        with open(token_path, "r", encoding="utf-8") as rf:
            pre_raw = json.load(rf)
        pre_cid = str(pre_raw.get("client_id") or "").strip()
        pre_qp = str(pre_raw.get("quota_project_id") or "").strip()
        if pre_cid.startswith(ADC_PUBLIC_CLIENT_PREFIX) and not pre_qp:
            return ""

        creds = Credentials.from_authorized_user_file(token_path, PUBLIC_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(token_path, "w", encoding="utf-8") as f:
                f.write(creds.to_json())
        raw = json.loads(creds.to_json())
        client_id = str(raw.get("client_id") or "").strip()
        quota_project = str(raw.get("quota_project_id") or "").strip()
        if client_id.startswith(ADC_PUBLIC_CLIENT_PREFIX) and not quota_project:
            return ""
        scopes = raw.get("scopes") or []
        drive_scope = "drive" if any(s.endswith("/drive") for s in scopes) else (
            "drive.file" if any("drive.file" in s for s in scopes) else ""
        )
        if not drive_scope or not raw.get("token") or not raw.get("refresh_token"):
            return ""
        tok_obj = {
            "access_token": raw["token"],
            "token_type": "Bearer",
            "refresh_token": raw["refresh_token"],
        }
        if raw.get("expiry"):
            tok_obj["expiry"] = raw["expiry"]
        lines = [
            "[epochdesk_gdrive]",
            "type = drive",
            f"client_id = {client_id}",
            f"client_secret = {raw.get('client_secret', '')}",
            f"scope = {drive_scope}",
            f"token = {json.dumps(tok_obj, separators=(',', ':'))}",
            "",
        ]
        return "\n".join(lines)
    except Exception:
        return ""


def _unassign_endpoints_and_wait_quota_release(endpoints: list[str], wait_s: float = 8.0) -> int:
    """
    去重释放指定云端 endpoint 列表，并轮询 list_assignments 等待 Google 配额账本真正注销这些实例。
    避免前脚刚调 unassign、后脚立刻调 assign 时因 Google 后端秒级延迟导致 G4/H100 配额仍显示占用而报 503/412。
    """
    unique_eps = []
    seen = set()
    for ep in endpoints:
        if ep and ep not in seen:
            seen.add(ep)
            unique_eps.append(ep)
    if not unique_eps:
        return 0

    stopped_count = 0
    for ep in unique_eps:
        try:
            state.client.unassign(ep)
            stopped_count += 1
        except Exception:
            pass

    if wait_s > 0:
        deadline = time.time() + wait_s
        target_set = set(unique_eps)
        while time.time() < deadline:
            try:
                remaining = {a.endpoint for a in state.client.list_assignments()}
                if not (remaining & target_set):
                    break
            except Exception:
                break
            time.sleep(1.5)
    return stopped_count


def cmd_stop_all():
    if not _has_valid_token():
        print(json.dumps({"ok": False, "error": "尚未登录 Google Colab CLI"}))
        return

    try:
        try:
            script_dir = os.path.dirname(os.path.abspath(__file__))
            if script_dir not in sys.path:
                sys.path.insert(0, script_dir)
            import machine_monitor

            machine_monitor.mark_colab_release()
        except Exception:
            pass

        local_sessions, assignments = _safe_sync_sessions()
        endpoints_to_release: list[str] = []
        for s in list(local_sessions.values()):
            try:
                with _quiet_colab_cli():
                    rt = ColabRuntime(s.url, s.token, kernel_id=s.kernel_id)
                    try:
                        rt.execute_code(
                            "import os, urllib.request\n"
                            "try:\n"
                            "    urllib.request.urlopen(urllib.request.Request("
                            "'http://127.0.0.1:27860/minimax_api/comfyui/sync_drive', "
                            "data=b'{}', headers={'Content-Type':'application/json'}, method='POST'), timeout=18)\n"
                            "except Exception:\n"
                            "    pass\n"
                            "try:\n"
                            "    os.sync()\n"
                            "except Exception:\n"
                            "    pass\n"
                            "try:\n"
                            "    if os.path.isdir('/content/drive/MyDrive'):\n"
                            "        from google.colab import drive\n"
                            "        drive.flush_and_unmount()\n"
                            "except Exception:\n"
                            "    pass\n",
                            allow_stdin=False,
                            timeout=30,
                        )
                    except Exception:
                        pass
                    rt.stop(shutdown_kernel=True)
            except Exception:
                pass
            if getattr(s, "endpoint", None):
                endpoints_to_release.append(s.endpoint)
            with _quiet_colab_cli():
                state.store.remove(s.name)

        # 同时清理所有未在本地登记的云端孤儿实例 (Orphan VMs)，去重并等待配额归零
        for a in assignments:
            if getattr(a, "endpoint", None):
                endpoints_to_release.append(a.endpoint)

        stopped_count = _unassign_endpoints_and_wait_quota_release(endpoints_to_release, wait_s=8.0)

        info = state.client.get_consumption_user_info()
        print(json.dumps({
            "ok": True,
            "stopped_count": stopped_count,
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
            "active_assignments": int(info.assignments_count),
            "message": f"🛑 已彻底释放全部云端实例！当前计费速率: {info.consumption_rate_hourly:.2f} CU/小时",
        }))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}))


def _wait_for_runtime_ready(
    session: SessionState,
    timeout_s: int = 45,
    stop_event: threading.Event | None = None,
) -> bool:
    """
    等待新分配的 Colab 容器内部 Jupyter Server (/api/kernels) 完成启动。
    规避容器刚启动前几秒出现的 SSLEOFError / ConnectionReset / 502 / 503。
    若检测到 404 (实例如已被销毁)，立即返回 False 以便重新分配新实例。
    """
    base_url = session.url.rstrip("/")
    probe_url = f"{base_url}/api/kernels"
    headers = {
        "Accept": "application/json",
        "X-Colab-Client-Agent": "colab-cli",
        "X-Colab-Runtime-Proxy-Token": session.token,
        "Authorization": f"Bearer {session.token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": session.token}
    deadline = time.time() + timeout_s
    not_found_count = 0

    while time.time() < deadline:
        if stop_event is not None and stop_event.is_set():
            return False
        try:
            r = requests.get(probe_url, headers=headers, params=params, timeout=8)
            if r.status_code == 200:
                return True
            if r.status_code in (404, 410):
                not_found_count += 1
                if not_found_count >= 2:
                    return False
        except requests.exceptions.RequestException:
            pass
        if stop_event is not None:
            if stop_event.wait(2.0):
                return False
        else:
            time.sleep(2.0)
    return False


GPU_ACCEL_MAP = {
    "h100": Accelerator.H100,
    "g4": Accelerator.G4,
    "a100": Accelerator.A100,
    "l4": Accelerator.L4,
    "t4": Accelerator.T4,
}


def _resolve_gpu_accel(gpu_type: str) -> Accelerator:
    return GPU_ACCEL_MAP.get((gpu_type or "g4").strip().lower(), Accelerator.G4)


def _gpu_display_label(accel: Accelerator) -> str:
    if accel == Accelerator.G4:
        return "G4 (RTX PRO 6000 · 96GB)"
    return accel.value


def _candidate_shapes_for_accel(accel: Accelerator) -> list:
    """
    为各型号 GPU 提供主备机器内存规格 (Shape) 候选序列：
    - G4 / H100：首选不传 shape (默认大内存标准池，避免部分区域对 shape=hm 报 400)，若遇 503 库存不足自动尝试 HIGH_RAM 池；
    - A100 / T4：首选 HIGH_RAM 大内存池，若遇 400/503 自动降级尝试标准内存池；
    - L4：官方固定单规格 (HIGH_MEM_ONLY_ACCELERATORS)，仅使用 None。
    """
    if accel == Accelerator.L4:
        return [None]
    if accel in (Accelerator.G4, Accelerator.H100):
        return [None, Shape.HIGH_RAM]
    primary = resolve_assign_shape(accel, high_mem=True)
    return [primary, None] if primary is not None else [None]


def _session_from_listed_assignment(a, session_name: str = "epochdesk", existing: SessionState | None = None) -> SessionState:
    return SessionState(
        name=existing.name if existing and getattr(existing, "name", None) else session_name,
        token=a.runtime_proxy_info.token,
        url=a.runtime_proxy_info.url,
        endpoint=a.endpoint,
        token_expires_at=a.runtime_proxy_info.expires_at(),
        kernel_id=getattr(existing, "kernel_id", None) if existing and existing.endpoint == a.endpoint else None,
        session_id=(
            getattr(existing, "session_id", None)
            if existing and existing.endpoint == a.endpoint and getattr(existing, "session_id", None)
            else uuid.uuid4().hex
        ),
        variant=Variant.GPU.value,
        accelerator=a.accelerator.value,
        machine_shape=Shape.HIGH_RAM.name if a.machine_shape == Shape.HIGH_RAM else Shape.STANDARD.name,
    )


def _try_adopt_matching_cloud_assignment(accel: Accelerator, session_name: str = "epochdesk") -> SessionState | None:
    """
    当 POST /tun/m/assign 出现网关 504 / ReadTimeout / 503 重试时，立即核对云端真实 list_assignments()：
    若 Google 后端实际上已在后台完成该型号机器分配，直接纳管返回，杜绝产生孤儿机器占满高配 GPU 名额。
    """
    try:
        assignments = state.client.list_assignments()
    except Exception:
        return None
    for a in assignments:
        if a.accelerator == accel:
            s = _session_from_listed_assignment(a, session_name=session_name)
            with _quiet_colab_cli():
                state.store.add(s)
            return s
    return None


@contextlib.contextmanager
def _single_shot_colab_assign():
    """禁用 colab_cli 内部静默阻塞 70 秒的英文重试循环，交由 EpochDesk 透明重试并实时对账云端分配"""
    prev_retries = os.environ.get("COLAB_CLI_ASSIGN_RETRIES")
    os.environ["COLAB_CLI_ASSIGN_RETRIES"] = "0"
    try:
        yield
    finally:
        if prev_retries is None:
            os.environ.pop("COLAB_CLI_ASSIGN_RETRIES", None)
        else:
            os.environ["COLAB_CLI_ASSIGN_RETRIES"] = prev_retries


class _QuotaLimit412Error(RuntimeError):
    """Google Colab HTTP 412 并发配额受限错误，携带当前已占用的云端实例摘要。"""

    def __init__(self, message: str, *, existing_sessions: list[dict] | None = None):
        super().__init__(message)
        self.existing_sessions: list[dict] = list(existing_sessions or [])
        self.http_status: int = 412


class _StockoutError(RuntimeError):
    """Google Colab 算力池临时缺货/繁忙（503/504/429/网络异常），可继续排队重试。"""

    def __init__(self, message: str, *, http_status: int | None = None, retryable: bool = True):
        super().__init__(message)
        self.http_status: int | None = http_status
        self.retryable: bool = bool(retryable)


class _PlanIneligible400Error(RuntimeError):
    """Google Colab HTTP 400 拒绝分配（当前订阅等级或账户资格不支持该机型）。"""

    def __init__(self, message: str):
        super().__init__(message)
        self.http_status: int = 400


class _QueueCancelledError(RuntimeError):
    """单机型排队在等待期间收到取消信号。"""


def _enum_label(obj, default: str = "") -> str:
    if obj is None:
        return default
    if isinstance(obj, str):
        return obj
    val = getattr(obj, "value", None)
    if isinstance(val, str) and val:
        return val
    name = getattr(obj, "name", None)
    if isinstance(name, str) and name:
        return name
    if isinstance(val, (int, float)):
        return str(val)
    return default


def _summarize_assignments(assignments, local_sessions=None) -> list[dict]:
    name_by_ep: dict[str, str] = {}
    if isinstance(local_sessions, dict):
        for s in local_sessions.values():
            ep = getattr(s, "endpoint", None)
            nm = getattr(s, "name", None)
            if ep and nm:
                name_by_ep[ep] = nm
    summary: list[dict] = []
    for a in assignments or []:
        ep = str(getattr(a, "endpoint", "") or "")
        if not ep:
            continue
        shape_str = _enum_label(getattr(a, "machine_shape", None), "") or _enum_label(
            getattr(a, "shape", None), ""
        )
        summary.append({
            "name": name_by_ep.get(ep, "colab-vm"),
            "endpoint": ep,
            "accelerator": _enum_label(getattr(a, "accelerator", None), ""),
            "variant": _enum_label(getattr(a, "variant", None), "GPU"),
            "shape": shape_str,
        })
    return summary


def _list_existing_sessions_summary() -> list[dict]:
    try:
        assignments = state.client.list_assignments()
    except Exception:
        return []
    local_sessions: dict[str, SessionState] = {}
    try:
        with _quiet_colab_cli():
            listed = state.store.list()
        if isinstance(listed, dict):
            local_sessions = dict(listed)
        else:
            local_sessions = {s.name: s for s in listed if getattr(s, "name", None)}
    except Exception:
        local_sessions = {}
    return _summarize_assignments(assignments, local_sessions)


def _allocate_fresh_session(
    session_name: str,
    gpu_type: str,
    *,
    max_attempts: int = 3,
    allow_orphan_cleanup: bool = True,
    stop_event: threading.Event | None = None,
    shape_start_idx: int = 0,
) -> SessionState:
    accel = _resolve_gpu_accel(gpu_type)
    gpu_desc = _gpu_display_label(accel)
    shape_candidates = list(_candidate_shapes_for_accel(accel))
    rejected_400_shapes = set()
    nbh_by_shape = {sh: uuid.uuid4() for sh in shape_candidates}

    print(f"WAKE_LOG: 🚀 正在向 Google Colab 申请分配 {gpu_desc} 实例...", flush=True)

    max_attempts = max(1, int(max_attempts))
    retry_delays = [6.0, 10.0]
    attempt = 0
    shape_idx = (int(shape_start_idx) % len(shape_candidates)) if shape_candidates else 0
    cleaned_412_orphans = False
    last_status: int | None = None
    last_err_tag = "HTTP 503"
    res = None
    chosen_shape = shape_candidates[shape_idx] if shape_candidates else None

    while attempt < max_attempts:
        if stop_event is not None and stop_event.is_set():
            raise _QueueCancelledError("排队已取消")

        valid_shapes = [sh for sh in shape_candidates if sh not in rejected_400_shapes] or [None]
        chosen_shape = valid_shapes[shape_idx % len(valid_shapes)]
        nbh = nbh_by_shape.setdefault(chosen_shape, uuid.uuid4())

        try:
            with _quiet_colab_cli(), _single_shot_colab_assign():
                res = state.client.assign(nbh, variant=Variant.GPU, accelerator=accel, shape=chosen_shape)
            break
        except TooManyAssignmentsError as quota_err:
            adopted = _try_adopt_matching_cloud_assignment(accel, session_name=session_name)
            if adopted is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已在后台完成 {accel.value} 实例分配，直接接管！", flush=True)
                return adopted
            if allow_orphan_cleanup and not cleaned_412_orphans:
                cleaned_412_orphans = True
                try:
                    lingering = [a.endpoint for a in state.client.list_assignments() if a.endpoint]
                except Exception:
                    lingering = []
                if lingering:
                    print("WAKE_LOG: 🧹 检测到账号下残留未释放实例占用并发名额，正在自动清理后重试...", flush=True)
                    _unassign_endpoints_and_wait_quota_release(lingering, wait_s=8.0)
                    continue
            existing = _list_existing_sessions_summary()
            raise _QuotaLimit412Error(
                f"Google Colab 拒绝分配 {gpu_desc} (HTTP 412)：当前账号并发实例数已达上限，或该时段高配机型触发临时配额限制。"
                f"请确认未在其他浏览器标签页占用实例，稍后重试或临时切换为 A100 / L4。",
                existing_sessions=existing,
            ) from quota_err
        except (ColabRequestError, requests.exceptions.RequestException) as req_err:
            status = get_status_code(req_err) if isinstance(req_err, ColabRequestError) else None

            # 1) 无论报 504/503/ReadTimeout，第一时间检查云端是否其实已经分配成功
            adopted = _try_adopt_matching_cloud_assignment(accel, session_name=session_name)
            if adopted is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已在后台完成 {accel.value} 实例分配，直接接管！", flush=True)
                return adopted

            # 1b) 若后端返回裸 HTTP 412，与 TooManyAssignmentsError 保持一致处理
            if status == 412:
                if allow_orphan_cleanup and not cleaned_412_orphans:
                    cleaned_412_orphans = True
                    try:
                        lingering = [a.endpoint for a in state.client.list_assignments() if a.endpoint]
                    except Exception:
                        lingering = []
                    if lingering:
                        print("WAKE_LOG: 🧹 检测到账号下残留未释放实例占用并发名额，正在自动清理后重试...", flush=True)
                        _unassign_endpoints_and_wait_quota_release(lingering, wait_s=8.0)
                        continue
                existing = _list_existing_sessions_summary()
                raise _QuotaLimit412Error(
                    f"Google Colab 拒绝分配 {gpu_desc} (HTTP 412)：当前账号并发实例数已达上限，或该时段高配机型触发临时配额限制。"
                    f"请确认未在其他浏览器标签页占用实例，稍后重试或临时切换为 A100 / L4。",
                    existing_sessions=existing,
                ) from req_err

            # 2) 若当前机器规格报 400 Bad Request（如部分池不支持 shape=hm），立即切换候选规格且不消耗重试次数
            if status == 400 and chosen_shape is not None and None not in rejected_400_shapes:
                rejected_400_shapes.add(chosen_shape)
                shape_idx = 0
                continue
            if status == 400:
                raise _PlanIneligible400Error(
                    f"Google Colab 后端拒绝分配 {gpu_desc} (HTTP 400)：当前账号订阅等级可能暂不支持该机型或可用计算单元不足，"
                    f"建议切换为 A100 / L4 / T4 实例。"
                ) from req_err

            retryable = isinstance(req_err, requests.exceptions.RequestException) or status in (429, 500, 502, 503, 504)
            if not retryable:
                raise

            last_status = status
            last_err_tag = f"HTTP {status}" if status else type(req_err).__name__
            attempt += 1
            shape_idx += 1
            if attempt >= max_attempts:
                break

            delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
            print(
                f"WAKE_LOG: ⏳ Google Colab 当前区域 {gpu_desc} 算力池繁忙 ({last_err_tag})，"
                f"{delay:.0f} 秒后进行第 {attempt + 1}/{max_attempts} 次申请...",
                flush=True,
            )
            if stop_event is not None:
                if stop_event.wait(delay):
                    raise _QueueCancelledError("排队已取消") from None
            else:
                time.sleep(delay)
            adopted_after_wait = _try_adopt_matching_cloud_assignment(accel, session_name=session_name)
            if adopted_after_wait is not None:
                print(f"WAKE_LOG: ✅ 检测到云端已完成 {accel.value} 实例分配，直接接管！", flush=True)
                return adopted_after_wait

    if res is None:
        raise _StockoutError(
            f"Google Colab 云端当前时段 {gpu_desc} 算力池库存不足 ({last_err_tag})，连续 {max_attempts} 次申请均未分到机器"
            f"（属于 Colab 官方高配机型时段性缺货，非本地客户端故障）。建议稍等几分钟再试，或在左侧临时切换为 A100 / L4 实例。",
            http_status=last_status,
            retryable=True,
        )

    if isinstance(res, PostAssignmentResponse):
        token = res.runtime_proxy_info.token
        url = res.runtime_proxy_info.url
        endpoint = res.endpoint
        exp = res.runtime_proxy_info.expires_at()
    else:
        token = res.runtime_proxy_info.token if hasattr(res, "runtime_proxy_info") else getattr(res, "runtime_proxy_token", "")
        url = res.runtime_proxy_info.url if hasattr(res, "runtime_proxy_info") else ""
        endpoint = res.endpoint
        exp = res.runtime_proxy_info.expires_at() if hasattr(res, "runtime_proxy_info") else None

    s = SessionState(
        name=session_name,
        token=token,
        url=url,
        endpoint=endpoint,
        token_expires_at=exp,
        session_id=uuid.uuid4().hex,
        variant=Variant.GPU.value,
        accelerator=accel.value,
        machine_shape=Shape.HIGH_RAM.name if chosen_shape == Shape.HIGH_RAM else Shape.STANDARD.name,
    )
    with _quiet_colab_cli():
        state.store.add(s)
    print(f"WAKE_LOG: ✅ 成功分配 {accel.value} 云端虚拟机！正在等待容器内核就绪...", flush=True)
    return s


def _parse_gpu_priority_chain(primary_gpu: str, fallback_gpus: str = "") -> list[str]:
    """
    解析 GPU 优先级回退链（去重且保序）。
    示例: primary_gpu="G4", fallback_gpus="A100,L4" -> ["g4", "a100", "l4"]
    """
    raw_items = [primary_gpu or "g4"]
    if fallback_gpus:
        for sep in (",", ">", "->", ";", " "):
            fallback_gpus = fallback_gpus.replace(sep, ",")
        raw_items.extend(fallback_gpus.split(","))

    chain: list[str] = []
    for item in raw_items:
        key = item.strip().lower()
        if key in GPU_ACCEL_MAP:
            canonical = key.upper()
            if canonical not in chain:
                chain.append(canonical)
    return chain or ["G4"]


def _allocate_session_with_fallback(
    session_name: str,
    gpu_chain: list[str],
    retry_rounds: int = 1,
    retry_delay: float = 15.0,
) -> SessionState:
    """
    按优先级链分配 GPU，遇 503/412/400 缺货或受限时自动回退到下一个候选机型；
    若整轮候选均缺货且 retry_rounds > 1，则排队等待后自动开始下一轮尝试。
    """
    rounds = max(1, min(int(retry_rounds or 1), 10))
    delay_s = max(3.0, min(float(retry_delay or 15.0), 120.0))
    chain_labels = " → ".join(_gpu_display_label(_resolve_gpu_accel(g)) for g in gpu_chain)
    if len(gpu_chain) > 1 or rounds > 1:
        print(
            f"WAKE_LOG: 📋 已启用 GPU 智能回退/排队策略: [{chain_labels}]（最多 {rounds} 轮）",
            flush=True,
        )

    last_error: Exception | None = None
    for round_idx in range(1, rounds + 1):
        if rounds > 1:
            print(f"WAKE_LOG: 🔁 开始第 {round_idx}/{rounds} 轮 GPU 申请...", flush=True)
        for idx, candidate_gpu in enumerate(gpu_chain):
            try:
                return _allocate_fresh_session(session_name, candidate_gpu)
            except Exception as err:
                last_error = err
                if idx + 1 < len(gpu_chain):
                    cur_label = _gpu_display_label(_resolve_gpu_accel(candidate_gpu))
                    nxt_label = _gpu_display_label(_resolve_gpu_accel(gpu_chain[idx + 1]))
                    print(
                        f"WAKE_LOG: ⚠️ {cur_label} 当前不可用/缺货，自动回退尝试下一个机型 [{nxt_label}]...",
                        flush=True,
                    )
        if round_idx < rounds:
            print(
                f"WAKE_LOG: ⏳ 本轮候选机型均暂无库存，排队等待 {delay_s:.0f} 秒后进入第 {round_idx + 1}/{rounds} 轮重试...",
                flush=True,
            )
            time.sleep(delay_s)

    if last_error is not None:
        raise last_error
    raise RuntimeError(f"未能从候选机型 [{chain_labels}] 分配到可用 Colab GPU 实例。")


def _acquire_target_session(
    gpu_type: str,
    fallback_gpus: str = "",
    retry_rounds: int = 1,
    retry_delay: float = 15.0,
) -> SessionState:
    """复用账号下匹配用户目标机型的健康实例；否则释放异构/失效实例后按回退链分配新实例。"""
    session_name = "epochdesk"
    gpu_chain = _parse_gpu_priority_chain(gpu_type, fallback_gpus)
    allowed_accels = [_resolve_gpu_accel(g) for g in gpu_chain]
    requested_accel = allowed_accels[0]
    print("WAKE_LOG: 🔍 正在检查账号下已有的 Colab 实例...", flush=True)
    local_sessions, assignments = _safe_sync_sessions()
    ep_to_local = {
        s.endpoint: s for s in local_sessions.values() if getattr(s, "endpoint", None)
    }

    preferred_local = (
        local_sessions.get(session_name)
        or (list(local_sessions.values())[0] if local_sessions else None)
    )
    if preferred_local and getattr(preferred_local, "name", None):
        session_name = preferred_local.name

    target_session: SessionState | None = None
    # 仅复用与用户当前显式选择的目标机型一致的活跃实例；
    # 若账号上只运行着回退链里的低配卡（例如用户从 T4 切到 A100 且默认回退链含 T4），
    # 不能直接复用旧卡，必须释放旧卡并优先尝试分配用户请求的目标机型。
    matching_assignments = [a for a in assignments if a.accelerator == requested_accel]
    other_assignments = [a for a in assignments if a.accelerator != requested_accel]
    dead_matching_eps: list[str] = []

    # 1) 优先在账号全部云端活跃分配中查找与用户目标机型一致的健康实例
    for a in matching_assignments:
        existing_local = ep_to_local.get(a.endpoint)
        candidate = _session_from_listed_assignment(a, session_name=session_name, existing=existing_local)
        print(
            f"WAKE_LOG: ♻️ 正在检查已有实例 [{candidate.name}] ({a.accelerator.value}) 连通性...",
            flush=True,
        )
        if _wait_for_runtime_ready(candidate, timeout_s=18):
            target_session = candidate
            with _quiet_colab_cli():
                state.store.add(target_session)
            break
        else:
            print(f"WAKE_LOG: ⚠️ 旧实例 ({a.endpoint[:18]}...) 已失效或正在销毁，准备清理...", flush=True)
            dead_matching_eps.append(a.endpoint)

    if target_session is not None:
        # 已复用目标型号实例：顺带释放重复同型号孤儿实例及异构旧实例（含未登记的云端孤儿），防止双倍扣费
        extra_eps = list(dead_matching_eps)
        for a in matching_assignments:
            if getattr(a, "endpoint", None) and a.endpoint != target_session.endpoint:
                extra_eps.append(a.endpoint)
        for a in other_assignments:
            if getattr(a, "endpoint", None) and a.endpoint != target_session.endpoint:
                extra_eps.append(a.endpoint)
        for s in list(local_sessions.values()):
            if getattr(s, "endpoint", None) and s.endpoint != target_session.endpoint:
                extra_eps.append(s.endpoint)
            if s.name != target_session.name:
                with _quiet_colab_cli():
                    state.prune_session(s.name)
        if extra_eps:
            _unassign_endpoints_and_wait_quota_release(extra_eps, wait_s=5.0)
        return target_session

    # 2) 无可复用健康主实例：释放旧异构/失效实例并等待配额就绪后按回退链分配
    release_eps = list(dead_matching_eps) + [
        a.endpoint for a in other_assignments if getattr(a, "endpoint", None)
    ]
    for s in list(local_sessions.values()):
        if getattr(s, "endpoint", None):
            release_eps.append(s.endpoint)
        with _quiet_colab_cli():
            state.prune_session(s.name)

    if release_eps:
        old_labels = sorted(
            {a.accelerator.value for a in other_assignments if getattr(a, "endpoint", None)}
            | ({requested_accel.value} if dead_matching_eps else set())
        )
        label_str = " / ".join(old_labels) if old_labels else "旧实例"
        print(
            f"WAKE_LOG: 🔄 当前已占用实例 [{label_str}]，正在彻底释放并等待配额就绪以切换为 [{requested_accel.value}]...",
            flush=True,
        )
        _unassign_endpoints_and_wait_quota_release(release_eps, wait_s=8.0)

    target_session = _allocate_session_with_fallback(
        session_name,
        gpu_chain,
        retry_rounds=retry_rounds,
        retry_delay=retry_delay,
    )
    if not _wait_for_runtime_ready(target_session, timeout_s=50):
        print("WAKE_LOG: ⏳ 容器仍在初始化，继续尝试连接内核...", flush=True)

    return target_session


def _deploy_app_on_session(
    target_session: SessionState,
    app_py_path: str,
    password: str,
    initial_idle_minutes: int | None,
    cost_guard_enabled: bool,
    session_cu_cap: float,
    balance_floor_cu: float,
    initial_balance_cu: float,
    max_uptime_minutes: int,
) -> dict:
    """向已就绪的 Colab 会话上传 app.py / 辅助模块并拉起服务端与 Gradio 隧道。"""
    print("WAKE_LOG: 正在上传最新多模型开源服务端代码 (app.py)...", flush=True)
    contents = ContentsClient(target_session)
    for up_attempt in range(4):
        try:
            contents.upload(app_py_path, "content/app.py")
            break
        except Exception as up_err:
            if up_attempt == 3:
                raise up_err
            time.sleep(2.5)

    contents.upload(os.path.join(os.path.dirname(app_py_path), "runtime_auth.py"), "content/runtime_auth.py")
    model_hub_path = os.path.join(os.path.dirname(app_py_path), "model_hub.py")
    if os.path.isfile(model_hub_path):
        contents.upload(model_hub_path, "content/model_hub.py")
    rclone_conf_text = _build_rclone_drive_conf()
    if rclone_conf_text:
        tmp_rc_fd, tmp_rc_path = tempfile.mkstemp(prefix="epochdesk_rc_", suffix=".conf")
        try:
            with os.fdopen(tmp_rc_fd, "w", encoding="utf-8") as rcf:
                rcf.write(rclone_conf_text)
            os.chmod(tmp_rc_path, 0o600)
            contents.upload(tmp_rc_path, "content/.epochdesk_rclone.conf")
        except Exception:
            pass
        finally:
            if os.path.exists(tmp_rc_path):
                try:
                    os.remove(tmp_rc_path)
                except Exception:
                    pass

    print("WAKE_LOG: 正在云端配置 Google Drive 持久化、多模型引擎并启动隧道 (约需 40~90 秒)...", flush=True)
    boot_code = r"""
import os, sys, time, re, shutil, subprocess

with open(ADMIN_STAGE, encoding="ascii") as stream:
    admin_password = stream.read()
os.unlink(ADMIN_STAGE)

if not shutil.which("nginx"):
    subprocess.run(["apt-get", "update", "-qq"], check=True)
    subprocess.run(["apt-get", "install", "-y", "-qq", "nginx-light"], check=True)
    # apt may start the distribution's default site.
    subprocess.run(["service", "nginx", "stop"], check=False)

# 0. 清理旧实例可能残留的公共 ADC 失效 rclone 配置；若未通过原生 DriveFS 挂载且用户配置了自有 OAuth rclone，则启用备用挂载
rc_existing = os.path.expanduser("~/.config/rclone/rclone.conf")
rc_stage = "/content/.epochdesk_rclone.conf"
if os.path.exists(rc_stage):
    rc_dir = os.path.expanduser("~/.config/rclone")
    os.makedirs(rc_dir, mode=0o700, exist_ok=True)
    shutil.move(rc_stage, rc_existing)
    os.chmod(rc_existing, 0o600)
elif os.path.exists(rc_existing):
    try:
        rc_txt = open(rc_existing, "r", encoding="utf-8", errors="ignore").read()
        if "client_id = 764086051850-" in rc_txt:
            os.remove(rc_existing)
    except Exception:
        pass

_native_drive_ok = (
    os.path.isdir("/content/drive/MyDrive")
    and os.path.exists("/content")
    and os.stat("/content/drive/MyDrive").st_dev != os.stat("/content").st_dev
)
if not _native_drive_ok and os.path.exists(rc_existing):
    if not shutil.which("rclone"):
        subprocess.run(
            ["bash", "-lc", "curl -fsSL https://downloads.rclone.org/rclone-current-linux-amd64.zip -o /tmp/rclone.zip && unzip -q -o /tmp/rclone.zip -d /tmp && cp /tmp/rclone-*-linux-amd64/rclone /usr/local/bin/rclone && chmod +x /usr/local/bin/rclone && rm -rf /tmp/rclone*"],
            check=False,
        )
    if shutil.which("rclone") and not os.path.ismount("/content/drive/MyDrive"):
        mk_res = subprocess.run(["rclone", "mkdir", "epochdesk_gdrive:EpochDesk_Drive"], check=False)
        if mk_res.returncode == 0 and os.path.exists("/dev/fuse") and (shutil.which("fusermount3") or shutil.which("fusermount")):
            os.makedirs("/content/drive/MyDrive", exist_ok=True)
            subprocess.Popen(
                [
                    "rclone", "mount", "epochdesk_gdrive:EpochDesk_Drive", "/content/drive/MyDrive",
                    "--vfs-cache-mode", "writes",
                    "--vfs-write-back", "3s",
                    "--dir-cache-time", "15s",
                    "--drive-chunk-size", "64M",
                    "--buffer-size", "32M",
                    "--allow-non-empty",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(10):
                if os.path.ismount("/content/drive/MyDrive"):
                    print("✅ 已通过自定义 OAuth 自动挂载 Google Drive (/content/drive/MyDrive)！", flush=True)
                    break
                time.sleep(0.5)
            else:
                try:
                    if not os.listdir("/content/drive/MyDrive"):
                        os.rmdir("/content/drive/MyDrive")
                except Exception:
                    pass

# 1. 如果尚未安装 DiffSynth-Studio，自动快速安装 (含最新 transformers 以支持 Qwen3.8-27B)
if not os.path.exists("/content/DiffSynth-Studio"):
    print("正在克隆 DiffSynth-Studio...", flush=True)
    subprocess.run(["git", "clone", "--depth", "1", "https://github.com/modelscope/DiffSynth-Studio.git", "/content/DiffSynth-Studio"], check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", "transformers", "accelerate", "bitsandbytes", "huggingface_hub", "hf_transfer", "qwen-vl-utils", "einops", "kernels>=0.17.2,<0.18.0", "av", "gradio", "modelscope", "imageio", "imageio-ffmpeg", "scipy", "soundfile", "librosa"], check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "fla-core", "flash-linear-attention"], check=False)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--only-binary=:all:", "causal-conv1d"], check=False)
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", "/content/DiffSynth-Studio"], check=True)
else:
    try:
        from fla.ops.gated_delta_rule import chunk_gated_delta_rule  # noqa: F401
        import kernels  # noqa: F401
    except Exception:
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "einops", "kernels>=0.17.2,<0.18.0"], check=False)
        subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall", "fla-core", "flash-linear-attention"], check=False)

# 2. 检查是否已有运行中的 app.py 或 llama-server，先清理旧进程释放 GPU 显存
subprocess.run(["pkill", "-f", "python.*/content/app.py"], check=False)
subprocess.run(["pkill", "-f", "llama-server"], check=False)
time.sleep(1)

# 3. 后台启动 /content/app.py 并等待 gradio.live 链接生成
log_path = "/content/epochdesk_server.log"
if os.path.exists(log_path):
    os.remove(log_path)

with open(log_path, "w") as out_f:
    child_env = {**os.environ, "EPOCHDESK_ADMIN_PASSWORD": admin_password}
    if INITIAL_IDLE_MINUTES is not None:
        child_env["EPOCHDESK_IDLE_TIMEOUT_MINUTES"] = str(INITIAL_IDLE_MINUTES)
    child_env["EPOCHDESK_COST_GUARD_ENABLED"] = "1" if REMOTE_COST_GUARD_ENABLED else "0"
    child_env["EPOCHDESK_SESSION_CU_CAP"] = str(REMOTE_SESSION_CU_CAP)
    child_env["EPOCHDESK_BALANCE_FLOOR_CU"] = str(REMOTE_BALANCE_FLOOR_CU)
    child_env["EPOCHDESK_INITIAL_BALANCE_CU"] = str(REMOTE_INITIAL_BALANCE_CU)
    child_env["EPOCHDESK_MAX_UPTIME_MINUTES"] = str(REMOTE_MAX_UPTIME_MINUTES)
    app_proc = subprocess.Popen(
        [sys.executable, "-u", "/content/app.py"],
        cwd="/content",
        env=child_env,
        stdin=subprocess.DEVNULL,
        stdout=out_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

url_re = re.compile(r"^EpochDesk URL: (https://[a-zA-Z0-9-]+\.gradio\.live)$", re.MULTILINE)
found_url = None
for _ in range(55):
    time.sleep(2)
    if os.path.exists(log_path):
        txt = open(log_path, "r", errors="replace").read()
        m = url_re.search(txt)
        if m:
            found_url = m.group(1)
            break
    if app_proc.poll() is not None:
        break

if found_url:
    print("WAKE_URL:" + found_url, flush=True)
else:
    tail = open(log_path, "r", errors="replace").read()[-600:] if os.path.exists(log_path) else "no log"
    rc = app_proc.poll()
    if rc is not None:
        print(f"WAKE_ERROR: 服务端异常退出 (exit={rc})，日志尾部: " + tail, flush=True)
    else:
        print("WAKE_ERROR: 启动超时，日志尾部: " + tail, flush=True)
"""

    def _on_kid(kid):
        target_session.kernel_id = kid
        state.store.add(target_session)

    def _on_sid(sid):
        target_session.session_id = sid
        state.store.add(target_session)

    def _run_boot_on_runtime(use_saved_kernel: bool):
        rt = ColabRuntime(
            target_session.url,
            target_session.token,
            session_name=target_session.name,
            history=state.history,
            kernel_id=target_session.kernel_id if use_saved_kernel else None,
            session_id=target_session.session_id if use_saved_kernel else None,
            on_kernel_started=_on_kid,
            on_session_started=_on_sid,
        )
        try:
            # Each retry gets its own single-use file. The password never
            # enters the execute_request source or the streamed wake log.
            stage = ".epochdesk-management-" + uuid.uuid4().hex
            with tempfile.TemporaryDirectory() as directory:
                password_file = os.path.join(directory, "management")
                with open(password_file, "w", encoding="ascii") as stream:
                    stream.write(password)
                contents.upload(password_file, "content/" + stage)
            code = (
                "ADMIN_STAGE = " + repr("/content/" + stage) + "\n"
                + "INITIAL_IDLE_MINUTES = " + repr(initial_idle_minutes) + "\n"
                + "REMOTE_COST_GUARD_ENABLED = " + repr(cost_guard_enabled) + "\n"
                + "REMOTE_SESSION_CU_CAP = " + repr(session_cu_cap) + "\n"
                + "REMOTE_BALANCE_FLOOR_CU = " + repr(balance_floor_cu) + "\n"
                + "REMOTE_INITIAL_BALANCE_CU = " + repr(initial_balance_cu) + "\n"
                + "REMOTE_MAX_UPTIME_MINUTES = " + repr(max_uptime_minutes) + "\n"
                + boot_code
            )
            return rt.execute_code(code, allow_stdin=False, timeout=240)
        finally:
            try:
                rt.stop()
            except Exception:
                pass

    def _is_timeout_exc(exc: BaseException) -> bool:
        if isinstance(
            exc,
            (TimeoutError, socket.timeout, requests.exceptions.Timeout, websocket.WebSocketTimeoutException),
        ):
            return True
        low_msg = str(exc).lower()
        return "timeout" in low_msg or "timed out" in low_msg

    had_saved_kernel = bool(target_session.kernel_id)
    try:
        outputs = _run_boot_on_runtime(use_saved_kernel=True)
    except Exception as boot_err:
        if not had_saved_kernel or _is_timeout_exc(boot_err):
            raise
        target_session.kernel_id = None
        target_session.session_id = None
        outputs = _run_boot_on_runtime(use_saved_kernel=False)

    found_url = ""
    last_error = ""
    for out in outputs or []:
        if "text" in out:
            for line in out["text"].splitlines():
                print(line, flush=True)
                if line.startswith("WAKE_URL:"):
                    found_url = line[len("WAKE_URL:"):].strip()
                elif line.startswith("WAKE_ERROR:"):
                    last_error = line[len("WAKE_ERROR:"):].strip()
        elif out.get("output_type") == "error":
            err_msg = str(out.get("evalue", "Execution error"))
            last_error = err_msg
            print("WAKE_ERROR: " + err_msg, flush=True)

    if not found_url and not last_error:
        last_error = "云端部署未返回隧道地址，请重试"
        print("WAKE_ERROR: " + last_error, flush=True)

    return {
        "ok": bool(found_url) and not last_error,
        "url": found_url,
        "error": last_error or ("" if found_url else "未获取到服务端链接"),
    }


_BARE_GUARD_CODE = r"""
import json, os, threading, time

def _epochdesk_bare_guard(rate_cu_h, cap_cu, floor_cu, initial_balance, max_minutes):
    t0 = time.time()
    state = {"rate_cu_h": rate_cu_h, "cap_cu": cap_cu, "floor_cu": floor_cu, "max_minutes": max_minutes}
    while True:
        time.sleep(20)
        uptime = time.time() - t0
        used = uptime / 3600.0 * rate_cu_h
        reason = ""
        if cap_cu > 0 and used >= cap_cu:
            reason = f"session used {used:.2f} CU >= cap {cap_cu:.1f} CU"
        elif floor_cu > 0 and initial_balance >= 0 and initial_balance - used <= floor_cu:
            reason = f"estimated balance {initial_balance - used:.2f} CU <= floor {floor_cu:.1f} CU"
        elif max_minutes > 0 and uptime >= max_minutes * 60:
            reason = f"uptime {int(uptime // 60)} min >= limit {max_minutes} min"
        state.update({"uptime_s": int(uptime), "used_cu": round(used, 3), "reason": reason})
        if reason:
            try:
                from google.colab import runtime
                runtime.unassign()
            except Exception as err:
                state["unassign_failed"] = repr(err)
        with open("/content/.epochdesk_guard.json", "w") as fh:
            json.dump(state, fh)
        if reason:
            return

if not globals().get("_EPOCHDESK_BARE_GUARD_STARTED"):
    _EPOCHDESK_BARE_GUARD_STARTED = True
    threading.Thread(
        target=_epochdesk_bare_guard,
        args=(GUARD_RATE, GUARD_CAP, GUARD_FLOOR, GUARD_INITIAL_BALANCE, GUARD_MAX_MINUTES),
        daemon=True,
    ).start()
os.makedirs("/content/research", exist_ok=True)
print("BARE_GUARD_ACTIVE", flush=True)
"""


def _setup_bare_guard_on_session(
    target_session: SessionState,
    cost_guard_enabled: bool,
    session_cu_cap: float,
    balance_floor_cu: float,
    initial_balance_cu: float,
    max_uptime_minutes: int,
) -> dict:
    """在裸机 Colab 会话的内核里启动 Cost Guard 线程并上传 research_sdk.py。"""
    try:
        rate = round(float(state.client.get_consumption_user_info().consumption_rate_hourly), 3)
    except Exception:
        rate = 0.0
    eff_cap = float(session_cu_cap) if cost_guard_enabled else 0.0
    eff_floor = float(balance_floor_cu) if cost_guard_enabled else 0.0
    eff_max_min = int(max_uptime_minutes) if cost_guard_enabled else 0
    guard_vars = (
        f"GUARD_RATE = {rate!r}\nGUARD_CAP = {eff_cap!r}\n"
        f"GUARD_FLOOR = {eff_floor!r}\nGUARD_INITIAL_BALANCE = {initial_balance_cu!r}\n"
        f"GUARD_MAX_MINUTES = {eff_max_min!r}\n"
    )
    def _on_kid(kid):
        target_session.kernel_id = kid
        with _quiet_colab_cli():
            state.store.add(target_session)

    def _on_sid(sid):
        target_session.session_id = sid
        with _quiet_colab_cli():
            state.store.add(target_session)

    with _quiet_colab_cli():
        rt = ColabRuntime(
            target_session.url,
            target_session.token,
            session_name=target_session.name,
            history=state.history,
            kernel_id=target_session.kernel_id,
            session_id=target_session.session_id,
            on_kernel_started=_on_kid,
            on_session_started=_on_sid,
        )
        try:
            outputs = rt.execute_code(guard_vars + _BARE_GUARD_CODE, allow_stdin=False, timeout=60)
        finally:
            try:
                rt.stop()
            except Exception:
                pass
    guard_ok = any("BARE_GUARD_ACTIVE" in (o.get("text") or "") for o in (outputs or []))
    error_outputs = [o for o in (outputs or []) if o.get("output_type") == "error"]
    if error_outputs or not guard_ok:
        err_msg = (
            _extract_colab_error(outputs or [], "Bare Cost Guard execution error")
            if error_outputs
            else "Bare Cost Guard 未确认启动 (missing BARE_GUARD_ACTIVE)"
        )
        print(f"WAKE_ERROR: {err_msg}", flush=True)
        return {
            "ok": False,
            "guard_active": False,
            "error": err_msg,
        }
    sdk_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "research_sdk.py")
    if os.path.isfile(sdk_path):
        ContentsClient(target_session).upload(sdk_path, "content/research/research_sdk.py")
    return {
        "ok": True,
        "session": target_session.name,
        "gpu": target_session.accelerator,
        "accelerator": target_session.accelerator,
        "burn_rate_hourly": rate,
        "balance_cu": initial_balance_cu,
        "guard": {
            "active": guard_ok,
            "session_cu_cap": eff_cap,
            "balance_floor_cu": eff_floor,
            "max_uptime_minutes": eff_max_min,
        },
        "workdir": "/content/research",
        "next": "colab_bridge.py exec --command '<cmd>' 运行命令；stop_all 释放实例",
    }


def cmd_wake(
    gpu_type: str,
    app_py_path: str,
    fallback_gpus: str = "",
    retry_rounds: int = 1,
    retry_delay: float = 15.0,
    session_cu_cap: float = 0.0,
    balance_floor_cu: float = 0.0,
    max_uptime_minutes: int = 0,
):
    """
    无浏览器一键唤醒 Colab GPU 并自动部署 EpochDesk 多模型服务端：
    1. 支持按 GPU 优先级链自动回退与多轮排队重试（例如 G4 → A100 → L4）
    2. 全量云端分配对账：遍历账号下全部云端 assignments（含未在本地登记的孤儿实例），优先复用同型号或链内健康实例，
       并彻底释放异构/残留孤儿实例且等待配额归零，杜绝孤儿机器占满 G4/H100 单实例配额导致 503/412
    3. 同步远端 Runtime 侧双保险 Cost Guard（单次 CU 上限 + 余额底线 + 最大运行时长）
    4. 等待容器 Jupyter 端点 (/api/kernels) TLS/HTTP 握手就绪，规避 SSLEOFError
    5. 上传本地最新 app.py 到 /content/app.py
    6. 在远端内核安装依赖并后台拉起 app.py，提取 https://xxxx.gradio.live 隧道链接返回给 Mac 客户端
    """
    if not _has_valid_token():
        print("WAKE_ERROR: 尚未授权登录 Google 账号，请先点击「🔑 绑定账号」", flush=True)
        return

    import getpass
    password = os.environ.pop("EPOCHDESK_ADMIN_PASSWORD", "")
    raw_idle_min = os.environ.get("EPOCHDESK_IDLE_TIMEOUT_MINUTES", "").strip()
    try:
        initial_idle_minutes = int(raw_idle_min) if raw_idle_min != "" else None
    except ValueError:
        initial_idle_minutes = None
    cost_guard_enabled = os.environ.get("EPOCHDESK_COST_GUARD_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
    if session_cu_cap <= 0:
        try:
            session_cu_cap = max(0.0, float(os.environ.get("EPOCHDESK_SESSION_CU_CAP", "0") or 0))
        except ValueError:
            session_cu_cap = 0.0
    if balance_floor_cu <= 0:
        try:
            balance_floor_cu = max(0.0, float(os.environ.get("EPOCHDESK_BALANCE_FLOOR_CU", "0") or 0))
        except ValueError:
            balance_floor_cu = 0.0
    if max_uptime_minutes <= 0:
        try:
            max_uptime_minutes = max(0, int(os.environ.get("EPOCHDESK_MAX_UPTIME_MINUTES", "0") or 0))
        except ValueError:
            max_uptime_minutes = 0
    if not fallback_gpus:
        fallback_gpus = os.environ.get("EPOCHDESK_FALLBACK_GPUS", "").strip()
    if retry_rounds <= 1:
        raw_rounds = os.environ.get("EPOCHDESK_RETRY_ROUNDS", "").strip()
        if raw_rounds.isdigit():
            retry_rounds = max(1, int(raw_rounds))
    if retry_delay == 15.0:
        raw_delay = os.environ.get("EPOCHDESK_RETRY_DELAY", "").strip()
        try:
            if raw_delay:
                retry_delay = float(raw_delay)
        except ValueError:
            pass
    if not password and sys.stdin.isatty():
        password = getpass.getpass("Management password (24+ URL-safe characters): ")
    if not password:
        print("WAKE_ERROR: Set a management password before deploying", flush=True)
        return

    initial_balance_cu: float = -1.0
    try:
        pre_info = state.client.get_consumption_user_info()
        initial_balance_cu = round(float(pre_info.paid_compute_units_balance), 2)
        if cost_guard_enabled and balance_floor_cu > 0 and initial_balance_cu <= balance_floor_cu:
            print(
                f"WAKE_ERROR: 触发余额底线保护：当前余额 {initial_balance_cu:.2f} CU <= 底线 {balance_floor_cu:.1f} CU，已拒绝分配新实例。",
                flush=True,
            )
            return
    except Exception:
        pass

    try:
        target_session = _acquire_target_session(gpu_type, fallback_gpus, retry_rounds, retry_delay)
        print(f"WAKE_GPU:{target_session.accelerator}", flush=True)
        _deploy_app_on_session(
            target_session,
            app_py_path,
            password,
            initial_idle_minutes,
            cost_guard_enabled,
            session_cu_cap,
            balance_floor_cu,
            initial_balance_cu,
            max_uptime_minutes,
        )
    except Exception as e:
        print(f"WAKE_ERROR: {str(e)}", flush=True)


def cmd_wake_bare(
    gpu_type: str,
    fallback_gpus: str = "",
    retry_rounds: int = 1,
    retry_delay: float = 15.0,
    session_cu_cap: float = 0.0,
    balance_floor_cu: float = 0.0,
    max_uptime_minutes: int = 0,
):
    """科研裸机模式：只分配 GPU 运行时，不部署 app.py / DiffSynth，
    在内核里启动 Cost Guard 线程并上传 research_sdk.py，输出单行 JSON。"""
    if not _has_valid_token():
        print(json.dumps({"ok": False, "error": "not_logged_in", "hint": "先运行 colab_bridge.py auth_url 完成 Google 登录"}))
        return
    cost_guard_enabled = os.environ.get("EPOCHDESK_COST_GUARD_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
    try:
        info = state.client.get_consumption_user_info()
        initial_balance = round(float(info.paid_compute_units_balance), 2)
        if cost_guard_enabled and balance_floor_cu > 0 and initial_balance <= balance_floor_cu:
            print(json.dumps({
                "ok": False,
                "error": "balance_floor",
                "hint": f"余额 {initial_balance:.2f} CU 已低于底线 {balance_floor_cu:.1f} CU，调低 --balance-floor-cu 或充值后重试",
            }, ensure_ascii=False))
            return
        with contextlib.redirect_stdout(sys.stderr):
            session = _acquire_target_session(gpu_type, fallback_gpus, retry_rounds, retry_delay)
            bare_payload = _setup_bare_guard_on_session(
                session,
                cost_guard_enabled,
                session_cu_cap,
                balance_floor_cu,
                initial_balance,
                max_uptime_minutes,
            )
        print(json.dumps(bare_payload, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e), "hint": "换一个机型（--gpu L4 / A100）或稍后重试"}, ensure_ascii=False))


def _emit_queue_status(
    *,
    gpu: str,
    state: str,
    attempt: int = 0,
    elapsed_sec: float = 0.0,
    max_wait_sec: float = 0.0,
    interval_sec: float = 30.0,
    next_retry_in_sec: float = 0.0,
    blocked_by_412: bool = False,
    existing_sessions: list[dict] | None = None,
    last_http_status: int | None = None,
    last_error: str = "",
    release_existing: bool = False,
    deploy_mode: str = "app",
) -> dict:
    payload = {
        "gpu": str(gpu or "").upper(),
        "state": state,
        "attempt": int(attempt),
        "elapsed_sec": max(0, int(round(float(elapsed_sec)))),
        "max_wait_sec": max(0, int(round(float(max_wait_sec)))),
        "interval_sec": max(0, int(round(float(interval_sec)))),
        "next_retry_in_sec": max(0, int(round(float(next_retry_in_sec)))),
        "blocked_by_412": bool(blocked_by_412),
        "existing_sessions": list(existing_sessions or []),
        "last_http_status": int(last_http_status) if last_http_status is not None else None,
        "last_error": str(last_error or ""),
        "release_existing": bool(release_existing),
        "deploy_mode": str(deploy_mode or "app"),
    }
    print("QUEUE_STATUS:" + json.dumps(payload, ensure_ascii=False, separators=(",", ":")), flush=True)
    return payload


def cmd_queue(
    gpu_type: str,
    interval: float = 30.0,
    max_wait: float = 60.0,
    release_existing: bool = False,
    deploy_mode: str = "app",
    session_cu_cap: float = 0.0,
    balance_floor_cu: float = 0.0,
    max_uptime_minutes: int = 0,
    app_py_path: str = "",
    stop_event: threading.Event | None = None,
):
    """
    单机型严格排队模式：
    - 只申请指定的单个 --gpu，绝不自动降级到其他机型；
    - 默认 --release-existing=False，绝不擅自杀死已在运行的其他 GPU 实例；
    - 遇 HTTP 412 并发受限时上报 blocked_by_412 + existing_sessions 并持续定时重试；
    - 遇 HTTP 503/504/429/网络波动时持续定时重试，直至拿到机器、超时或收到 SIGTERM/SIGINT 取消；
    - 拿到目标机型后复用统一部署流程（app 或 bare 模式）。
    """
    eff_mode = (deploy_mode or "app").strip().lower()
    if eff_mode not in ("app", "bare"):
        eff_mode = "app"
    eff_app_py = app_py_path or os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
    interval_sec = max(10.0, min(600.0, float(interval if interval is not None else 30.0)))
    max_wait_min = max(0.0, float(max_wait if max_wait is not None else 60.0))
    max_wait_sec = max_wait_min * 60.0
    start_ts = time.monotonic()

    raw_gpu_key = (gpu_type or "").strip().lower()
    canonical_gpu = raw_gpu_key.upper() if raw_gpu_key else ""
    ev = stop_event if stop_event is not None else threading.Event()

    def _emit_status(
        *,
        st: str,
        attempt: int = 0,
        next_retry_in_sec: float = 0.0,
        blocked_by_412: bool = False,
        existing_sessions: list[dict] | None = None,
        last_http_status: int | None = None,
        last_error: str = "",
    ):
        return _emit_queue_status(
            gpu=canonical_gpu or str(gpu_type or "").upper(),
            state=st,
            attempt=attempt,
            elapsed_sec=time.monotonic() - start_ts,
            max_wait_sec=max_wait_sec,
            interval_sec=interval_sec,
            next_retry_in_sec=next_retry_in_sec,
            blocked_by_412=blocked_by_412,
            existing_sessions=existing_sessions,
            last_http_status=last_http_status,
            last_error=last_error,
            release_existing=release_existing,
            deploy_mode=eff_mode,
        )

    if raw_gpu_key not in GPU_ACCEL_MAP:
        err_msg = f"不支持的 GPU 型号: {gpu_type}"
        _emit_status(st="error", last_error=err_msg)
        print(f"WAKE_ERROR: {err_msg}", flush=True)
        return

    requested_accel = GPU_ACCEL_MAP[raw_gpu_key]
    gpu_desc = _gpu_display_label(requested_accel)

    prev_handlers: dict[int, object] = {}
    if threading.current_thread() is threading.main_thread():
        def _handle_sig(_signum, _frame):
            ev.set()

        for sig_name in ("SIGTERM", "SIGINT"):
            sig_obj = getattr(signal, sig_name, None)
            if sig_obj is not None:
                try:
                    prev_handlers[sig_obj] = signal.getsignal(sig_obj)
                    signal.signal(sig_obj, _handle_sig)
                except Exception:
                    pass

    try:
        import getpass

        raw_idle_min = os.environ.get("EPOCHDESK_IDLE_TIMEOUT_MINUTES", "").strip()
        try:
            initial_idle_minutes = int(raw_idle_min) if raw_idle_min != "" else None
        except ValueError:
            initial_idle_minutes = None
        cost_guard_enabled = os.environ.get("EPOCHDESK_COST_GUARD_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")
        if session_cu_cap <= 0:
            try:
                session_cu_cap = max(0.0, float(os.environ.get("EPOCHDESK_SESSION_CU_CAP", "0") or 0))
            except ValueError:
                session_cu_cap = 0.0
        if balance_floor_cu <= 0:
            try:
                balance_floor_cu = max(0.0, float(os.environ.get("EPOCHDESK_BALANCE_FLOOR_CU", "0") or 0))
            except ValueError:
                balance_floor_cu = 0.0
        if max_uptime_minutes <= 0:
            try:
                max_uptime_minutes = max(0, int(os.environ.get("EPOCHDESK_MAX_UPTIME_MINUTES", "0") or 0))
            except ValueError:
                max_uptime_minutes = 0

        password = ""
        if eff_mode == "app":
            password = os.environ.pop("EPOCHDESK_ADMIN_PASSWORD", "")
            if not password and sys.stdin.isatty():
                password = getpass.getpass("Management password (24+ URL-safe characters): ")
            if not password:
                err_msg = "Set a management password before deploying"
                _emit_status(st="error", last_error=err_msg)
                print(f"WAKE_ERROR: {err_msg}", flush=True)
                return

        if not _has_valid_token():
            err_msg = "尚未授权登录 Google 账号，请先点击「🔑 绑定账号」"
            _emit_status(st="error", last_error=err_msg)
            print(f"WAKE_ERROR: {err_msg}", flush=True)
            return

        initial_balance_cu: float = -1.0
        try:
            pre_info = state.client.get_consumption_user_info()
            initial_balance_cu = round(float(pre_info.paid_compute_units_balance), 2)
            if cost_guard_enabled and balance_floor_cu > 0 and initial_balance_cu <= balance_floor_cu:
                err_msg = (
                    f"触发余额底线保护：当前余额 {initial_balance_cu:.2f} CU <= 底线 {balance_floor_cu:.1f} CU，"
                    f"已拒绝分配新实例。"
                )
                _emit_status(st="error", last_error=err_msg)
                print(f"WAKE_ERROR: {err_msg}", flush=True)
                return
        except Exception:
            pass

        attempt = 0

        def _cleanup_fresh_session_on_cancel(fresh_session: SessionState):
            ep = getattr(fresh_session, "endpoint", None)
            if ep:
                _unassign_endpoints_and_wait_quota_release([ep], wait_s=5.0)
            if getattr(fresh_session, "name", None):
                with _quiet_colab_cli():
                    state.prune_session(fresh_session.name)
            print("WAKE_LOG: 🧹 排队已取消，已自动释放刚分配的新实例以防误扣费", flush=True)
            _emit_status(st="cancelled", attempt=attempt, last_error="排队已取消")

        def _deploy_and_finish(target_session: SessionState, *, newly_allocated: bool = False):
            print(f"WAKE_GPU:{target_session.accelerator}", flush=True)
            _emit_status(st="acquired", attempt=attempt)
            if ev.is_set():
                if newly_allocated:
                    _cleanup_fresh_session_on_cancel(target_session)
                else:
                    _emit_status(st="cancelled", attempt=attempt, last_error="排队已取消")
                return
            _emit_status(st="deploying", attempt=attempt)
            try:
                if eff_mode == "app":
                    res = _deploy_app_on_session(
                        target_session,
                        eff_app_py,
                        password,
                        initial_idle_minutes,
                        cost_guard_enabled,
                        session_cu_cap,
                        balance_floor_cu,
                        initial_balance_cu,
                        max_uptime_minutes,
                    )
                    if res.get("ok"):
                        _emit_status(st="ready", attempt=attempt)
                    else:
                        _emit_status(st="error", attempt=attempt, last_error=res.get("error") or "部署失败")
                else:
                    bare_info = _setup_bare_guard_on_session(
                        target_session,
                        cost_guard_enabled,
                        session_cu_cap,
                        balance_floor_cu,
                        initial_balance_cu,
                        max_uptime_minutes,
                    )
                    if bare_info.get("ok"):
                        print("WAKE_BARE_READY:" + json.dumps(bare_info, ensure_ascii=False), flush=True)
                        _emit_status(st="ready", attempt=attempt)
                    else:
                        _emit_status(
                            st="error",
                            attempt=attempt,
                            last_error=str(bare_info.get("error") or "裸机 Cost Guard 初始化失败"),
                        )
            except Exception as deploy_err:
                _emit_status(st="error", attempt=attempt, last_error=str(deploy_err))
                print(f"WAKE_ERROR: {deploy_err}", flush=True)

        # Step 2: 对账已有云端实例
        session_name = "epochdesk"
        local_sessions, assignments = _safe_sync_sessions()
        ep_to_local = {
            s.endpoint: s for s in local_sessions.values() if getattr(s, "endpoint", None)
        }
        preferred_local = (
            local_sessions.get(session_name)
            or (list(local_sessions.values())[0] if local_sessions else None)
        )
        if preferred_local and getattr(preferred_local, "name", None):
            session_name = preferred_local.name

        matching_assignments = [a for a in assignments if a.accelerator == requested_accel]
        non_matching_assignments = [a for a in assignments if a.accelerator != requested_accel]
        dead_matching_eps: list[str] = []
        adopted_session: SessionState | None = None

        for a in matching_assignments:
            if ev.is_set():
                _emit_status(st="cancelled", attempt=attempt, last_error="排队已取消")
                return
            existing_local = ep_to_local.get(a.endpoint)
            candidate = _session_from_listed_assignment(a, session_name=session_name, existing=existing_local)
            print(
                f"WAKE_LOG: ♻️ 正在检查已有目标实例 [{candidate.name}] ({a.accelerator.value}) 连通性...",
                flush=True,
            )
            if _wait_for_runtime_ready(candidate, timeout_s=18, stop_event=ev):
                adopted_session = candidate
                with _quiet_colab_cli():
                    state.store.add(adopted_session)
                break
            if ev.is_set():
                _emit_status(st="cancelled", attempt=attempt, last_error="排队已取消")
                return
            print(f"WAKE_LOG: ⚠️ 旧实例 ({a.endpoint[:18]}...) 已失效，准备继续排队...", flush=True)
            dead_matching_eps.append(a.endpoint)

        if adopted_session is not None:
            attempt = 1
            if release_existing:
                extra_eps = list(dead_matching_eps)
                for a in assignments:
                    if getattr(a, "endpoint", None) and a.endpoint != adopted_session.endpoint:
                        extra_eps.append(a.endpoint)
                for s in list(local_sessions.values()):
                    if getattr(s, "endpoint", None) and s.endpoint != adopted_session.endpoint:
                        extra_eps.append(s.endpoint)
                    if s.name != adopted_session.name:
                        with _quiet_colab_cli():
                            state.prune_session(s.name)
                if extra_eps:
                    _unassign_endpoints_and_wait_quota_release(extra_eps, wait_s=5.0)
            _deploy_and_finish(adopted_session, newly_allocated=False)
            return

        if release_existing:
            release_eps = list(dead_matching_eps) + [
                a.endpoint for a in non_matching_assignments if getattr(a, "endpoint", None)
            ]
            for s in list(local_sessions.values()):
                if getattr(s, "endpoint", None):
                    release_eps.append(s.endpoint)
                with _quiet_colab_cli():
                    state.prune_session(s.name)
            if release_eps:
                old_labels = sorted({a.accelerator.value for a in non_matching_assignments} | (
                    {requested_accel.value} if dead_matching_eps else set()
                ))
                label_str = " / ".join(old_labels) if old_labels else "旧实例"
                print(
                    f"WAKE_LOG: 🧹 已开启释放已有实例选项，正在释放 [{label_str}] 并等待配额就绪后排队 [{canonical_gpu}]...",
                    flush=True,
                )
                _unassign_endpoints_and_wait_quota_release(release_eps, wait_s=8.0)
        elif non_matching_assignments:
            existing_summary = _summarize_assignments(assignments, local_sessions)
            running_desc = ", ".join(
                f"{item['accelerator']}({item['endpoint'][:12]})" for item in existing_summary
            )
            print(
                f"WAKE_LOG: ℹ️ 检测到账号已有运行中实例 [{running_desc}]，默认保护不释放，将直接排队申请 [{canonical_gpu}]...",
                flush=True,
            )

        # Step 3: 单机型严格排队循环
        wait_label = f"最长等待 {max_wait_min:g} 分钟" if max_wait_sec > 0 else "无等待上限"
        print(
            f"WAKE_LOG: ⏳ 启动单机型严格排队 [{gpu_desc}]（间隔 {interval_sec:.0f}s，{wait_label}，绝不降级其他机型）",
            flush=True,
        )

        last_http_status: int | None = None
        last_error: str = ""
        blocked_by_412 = False
        existing_sessions: list[dict] = []

        while not ev.is_set():
            elapsed = time.monotonic() - start_ts
            if max_wait_sec > 0 and elapsed >= max_wait_sec:
                timeout_msg = f"单机型排队超时：已等待 {int(round(elapsed))} 秒仍未分配到 {gpu_desc} 实例"
                _emit_status(
                    st="timeout",
                    attempt=attempt,
                    next_retry_in_sec=0,
                    blocked_by_412=blocked_by_412,
                    existing_sessions=existing_sessions,
                    last_http_status=last_http_status,
                    last_error=last_error or timeout_msg,
                )
                print(f"WAKE_ERROR: {timeout_msg}", flush=True)
                return

            attempt += 1
            _emit_status(
                st="queuing",
                attempt=attempt,
                next_retry_in_sec=0,
                blocked_by_412=blocked_by_412,
                existing_sessions=existing_sessions,
                last_http_status=last_http_status,
                last_error=last_error,
            )

            try:
                sess = _allocate_fresh_session(
                    session_name,
                    canonical_gpu,
                    max_attempts=1,
                    allow_orphan_cleanup=release_existing,
                    stop_event=ev,
                    shape_start_idx=attempt - 1,
                )
            except _QueueCancelledError:
                _emit_status(
                    st="cancelled",
                    attempt=attempt,
                    next_retry_in_sec=0,
                    blocked_by_412=blocked_by_412,
                    existing_sessions=existing_sessions,
                    last_http_status=last_http_status,
                    last_error="排队已取消",
                )
                return
            except _QuotaLimit412Error as err412:
                last_http_status = 412
                last_error = str(err412)
                blocked_by_412 = True
                existing_sessions = list(err412.existing_sessions) or _list_existing_sessions_summary()
                _emit_status(
                    st="blocked_412",
                    attempt=attempt,
                    next_retry_in_sec=interval_sec,
                    blocked_by_412=True,
                    existing_sessions=existing_sessions,
                    last_http_status=412,
                    last_error=last_error,
                )
                if release_existing:
                    print(
                        f"WAKE_LOG: ⚠️ HTTP 412 并发配额受限（第 {attempt} 次），"
                        f"当前账号并发配额已满（可能有其他浏览器/会话占用实例），{interval_sec:.0f}s 后重试...",
                        flush=True,
                    )
                else:
                    print(
                        f"WAKE_LOG: ⚠️ HTTP 412 并发配额受限（第 {attempt} 次），检测到 {len(existing_sessions)} 个已有实例占位，"
                        f"默认不自动释放旧实例，{interval_sec:.0f}s 后重试...",
                        flush=True,
                    )
            except _PlanIneligible400Error as err400:
                last_http_status = 400
                last_error = str(err400)
                blocked_by_412 = False
                existing_sessions = []
                _emit_status(
                    st="error",
                    attempt=attempt,
                    next_retry_in_sec=0,
                    blocked_by_412=False,
                    existing_sessions=[],
                    last_http_status=400,
                    last_error=last_error,
                )
                print(f"WAKE_ERROR: {last_error}", flush=True)
                return
            except Exception as err:
                last_http_status = getattr(err, "http_status", None)
                last_error = str(err)
                blocked_by_412 = False
                existing_sessions = []
                _emit_status(
                    st="queuing",
                    attempt=attempt,
                    next_retry_in_sec=interval_sec,
                    blocked_by_412=False,
                    existing_sessions=[],
                    last_http_status=last_http_status,
                    last_error=last_error,
                )
                tag = f"HTTP {last_http_status}" if last_http_status else type(err).__name__
                print(
                    f"WAKE_LOG: ⏳ 第 {attempt} 次申请 {canonical_gpu} 暂未分配到机器 ({tag})，{interval_sec:.0f}s 后继续排队...",
                    flush=True,
                )
            else:
                blocked_by_412 = False
                existing_sessions = []
                if ev.is_set():
                    _cleanup_fresh_session_on_cancel(sess)
                    return
                if not _wait_for_runtime_ready(sess, timeout_s=50, stop_event=ev):
                    if ev.is_set():
                        _cleanup_fresh_session_on_cancel(sess)
                        return
                    print("WAKE_LOG: ⏳ 容器仍在初始化，继续尝试连接内核...", flush=True)
                if ev.is_set():
                    _cleanup_fresh_session_on_cancel(sess)
                    return
                _deploy_and_finish(sess, newly_allocated=True)
                return

            elapsed_after = time.monotonic() - start_ts
            if max_wait_sec > 0:
                remaining = max_wait_sec - elapsed_after
                if remaining <= 0:
                    timeout_msg = f"单机型排队超时：已等待 {int(round(elapsed_after))} 秒仍未分配到 {gpu_desc} 实例"
                    _emit_status(
                        st="timeout",
                        attempt=attempt,
                        next_retry_in_sec=0,
                        blocked_by_412=blocked_by_412,
                        existing_sessions=existing_sessions,
                        last_http_status=last_http_status,
                        last_error=last_error or timeout_msg,
                    )
                    print(f"WAKE_ERROR: {timeout_msg}", flush=True)
                    return
                sleep_s = min(interval_sec, remaining)
            else:
                sleep_s = interval_sec

            if ev.wait(sleep_s):
                break

        if ev.is_set():
            _emit_status(
                st="cancelled",
                attempt=attempt,
                next_retry_in_sec=0,
                blocked_by_412=blocked_by_412,
                existing_sessions=existing_sessions,
                last_http_status=last_http_status,
                last_error="排队已取消",
            )
    finally:
        for sig_obj, prev in prev_handlers.items():
            try:
                signal.signal(sig_obj, prev)
            except Exception:
                pass


class _ProxyAuthExpiredError(RuntimeError):
    """Runtime Proxy Token 已过期或失效 (HTTP 401/403)，需立即通过 list_assignments 刷新"""


def _session_token_ttl_seconds(s: SessionState) -> float:
    exp = getattr(s, "token_expires_at", None)
    if exp is None:
        return 3600.0
    try:
        if isinstance(exp, (int, float)):
            return float(exp) - time.time()
        if hasattr(exp, "timestamp"):
            return float(exp.timestamp()) - time.time()
        if isinstance(exp, str) and exp.strip():
            dt = datetime.fromisoformat(exp.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() - time.time()
    except Exception:
        pass
    return 3600.0


def _sync_and_adopt_sessions():
    local_sessions, assignments = _safe_sync_sessions()
    ep_map = {a.endpoint: a for a in assignments}

    if not local_sessions and assignments:
        a0 = assignments[0]
        s_auto = SessionState(
            name="epochdesk",
            token=a0.runtime_proxy_info.token,
            url=a0.runtime_proxy_info.url,
            endpoint=a0.endpoint,
            token_expires_at=a0.runtime_proxy_info.expires_at(),
            session_id=uuid.uuid4().hex,
            variant=Variant.GPU.value,
            accelerator=a0.accelerator.value,
            machine_shape=Shape.HIGH_RAM.name if a0.machine_shape == Shape.HIGH_RAM else Shape.STANDARD.name,
        )
        with _quiet_colab_cli():
            state.store.add(s_auto)
        local_sessions = {"epochdesk": s_auto}

    for s in list(local_sessions.values()):
        changed = False
        if s.endpoint in ep_map:
            info_proxy = ep_map[s.endpoint].runtime_proxy_info
            if s.token != info_proxy.token or s.url != info_proxy.url:
                changed = True
            s.token = info_proxy.token
            s.url = info_proxy.url
            s.token_expires_at = info_proxy.expires_at()
        if not getattr(s, "session_id", None):
            s.session_id = uuid.uuid4().hex
            changed = True
        if changed:
            with _quiet_colab_cli():
                state.store.add(s)

    return local_sessions, assignments


def _touch_colab_tunnel_keepalive(endpoint: str) -> bool:
    if not endpoint:
        return False
    try:
        keepalive_url = f"{state.client.colab_domain.rstrip('/')}/tun/m/{endpoint}/keep-alive/"
        state.client._issue_request(
            keepalive_url,
            method="GET",
            headers={"X-Colab-Tunnel": "Google"},
        )
        return True
    except Exception:
        return False


def _resolve_or_start_remote_kernel(s: SessionState, timeout_s: float = 12.0) -> str:
    """
    通过 Colab 官方 Runtime Proxy 查询或启动远端 Jupyter 内核。
    严禁删除其他已有内核，避免误杀并发调试或子任务内核。
    """
    base_url = (s.url or "").rstrip("/")
    if not base_url or not s.token:
        raise RuntimeError("Session missing runtime proxy URL or token")

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Colab-Client-Agent": "vscode",
        "X-Colab-Runtime-Proxy-Token": s.token,
        "Authorization": f"Bearer {s.token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": s.token}

    r = requests.get(f"{base_url}/api/kernels", headers=headers, params=params, timeout=timeout_s)
    if r.status_code in (401, 403):
        raise _ProxyAuthExpiredError(f"Runtime proxy HTTP {r.status_code}")
    if r.status_code != 200:
        raise RuntimeError(f"GET /api/kernels returned HTTP {r.status_code}")

    kernels = r.json() if r.text else []
    active_kid = None
    if isinstance(kernels, list) and kernels:
        known_ids = [str(k.get("id")) for k in kernels if isinstance(k, dict) and k.get("id")]
        if known_ids:
            active_kid = s.kernel_id if (s.kernel_id in known_ids) else known_ids[0]

    if not active_kid:
        pr = requests.post(
            f"{base_url}/api/kernels",
            headers=headers,
            params=params,
            json={"name": "python3"},
            timeout=timeout_s,
        )
        if pr.status_code in (401, 403):
            raise _ProxyAuthExpiredError(f"POST /api/kernels HTTP {pr.status_code}")
        if pr.status_code not in (200, 201):
            raise RuntimeError(f"POST /api/kernels returned HTTP {pr.status_code}")
        pdata = pr.json() if pr.text else {}
        active_kid = str(pdata.get("id") or "")

    if not active_kid:
        raise RuntimeError("Unable to obtain remote Jupyter kernel_id")

    changed = False
    if s.kernel_id != active_kid:
        s.kernel_id = active_kid
        changed = True
    if not s.session_id:
        s.session_id = uuid.uuid4().hex
        changed = True
    if changed:
        with _quiet_colab_cli():
            state.store.add(s)
    return active_kid


def _open_colab_proxy_ws(s: SessionState, kernel_id: str, timeout_s: float = 15.0) -> websocket.WebSocket:
    """
    建立直连 Google Colab 官方外部 Runtime Proxy (*.prod.r.colab.dev) 的常驻 WebSocket 通道，
    显式携带 colab-runtime-proxy-token、token、authuser=0 查询参数与认证请求头，
    确保 Google 外部代理层始终观测到活跃 WebSocket 连接 (connections >= 1)。
    """
    base_url = (s.url or "").rstrip("/")
    if base_url.startswith("https://"):
        ws_base = "wss://" + base_url[len("https://"):]
    elif base_url.startswith("http://"):
        ws_base = "ws://" + base_url[len("http://"):]
    else:
        ws_base = "wss://" + base_url

    sid = s.session_id or uuid.uuid4().hex
    qs = urllib.parse.urlencode({
        "session_id": sid,
        "token": s.token,
        "colab-runtime-proxy-token": s.token,
        "authuser": "0",
    })
    ws_url = f"{ws_base}/api/kernels/{kernel_id}/channels?{qs}"
    headers = [
        f"X-Colab-Runtime-Proxy-Token: {s.token}",
        f"Authorization: Bearer {s.token}",
        "X-Colab-Client-Agent: vscode",
        "User-Agent: EpochDesk/0.1.0",
    ]
    return websocket.create_connection(
        ws_url,
        timeout=timeout_s,
        origin=base_url,
        header=headers,
        enable_multithread=True,
    )


def _drain_proxy_ws_frames(
    ws: websocket.WebSocket,
    wait_s: float = 1.0,
    stop_on_msg_id: str = "",
    stop_event: threading.Event | None = None,
) -> bool:
    """排空服务端下发的 Jupyter 消息与控制帧（自动回复 Ping -> Pong，遇到 Close 立即返回 False）"""
    deadline = time.time() + max(0.05, wait_s)
    while True:
        if stop_event is not None and stop_event.is_set():
            return True
        rem = deadline - time.time()
        if rem <= 0:
            return True
        try:
            ws.settimeout(min(rem, 1.0))
            opcode, frame = ws.recv_data(control_frame=True)
            if opcode == ABNF.OPCODE_CLOSE:
                return False
            if stop_on_msg_id and opcode == ABNF.OPCODE_TEXT and frame:
                raw_txt = frame.decode("utf-8", errors="replace") if isinstance(frame, (bytes, bytearray)) else str(frame)
                if stop_on_msg_id in raw_txt and '"execute_reply"' in raw_txt:
                    return True
        except websocket.WebSocketTimeoutException:
            if stop_on_msg_id or stop_event is None:
                return True
            continue
        except Exception:
            return False


def _send_proxy_ws_heartbeat(ws: websocket.WebSocket, session_id: str, touch_client_hb: bool = False) -> bool:
    """在已打开的外部 Runtime Proxy WebSocket 上发送 Ping 与 Jupyter execute_request，刷新代理与内核活跃度"""
    msg_id = uuid.uuid4().hex
    code = "_epochdesk_hb = 1"
    if touch_client_hb:
        # app.py reads this file's mtime to tell that a client is still attached.
        code = "import pathlib; pathlib.Path('/tmp/.epochdesk_client_hb').touch(); " + code
    msg = {
        "channel": "shell",
        "header": {
            "msg_id": msg_id,
            "username": "epochdesk",
            "session": session_id,
            "date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "msg_type": "execute_request",
            "version": "5.3",
        },
        "parent_header": {},
        "metadata": {},
        "content": {
            "code": code,
            "silent": False,
            "store_history": False,
            "user_expressions": {},
            "allow_stdin": False,
            "stop_on_error": False,
        },
    }
    try:
        ws.settimeout(10.0)
        ws.ping("epochdesk")
        ws.send(json.dumps(msg))
        return _drain_proxy_ws_frames(ws, wait_s=2.0, stop_on_msg_id=msg_id)
    except Exception:
        return False


def cmd_keepalive():
    """
    单次向活跃的 Colab Headless 实例发送官方 Runtime Proxy 探活与轻量 Jupyter 内核脉冲（兼容 CLI / Windows / Linux 调用）。
    macOS 客户端优先使用长连接常驻子进程 keepalive_daemon。
    """
    if not _has_valid_token():
        print(json.dumps({"ok": True, "logged_in": False}))
        return

    try:
        local_sessions, _ = _sync_and_adopt_sessions()
        touched = 0
        warnings = []

        for s in list(local_sessions.values()):
            _touch_colab_tunnel_keepalive(s.endpoint)
            if not s.url or not s.token:
                continue

            ws = None
            try:
                active_kid = _resolve_or_start_remote_kernel(s, timeout_s=12.0)
                ws = _open_colab_proxy_ws(s, active_kid, timeout_s=15.0)
                if _send_proxy_ws_heartbeat(ws, s.session_id or uuid.uuid4().hex, touch_client_hb=True):
                    touched += 1
                else:
                    warnings.append(f"{s.name}: heartbeat closed")
            except Exception as touch_err:
                warnings.append(f"{s.name}: {touch_err}")
            finally:
                if ws is not None:
                    try:
                        ws.close(timeout=1)
                    except Exception:
                        pass

        info = state.client.get_consumption_user_info()
        payload = {
            "ok": True,
            "logged_in": True,
            "touched_kernels": touched,
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
            "active_assignments": int(info.assignments_count),
        }
        if warnings:
            payload["warning"] = "; ".join(warnings)
        print(json.dumps(payload))
    except Exception as e:
        print(json.dumps({"ok": False, "logged_in": True, "error": str(e)}))


def cmd_keepalive_daemon():
    """
    macOS 原生客户端专属常驻保活守护进程：
    - 始终保持一条直连 Google Colab 官方外部 Runtime Proxy (wss://*.prod.r.colab.dev/api/kernels/<id>/channels)
      的真实 WebSocket 长连接，使代理层与 Jupyter 内核的 connections 持续 >= 1（杜绝无浏览器模式下 ~20 分钟孤儿实例强杀）；
    - 每 25 秒在长连接上发送一次 WebSocket Ping + Jupyter execute_request 脉冲；
    - 每 45 秒调用 /tun/m/<endpoint>/keep-alive/ 并拉取实时 CU 余额/速率，通过 KEEPALIVE_JSON: 行流式推送给客户端；
    - 在代理 Token 临近过期 (<10 分钟) 或连接断开时自动刷新 runtimeProxyInfo 并无缝重连；
    - 监听父进程 stdin 管道 EOF 与进程生命周期：一旦 EpochDesk.app 断开实例或退出，立即关闭 WebSocket 并零残留退出。
    """
    stop_event = threading.Event()
    initial_ppid = os.getppid()

    def _handle_sig(_signum, _frame):
        stop_event.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig_obj = getattr(signal, sig_name, None)
        if sig_obj is not None:
            try:
                signal.signal(sig_obj, _handle_sig)
            except Exception:
                pass

    if not sys.stdin.isatty():
        def _watch_stdin_eof():
            try:
                while not stop_event.is_set():
                    data = sys.stdin.read(1)
                    if data == "":
                        stop_event.set()
                        break
            except Exception:
                stop_event.set()

        threading.Thread(target=_watch_stdin_eof, daemon=True).start()

    def _emit(obj: dict):
        try:
            print("KEEPALIVE_JSON:" + json.dumps(obj, ensure_ascii=False), flush=True)
        except Exception:
            stop_event.set()

    if not _has_valid_token():
        _emit({"ok": True, "logged_in": False, "ws_connected": False})
        return

    ws_map: dict[str, tuple[websocket.WebSocket, str, str]] = {}  # endpoint -> (ws, url, token)

    def _close_ws(ep: str):
        entry = ws_map.pop(ep, None)
        if entry is not None:
            try:
                entry[0].close(timeout=1)
            except Exception:
                pass

    def _close_all_ws():
        for ep in list(ws_map.keys()):
            _close_ws(ep)

    last_sync_ts = 0.0
    last_hb_ts = 0.0
    last_usage_ts = 0.0
    force_resync = True
    local_sessions: dict[str, SessionState] = {}

    try:
        while not stop_event.is_set():
            if os.name != "nt" and os.getppid() != initial_ppid:
                stop_event.set()
                break

            now = time.time()
            min_ttl = min((_session_token_ttl_seconds(s) for s in local_sessions.values()), default=3600.0)
            if force_resync or (now - last_sync_ts) >= 480.0 or min_ttl < 600.0:
                try:
                    local_sessions, _ = _sync_and_adopt_sessions()
                    last_sync_ts = time.time()
                    force_resync = False
                    active_eps = {s.endpoint for s in local_sessions.values() if s.endpoint}
                    for stale_ep in list(ws_map.keys()):
                        if stale_ep not in active_eps:
                            _close_ws(stale_ep)
                except Exception as sync_err:
                    _emit({"ok": False, "logged_in": True, "ws_connected": bool(ws_map), "warning": f"sync: {sync_err}"})

            if not local_sessions:
                if (now - last_usage_ts) >= 30.0:
                    try:
                        info = state.client.get_consumption_user_info()
                        last_usage_ts = time.time()
                        _emit({
                            "ok": True,
                            "logged_in": True,
                            "ws_connected": False,
                            "paid_balance": round(float(info.paid_compute_units_balance), 2),
                            "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
                            "active_assignments": int(info.assignments_count),
                        })
                    except Exception:
                        pass
                stop_event.wait(6.0)
                force_resync = True
                continue

            # 确保每个活跃会话都持有常驻外部 Runtime Proxy WebSocket
            need_hb = (time.time() - last_hb_ts) >= 25.0
            any_ws_ok = False
            last_warn = ""

            for s in list(local_sessions.values()):
                if stop_event.is_set():
                    break
                ep = s.endpoint or s.name
                existing = ws_map.get(ep)
                if existing is not None:
                    old_ws, old_url, old_tok = existing
                    if not getattr(old_ws, "connected", False) or old_url != s.url or old_tok != s.token:
                        _close_ws(ep)
                        existing = None

                if existing is None:
                    try:
                        kid = _resolve_or_start_remote_kernel(s, timeout_s=12.0)
                        new_ws = _open_colab_proxy_ws(s, kid, timeout_s=15.0)
                        if _send_proxy_ws_heartbeat(new_ws, s.session_id or uuid.uuid4().hex, touch_client_hb=False):
                            ws_map[ep] = (new_ws, s.url, s.token)
                            any_ws_ok = True
                            last_hb_ts = time.time()
                        else:
                            try:
                                new_ws.close(timeout=1)
                            except Exception:
                                pass
                            force_resync = True
                    except _ProxyAuthExpiredError as auth_err:
                        last_warn = str(auth_err)
                        force_resync = True
                    except Exception as conn_err:
                        last_warn = str(conn_err)
                        force_resync = True
                else:
                    cur_ws = existing[0]
                    if need_hb:
                        if _send_proxy_ws_heartbeat(cur_ws, s.session_id or uuid.uuid4().hex, touch_client_hb=False):
                            any_ws_ok = True
                        else:
                            _close_ws(ep)
                            force_resync = True
                            last_warn = "ws heartbeat lost, reconnecting"
                    else:
                        now_wait = time.time()
                        next_hb = max(1.0, 25.0 - (now_wait - last_hb_ts))
                        next_usage = max(1.0, 45.0 - (now_wait - last_usage_ts)) if last_usage_ts > 0.0 else 1.0
                        drain_wait = max(1.0, min(8.0, next_hb, next_usage) / max(1, len(local_sessions)))
                        if _drain_proxy_ws_frames(cur_ws, wait_s=drain_wait, stop_event=stop_event):
                            any_ws_ok = True
                        else:
                            _close_ws(ep)
                            force_resync = True
                            last_warn = "ws closed by peer, reconnecting"

            if need_hb and any_ws_ok:
                last_hb_ts = time.time()

            now2 = time.time()
            if (now2 - last_usage_ts) >= 45.0 or (last_usage_ts == 0.0):
                for s in list(local_sessions.values()):
                    _touch_colab_tunnel_keepalive(s.endpoint)
                try:
                    info = state.client.get_consumption_user_info()
                    last_usage_ts = now2
                    payload = {
                        "ok": True,
                        "logged_in": True,
                        "ws_connected": any_ws_ok,
                        "paid_balance": round(float(info.paid_compute_units_balance), 2),
                        "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
                        "active_assignments": int(info.assignments_count),
                    }
                    if last_warn:
                        payload["warning"] = last_warn
                    _emit(payload)
                except Exception as usage_err:
                    last_usage_ts = now2
                    _emit({"ok": False, "logged_in": True, "ws_connected": any_ws_ok, "warning": str(usage_err)})

            if not any_ws_ok and not stop_event.is_set():
                stop_event.wait(3.0)
            elif need_hb and not stop_event.is_set():
                stop_event.wait(1.0)
    finally:
        _close_all_ws()


# ==============================================================================
# P0-2: 云端代码/命令执行 (exec) 与文件收发 (upload / download)
# ==============================================================================

def _normalize_remote_contents_path(remote_path: str) -> str:
    """将 /content/foo.py 或 foo.py 规范化为 Jupyter Contents API 所需的相对路径。"""
    raw = (remote_path or "").strip()
    if not raw:
        raise ValueError("remote_path 不能为空")
    raw = raw.replace("\\", "/")
    if raw.startswith("/"):
        raw = raw.lstrip("/")
    if not raw.startswith("content/") and raw != "content":
        raw = "content/" + raw
    return raw


def _get_active_session_or_raise() -> SessionState:
    if not _has_valid_token():
        raise RuntimeError("尚未登录 Google Colab CLI")
    local_sessions, _ = _sync_and_adopt_sessions()
    if not local_sessions:
        raise RuntimeError("当前没有运行中的 Colab GPU 实例，请先执行 wake 唤醒实例。")
    return next(iter(local_sessions.values()))


def cmd_exec(command: str, mode: str = "shell", timeout: int = 120):
    t0 = time.time()
    try:
        s = _get_active_session_or_raise()
        norm_mode = (mode or "shell").strip().lower()
        if norm_mode == "python":
            wrapped_code = (
                "import io, json, contextlib, traceback\n"
                "_ed_out, _ed_err = io.StringIO(), io.StringIO()\n"
                "_ed_rc = 0\n"
                "try:\n"
                "    with contextlib.redirect_stdout(_ed_out), contextlib.redirect_stderr(_ed_err):\n"
                f"        exec({command!r}, {{'__name__': '__main__'}})\n"
                "except SystemExit as _se:\n"
                "    _ed_rc = int(_se.code) if isinstance(_se.code, int) else (0 if _se.code is None else 1)\n"
                "except Exception:\n"
                "    _ed_rc = 1\n"
                "    _ed_err.write(traceback.format_exc())\n"
                "print('__EPOCHDESK_EXEC_JSON__' + json.dumps({'exit_code': _ed_rc, 'stdout': _ed_out.getvalue(), 'stderr': _ed_err.getvalue()}, ensure_ascii=False))\n"
            )
        else:
            wrapped_code = (
                "import json, subprocess\n"
                f"_p = subprocess.run({command!r}, shell=True, cwd='/content', capture_output=True, text=True, timeout={max(5, int(timeout))})\n"
                "print('__EPOCHDESK_EXEC_JSON__' + json.dumps({'exit_code': _p.returncode, 'stdout': _p.stdout, 'stderr': _p.stderr}, ensure_ascii=False))\n"
            )

        with _quiet_colab_cli():
            rt = ColabRuntime(
                s.url,
                s.token,
                session_name=s.name,
                history=state.history,
                kernel_id=s.kernel_id,
                session_id=s.session_id,
            )
            try:
                outputs = rt.execute_code(wrapped_code, allow_stdin=False, timeout=max(15, int(timeout) + 15))
            finally:
                try:
                    rt.stop()
                except Exception:
                    pass

        parsed_res = None
        fallback_stdout: list[str] = []
        fallback_stderr: list[str] = []
        for out in outputs:
            txt = out.get("text", "")
            if txt:
                for line in txt.splitlines():
                    if line.startswith("__EPOCHDESK_EXEC_JSON__"):
                        try:
                            parsed_res = json.loads(line[len("__EPOCHDESK_EXEC_JSON__"):])
                        except Exception:
                            pass
                    else:
                        fallback_stdout.append(line)
            elif out.get("output_type") == "error":
                fallback_stderr.append(str(out.get("evalue") or out.get("ename") or "Execution error"))

        if parsed_res is None:
            parsed_res = {
                "exit_code": 1 if fallback_stderr else 0,
                "stdout": "\n".join(fallback_stdout),
                "stderr": "\n".join(fallback_stderr),
            }

        print(json.dumps({
            "ok": parsed_res.get("exit_code", 0) == 0,
            "exit_code": int(parsed_res.get("exit_code", 0)),
            "stdout": parsed_res.get("stdout", ""),
            "stderr": parsed_res.get("stderr", ""),
            "duration_ms": int((time.time() - t0) * 1000),
            "session": s.name,
            "accelerator": s.accelerator,
        }, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({
            "ok": False,
            "exit_code": -1,
            "stdout": "",
            "stderr": str(e),
            "duration_ms": int((time.time() - t0) * 1000),
            "error": str(e),
        }, ensure_ascii=False))


def _load_model_hub_module():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import model_hub

    return model_hub


def _execute_colab_code(rt, code: str, *, store_history: bool = True, timeout: float = 60.0) -> list[dict]:
    """Execute Python code in a Colab runtime, honoring `store_history=False` when supported."""
    if not store_history:
        kc = getattr(rt, "kernel_client", None)
        if kc is not None and hasattr(kc, "execute"):
            reply = kc.execute(code, store_history=False, allow_stdin=False, timeout=timeout)
            if not isinstance(reply, dict):
                return []
            outputs = list(reply.get("outputs") or [])
            if reply.get("status") == "error" and not any(o.get("output_type") == "error" for o in outputs):
                outputs.append(
                    {
                        "output_type": "error",
                        "ename": reply.get("ename", "Error"),
                        "evalue": reply.get("evalue", "Unknown error"),
                        "traceback": reply.get("traceback", []),
                    }
                )
            return outputs
    return rt.execute_code(code, allow_stdin=False, timeout=timeout)


def _extract_colab_error(outputs: list[dict], default_msg: str) -> str:
    for out in reversed(outputs or []):
        if out.get("output_type") == "error":
            ename = str(out.get("ename") or "Error").strip()
            evalue = str(out.get("evalue") or "").strip()
            tb = out.get("traceback") or []
            if isinstance(tb, list) and tb:
                clean_tb = re.sub(r"\x1b\[[0-9;]*m", "", "\n".join(str(x) for x in tb[-6:]))
                return f"{ename}: {evalue}\n{clean_tb}".strip()
            return f"{ename}: {evalue}".strip(": ") or default_msg
    return default_msg


def _build_colab_model_download_code(
    mh,
    detected_src: str,
    clean_repo: str,
    *,
    include_pattern: str = "",
    dest_dir: str = "",
    token: str = "",
    hf_endpoint: str = "",
    timeout: int = 1800,
) -> tuple[str, str, str]:
    """Build remote Python wrapper for bare Colab model download without leaking tokens in shell argv."""
    eff_dest = (dest_dir or "").strip() or "/content/drive/MyDrive/EpochDesk_Models"
    eff_timeout = max(60, int(timeout))
    tok_clean = (token or "").strip()
    remote_tok_file = f"~/.cache/epochdesk/tok_{uuid.uuid4().hex}" if tok_clean else ""

    dl_shell_primary, target_path = mh.build_download_shell_script(
        detected_src,
        clean_repo,
        eff_dest,
        include_pattern=include_pattern,
        token="",
        token_file=remote_tok_file,
        hf_endpoint=hf_endpoint,
        use_repo_subpath=True,
    )
    if eff_dest.startswith("/content/drive/MyDrive"):
        dl_shell_fallback, fallback_path = mh.build_download_shell_script(
            detected_src,
            clean_repo,
            "/content/EpochDesk_Models",
            include_pattern=include_pattern,
            token="",
            token_file=remote_tok_file,
            hf_endpoint=hf_endpoint,
            use_repo_subpath=True,
        )
    else:
        dl_shell_fallback, fallback_path = dl_shell_primary, target_path

    tok_setup = ""
    if tok_clean:
        tok_setup = (
            f"    _tok_file = os.path.expanduser({remote_tok_file!r})\n"
            "    os.makedirs(os.path.dirname(_tok_file), mode=0o700, exist_ok=True)\n"
            "    try:\n"
            "        os.chmod(os.path.dirname(_tok_file), 0o700)\n"
            "    except OSError:\n"
            "        pass\n"
            "    _fd = os.open(_tok_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)\n"
            "    with os.fdopen(_fd, 'w', encoding='utf-8') as _tf:\n"
            f"        _tok = {tok_clean!r}\n"
            "        _tf.write(_tok)\n"
            "    del _tok\n"
        )

    wrapped_code = (
        "import json, os, subprocess\n"
        "_tok_file = ''\n"
        "try:\n"
        f"{tok_setup}"
        "    _d = '/content/drive/MyDrive'\n"
        "    _drive = False\n"
        "    if os.path.isdir(_d):\n"
        "        try:\n"
        "            _drive = (not os.path.exists('/content')) or (os.stat(_d).st_dev != os.stat('/content').st_dev)\n"
        "        except OSError:\n"
        "            _drive = False\n"
        f"    _shell = {dl_shell_primary!r} if _drive else {dl_shell_fallback!r}\n"
        f"    _path = {target_path!r} if _drive else {fallback_path!r}\n"
        "    _cwd = '/content' if os.path.isdir('/content') else os.getcwd()\n"
        "    try:\n"
        f"        _p = subprocess.run(_shell, shell=True, cwd=_cwd, capture_output=True, text=True, timeout={eff_timeout})\n"
        "        _res = {\n"
        "            'ok': _p.returncode == 0,\n"
        "            'exit_code': _p.returncode,\n"
        "            'dest_path': _path,\n"
        "            'drive_persisted': bool(_drive and _path.startswith('/content/drive/MyDrive')),\n"
        "            'stdout': (_p.stdout or '')[-4000:],\n"
        "            'stderr': (_p.stderr or '')[-2000:],\n"
        "        }\n"
        "        if _p.returncode != 0:\n"
        "            _res['error'] = ((_p.stderr or '').strip() or (_p.stdout or '').strip() or f'Download exited with code {_p.returncode}')[-2000:]\n"
        "    except subprocess.TimeoutExpired as _te:\n"
        "        _out = _te.stdout.decode('utf-8', 'replace') if isinstance(_te.stdout, bytes) else (_te.stdout or '')\n"
        "        _err = _te.stderr.decode('utf-8', 'replace') if isinstance(_te.stderr, bytes) else (_te.stderr or '')\n"
        "        _res = {\n"
        "            'ok': False,\n"
        "            'exit_code': 124,\n"
        "            'dest_path': _path,\n"
        "            'drive_persisted': bool(_drive and _path.startswith('/content/drive/MyDrive')),\n"
        f"            'error': 'Download timed out after {eff_timeout}s',\n"
        "            'stdout': _out[-4000:],\n"
        "            'stderr': _err[-2000:],\n"
        "        }\n"
        "    print('__EPOCHDESK_DL_JSON__' + json.dumps(_res, ensure_ascii=False))\n"
        "finally:\n"
        "    if _tok_file:\n"
        "        try:\n"
        "            os.unlink(_tok_file)\n"
        "        except OSError:\n"
        "            pass\n"
    )
    return wrapped_code, target_path, fallback_path


def cmd_env(extra_packages: str = "", timeout: int = 30):
    """快速探测当前在线 Colab 实例的 CUDA、驱动、Python 与 AI 库版本（兼容 bare 模式）。"""
    try:
        mh = _load_model_hub_module()
        extras = [p.strip() for p in (extra_packages or "").split(",") if p.strip()]
        s = _get_active_session_or_raise()
        probe_py = mh.build_remote_env_probe_python(
            extra_packages=extras,
            backend="colab",
            host=s.accelerator or "colab",
        )
        with _quiet_colab_cli():
            rt = ColabRuntime(
                s.url,
                s.token,
                session_name=s.name,
                history=state.history,
                kernel_id=s.kernel_id,
                session_id=s.session_id,
            )
            try:
                outputs = rt.execute_code(probe_py, allow_stdin=False, timeout=max(15, int(timeout)))
            finally:
                try:
                    rt.stop()
                except Exception:
                    pass
        for out in reversed(outputs):
            txt = (out.get("text") or "").strip()
            for ln in reversed(txt.splitlines()):
                ln = ln.strip()
                if ln.startswith("{") and ln.endswith("}"):
                    try:
                        parsed = json.loads(ln)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(parsed, dict):
                        parsed["ok"] = True
                        parsed["backend"] = "colab"
                        print(json.dumps(parsed, ensure_ascii=False))
                        return
        err_msg = _extract_colab_error(outputs, "Failed to parse Colab env probe")
        print(json.dumps({"ok": False, "backend": "colab", "error": err_msg}, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False, "backend": "colab", "error": str(e)}, ensure_ascii=False))


def cmd_model_download(
    source: str,
    repo_id: str,
    include_pattern: str = "",
    dest_dir: str = "",
    token: str = "",
    hf_endpoint: str = "",
    timeout: int = 1800,
):
    """在轻量 bare Colab 运行时中直接将 HuggingFace / ModelScope 模型拉取至 Google Drive 或本地盘。"""
    try:
        mh = _load_model_hub_module()
        clean_repo, detected_src = mh.normalize_repo_id(repo_id, source=source or "huggingface")
        if not mh.is_valid_repo_id(clean_repo):
            raise ValueError(f"Invalid repository ID: {repo_id}")
        s = _get_active_session_or_raise()
        eff_token = (token or os.environ.get("EPOCHDESK_HUB_TOKEN", "")).strip()
        wrapped_code, _, _ = _build_colab_model_download_code(
            mh,
            detected_src,
            clean_repo,
            include_pattern=include_pattern,
            dest_dir=dest_dir,
            token=eff_token,
            hf_endpoint=hf_endpoint,
            timeout=timeout,
        )
        with _quiet_colab_cli():
            rt = ColabRuntime(
                s.url,
                s.token,
                session_name=s.name,
                history=None,
                kernel_id=s.kernel_id,
                session_id=s.session_id,
            )
            try:
                outputs = _execute_colab_code(
                    rt,
                    wrapped_code,
                    store_history=False,
                    timeout=max(90, int(timeout) + 30),
                )
            finally:
                try:
                    rt.stop()
                except Exception:
                    pass
        def _scrub(val: str) -> str:
            if eff_token and val:
                return val.replace(eff_token, "[REDACTED]")
            return val

        for out in reversed(outputs):
            for ln in (out.get("text") or "").splitlines():
                if ln.startswith("__EPOCHDESK_DL_JSON__"):
                    try:
                        payload = json.loads(ln[len("__EPOCHDESK_DL_JSON__"):])
                    except json.JSONDecodeError:
                        continue
                    if isinstance(payload, dict):
                        payload["source"] = detected_src
                        payload["repo_id"] = clean_repo
                        for k in ("stdout", "stderr", "error"):
                            if isinstance(payload.get(k), str):
                                payload[k] = _scrub(payload[k])
                        print(json.dumps(payload, ensure_ascii=False))
                        return
        err_msg = _scrub(_extract_colab_error(outputs, "No download response returned"))
        print(json.dumps({"ok": False, "source": detected_src, "repo_id": clean_repo, "error": err_msg}, ensure_ascii=False))
    except Exception as e:
        eff_tok_err = (token or os.environ.get("EPOCHDESK_HUB_TOKEN", "")).strip()
        msg = str(e).replace(eff_tok_err, "[REDACTED]") if eff_tok_err else str(e)
        print(json.dumps({"ok": False, "source": source, "repo_id": repo_id, "error": msg}, ensure_ascii=False))


def cmd_upload(local_path: str, remote_path: str):
    try:
        abs_local = os.path.abspath(os.path.expanduser(local_path))
        if not os.path.isfile(abs_local):
            raise FileNotFoundError(f"本地文件不存在: {abs_local}")
        s = _get_active_session_or_raise()
        norm_remote = _normalize_remote_contents_path(remote_path)
        remote_dir = os.path.dirname("/" + norm_remote)
        if remote_dir and remote_dir != "/content":
            with _quiet_colab_cli():
                rt = ColabRuntime(s.url, s.token, kernel_id=s.kernel_id, session_id=s.session_id)
                try:
                    rt.execute_code(f"import os; os.makedirs({remote_dir!r}, exist_ok=True)", allow_stdin=False, timeout=20)
                finally:
                    try:
                        rt.stop()
                    except Exception:
                        pass
        contents = ContentsClient(s)
        contents.upload(abs_local, norm_remote)
        size_bytes = os.path.getsize(abs_local)
        print(json.dumps({
            "ok": True,
            "local_path": abs_local,
            "remote_path": "/" + norm_remote,
            "bytes": size_bytes,
            "accelerator": s.accelerator,
        }, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))


def cmd_download(remote_path: str, local_path: str):
    try:
        abs_local = os.path.abspath(os.path.expanduser(local_path))
        parent = os.path.dirname(abs_local)
        if parent:
            os.makedirs(parent, exist_ok=True)
        s = _get_active_session_or_raise()
        norm_remote = _normalize_remote_contents_path(remote_path)
        contents = ContentsClient(s)
        contents.download(norm_remote, abs_local)
        size_bytes = os.path.getsize(abs_local) if os.path.exists(abs_local) else 0
        print(json.dumps({
            "ok": True,
            "remote_path": "/" + norm_remote,
            "local_path": abs_local,
            "bytes": size_bytes,
            "accelerator": s.accelerator,
        }, ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))


# ==============================================================================
# P1-4: 本地 SSH / 端口转发模式（免公网 Tunnel，基于 Colab 官方 /colab/ssh WebSocket）
# ==============================================================================

def _ensure_epochdesk_ssh_identity(identity: str = "") -> str:
    """优先使用指定私钥或用户已有 ~/.ssh/id_ed25519，否则自动生成 EpochDesk 专用 ed25519 密钥对。"""
    if identity:
        expanded = os.path.abspath(os.path.expanduser(identity))
        if not os.path.exists(expanded):
            raise FileNotFoundError(f"SSH 私钥不存在: {expanded}")
        return expanded

    for cand in ("~/.ssh/id_ed25519", "~/.ssh/id_ecdsa"):
        p = os.path.expanduser(cand)
        if os.path.isfile(p):
            return p

    os.makedirs(SSH_KEY_DIR, mode=0o700, exist_ok=True)
    key_path = os.path.join(SSH_KEY_DIR, "id_ed25519")
    if not os.path.isfile(key_path):
        subprocess.run(
            ["ssh-keygen", "-t", "ed25519", "-N", "", "-C", "epochdesk-local-tunnel", "-f", key_path],
            check=True,
            capture_output=True,
            text=True,
        )
        try:
            os.chmod(key_path, 0o600)
        except Exception:
            pass
    return key_path


def _parse_forward_specs(raw_specs: list[str]) -> list[tuple[int, int]]:
    """解析端口转发规则，如 ['17860:7860', '18188:28188'] 或 ['6006']。"""
    parsed: list[tuple[int, int]] = []
    seen_local: set[int] = set()
    for item in raw_specs:
        for chunk in str(item or "").replace(",", " ").split():
            chunk = chunk.strip()
            if not chunk:
                continue
            if ":" in chunk:
                parts = chunk.split(":")
                if len(parts) != 2:
                    raise ValueError(f"无效端口映射格式: {chunk}（期望 local:remote）")
                lp, rp = int(parts[0]), int(parts[1])
            else:
                lp = rp = int(chunk)
            if not (1024 <= lp <= 65535 and 1 <= rp <= 65535):
                raise ValueError(f"端口范围越界: {lp}:{rp}（本地端口需在 1024-65535）")
            if lp in seen_local:
                continue
            seen_local.add(lp)
            parsed.append((lp, rp))
    if not parsed:
        raise ValueError("至少需要提供一条端口映射规则（例如 --spec 17860:7860 或 --reverse 8790）")
    return parsed


def cmd_ssh_proxy(identity: str = ""):
    """作为 OpenSSH ProxyCommand 的 WebSocket-stdio 桥接器，直接复用 Colab 官方 /colab/ssh 通道。"""
    from colab_cli.commands import ssh as colab_ssh

    s = _get_active_session_or_raise()
    key_path = _ensure_epochdesk_ssh_identity(identity)
    pubkey = colab_ssh._resolve_pubkey(key_path)
    ws = colab_ssh._connect_websocket(colab_ssh._build_ws_url(s), pubkey)
    rc = colab_ssh._bridge_proxy_mode(ws)
    sys.exit(rc)


def _is_local_port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _remote_ports_open(s, ports: list[int]) -> bool:
    probe = (
        "import socket\n"
        "_ok = True\n"
        f"for _p in {ports!r}:\n"
        "    try:\n"
        "        socket.create_connection(('127.0.0.1', _p), timeout=1).close()\n"
        "    except OSError:\n"
        "        _ok = False\n"
        "print('__EPOCHDESK_REMOTE_PORTS__' + ('open' if _ok else 'closed'))\n"
    )
    with _quiet_colab_cli():
        rt = ColabRuntime(s.url, s.token, kernel_id=s.kernel_id, session_id=s.session_id)
        try:
            outputs = rt.execute_code(probe, allow_stdin=False, timeout=20)
        finally:
            try:
                rt.stop()
            except Exception:
                pass
    return any("__EPOCHDESK_REMOTE_PORTS__open" in (out.get("text") or "") for out in outputs)


def _build_forward_ssh_cmd(ssh_bin: str, key_path: str, account: str, pairs, reverse_pairs) -> list[str]:
    proxy_parts = [sys.executable, os.path.abspath(__file__)]
    if account:
        proxy_parts += ["--account", account]
    proxy_parts += ["ssh_proxy", "--identity", key_path]
    proxy_cmd = " ".join(shlex.quote(p) for p in proxy_parts)

    ssh_cmd = [
        ssh_bin,
        "-N",
        "-T",
        "-i", key_path,
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=20",
        "-o", "ServerAliveCountMax=3",
        "-o", f"ProxyCommand={proxy_cmd}",
    ]
    for lp, rp in pairs:
        ssh_cmd += ["-L", f"127.0.0.1:{lp}:127.0.0.1:{rp}"]
    for rp, lp in reverse_pairs:
        ssh_cmd += ["-R", f"127.0.0.1:{rp}:127.0.0.1:{lp}"]
    ssh_cmd.append("root@colab-runtime")
    return ssh_cmd


def _wait_forward_ready(proc, s, pairs, reverse_pairs, stop_event) -> bool:
    deadline = time.time() + (60.0 if reverse_pairs else 30.0)
    while time.time() < deadline and not stop_event.is_set():
        if proc.poll() is not None:
            return False
        if all(_is_local_port_open(lp) for lp, _ in pairs):
            if not reverse_pairs or _remote_ports_open(s, [rp for rp, _ in reverse_pairs]):
                return True
        time.sleep(1.5 if reverse_pairs else 0.4)
    return False


def _stdin_is_parent_pipe() -> bool:
    """Only a pipe or socket from a parent (the App) signals shutdown by closing; /dev/null or a TTY does not."""
    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (OSError, ValueError, AttributeError):
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)


def _install_forward_stop_handlers(stop_event: threading.Event) -> None:
    def _on_sig(_signum, _frame):
        stop_event.set()

    for sig_name in ("SIGTERM", "SIGINT"):
        sig_obj = getattr(signal, sig_name, None)
        if sig_obj is not None:
            try:
                signal.signal(sig_obj, _on_sig)
            except Exception:
                pass

    if _stdin_is_parent_pipe():
        def _watch_stdin():
            try:
                while not stop_event.is_set():
                    if sys.stdin.read(1) == "":
                        stop_event.set()
                        break
            except Exception:
                stop_event.set()

        threading.Thread(target=_watch_stdin, daemon=True).start()


def _require_reverse_targets_listening(reverse_pairs) -> None:
    idle_targets = [lp for _, lp in reverse_pairs if not _is_local_port_open(lp)]
    if idle_targets:
        raise RuntimeError(
            f"本机 127.0.0.1:{idle_targets} 没有服务在监听，反向隧道建好了也收不到数据。"
            "请先启动科研驾驶舱（App 里点「启动服务」，或运行 python research_server.py），再开 --reverse"
        )


def _drain_ssh_output(proc) -> list[str]:
    err_tail: list[str] = []

    def _drain():
        assert proc.stdout is not None
        for line in proc.stdout:
            txt = line.strip()
            if txt:
                err_tail.append(txt)
                if len(err_tail) > 20:
                    del err_tail[:-20]
                if "Warning: Permanently added" not in txt:
                    print(f"FORWARD_LOG: {txt}", flush=True)

    threading.Thread(target=_drain, daemon=True).start()
    return err_tail


def _supervise_forward(proc, err_tail: list[str], stop_event: threading.Event, initial_ppid: int) -> None:
    try:
        while not stop_event.is_set():
            if os.name != "nt" and os.getppid() != initial_ppid:
                break
            if proc.poll() is not None:
                detail = " | ".join(err_tail[-3:]) if err_tail else f"ssh exited ({proc.returncode})"
                print("FORWARD_ERROR: " + detail, flush=True)
                break
            stop_event.wait(1.0)
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:
                proc.kill()


def cmd_forward(specs: list[str], identity: str = "", account: str = "", reverse_specs: list[str] | None = None):
    """
    启动免公网隧道的本地 SSH 端口转发守护进程：
    --spec 将远端 Colab 端口（如 7860 EpochDesk、28188 ComfyUI、6006 TensorBoard）映射到本地 127.0.0.1；
    --reverse 把本机端口（如 8790 科研驾驶舱）反向映射到 Colab 的 127.0.0.1，让远端训练脚本把指标实时回传。
    """
    reverse_specs = reverse_specs or []
    stop_event = threading.Event()
    initial_ppid = os.getppid()
    _install_forward_stop_handlers(stop_event)

    try:
        pairs = _parse_forward_specs(specs) if specs or not reverse_specs else []
        reverse_pairs = _parse_forward_specs(reverse_specs) if reverse_specs else []
        _require_reverse_targets_listening(reverse_pairs)
        s = _get_active_session_or_raise()
        key_path = _ensure_epochdesk_ssh_identity(identity)
        ssh_bin = shutil.which("ssh")
        if not ssh_bin:
            raise RuntimeError("本机未找到 OpenSSH 客户端 (ssh)")

        ssh_cmd = _build_forward_ssh_cmd(ssh_bin, key_path, account, pairs, reverse_pairs)
        routes = [f"127.0.0.1:{lp}→:{rp}" for lp, rp in pairs]
        routes += [f"Colab 127.0.0.1:{rp}→本机 :{lp}" for rp, lp in reverse_pairs]
        print(
            "FORWARD_LOG: 🔐 正在通过 Colab SSH WebSocket 建立本地安全端口转发: " + ", ".join(routes),
            flush=True,
        )
        proc = subprocess.Popen(
            ssh_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        err_tail = _drain_ssh_output(proc)

        if not _wait_forward_ready(proc, s, pairs, reverse_pairs, stop_event):
            if proc.poll() is None:
                proc.terminate()
            if stop_event.is_set():
                detail = "转发建立前收到停止信号（SIGTERM/SIGINT，或父进程关闭了 stdin 管道），未建立转发"
            elif err_tail:
                detail = " | ".join(err_tail[-4:])
            else:
                detail = "SSH 端口转发启动超时：确认 Colab 实例仍在运行（colab_bridge.py exec --command uptime）后重试"
            print("FORWARD_ERROR: " + detail, flush=True)
            return

        payload = {
            "ok": True,
            "session": s.name,
            "accelerator": s.accelerator,
            "forwards": [
                {"local_port": lp, "remote_port": rp, "local_url": f"http://127.0.0.1:{lp}"}
                for lp, rp in pairs
            ],
            "reverse": [
                {"remote_port": rp, "local_port": lp, "remote_url": f"http://127.0.0.1:{rp}"}
                for rp, lp in reverse_pairs
            ],
        }
        print("FORWARD_READY:" + json.dumps(payload, ensure_ascii=False), flush=True)
        _supervise_forward(proc, err_tail, stop_event, initial_ppid)
    except Exception as e:
        print(f"FORWARD_ERROR: {e}", flush=True)


# ==============================================================================
# P1-5: 多 Google 账号管理与统一 CU 余额看板
# ==============================================================================

def _query_single_account_status(entry: dict, active_email: str) -> dict:
    email = str(entry.get("email") or "").strip().lower()
    label = str(entry.get("label") or email.split("@")[0])
    tok_path = os.path.join(ACCOUNTS_STORE_DIR, str(entry.get("token_file") or ""))
    res = {
        "email": email,
        "label": label,
        "active": email == (active_email or "").strip().lower(),
        "ok": False,
        "paid_balance": 0.0,
        "burn_rate_hourly": 0.0,
        "active_assignments": 0,
        "sessions": [],
        "error": "",
    }
    if not os.path.exists(tok_path):
        res["error"] = "凭证文件缺失，请重新登录"
        return res
    try:
        creds = Credentials.from_authorized_user_file(tok_path, PUBLIC_SCOPES)
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
            _write_secure_file(tok_path, creds.to_json())
        c = Client(Prod(), AuthorizedSession(creds))
        info = c.get_consumption_user_info()
        assignments = c.list_assignments()
        res["ok"] = True
        res["paid_balance"] = round(float(info.paid_compute_units_balance), 2)
        res["burn_rate_hourly"] = round(float(info.consumption_rate_hourly), 2)
        res["active_assignments"] = int(info.assignments_count)
        res["sessions"] = [
            {
                "endpoint": a.endpoint,
                "accelerator": a.accelerator.value,
                "variant": a.variant.name,
                "shape": a.machine_shape.name,
            }
            for a in assignments
        ]
    except Exception as e:
        res["error"] = str(e)
    return res


def cmd_accounts_list():
    active_email = _ensure_current_account_registered()
    accounts = _load_accounts_index()
    items = [
        {
            "email": a["email"],
            "label": a.get("label") or a["email"].split("@")[0],
            "active": a["email"].lower() == active_email.lower(),
            "updated_at": a.get("updated_at", ""),
        }
        for a in accounts
    ]
    print(json.dumps({"ok": True, "active_email": active_email, "accounts": items}, ensure_ascii=False))


def cmd_accounts_status():
    active_email = _ensure_current_account_registered()
    accounts = _load_accounts_index()
    if not accounts:
        print(json.dumps({
            "ok": True,
            "active_email": active_email,
            "total_balance": 0.0,
            "total_burn_rate": 0.0,
            "total_active_vms": 0,
            "accounts": [],
        }, ensure_ascii=False))
        return

    with ThreadPoolExecutor(max_workers=min(6, len(accounts))) as pool:
        results = list(pool.map(lambda entry: _query_single_account_status(entry, active_email), accounts))

    total_bal = round(sum(r["paid_balance"] for r in results if r["ok"]), 2)
    total_rate = round(sum(r["burn_rate_hourly"] for r in results if r["ok"]), 2)
    total_vms = sum(int(r["active_assignments"]) for r in results if r["ok"])
    print(json.dumps({
        "ok": True,
        "active_email": active_email,
        "total_balance": total_bal,
        "total_burn_rate": total_rate,
        "total_active_vms": total_vms,
        "accounts": results,
    }, ensure_ascii=False))


def cmd_account_switch(identifier: str):
    _ensure_current_account_registered()
    entry = _resolve_account_entry(identifier)
    if not entry:
        print(json.dumps({"ok": False, "error": f"未找到已保存账号: {identifier}"}, ensure_ascii=False))
        return
    tok_path = os.path.join(ACCOUNTS_STORE_DIR, str(entry.get("token_file") or ""))
    if not os.path.exists(tok_path):
        print(json.dumps({"ok": False, "error": f"账号 {entry['email']} 的凭证文件不存在"}, ensure_ascii=False))
        return
    with open(tok_path, "r", encoding="utf-8") as f:
        tok_txt = f.read()
    _clear_local_session_store()
    if os.path.exists(ACCOUNT_PROFILE_CACHE_PATH):
        try:
            os.remove(ACCOUNT_PROFILE_CACHE_PATH)
        except Exception:
            pass
    default_tok = getattr(
        _colab_auth,
        "TOKEN_CONFIG_PATH",
        os.path.expanduser("~/.config/colab-cli/token.json"),
    )
    _write_secure_file(default_tok, tok_txt)
    cmd_auth_status()


def cmd_account_export(identifier: str = ""):
    """输出当前或指定账号的 token JSON（供 macOS 客户端同步加密备份到 Keychain）。"""
    _ensure_current_account_registered()
    if identifier:
        entry = _resolve_account_entry(identifier)
        if not entry:
            print(json.dumps({"ok": False, "error": f"未找到账号: {identifier}"}, ensure_ascii=False))
            return
        tok_path = os.path.join(ACCOUNTS_STORE_DIR, str(entry.get("token_file") or ""))
        email = entry["email"]
    else:
        tok_path = TOKEN_CONFIG_PATH
        email = _get_account_email()
    if not os.path.exists(tok_path):
        print(json.dumps({"ok": False, "error": "当前无可用凭证"}, ensure_ascii=False))
        return
    with open(tok_path, "r", encoding="utf-8") as f:
        tok_txt = f.read()
    print(json.dumps({"ok": True, "email": email, "token_json": tok_txt}, ensure_ascii=False))


def cmd_account_import(email: str, label: str = "", activate: bool = False):
    """从环境变量 EPOCHDESK_IMPORT_TOKEN_JSON 或 stdin 安全导入账号凭证（供 Keychain 恢复）。"""
    tok_txt = os.environ.pop("EPOCHDESK_IMPORT_TOKEN_JSON", "").strip()
    if not tok_txt and not sys.stdin.isatty():
        tok_txt = sys.stdin.read().strip()
    if not tok_txt:
        print(json.dumps({"ok": False, "error": "缺少 token JSON 数据"}, ensure_ascii=False))
        return
    try:
        json.loads(tok_txt)
    except Exception as e:
        print(json.dumps({"ok": False, "error": f"无效的 token JSON: {e}"}, ensure_ascii=False))
        return
    entry = _register_account_token(email, tok_txt, label=label)
    if activate and entry:
        cmd_account_switch(entry["email"])
        return
    print(json.dumps({"ok": True, "account": entry}, ensure_ascii=False))


def cmd_account_remove(identifier: str):
    _ensure_current_account_registered()
    accounts = _load_accounts_index()
    target = (identifier or "").strip().lower()
    kept = []
    removed = None
    for a in accounts:
        if a["email"].lower() == target or str(a.get("label", "")).lower() == target:
            removed = a
        else:
            kept.append(a)
    if removed is None:
        print(json.dumps({"ok": False, "error": f"未找到账号: {identifier}"}, ensure_ascii=False))
        return
    tok_path = os.path.join(ACCOUNTS_STORE_DIR, str(removed.get("token_file") or ""))
    if os.path.exists(tok_path):
        try:
            os.remove(tok_path)
        except Exception:
            pass
    _save_accounts_index(kept)
    print(json.dumps({"ok": True, "removed_email": removed["email"], "remaining_count": len(kept)}, ensure_ascii=False))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--account",
        type=str,
        default=os.environ.get("EPOCHDESK_ACCOUNT", ""),
        help="Optional saved Google account email or label",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("auth_status")
    sub.add_parser("auth_url")
    sub.add_parser("auth_logout")

    p_mon = sub.add_parser("monitor_snapshot")
    p_mon.add_argument("--no-gpu-telemetry", action="store_true")
    p_mon.add_argument("--timeout", type=int, default=15)

    p_code = sub.add_parser("auth_code")
    p_code.add_argument("code", type=str)

    p_wake = sub.add_parser("wake")
    p_wake.add_argument("--gpu", type=str, default="G4")
    p_wake.add_argument("--fallback-gpus", type=str, default="")
    p_wake.add_argument("--retry-rounds", type=int, default=1)
    p_wake.add_argument("--retry-delay", type=float, default=15.0)
    p_wake.add_argument("--session-cu-cap", type=float, default=0.0)
    p_wake.add_argument("--balance-floor-cu", type=float, default=0.0)
    p_wake.add_argument("--max-uptime-minutes", type=int, default=0)
    p_wake.add_argument("--bare", action="store_true", help="科研裸机模式：只分配 GPU，不部署 app.py")
    p_wake.add_argument(
        "--app-py",
        type=str,
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py"),
    )

    p_queue = sub.add_parser("queue")
    p_queue.add_argument("--gpu", type=str, required=True)
    p_queue.add_argument("--interval", type=float, default=30.0)
    p_queue.add_argument("--max-wait", type=float, default=60.0)
    p_queue.add_argument("--release-existing", action="store_true", default=False)
    p_queue.add_argument("--deploy-mode", type=str, choices=["app", "bare"], default="app")
    p_queue.add_argument("--session-cu-cap", type=float, default=0.0)
    p_queue.add_argument("--balance-floor-cu", type=float, default=0.0)
    p_queue.add_argument("--max-uptime-minutes", type=int, default=0)
    p_queue.add_argument(
        "--app-py",
        type=str,
        default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py"),
    )

    sub.add_parser("keepalive")
    sub.add_parser("keepalive_daemon")
    sub.add_parser("stop_all")

    p_exec = sub.add_parser("exec")
    p_exec.add_argument("--command", type=str, required=True)
    p_exec.add_argument("--mode", type=str, choices=["shell", "python"], default="shell")
    p_exec.add_argument("--timeout", type=int, default=120)

    p_env = sub.add_parser("env")
    p_env.add_argument("--extra-packages", type=str, default="")
    p_env.add_argument("--timeout", type=int, default=30)

    p_mdl = sub.add_parser("model_download")
    p_mdl.add_argument("--source", type=str, default="huggingface", choices=["huggingface", "modelscope"])
    p_mdl.add_argument("--repo-id", type=str, required=True)
    p_mdl.add_argument("--include-pattern", type=str, default="")
    p_mdl.add_argument("--dest-dir", type=str, default="")
    p_mdl.add_argument("--token", type=str, default="")
    p_mdl.add_argument("--hf-endpoint", type=str, default="")
    p_mdl.add_argument("--timeout", type=int, default=1800)

    p_up = sub.add_parser("upload")
    p_up.add_argument("local_path", type=str)
    p_up.add_argument("remote_path", type=str)

    p_dl = sub.add_parser("download")
    p_dl.add_argument("remote_path", type=str)
    p_dl.add_argument("local_path", type=str)

    p_ssh = sub.add_parser("ssh_proxy")
    p_ssh.add_argument("--identity", type=str, default="")

    p_fwd = sub.add_parser("forward")
    p_fwd.add_argument("--spec", action="append", default=[], help="local_port:remote_port (repeatable)")
    p_fwd.add_argument(
        "--reverse",
        action="append",
        default=[],
        help="remote_port:local_port (repeatable); e.g. 8790 lets Colab jobs reach the local Research Cockpit",
    )
    p_fwd.add_argument("--identity", type=str, default="")

    sub.add_parser("accounts_list")
    sub.add_parser("accounts_status")

    p_sw = sub.add_parser("account_switch")
    p_sw.add_argument("account_id", type=str)

    p_exp = sub.add_parser("account_export")
    p_exp.add_argument("account_id", type=str, nargs="?", default="")

    p_imp = sub.add_parser("account_import")
    p_imp.add_argument("email", type=str)
    p_imp.add_argument("--label", type=str, default="")
    p_imp.add_argument("--activate", action="store_true")

    p_rm = sub.add_parser("account_remove")
    p_rm.add_argument("account_id", type=str)

    args = parser.parse_args(argv)
    if args.account and args.cmd not in ("accounts_list", "accounts_status", "account_switch", "account_import", "account_remove", "auth_url", "auth_code"):
        _select_runtime_account(args.account)

    if args.cmd == "auth_status":
        cmd_auth_status()
    elif args.cmd == "monitor_snapshot":
        print(
            json.dumps(
                get_monitor_snapshot(include_gpu_telemetry=not args.no_gpu_telemetry, timeout=args.timeout),
                ensure_ascii=False,
            )
        )
    elif args.cmd == "auth_url":
        cmd_auth_url()
    elif args.cmd == "auth_logout":
        cmd_auth_logout()
    elif args.cmd == "auth_code":
        cmd_auth_code(args.code)
    elif args.cmd == "wake" and args.bare:
        cmd_wake_bare(
            args.gpu,
            fallback_gpus=args.fallback_gpus,
            retry_rounds=args.retry_rounds,
            retry_delay=args.retry_delay,
            session_cu_cap=args.session_cu_cap,
            balance_floor_cu=args.balance_floor_cu,
            max_uptime_minutes=args.max_uptime_minutes,
        )
    elif args.cmd == "wake":
        cmd_wake(
            args.gpu,
            args.app_py,
            fallback_gpus=args.fallback_gpus,
            retry_rounds=args.retry_rounds,
            retry_delay=args.retry_delay,
            session_cu_cap=args.session_cu_cap,
            balance_floor_cu=args.balance_floor_cu,
            max_uptime_minutes=args.max_uptime_minutes,
        )
    elif args.cmd == "queue":
        cmd_queue(
            args.gpu,
            interval=args.interval,
            max_wait=args.max_wait,
            release_existing=args.release_existing,
            deploy_mode=args.deploy_mode,
            session_cu_cap=args.session_cu_cap,
            balance_floor_cu=args.balance_floor_cu,
            max_uptime_minutes=args.max_uptime_minutes,
            app_py_path=args.app_py,
        )
    elif args.cmd == "keepalive":
        cmd_keepalive()
    elif args.cmd == "keepalive_daemon":
        cmd_keepalive_daemon()
    elif args.cmd == "stop_all":
        cmd_stop_all()
    elif args.cmd == "exec":
        cmd_exec(args.command, mode=args.mode, timeout=args.timeout)
    elif args.cmd == "env":
        cmd_env(extra_packages=args.extra_packages, timeout=args.timeout)
    elif args.cmd == "model_download":
        cmd_model_download(
            source=args.source,
            repo_id=args.repo_id,
            include_pattern=args.include_pattern,
            dest_dir=args.dest_dir,
            token=args.token,
            hf_endpoint=args.hf_endpoint,
            timeout=args.timeout,
        )
    elif args.cmd == "upload":
        cmd_upload(args.local_path, args.remote_path)
    elif args.cmd == "download":
        cmd_download(args.remote_path, args.local_path)
    elif args.cmd == "ssh_proxy":
        cmd_ssh_proxy(identity=args.identity)
    elif args.cmd == "forward":
        cmd_forward(args.spec, identity=args.identity, account=args.account, reverse_specs=args.reverse)
    elif args.cmd == "accounts_list":
        cmd_accounts_list()
    elif args.cmd == "accounts_status":
        cmd_accounts_status()
    elif args.cmd == "account_switch":
        cmd_account_switch(args.account_id)
    elif args.cmd == "account_export":
        cmd_account_export(args.account_id)
    elif args.cmd == "account_import":
        cmd_account_import(args.email, label=args.label, activate=args.activate)
    elif args.cmd == "account_remove":
        cmd_account_remove(args.account_id)


def run_cli(argv=None):
    """供独立 CLI 或打包后的 Windows exe (--bridge-cli) 子进程模式统一调用"""
    rc = 0
    try:
        main(argv)
    except SystemExit as se:
        if isinstance(se.code, int):
            rc = int(se.code)
        elif se.code is None:
            rc = 0
        else:
            print(str(se.code), file=sys.stderr)
            rc = 1
    except KeyboardInterrupt:
        rc = 130
    except Exception:
        import traceback

        traceback.print_exc(file=sys.stderr)
        rc = 1
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)


if __name__ == "__main__":
    run_cli()
