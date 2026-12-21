"""Offline tests for one-way result sync (research_sync.py): bindings, plans, adapters, HTTP endpoints and MCP tools.

Nothing here talks to Overleaf, Feishu or Notion: every HTTP and git call goes through fakes injected via
`research_sync.SyncDeps`, and `research_sync.DEPS` is replaced by a guard that fails on any unexpected call.
"""

from __future__ import annotations

import base64
import email.utils
import http.client
import itertools
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import epochdesk_mcp
import research_server
import research_sync
from research_sync import HttpResponse, SyncDeps, SyncError

FEISHU_HOST = "https://open.feishu.cn"
LARK_HOST = "https://open.larksuite.com"
FEISHU_TABLE = "/open-apis/bitable/v1/apps/bascnAPP/tables/tblTABLE"
FEISHU_TEXT, FEISHU_NUMBER = 1, 2


def _blocked_http(method: str, url: str, *_args: Any) -> HttpResponse:
    raise AssertionError(f"unexpected network call in tests: {method} {url}")


def _blocked_git(args: list[str], *_args: Any) -> tuple[int, str, str]:
    raise AssertionError(f"unexpected git call in tests: git {' '.join(args)}")


def offline_deps() -> SyncDeps:
    return SyncDeps(http=_blocked_http, git=_blocked_git, secret=lambda *_: None, sleep=lambda _s: None, clock=lambda: 0.0)


class FakeTime:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_deps(http: Any = _blocked_http, *, git: Any = _blocked_git, secrets: dict[str, str] | None = None, clock: FakeTime | None = None) -> SyncDeps:
    ft = clock or FakeTime()
    tokens = secrets or {}
    return SyncDeps(http=http, git=git, secret=lambda _bid, platform: tokens.get(platform), sleep=ft.sleep, clock=ft.clock)


def seed_runs(store: research_server.ResearchStore, ws: str = "ws") -> None:
    store.create_run({"id": "run_a", "name": "Run A", "group_id": "g1", "summary_metrics": {"val_loss": 0.5, "acc": 0.8}}, ws_name=ws)
    store.create_run({"id": "run_b", "name": "Run B", "group_id": "g1", "summary_metrics": {"val_loss": 0.7, "acc": 0.6}}, ws_name=ws)
    store.create_run({"id": "run_c", "name": "Run C", "summary_metrics": {"val_loss": 0.4, "acc": 0.9}}, ws_name=ws)
    store.log_benchmarks("run_a", "gsm8k", {"acc": 0.3}, ws_name=ws)


def write_bindings(ws_dir: Path, *bindings: dict[str, Any]) -> None:
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / research_sync.BINDINGS_FILENAME).write_text(json.dumps({"bindings": list(bindings)}), encoding="utf-8")


def read_bindings(ws_dir: Path) -> list[dict[str, Any]]:
    return json.loads((ws_dir / research_sync.BINDINGS_FILENAME).read_text(encoding="utf-8"))["bindings"]


def _page(items: list[Any], size: int, token: str) -> tuple[list[Any], bool, str]:
    start = int(token or 0)
    chunk = items[start : start + size]
    more = start + size < len(items)
    return chunk, more, str(start + size) if more else ""


def _ok(data: dict[str, Any]) -> HttpResponse:
    return HttpResponse(200, {}, {"code": 0, "msg": "success", "data": data})


class FakeFeishu:
    """In-memory Bitable table that speaks the subset of the open-apis the adapter uses."""

    TOKEN = "t-fake-tenant"

    def __init__(self, fields: list[tuple[str, int]], records: dict[str, dict[str, Any]], *, host: str = FEISHU_HOST) -> None:
        self.host = host
        self.fields = [{"field_id": f"fld{i}", "field_name": n, "type": t} for i, (n, t) in enumerate(fields)]
        self.records = {rid: dict(v) for rid, v in records.items()}
        self.field_page = 2
        self.search_page = 1
        self.calls: list[tuple[str, str]] = []
        self.batch_sizes: list[tuple[str, int]] = []
        self._next = 0

    def _type(self, name: str) -> int | None:
        return next((f["type"] for f in self.fields if f["field_name"] == name), None)

    def _render(self, name: str, value: Any) -> Any:
        return [{"text": value, "type": "text"}] if self._type(name) == FEISHU_TEXT else value

    def __call__(self, method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> HttpResponse:
        assert url.startswith(self.host + "/open-apis/"), url
        parsed = urllib.parse.urlparse(url)
        query = dict(urllib.parse.parse_qsl(parsed.query))
        self.calls.append((method, parsed.path))
        if parsed.path == "/open-apis/auth/v3/tenant_access_token/internal":
            if body != {"app_id": "cli_test", "app_secret": "fs-secret"}:
                return HttpResponse(200, {}, {"code": 10014, "msg": "app secret invalid"})
            return HttpResponse(200, {}, {"code": 0, "msg": "ok", "tenant_access_token": self.TOKEN, "expire": 7200})
        if headers.get("Authorization") != f"Bearer {self.TOKEN}":
            return HttpResponse(401, {}, {"code": 99991663, "msg": "Invalid access token"})
        assert parsed.path.startswith(FEISHU_TABLE), parsed.path
        return self._route(method, parsed.path[len(FEISHU_TABLE) :], query, body)

    def _route(self, method: str, sub: str, query: dict[str, str], body: Any) -> HttpResponse:
        if (method, sub) == ("GET", "/fields"):
            items, more, token = _page(self.fields, self.field_page, query.get("page_token", ""))
            return _ok({"items": items, "has_more": more, "page_token": token, "total": len(self.fields)})
        if (method, sub) == ("POST", "/fields"):
            assert body["type"] in (FEISHU_TEXT, FEISHU_NUMBER)
            self.fields.append({"field_id": f"fld{len(self.fields)}", "field_name": body["field_name"], "type": body["type"]})
            return _ok({"field": self.fields[-1]})
        if (method, sub) == ("POST", "/records/search"):
            return self._search(query, body)
        if (method, sub) == ("POST", "/records/batch_create"):
            return self._write(body["records"], create=True)
        if (method, sub) == ("POST", "/records/batch_update"):
            return self._write(body["records"], create=False)
        return HttpResponse(404, {}, {"code": 404, "msg": f"no route {method} {sub}"})

    def _search(self, query: dict[str, str], body: dict[str, Any]) -> HttpResponse:
        assert int(query["page_size"]) <= 500
        cond = body["filter"]["conditions"][0]
        assert cond["operator"] == "isNotEmpty" and cond["value"] == []
        names = body["field_names"]
        hits = [(rid, rec) for rid, rec in self.records.items() if rec.get(cond["field_name"])]
        rows = [{"record_id": rid, "fields": {n: self._render(n, rec[n]) for n in names if rec.get(n) is not None}} for rid, rec in hits]
        items, more, token = _page(rows, self.search_page, query.get("page_token", ""))
        return _ok({"items": items, "has_more": more, "page_token": token, "total": len(rows)})

    def _write(self, records: list[dict[str, Any]], *, create: bool) -> HttpResponse:
        assert len(records) <= 1000
        self.batch_sizes.append(("create" if create else "update", len(records)))
        for rec in records:
            for name, value in rec["fields"].items():
                kind = self._type(name)
                if kind is None:
                    return HttpResponse(200, {}, {"code": 1254045, "msg": "FieldNameNotFound"})
                assert kind != FEISHU_NUMBER or isinstance(value, (int, float)) or value is None, (name, value)
            if create:
                self._next += 1
                self.records[f"recNew{self._next}"] = dict(rec["fields"])
            else:
                self.records[rec["record_id"]].update(rec["fields"])
        return _ok({"records": records})


class FakeNotion:
    """In-memory Notion database with one data source (API version 2026-03-11 shapes)."""

    def __init__(self, properties: dict[str, str], pages: dict[str, dict[str, Any]], clock: FakeTime) -> None:
        self.properties = dict(properties)
        self.pages = {pid: dict(v) for pid, v in pages.items()}
        self.data_sources = [{"id": "ds-1", "name": "Runs"}]
        self.clock = clock
        self.page_size = 1
        self.rate_limited = 0
        self.requests: list[tuple[str, str]] = []
        self.times: list[float] = []
        self._next = 0

    def __call__(self, method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> HttpResponse:
        assert url.startswith("https://api.notion.com/v1/"), url
        path = urllib.parse.urlparse(url).path[len("/v1") :]
        self.requests.append((method, path))
        self.times.append(self.clock.now)
        assert headers["Notion-Version"] == "2026-03-11"
        if headers.get("Authorization") != "Bearer secret_notion":
            return self._error(401, "unauthorized", "API token is invalid.")
        if self.rate_limited:
            self.rate_limited -= 1
            return HttpResponse(429, {"retry-after": "2"}, {"object": "error", "status": 429, "code": "rate_limited", "message": "slow down"})
        return self._route(method, path, body)

    @staticmethod
    def _error(status: int, code: str, message: str) -> HttpResponse:
        return HttpResponse(status, {}, {"object": "error", "status": status, "code": code, "message": message})

    def _route(self, method: str, path: str, body: Any) -> HttpResponse:
        if (method, path) == ("GET", "/databases/db-1"):
            return HttpResponse(200, {}, {"object": "database", "id": "db-1", "data_sources": self.data_sources})
        if method == "GET" and path.startswith("/databases/"):
            return self._error(404, "object_not_found", "Could not find database.")
        if path.startswith("/data_sources/"):
            return self._data_source(method, path, body)
        if (method, path) == ("POST", "/pages"):
            assert body["parent"] == {"type": "data_source_id", "data_source_id": "ds-1"}
            return self._save(None, body["properties"])
        if method == "PATCH" and path.startswith("/pages/"):
            return self._save(path.split("/")[-1], body["properties"])
        return self._error(400, "invalid_request_url", f"no route {method} {path}")

    def _data_source(self, method: str, path: str, body: Any) -> HttpResponse:
        if (method, path) == ("GET", "/data_sources/ds-1"):
            props = {name: {"id": name[:4], "name": name, "type": kind} for name, kind in self.properties.items()}
            return HttpResponse(200, {}, {"object": "data_source", "id": "ds-1", "properties": props})
        if (method, path) == ("PATCH", "/data_sources/ds-1"):
            for name, spec in body["properties"].items():
                self.properties[name] = next(iter(spec))
            return HttpResponse(200, {}, {"object": "data_source", "id": "ds-1"})
        if (method, path) == ("POST", "/data_sources/ds-1/query"):
            return self._query(body)
        return self._error(404, "object_not_found", f"Could not find data source for {method} {path}.")

    def _prop(self, name: str, value: Any) -> dict[str, Any]:
        kind = self.properties[name]
        if kind == "number":
            return {"id": name[:4], "type": "number", "number": value}
        text = [] if not value else [{"type": "text", "text": {"content": value}, "plain_text": value}]
        return {"id": name[:4], "type": kind, kind: text}

    def _query(self, body: dict[str, Any]) -> HttpResponse:
        flt = body["filter"]
        if self.properties.get(flt["property"]) != "rich_text" or flt["rich_text"] != {"is_not_empty": True}:
            return self._error(400, "validation_error", "bad filter")
        hits = [(pid, page) for pid, page in self.pages.items() if page.get(flt["property"])]
        results = [{"object": "page", "id": pid, "properties": {n: self._prop(n, page.get(n)) for n in self.properties}} for pid, page in hits]
        items, more, token = _page(results, min(self.page_size, body["page_size"]), body.get("start_cursor", ""))
        return HttpResponse(200, {}, {"object": "list", "results": items, "has_more": more, "next_cursor": token or None})

    def _save(self, page_id: str | None, props: dict[str, Any]) -> HttpResponse:
        values: dict[str, Any] = {}
        for name, spec in props.items():
            if name not in self.properties:
                return self._error(400, "validation_error", f"{name} is not a property that exists.")
            kind = self.properties[name]
            if kind == "number":
                values[name] = spec["number"]
            else:
                values[name] = "".join(seg["text"]["content"] for seg in spec[kind])
        if page_id is None:
            self._next += 1
            page_id = f"page-new-{self._next}"
            self.pages[page_id] = {}
        self.pages[page_id].update(values)
        return HttpResponse(200, {}, {"object": "page", "id": page_id})


class FakeGit:
    def __init__(self, fail_on: str = "", stderr: str = "", *, origin_url: str = "") -> None:
        self.calls: list[tuple[list[str], Path | None, dict[str, str]]] = []
        self.fail_on = fail_on
        self.stderr = stderr
        self.origin_url = origin_url
        self.fail_once = False

    @staticmethod
    def verb(args: list[str]) -> str:
        return next(a for a in args if not a.startswith("-") and "=" not in a)

    def __call__(self, args: list[str], cwd: Path | None, env: dict[str, str]) -> tuple[int, str, str]:
        self.calls.append((list(args), cwd, dict(env)))
        if self.verb(args) == self.fail_on:
            if self.fail_once:
                self.fail_on = ""
            return 128, "", self.stderr
        if args[0] == "clone":
            self.origin_url = args[-2]
            Path(args[-1], ".git").mkdir(parents=True, exist_ok=True)
        if args == ["remote", "get-url", "origin"]:
            return 0, self.origin_url + "\n", ""
        if args[:3] == ["diff", "--cached", "--quiet"]:
            return 1, "", ""
        return 0, "", ""


class SyncTestCase(unittest.TestCase):
    """A temp workspace root with three runs, and no way to reach the network or the Keychain."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = research_server.ResearchStore(self.root / "workspaces", active_workspace="ws")
        self.ws_dir = self.store.workspace_dir("ws")
        seed_runs(self.store)
        self.paper = self.root / "paper"
        self.paper.mkdir()
        guard = mock.patch.object(research_sync, "DEPS", offline_deps())
        guard.start()
        self.addCleanup(guard.stop)

    def overleaf_binding(self, **extra: Any) -> dict[str, Any]:
        base = {
            "id": "paper",
            "platform": "overleaf",
            "target": {"mode": "dir", "path": str(self.paper)},
            "select": {"group": "g1"},
            "metrics": ["val_loss", "acc"],
            "table_name": "main",
        }
        return {**base, **extra}


# ---------------------------------------------------------------------------
# Bindings and validation
# ---------------------------------------------------------------------------


class BindingValidationTests(unittest.TestCase):
    def valid(self, **extra: Any) -> dict[str, Any]:
        base = {"id": "b1", "platform": "notion", "target": {"database_id": "db"}, "select": {"ids": ["r1", "r1", "r2"]}, "metrics": ["m"]}
        return {**base, **extra}

    def assertInvalid(self, raw: Any, fragment: str) -> None:
        with self.assertRaises(SyncError) as ctx:
            research_sync.normalize_binding(raw)
        self.assertIn(fragment, ctx.exception.message)

    def test_normalizes_defaults(self) -> None:
        b = research_sync.normalize_binding(self.valid())
        self.assertEqual(b["select"], {"ids": ["r1", "r2"]})
        self.assertEqual(b["aggregate"], "runs")
        self.assertFalse(b["create_missing_properties"])
        self.assertEqual(b["target"], {"database_id": "db", "data_source_id": ""})
        self.assertEqual(b["label"], "tab:b1")

    def test_rejects_secrets_in_target(self) -> None:
        self.assertInvalid(self.valid(target={"database_id": "db", "token": "secret_x"}), "Secrets must not be stored")
        self.assertInvalid(self.valid(target={"database_id": "db", "api_key": "x"}), "api_key")
        feishu = self.valid(platform="feishu", target={"app_id": "cli", "app_token": "bascn", "table_id": "tbl"})
        self.assertEqual(research_sync.normalize_binding(feishu)["target"]["app_token"], "bascn")

    def test_rejects_bad_fields(self) -> None:
        self.assertInvalid(self.valid(id="../x"), "is invalid")
        self.assertInvalid(self.valid(platform="dropbox"), "not supported")
        self.assertInvalid(self.valid(select={"ids": ["a"], "group": "g"}), "exactly one")
        self.assertInvalid(self.valid(select={"filter": {"owner": "me"}}), "only accepts")
        self.assertInvalid(self.valid(metrics=[]), "'metrics' must list")
        self.assertInvalid(self.valid(directions={"m": "up"}), "Use 'higher' or 'lower'")
        self.assertInvalid(self.valid(aggregate="median"), "aggregate 'median'")
        self.assertInvalid(self.valid(target={}), "missing database_id")
        self.assertInvalid(self.valid(platform="feishu", target={"app_id": "a", "app_token": "b", "table_id": "c", "domain": "x"}), "domain 'x'")

    def test_rejects_overleaf_url_with_password(self) -> None:
        raw = self.valid(platform="overleaf", target={"mode": "git", "url": "https://git:abc123@git.overleaf.com/123"})
        self.assertInvalid(raw, "contains a password")
        self.assertInvalid(self.valid(platform="overleaf", target={"mode": "zip"}), "not supported")

    def test_overleaf_url_security_rules(self) -> None:
        def ov_git(**target: Any) -> dict[str, Any]:
            return self.valid(platform="overleaf", target={"mode": "git", **target})

        self.assertInvalid(ov_git(url="--upload-pack=sh"), "is invalid")
        self.assertInvalid(ov_git(url="-u"), "is invalid")
        self.assertInvalid(ov_git(url="https://user@git.overleaf.com/123"), "contains a password or username")
        self.assertInvalid(ov_git(url="https://@git.overleaf.com/123"), "contains a password or username")
        self.assertInvalid(ov_git(url="http://git.overleaf.com/123"), "must use https://")
        self.assertInvalid(ov_git(url="file:///tmp/repo.git"), "must use https://")
        self.assertInvalid(ov_git(url="ext::sh -c id"), "must use https://")
        self.assertInvalid(ov_git(url="ssh://git@example.com/repo"), "must use https://")
        self.assertInvalid(ov_git(url="git@github.com:org/repo.git"), "must be an https:// URL")
        self.assertInvalid(ov_git(url="//evil.example/repo.git"), "must be an https:// URL")
        self.assertInvalid(ov_git(url="https://evil.example/proj"), "not git.overleaf.com")
        self.assertInvalid(ov_git(url="https://evil.example/proj", allow_custom_host="true"), "not git.overleaf.com")

        custom = research_sync.normalize_binding(ov_git(url="https://overleaf.lab.edu/proj", allow_custom_host=True))
        self.assertTrue(custom["target"]["allow_custom_host"])
        self.assertTrue(research_sync._needs_secret(custom))

        local = research_sync.normalize_binding(ov_git(url="/tmp/bare.git"))
        self.assertFalse(research_sync._needs_secret(local))

    def test_rejects_top_level_and_nested_secrets_but_allows_metric_names(self) -> None:
        self.assertInvalid(self.valid(token="secret_top"), "Secrets must not be stored")
        self.assertInvalid(self.valid(api_key="k"), "api_key")
        self.assertInvalid(self.valid(target={"database_id": "db", "nested": {"password": "p"}}), "target.nested.password")
        ok = research_sync.normalize_binding(self.valid(metrics=["tokens_per_sec"], directions={"tokens_per_sec": "higher"}))
        self.assertEqual(ok["directions"], {"tokens_per_sec": True})

    def test_null_select_ids_and_metrics_and_label_caption_validation(self) -> None:
        self.assertInvalid(self.valid(select={"ids": [None]}), "non-empty list")
        self.assertInvalid(self.valid(metrics=[None]), "'metrics' must list")
        cleaned = research_sync.normalize_binding(self.valid(select={"ids": ["r1", None]}, metrics=["m", None], caption="Line 1\nLine 2"))
        self.assertEqual(cleaned["select"], {"ids": ["r1"]})
        self.assertEqual(cleaned["metrics"], ["m"])
        self.assertEqual(cleaned["caption"], "Line 1 Line 2")
        self.assertInvalid(self.valid(label="tab:x}\\input{/etc/passwd}"), "label")
        self.assertInvalid(self.valid(label="tab:has space"), "label")
        self.assertEqual(research_sync.normalize_binding(self.valid(label="tab:ok_1.2-a"))["label"], "tab:ok_1.2-a")

    def test_find_binding_rejects_duplicate_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp)
            write_bindings(ws_dir, self.valid(id="dup"), self.valid(id="dup"))
            with self.assertRaises(SyncError) as ctx:
                research_sync.find_binding(ws_dir, "dup")
            self.assertEqual(ctx.exception.status, 400)
            self.assertIn("defined 2 times", ctx.exception.message)

    def test_list_marks_invalid_and_duplicate_bindings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws_dir = Path(tmp)
            empty = research_sync.list_bindings(ws_dir)
            self.assertFalse(empty["exists"])
            self.assertEqual(empty["bindings"], [])
            self.assertTrue(empty["example"]["bindings"])
            write_bindings(ws_dir, self.valid(), self.valid(), self.valid(id="bad", metrics=[]))
            items = research_sync.list_bindings(ws_dir)["bindings"]
            self.assertEqual([i["valid"] for i in items], [True, False, False])
            self.assertIn("used twice", items[1]["error"])
            self.assertEqual(items[0]["credential"]["command"], "security add-generic-password -U -s dev.snseam.epochdesk.sync -a notion -w")

    def test_broken_bindings_file_explains_fix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / research_sync.BINDINGS_FILENAME).write_text("{not json", encoding="utf-8")
            with self.assertRaises(SyncError) as ctx:
                research_sync.list_bindings(Path(tmp))
            self.assertIn("Fix the JSON", ctx.exception.message)

    def test_example_bindings_are_valid(self) -> None:
        for raw in research_sync.EXAMPLE_BINDINGS["bindings"]:
            research_sync.normalize_binding(raw)


# ---------------------------------------------------------------------------
# Credentials
# ---------------------------------------------------------------------------


class CredentialTests(unittest.TestCase):
    def test_env_override_prefers_binding_then_platform(self) -> None:
        env = {"EPOCHDESK_SYNC_TOKEN_NOTION": "platform-token", "EPOCHDESK_SYNC_TOKEN_MY_DB": "binding-token"}
        run = mock.Mock(side_effect=AssertionError("Keychain must not be read when the env var is set"))
        self.assertEqual(research_sync.read_secret("my-db", "notion", env=env, run=run), "binding-token")
        self.assertEqual(research_sync.read_secret("other", "notion", env=env, run=run), "platform-token")

    def test_keychain_lookup_falls_back_to_platform_account(self) -> None:
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kwargs: Any) -> Any:
            calls.append(cmd)
            found = cmd[cmd.index("-a") + 1] == "feishu"
            return mock.Mock(returncode=0 if found else 44, stdout="kc-secret\n" if found else "")

        self.assertEqual(research_sync.read_secret("lab", "feishu", env={}, run=fake_run), "kc-secret")
        self.assertEqual(calls[0], ["security", "find-generic-password", "-s", "dev.snseam.epochdesk.sync", "-a", "lab", "-w"])
        self.assertEqual(calls[1][-2:], ["feishu", "-w"])

    def test_no_keychain_off_macos(self) -> None:
        with mock.patch.object(research_sync.sys, "platform", "linux"):
            self.assertIsNone(research_sync.read_secret("lab", "feishu", env={}))

    def test_missing_secret_names_fix_command(self) -> None:
        binding = {"id": "nt", "platform": "notion"}
        with self.assertRaises(SyncError) as ctx:
            research_sync.require_secret(binding, offline_deps())
        msg = ctx.exception.message
        self.assertIn("security add-generic-password -U -s dev.snseam.epochdesk.sync -a notion -w", msg)
        self.assertIn("EPOCHDESK_SYNC_TOKEN_NOTION", msg)

    def test_keychain_errors_distinguished_from_not_found(self) -> None:
        def timeout_run(*_a: Any, **_kw: Any) -> Any:
            raise subprocess.TimeoutExpired(cmd=["security"], timeout=10)

        with self.assertRaises(SyncError) as ctx:
            research_sync.read_secret("lab", "feishu", env={}, run=timeout_run)
        self.assertIn("timed out", ctx.exception.message)

        locked_run = mock.Mock(return_value=mock.Mock(returncode=36, stdout="", stderr="User interaction is not allowed"))
        with self.assertRaises(SyncError) as ctx:
            research_sync.read_secret("lab", "feishu", env={}, run=locked_run)
        self.assertIn("exit 36", ctx.exception.message)
        self.assertIn("Unlock the Keychain", ctx.exception.message)


# ---------------------------------------------------------------------------
# Local rows, macros, schema and diff logic
# ---------------------------------------------------------------------------


class RowAndDiffTests(SyncTestCase):
    def binding(self, **extra: Any) -> dict[str, Any]:
        raw = {"id": "b", "platform": "notion", "target": {"database_id": "db"}, "select": {"filter": {}}, "metrics": ["val_loss", "gsm8k/acc"]}
        return research_sync.normalize_binding({**raw, **extra})

    def test_rows_per_run_with_benchmarks(self) -> None:
        rows = research_sync.collect_rows(self.store, "ws", self.binding(select={"ids": ["run_c", "run_a"]}))
        self.assertEqual([r["key"] for r in rows], ["run_c", "run_a"])
        self.assertEqual(rows[1]["values"], {"val_loss": 0.5, "gsm8k/acc": 0.3})
        self.assertIsNone(rows[0]["values"]["gsm8k/acc"])
        self.assertEqual(rows[1]["n"], 1)

    def test_rows_per_group(self) -> None:
        rows = research_sync.collect_rows(self.store, "ws", self.binding(aggregate="groups"))
        by_key = {r["key"]: r for r in rows}
        self.assertEqual(set(by_key), {"g1", "run_c"})
        self.assertEqual(by_key["g1"]["n"], 2)
        self.assertAlmostEqual(by_key["g1"]["values"]["val_loss"], 0.6)
        self.assertAlmostEqual(by_key["g1"]["std"]["val_loss"], 0.1414213562)
        self.assertEqual(by_key["g1"]["values"]["gsm8k/acc"], 0.3)
        self.assertIsNone(by_key["g1"]["std"]["gsm8k/acc"])
        self.assertEqual(by_key["run_c"]["n"], 1)

    def test_selection_errors(self) -> None:
        with self.assertRaises(SyncError) as ctx:
            research_sync.collect_rows(self.store, "ws", self.binding(select={"ids": ["run_a", "nope"]}))
        self.assertIn("nope", ctx.exception.message)
        with self.assertRaises(SyncError) as ctx:
            research_sync.collect_rows(self.store, "ws", self.binding(select={"group": "missing"}))
        self.assertIn("selects no runs", ctx.exception.message)

    def test_hash_tracks_local_results(self) -> None:
        binding = self.binding()
        first = research_sync.content_hash(binding, research_sync.collect_rows(self.store, "ws", binding), {})
        self.store.update_run("run_c", {"summary_metrics": {"val_loss": 0.35}}, ws_name="ws")
        second = research_sync.content_hash(binding, research_sync.collect_rows(self.store, "ws", binding), {})
        self.assertNotEqual(first, second)

    def test_macro_names_are_letters_only(self) -> None:
        self.assertEqual(research_sync.macro_name("best", "gsm8k/acc"), "EDBestGsmEightKAcc")
        self.assertEqual(research_sync.macro_name("run_a", "val_loss", "std"), "EDRunAValLossStd")
        self.assertRegex(research_sync.macro_name("2024-run.v1", "top-1"), r"^ED[A-Za-z]+$")
        cjk_a = research_sync.macro_name("实验一", "val_loss")
        cjk_b = research_sync.macro_name("实验二", "val_loss")
        cjk_both = research_sync.macro_name("实验一", "准确率")
        self.assertRegex(cjk_a, r"^ED[A-Za-z]+$")
        self.assertRegex(cjk_both, r"^ED[A-Za-z]+$")
        self.assertNotEqual(cjk_a, cjk_b)
        self.assertEqual(cjk_a, research_sync.macro_name("实验一", "val_loss"))

    def test_latex_escape_single_pass_and_newlines(self) -> None:
        raw = "a\\b & % $ # _ { } ~ ^\nnext"
        escaped = research_server._latex_escape(raw)
        self.assertEqual(
            escaped,
            r"a\textbackslash{}b \& \% \$ \# \_ \{ \} \textasciitilde{} \textasciicircum{} next",
        )
        self.assertNotIn(r"\textbackslash\{\}", escaped)
        self.assertNotIn("\n", escaped)

    def test_same_value_distinguishes_bool_from_int(self) -> None:
        self.assertFalse(research_sync.same_value(True, 1))
        self.assertFalse(research_sync.same_value(1, True))
        self.assertFalse(research_sync.same_value(False, 0))
        self.assertFalse(research_sync.same_value(0, False))
        self.assertTrue(research_sync.same_value(True, True))
        self.assertTrue(research_sync.same_value(1, 1.0))

    def test_macro_collisions_warn_and_keep_first(self) -> None:
        binding = self.binding(metrics=["m"])
        rows = [
            {"key": "run_1", "name": "A", "n": 1, "values": {"m": 1.0}, "std": {"m": None}},
            {"key": "run1", "name": "B", "n": 1, "values": {"m": 2.0}, "std": {"m": None}},
        ]
        tex, warnings = research_sync._macros_tex(binding, rows)
        self.assertIn("\\newcommand{\\EDRunOneM}{1.0000}", tex)
        self.assertEqual(tex.count("\\newcommand{\\EDRunOneM}"), 1)
        self.assertTrue(any("generated twice" in w for w in warnings))

    def test_schema_plan_and_writable_columns(self) -> None:
        cols = research_sync.table_columns(self.binding(), research_sync.NOTION_NAMES, research_sync.Column("Name", "title", "name", create_only=True))
        remote = {"Run ID": "text", "Name": "title", "val_loss": "text"}
        open_plan = research_sync.schema_plan(cols, remote, can_create=True)
        self.assertEqual([c["name"] for c in open_plan["create"]], ["gsm8k/acc"])
        self.assertEqual(open_plan["conflicts"], [{"name": "val_loss", "expected": "number", "actual": "text"}])
        closed = research_sync.schema_plan(cols, remote, can_create=False)
        self.assertEqual([c["name"] for c in closed["missing"]], ["gsm8k/acc"])
        writable = research_sync.writable_columns(cols, closed, "hint")
        self.assertEqual([c.name for c in writable], ["Run ID", "Name"])
        with self.assertRaises(SyncError):
            research_sync.writable_columns(cols, research_sync.schema_plan(cols, {}, can_create=False), "add it")

    def test_diff_rows(self) -> None:
        cols = [
            research_sync.Column("key", "text", "key"),
            research_sync.Column("title", "title", "name", create_only=True),
            research_sync.Column("m", "number", "metric", "m"),
        ]
        rows = [
            {"key": "a", "name": "A", "n": 1, "values": {"m": 0.1 + 0.2}, "std": {}},
            {"key": "b", "name": "B", "n": 1, "values": {"m": 2.0}, "std": {}},
            {"key": "c", "name": "C", "n": 1, "values": {"m": None}, "std": {}},
        ]
        remote = {
            "a": ("ra", {"key": "a", "title": "User title", "m": 0.3}),
            "b": ("rb", {"key": "b", "title": "B", "m": 1.0}),
            "z": ("rz", {"key": "z"}),
        }
        diff = research_sync.diff_rows(rows, cols, remote)
        self.assertEqual(diff["unchanged"], 1)
        self.assertEqual(diff["update"], [{"key": "b", "id": "rb", "changes": [{"column": "m", "old": 1.0, "new": 2.0}]}])
        self.assertEqual([c["key"] for c in diff["create"]], ["c"])
        self.assertEqual(diff["remote_only"], 1)

    def test_column_name_collision_is_an_error(self) -> None:
        with self.assertRaises(SyncError):
            research_sync.table_columns(self.binding(metrics=["run_id"]), research_sync.FEISHU_NAMES, research_sync.Column("run_name", "text", "name"))


class ApiClientTests(unittest.TestCase):
    def test_retries_on_429_with_retry_after_then_gives_up(self) -> None:
        ft = FakeTime()
        statuses = iter([429, 429, 200])

        def http(*_args: Any) -> HttpResponse:
            status = next(statuses)
            return HttpResponse(status, {"retry-after": "3"} if status == 429 else {}, {})

        client = research_sync.ApiClient(make_deps(http, clock=ft), "https://x", {})
        self.assertEqual(client.send("GET", "/").status, 200)
        self.assertEqual(ft.sleeps, [3.0, 3.0])
        always = research_sync.ApiClient(make_deps(lambda *_a: HttpResponse(529, {}, {"additional_data": {"retry_after": 1}}), clock=ft), "https://x", {})
        self.assertEqual(always.send("GET", "/").status, 529)
        self.assertEqual(ft.sleeps[2:], [1.0] * research_sync.MAX_RETRIES)

    def test_throttle_spaces_requests(self) -> None:
        ft = FakeTime()
        times: list[float] = []

        def http(*_args: Any) -> HttpResponse:
            times.append(ft.now)
            return HttpResponse(200, {}, {})

        client = research_sync.ApiClient(make_deps(http, clock=ft), "https://x", {}, min_interval=0.5)
        for _ in range(4):
            client.send("GET", "/")
        self.assertEqual([round(b - a, 6) for a, b in itertools.pairwise(times)], [0.5, 0.5, 0.5])

    def test_retry_after_http_date_and_body_codes(self) -> None:
        future_date = email.utils.format_datetime(datetime.now(UTC) + timedelta(seconds=12), usegmt=True)
        past_date = email.utils.format_datetime(datetime.now(UTC) - timedelta(seconds=30), usegmt=True)
        far_date = email.utils.format_datetime(datetime.now(UTC) + timedelta(hours=1), usegmt=True)
        self.assertGreater(research_sync._retry_delay(HttpResponse(429, {"retry-after": future_date}, {}), 0), 5.0)
        self.assertEqual(research_sync._retry_delay(HttpResponse(429, {"retry-after": past_date}, {}), 0), 0.0)
        self.assertEqual(research_sync._retry_delay(HttpResponse(429, {"retry-after": far_date}, {}), 0), 60.0)
        self.assertEqual(research_sync._retry_delay(HttpResponse(429, {"retry-after": "not-a-date"}, {}), 2), 4.0)

        ft = FakeTime()
        bodies = iter([{"code": 1254290, "msg": "rate"}, {"code": 1254607, "msg": "conflict"}, {"code": 0, "data": {}}])
        client = research_sync.ApiClient(
            make_deps(lambda *_a: HttpResponse(200, {}, next(bodies)), clock=ft),
            "https://x",
            {},
            retry_codes=research_sync.FEISHU_RETRY_CODES,
        )
        self.assertEqual(client.send("POST", "/").body["code"], 0)
        self.assertEqual(len(ft.sleeps), 2)

    def test_urllib_transport_handles_http_exception_and_closes_http_error(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=http.client.RemoteDisconnected("closed")):
            with self.assertRaises(SyncError) as ctx:
                research_sync.urllib_transport("GET", "https://example.invalid/x", {}, None, 5.0)
            self.assertEqual(ctx.exception.status, 502)

        closed = {"called": False}

        class FakeHttpError(urllib.error.HTTPError):
            def read(self, *_args: Any) -> bytes:
                return b'{"error":"bad"}'

            def close(self) -> None:
                closed["called"] = True

        err = FakeHttpError("https://example.invalid/x", 400, "Bad Request", {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=err):
            resp = research_sync.urllib_transport("GET", "https://example.invalid/x", {}, None, 5.0)
        self.assertEqual((resp.status, resp.body, closed["called"]), (400, {"error": "bad"}, True))


# ---------------------------------------------------------------------------
# Overleaf
# ---------------------------------------------------------------------------


class OverleafDirTests(SyncTestCase):
    def test_preview_is_read_only_and_push_writes_files(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding(directions={"acc": "lower"}))
        preview = research_sync.preview(self.store, "ws", "paper")
        self.assertEqual([(f["path"], f["status"]) for f in preview["files"]], [("epochdesk/tables/main.tex", "create"), ("epochdesk/macros/main.tex", "create")])
        self.assertFalse(preview["up_to_date"])
        self.assertEqual(list(self.paper.iterdir()), [])

        result = research_sync.push(self.store, "ws", "paper", expected_hash=preview["hash"])
        self.assertEqual(result["status"], "pushed")
        macros = (self.paper / "epochdesk/macros/main.tex").read_text(encoding="utf-8")
        self.assertTrue(macros.startswith("% Generated by EpochDesk sync (binding: paper)"))
        self.assertIn("\\input{epochdesk/macros/main}", macros)
        self.assertIn("\\newcommand{\\EDBestValLoss}{0.5000}", macros)
        self.assertIn("\\newcommand{\\EDBestValLossRun}{Run A}", macros)
        self.assertIn("\\newcommand{\\EDBestAcc}{0.6000}", macros)  # direction override: lower acc wins
        self.assertIn("\\newcommand{\\EDRunBValLoss}{0.7000}", macros)
        table = (self.paper / "epochdesk/tables/main.tex").read_text(encoding="utf-8")
        self.assertIn("\\begin{table}", table)
        self.assertIn("\\label{tab:main}", table)
        stored = read_bindings(self.ws_dir)[0]
        self.assertEqual(stored["last_pushed_hash"], preview["hash"])
        self.assertTrue(stored["last_pushed_at"])

    def test_second_push_is_skipped_until_results_change(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding())
        research_sync.push(self.store, "ws", "paper")
        self.assertEqual(research_sync.push(self.store, "ws", "paper")["status"], "unchanged")
        self.assertTrue(research_sync.preview(self.store, "ws", "paper")["up_to_date"])
        forced = research_sync.push(self.store, "ws", "paper", force=True)
        self.assertEqual(forced["status"], "pushed")
        self.assertEqual(forced["applied"]["files_written"], [])
        self.store.update_run("run_b", {"summary_metrics": {"val_loss": 0.2, "acc": 0.6}}, ws_name="ws")
        preview = research_sync.preview(self.store, "ws", "paper")
        self.assertEqual({f["status"] for f in preview["files"]}, {"update"})
        self.assertEqual(research_sync.push(self.store, "ws", "paper")["status"], "pushed")
        self.assertIn("\\newcommand{\\EDBestValLoss}{0.2000}", (self.paper / "epochdesk/macros/main.tex").read_text(encoding="utf-8"))

    def test_remote_drift_clears_up_to_date_and_recovers(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding())
        first = research_sync.push(self.store, "ws", "paper")
        self.assertTrue(research_sync.preview(self.store, "ws", "paper")["up_to_date"])
        (self.paper / "epochdesk/tables/main.tex").unlink()
        drifted = research_sync.preview(self.store, "ws", "paper")
        self.assertFalse(drifted["up_to_date"])
        self.assertTrue(drifted["has_changes"])
        self.assertTrue(drifted["remote_drifted"])
        repaired = research_sync.push(self.store, "ws", "paper", expected_hash=first["hash"])
        self.assertEqual(repaired["status"], "pushed")
        self.assertTrue((self.paper / "epochdesk/tables/main.tex").is_file())

    def test_two_bindings_with_distinct_table_names_coexist(self) -> None:
        b1 = self.overleaf_binding(id="paper-main", table_name="main")
        b2 = self.overleaf_binding(id="paper-abl", table_name="ablation", select={"ids": ["run_c"]})
        write_bindings(self.ws_dir, b1, b2)
        self.assertEqual(research_sync.push(self.store, "ws", "paper-main")["status"], "pushed")
        self.assertEqual(research_sync.push(self.store, "ws", "paper-abl")["status"], "pushed")
        for rel in (
            "epochdesk/tables/main.tex",
            "epochdesk/macros/main.tex",
            "epochdesk/tables/ablation.tex",
            "epochdesk/macros/ablation.tex",
        ):
            self.assertTrue((self.paper / rel).is_file(), rel)

    def test_tmp_symlink_and_dir_symlink_cannot_escape_root(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding())
        victim = self.root / "victim.txt"
        victim.write_text("KEEP", encoding="utf-8")
        (self.paper / "epochdesk/tables").mkdir(parents=True)
        (self.paper / "epochdesk/tables/main.tex.tmp").symlink_to(victim)
        (self.ws_dir / "sync_bindings.json.tmp").symlink_to(victim)
        res = research_sync.push(self.store, "ws", "paper")
        self.assertEqual(res["status"], "pushed")
        self.assertEqual(victim.read_text(encoding="utf-8"), "KEEP")

        outside = self.root / "outside"
        outside.mkdir()
        shutil.rmtree(self.paper / "epochdesk")
        (self.paper / "epochdesk").symlink_to(outside)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "paper")
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("symlink", ctx.exception.message)

    def test_user_files_are_never_overwritten(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding())
        (self.paper / "epochdesk/macros").mkdir(parents=True)
        user_tex = "% my own macros\n\\newcommand{\\foo}{1}\n"
        (self.paper / "epochdesk/macros/main.tex").write_text(user_tex, encoding="utf-8")
        preview = research_sync.preview(self.store, "ws", "paper")
        status = {f["path"]: f["status"] for f in preview["files"]}
        self.assertEqual(status["epochdesk/macros/main.tex"], "conflict")
        self.assertEqual(preview["summary"]["conflicts"], 1)
        result = research_sync.push(self.store, "ws", "paper")
        self.assertEqual(result["status"], "pushed_with_warnings")
        self.assertEqual((self.paper / "epochdesk/macros/main.tex").read_text(encoding="utf-8"), user_tex)
        self.assertTrue((self.paper / "epochdesk/tables/main.tex").is_file())
        self.assertEqual(read_bindings(self.ws_dir)[0].get("last_pushed_hash", ""), "")

    def test_file_owned_by_another_binding_is_a_conflict(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding(), self.overleaf_binding(id="other"))
        research_sync.push(self.store, "ws", "paper")
        preview = research_sync.preview(self.store, "ws", "other")
        reasons = {f["path"]: f["reason"] for f in preview["files"]}
        self.assertIn("belongs to sync binding 'paper'", reasons["epochdesk/macros/main.tex"])

    def test_push_refuses_a_stale_preview(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding())
        with self.assertRaises(SyncError) as ctx:
            research_sync.push(self.store, "ws", "paper", expected_hash="0" * 64)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(list(self.paper.iterdir()), [])

    def test_missing_folder_and_unknown_binding(self) -> None:
        write_bindings(self.ws_dir, self.overleaf_binding(target={"mode": "dir", "path": str(self.root / "nope")}))
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "paper")
        self.assertIn("does not exist", ctx.exception.message)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "ghost")
        self.assertEqual(ctx.exception.status, 404)
        self.assertIn("Known bindings: paper", ctx.exception.message)

    def test_per_binding_lock_serializes_preview_vs_push_and_allows_parallel_bindings(self) -> None:
        paper2 = self.root / "paper2"
        paper2.mkdir()
        b1 = self.overleaf_binding(id="b1", table_name="t1")
        b2 = self.overleaf_binding(id="b2", table_name="t2", target={"mode": "dir", "path": str(paper2)})
        write_bindings(self.ws_dir, b1, b2)

        active = {"same": 0, "max_same": 0}
        both_in = threading.Barrier(2, timeout=5)
        real_plan = research_sync.overleaf_plan

        def tracked_plan(ctx: Any) -> tuple[dict[str, Any], Any]:
            if ctx.binding["id"] == "b1":
                active["same"] += 1
                active["max_same"] = max(active["max_same"], active["same"])
                time.sleep(0.05)
                active["same"] -= 1
            return real_plan(ctx)

        with mock.patch.dict(research_sync.ADAPTERS, {"overleaf": (tracked_plan, research_sync.overleaf_apply)}):
            t1 = threading.Thread(target=research_sync.push, args=(self.store, "ws", "b1"))
            t2 = threading.Thread(target=research_sync.preview, args=(self.store, "ws", "b1"))
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
        self.assertEqual(active["max_same"], 1)

        def parallel_plan(ctx: Any) -> tuple[dict[str, Any], Any]:
            both_in.wait()
            return real_plan(ctx)

        with mock.patch.dict(research_sync.ADAPTERS, {"overleaf": (parallel_plan, research_sync.overleaf_apply)}):
            t1 = threading.Thread(target=research_sync.push, args=(self.store, "ws", "b1"), kwargs={"force": True})
            t2 = threading.Thread(target=research_sync.push, args=(self.store, "ws", "b2"), kwargs={"force": True})
            t1.start()
            t2.start()
            t1.join(timeout=5)
            t2.join(timeout=5)
        saved = {b["id"]: b.get("last_pushed_hash") for b in read_bindings(self.ws_dir)}
        self.assertTrue(saved["b1"] and saved["b2"])


class OverleafGitTests(SyncTestCase):
    URL = "https://git.overleaf.com/0123456789abcdef"

    def git_binding(self) -> dict[str, Any]:
        return self.overleaf_binding(id="paper-git", target={"mode": "git", "url": self.URL})

    def test_git_flow_keeps_token_out_of_argv(self) -> None:
        write_bindings(self.ws_dir, self.git_binding())
        git = FakeGit()
        deps = make_deps(git=git, secrets={"overleaf": "ov-token"})
        preview = research_sync.preview(self.store, "ws", "paper-git", deps)
        self.assertEqual([FakeGit.verb(c[0]) for c in git.calls], ["clone"])
        self.assertEqual(git.calls[0][0][:3], ["clone", "--quiet", "--"])
        result = research_sync.push(self.store, "ws", "paper-git", expected_hash=preview["hash"], deps=deps)
        verbs = [FakeGit.verb(c[0]) for c in git.calls]
        self.assertEqual(verbs, ["clone", "remote", "fetch", "reset", "clean", "add", "diff", "commit", "push"])
        self.assertTrue(result["applied"]["committed"])
        expected_header = "Authorization: Basic " + base64.b64encode(b"git:ov-token").decode()
        expected_env = {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.https://git.overleaf.com/.extraHeader",
            "GIT_CONFIG_VALUE_0": expected_header,
            "GIT_CONFIG_KEY_1": "http.followRedirects",
            "GIT_CONFIG_VALUE_1": "false",
        }
        for args, _cwd, env in git.calls:
            self.assertNotIn("ov-token", " ".join(args))
            self.assertEqual(env, expected_env)
        cache = self.ws_dir / ".sync_cache" / "paper-git"
        self.assertTrue((cache / "epochdesk/macros/main.tex").is_file())
        self.assertNotIn("ov-token", json.dumps(read_bindings(self.ws_dir)))

    def test_git_cache_reclones_on_url_change_or_fetch_failure(self) -> None:
        write_bindings(self.ws_dir, self.git_binding())
        git = FakeGit(origin_url="https://git.overleaf.com/old-project")
        cache = self.ws_dir / ".sync_cache" / "paper-git"
        (cache / ".git").mkdir(parents=True)
        (cache / "stale.txt").write_text("old", encoding="utf-8")
        deps = make_deps(git=git, secrets={"overleaf": "ov-token"})
        research_sync.preview(self.store, "ws", "paper-git", deps)
        self.assertEqual([FakeGit.verb(c[0]) for c in git.calls], ["remote", "clone"])
        self.assertFalse((cache / "stale.txt").exists())

        git.calls.clear()
        git.fail_on = "fetch"
        git.fail_once = True
        research_sync.preview(self.store, "ws", "paper-git", deps)
        self.assertEqual([FakeGit.verb(c[0]) for c in git.calls], ["remote", "fetch", "clone"])

    def test_git_auth_failure_points_to_keychain_and_redacts_header(self) -> None:
        write_bindings(self.ws_dir, self.git_binding())
        git = FakeGit(
            fail_on="clone",
            stderr="> Authorization: Basic c2VjcmV0\nfatal: Authentication failed for 'https://git.overleaf.com/x'",
        )
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "paper-git", make_deps(git=git, secrets={"overleaf": "bad"}))
        self.assertIn("security add-generic-password -U -s dev.snseam.epochdesk.sync -a overleaf -w", ctx.exception.message)
        self.assertNotIn("c2VjcmV0", ctx.exception.message)
        self.assertIn("[REDACTED]", ctx.exception.message)

    def test_subprocess_git_strips_curl_trace_env_and_redacts_stderr(self) -> None:
        captured: dict[str, Any] = {}

        def fake_run(_cmd: list[str], **kwargs: Any) -> Any:
            captured["env"] = kwargs["env"]
            return mock.Mock(returncode=1, stdout="", stderr="Authorization: Basic dG9rZW4=\nerr")

        with (
            mock.patch.dict(os.environ, {"GIT_CURL_VERBOSE": "1", "GIT_TRACE_CURL": "1"}),
            mock.patch("subprocess.run", side_effect=fake_run),
        ):
            rc, _out, err = research_sync.subprocess_git(["status"], None, {"GIT_CURL_VERBOSE": "1"})
        self.assertEqual(rc, 1)
        self.assertNotIn("GIT_CURL_VERBOSE", captured["env"])
        self.assertNotIn("GIT_TRACE_CURL", captured["env"])
        self.assertNotIn("dG9rZW4=", err)
        self.assertIn("[REDACTED]", err)

    def test_git_token_is_required_for_https(self) -> None:
        write_bindings(self.ws_dir, self.git_binding())
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "paper-git", make_deps(git=FakeGit()))
        self.assertIn("No Overleaf git token", ctx.exception.message)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_real_git_against_local_bare_repo(self) -> None:
        iso = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
        ident = ["-c", "user.name=Author", "-c", "user.email=author@example.invalid", "-c", "commit.gpgsign=false"]

        def git(*args: str, cwd: Path | None = None) -> str:
            proc = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **iso}, capture_output=True, text=True, check=True)
            return proc.stdout

        bare = self.root / "remote.git"
        git("init", "--quiet", "--bare", "--initial-branch=main", str(bare))
        seed = self.root / "seed"
        git("init", "--quiet", "--initial-branch=main", str(seed))
        (seed / "main.tex").write_text("\\documentclass{article}\n", encoding="utf-8")
        git("add", "main.tex", cwd=seed)
        git(*ident, "commit", "--quiet", "-m", "init", cwd=seed)
        git("remote", "add", "origin", str(bare), cwd=seed)
        git("push", "--quiet", "-u", "origin", "main", cwd=seed)

        b_main = self.overleaf_binding(id="paper-git", target={"mode": "git", "url": str(bare)}, table_name="main")
        b_abl = self.overleaf_binding(id="paper-abl", target={"mode": "git", "url": str(bare)}, table_name="ablation", select={"ids": ["run_c"]})
        write_bindings(self.ws_dir, b_main, b_abl)
        deps = make_deps(git=lambda args, cwd, env: research_sync.subprocess_git(args, cwd, {**env, **iso}))
        research_sync.preview(self.store, "ws", "paper-git", deps)
        self.assertEqual(git("--git-dir", str(bare), "rev-list", "--count", "main").strip(), "1")
        # Stale untracked file in cache must be removed by `git clean -fdq` so preview still sees "create".
        stale = self.ws_dir / ".sync_cache" / "paper-git" / "epochdesk/tables/main.tex"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_text("% stale untracked\n", encoding="utf-8")
        clean_preview = research_sync.preview(self.store, "ws", "paper-git", deps)
        self.assertEqual({f["status"] for f in clean_preview["files"]}, {"create"})

        first = research_sync.push(self.store, "ws", "paper-git", deps=deps)
        self.assertTrue(first["applied"]["committed"])
        self.assertTrue(git("--git-dir", str(bare), "show", "main:epochdesk/macros/main.tex").startswith("% Generated by EpochDesk sync"))

        # Second binding with distinct table_name syncs to the same bare repo without conflict.
        other = research_sync.push(self.store, "ws", "paper-abl", deps=deps)
        self.assertEqual(other["status"], "pushed")
        self.assertTrue(git("--git-dir", str(bare), "show", "main:epochdesk/macros/ablation.tex").startswith("% Generated by EpochDesk sync"))

        # The author edits the paper on Overleaf meanwhile; the next push must build on top of that commit.
        git("pull", "--quiet", "--ff-only", cwd=seed)
        (seed / "main.tex").write_text("\\documentclass{article}\n% edited on Overleaf\n", encoding="utf-8")
        git(*ident, "commit", "--quiet", "-am", "author edit", cwd=seed)
        git("push", "--quiet", "origin", "main", cwd=seed)
        self.store.update_run("run_a", {"summary_metrics": {"val_loss": 0.1, "acc": 0.8}}, ws_name="ws")
        second = research_sync.push(self.store, "ws", "paper-git", deps=deps)
        self.assertTrue(second["applied"]["committed"])
        self.assertIn("% edited on Overleaf", git("--git-dir", str(bare), "show", "main:main.tex"))
        self.assertIn("{\\EDBestValLoss}{0.1000}", git("--git-dir", str(bare), "show", "main:epochdesk/macros/main.tex"))
        log = git("--git-dir", str(bare), "log", "--format=%s", "main").splitlines()
        self.assertEqual(log, ["EpochDesk sync: paper-git", "author edit", "EpochDesk sync: paper-abl", "EpochDesk sync: paper-git", "init"])
        forced = research_sync.push(self.store, "ws", "paper-git", force=True, deps=deps)
        self.assertFalse(forced["applied"]["committed"])


# ---------------------------------------------------------------------------
# Feishu Bitable
# ---------------------------------------------------------------------------


class FeishuTests(SyncTestCase):
    def binding(self, **target: str) -> dict[str, Any]:
        return {
            "id": "fs",
            "platform": "feishu",
            "target": {"app_id": "cli_test", "app_token": "bascnAPP", "table_id": "tblTABLE", **target},
            "select": {"ids": ["run_a", "run_b", "run_c"]},
            "metrics": ["val_loss", "gsm8k/acc"],
        }

    def fake(self, **kwargs: Any) -> FakeFeishu:
        fields = [("run_id", FEISHU_TEXT), ("notes", FEISHU_TEXT), ("val_loss", FEISHU_NUMBER)]
        records = {
            "recA": {"run_id": "run_a", "val_loss": 0.9, "notes": "keep me"},
            "recZ": {"run_id": "run_zzz", "notes": "remote only"},
            "recEmpty": {"notes": "no key"},
        }
        return FakeFeishu(fields, records, **kwargs)

    def test_preview_then_push_round_trip(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        fake = self.fake()
        deps = make_deps(fake, secrets={"feishu": "fs-secret"})
        preview = research_sync.preview(self.store, "ws", "fs", deps)
        self.assertEqual([c["name"] for c in preview["schema"]["create"]], ["run_name", "gsm8k/acc"])
        self.assertEqual([c["key"] for c in preview["rows"]["create"]], ["run_b", "run_c"])
        changes = {c["column"]: (c["old"], c["new"]) for c in preview["rows"]["update"][0]["changes"]}
        self.assertEqual(changes, {"run_name": (None, "Run A"), "val_loss": (0.9, 0.5), "gsm8k/acc": (None, 0.3)})
        self.assertEqual(preview["summary"]["remote_only"], 1)
        self.assertFalse([c for c in fake.calls if c[1].endswith(("/batch_create", "/batch_update")) or c == ("POST", FEISHU_TABLE + "/fields")])

        with mock.patch.object(research_sync, "FEISHU_BATCH_LIMIT", 1):
            result = research_sync.push(self.store, "ws", "fs", expected_hash=preview["hash"], deps=deps)
        self.assertEqual(result["status"], "pushed")
        self.assertEqual(result["applied"], {"fields_created": 2, "records_created": 2, "records_updated": 1})
        self.assertEqual(fake.batch_sizes, [("create", 1), ("create", 1), ("update", 1)])
        self.assertEqual(fake.records["recA"], {"run_id": "run_a", "val_loss": 0.5, "notes": "keep me", "run_name": "Run A", "gsm8k/acc": 0.3})
        self.assertEqual(fake.records["recZ"], {"run_id": "run_zzz", "notes": "remote only"})
        new_b = next(r for r in fake.records.values() if r.get("run_id") == "run_b")
        self.assertEqual(new_b, {"run_id": "run_b", "run_name": "Run B", "val_loss": 0.7})

        again = research_sync.preview(self.store, "ws", "fs", deps)
        self.assertEqual((again["summary"]["create"], again["summary"]["update"], again["summary"]["unchanged"]), (0, 0, 3))
        self.assertTrue(again["up_to_date"])

    def test_type_conflict_leaves_user_column_alone(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        fake = FakeFeishu([("run_id", FEISHU_TEXT), ("val_loss", FEISHU_TEXT)], {"recA": {"run_id": "run_a", "val_loss": "n/a"}})
        deps = make_deps(fake, secrets={"feishu": "fs-secret"})
        preview = research_sync.preview(self.store, "ws", "fs", deps)
        self.assertEqual(preview["schema"]["conflicts"], [{"name": "val_loss", "expected": "number", "actual": "text"}])
        self.assertTrue(any("val_loss" in w for w in preview["warnings"]))
        result = research_sync.push(self.store, "ws", "fs", deps=deps)
        self.assertEqual(result["status"], "pushed_with_warnings")
        self.assertEqual(fake.records["recA"]["val_loss"], "n/a")
        self.assertEqual(read_bindings(self.ws_dir)[0].get("last_pushed_hash", ""), "")

    def test_key_field_with_wrong_type_is_an_error(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        fake = FakeFeishu([("run_id", FEISHU_NUMBER)], {})
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "fs", make_deps(fake, secrets={"feishu": "fs-secret"}))
        self.assertIn("'run_id'", ctx.exception.message)

    def test_bad_app_secret_and_missing_secret(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "fs", make_deps(self.fake(), secrets={"feishu": "wrong"}))
        self.assertIn("code 10014", ctx.exception.message)
        self.assertIn("-a feishu -w", ctx.exception.message)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "fs", make_deps(self.fake()))
        self.assertIn("No Feishu app secret", ctx.exception.message)

    def test_lark_domain_uses_larksuite_host(self) -> None:
        write_bindings(self.ws_dir, self.binding(domain="lark"))
        fake = self.fake(host=LARK_HOST)
        preview = research_sync.preview(self.store, "ws", "fs", make_deps(fake, secrets={"feishu": "fs-secret"}))
        self.assertEqual(preview["summary"]["create"], 2)

    def test_non_json_body_and_empty_token_fail_cleanly(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        html_deps = make_deps(lambda *_a: HttpResponse(200, {}, "<html>proxy</html>"), secrets={"feishu": "fs-secret"})
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "fs", html_deps)
        self.assertIn("non-JSON response", ctx.exception.message)

        empty_tok_deps = make_deps(
            lambda *_a: HttpResponse(200, {}, {"code": 0, "msg": "ok", "tenant_access_token": ""}),
            secrets={"feishu": "fs-secret"},
        )
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "fs", empty_tok_deps)
        self.assertIn("empty token", ctx.exception.message)

    def test_retries_feishu_body_level_rate_limit_codes(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        fake = self.fake()
        ft = FakeTime()
        flaky = iter([1254290, 1254291])

        def flaky_http(method: str, url: str, headers: dict[str, str], body: Any, timeout: float) -> HttpResponse:
            if "/fields" in url:
                code = next(flaky, 0)
                if code:
                    return HttpResponse(200, {}, {"code": code, "msg": "busy"})
            return fake(method, url, headers, body, timeout)

        preview = research_sync.preview(self.store, "ws", "fs", make_deps(flaky_http, secrets={"feishu": "fs-secret"}, clock=ft))
        self.assertEqual(preview["summary"]["create"], 2)
        self.assertEqual([s for s in ft.sleeps if s >= 1.0], [1.0, 2.0])


# ---------------------------------------------------------------------------
# Notion
# ---------------------------------------------------------------------------


class NotionTests(SyncTestCase):
    def binding(self, **extra: Any) -> dict[str, Any]:
        base = {
            "id": "nt",
            "platform": "notion",
            "target": {"database_id": "db-1"},
            "select": {"filter": {}},
            "metrics": ["val_loss", "acc"],
            "aggregate": "groups",
        }
        return {**base, **extra}

    def fake(self, clock: FakeTime) -> FakeNotion:
        props = {"Name": "title", "Run ID": "rich_text", "Notes": "rich_text"}
        pages = {"page-1": {"Run ID": "g1", "Name": "My own title", "Notes": "hand-written"}}
        return FakeNotion(props, pages, clock)

    def test_missing_properties_are_reported_not_created(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        ft = FakeTime()
        fake = self.fake(ft)
        deps = make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft)
        preview = research_sync.preview(self.store, "ws", "nt", deps)
        self.assertEqual([m["name"] for m in preview["schema"]["missing"]], ["val_loss", "acc", "val_loss std", "acc std", "Seeds"])
        self.assertEqual(preview["schema"]["create"], [])
        self.assertEqual([c["key"] for c in preview["rows"]["create"]], ["run_c"])
        self.assertEqual(preview["rows"]["unchanged"], 1)
        self.assertEqual(len(preview["warnings"]), 5)
        self.assertFalse([r for r in fake.requests if r[0] in ("PATCH", "POST") and not r[1].endswith("/query")])

        result = research_sync.push(self.store, "ws", "nt", deps=deps)
        self.assertEqual(result["status"], "pushed_with_warnings")
        self.assertEqual(set(fake.properties), {"Name", "Run ID", "Notes"})
        self.assertIn({"Run ID": "run_c", "Name": "Run C"}, list(fake.pages.values()))
        self.assertEqual(read_bindings(self.ws_dir)[0].get("last_pushed_hash", ""), "")

    def test_creates_properties_when_allowed_and_keeps_user_title(self) -> None:
        write_bindings(self.ws_dir, self.binding(create_missing_properties=True))
        ft = FakeTime()
        fake = self.fake(ft)
        deps = make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft)
        preview = research_sync.preview(self.store, "ws", "nt", deps)
        self.assertEqual(len(preview["schema"]["create"]), 5)
        result = research_sync.push(self.store, "ws", "nt", expected_hash=preview["hash"], deps=deps)
        self.assertEqual(result["status"], "pushed")
        self.assertEqual(result["applied"], {"properties_created": 5, "pages_created": 1, "pages_updated": 1})
        self.assertEqual(fake.properties["val_loss std"], "number")
        g1 = fake.pages["page-1"]
        self.assertEqual((g1["Name"], g1["Notes"], g1["Seeds"]), ("My own title", "hand-written", 2))
        self.assertAlmostEqual(g1["val_loss"], 0.6)
        self.assertAlmostEqual(g1["acc std"], 0.1414213562)
        self.assertEqual(read_bindings(self.ws_dir)[0]["last_pushed_hash"], preview["hash"])
        again = research_sync.preview(self.store, "ws", "nt", deps)
        self.assertEqual((again["summary"]["create"], again["summary"]["update"], again["summary"]["unchanged"]), (0, 0, 2))
        self.assertEqual(research_sync.push(self.store, "ws", "nt", deps=deps)["status"], "unchanged")

    def test_rate_limit_retry_and_throttle(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        ft = FakeTime()
        fake = self.fake(ft)
        fake.rate_limited = 1
        research_sync.preview(self.store, "ws", "nt", make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn(2.0, ft.sleeps)
        gaps = [b - a for a, b in itertools.pairwise(fake.times)]
        self.assertTrue(all(g >= research_sync.NOTION_MIN_INTERVAL_SEC - 1e-9 for g in gaps), gaps)

    def test_rate_limit_exhausted_reports_error(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        ft = FakeTime()
        fake = self.fake(ft)
        fake.rate_limited = 100
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn("rate_limited", ctx.exception.message)
        self.assertEqual(ft.sleeps.count(2.0), research_sync.MAX_RETRIES)

    def test_data_source_selection_and_access_errors(self) -> None:
        write_bindings(self.ws_dir, self.binding(), self.binding(id="nt2", target={"database_id": "db-missing"}))
        ft = FakeTime()
        fake = self.fake(ft)
        fake.data_sources.append({"id": "ds-2", "name": "Archive"})
        deps = make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", deps)
        self.assertIn("target.data_source_id", ctx.exception.message)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt2", deps)
        self.assertIn("Share the database with your integration", ctx.exception.message)
        write_bindings(self.ws_dir, self.binding(target={"database_id": "db-1", "data_source_id": "ds-1"}))
        self.assertEqual(research_sync.preview(self.store, "ws", "nt", deps)["data_source_id"], "ds-1")

    def test_bad_token(self) -> None:
        write_bindings(self.ws_dir, self.binding())
        ft = FakeTime()
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", make_deps(self.fake(ft), secrets={"notion": "wrong"}, clock=ft))
        self.assertIn("-a notion -w", ctx.exception.message)

    def test_missing_title_and_run_id_title_and_rich_text_chunking(self) -> None:
        ft = FakeTime()
        write_bindings(self.ws_dir, self.binding())
        no_title = FakeNotion({"Run ID": "rich_text", "val_loss": "number"}, {}, ft)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", make_deps(no_title, secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn("no title property", ctx.exception.message)

        bad_title = FakeNotion({"Run ID": "title", "val_loss": "number"}, {}, ft)
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", make_deps(bad_title, secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn("Rename the title property", ctx.exception.message)

        long_prop = research_sync._notion_property("text", "x" * 4500)
        self.assertEqual([len(seg["text"]["content"]) for seg in long_prop["rich_text"]], [2000, 2000, 500])

    def test_url_quotes_ids_and_rejects_dot_segments(self) -> None:
        ft = FakeTime()
        write_bindings(self.ws_dir, self.binding(target={"database_id": "db-1", "data_source_id": ".."}))
        with self.assertRaises(SyncError) as ctx:
            research_sync.preview(self.store, "ws", "nt", make_deps(self.fake(ft), secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn("invalid", ctx.exception.message)

        seen_paths: list[str] = []

        def recording_http(method: str, url: str, _headers: dict[str, str], _body: Any, _timeout: float) -> HttpResponse:
            path = urllib.parse.urlparse(url).path
            seen_paths.append(f"{method} {path}")
            if path.endswith("/query"):
                return HttpResponse(200, {}, {"results": [{"id": "pg/1?x=2", "properties": {"Run ID": {"type": "rich_text", "rich_text": [{"plain_text": "g1"}]}, "Name": {"type": "title", "title": [{"plain_text": "G1"}]}, "val_loss": {"type": "number", "number": 0.1}}}], "has_more": False})
            if method == "GET":
                return HttpResponse(200, {}, {"properties": {"Name": {"type": "title"}, "Run ID": {"type": "rich_text"}, "val_loss": {"type": "number"}}})
            return HttpResponse(200, {}, {"id": "ok"})

        write_bindings(self.ws_dir, self.binding(target={"database_id": "db-1", "data_source_id": "ds/1?a=b"}, metrics=["val_loss"], select={"group": "g1"}))
        research_sync.push(self.store, "ws", "nt", deps=make_deps(recording_http, secrets={"notion": "secret_notion"}, clock=ft))
        self.assertIn("GET /v1/data_sources/ds%2F1%3Fa%3Db", seen_paths)
        self.assertIn("POST /v1/data_sources/ds%2F1%3Fa%3Db/query", seen_paths)
        self.assertIn("PATCH /v1/pages/pg%2F1%3Fx%3D2", seen_paths)

    def test_remote_drift_detection_on_notion(self) -> None:
        write_bindings(self.ws_dir, self.binding(create_missing_properties=True))
        ft = FakeTime()
        fake = self.fake(ft)
        deps = make_deps(fake, secrets={"notion": "secret_notion"}, clock=ft)
        first = research_sync.push(self.store, "ws", "nt", deps=deps)
        self.assertTrue(research_sync.preview(self.store, "ws", "nt", deps)["up_to_date"])
        fake.pages["page-1"]["val_loss"] = 9.9
        drifted = research_sync.preview(self.store, "ws", "nt", deps)
        self.assertFalse(drifted["up_to_date"])
        self.assertTrue(drifted["remote_drifted"])
        repaired = research_sync.push(self.store, "ws", "nt", expected_hash=first["hash"], deps=deps)
        self.assertEqual(repaired["status"], "pushed")
        self.assertAlmostEqual(fake.pages["page-1"]["val_loss"], 0.6)


# ---------------------------------------------------------------------------
# HTTP endpoints and MCP tools against a live ephemeral research_server
# ---------------------------------------------------------------------------


class SyncHttpAndMcpTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.httpd, self.store = research_server.create_server(host="127.0.0.1", port=0, workspace_root=self.root / "workspaces", active_workspace="ws")
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        guard = mock.patch.object(research_sync, "DEPS", offline_deps())
        guard.start()
        self.addCleanup(guard.stop)
        seed_runs(self.store)
        self.paper = self.root / "paper"
        self.paper.mkdir()
        self.ws_dir = self.store.workspace_dir("ws")
        binding = {"id": "paper", "platform": "overleaf", "target": {"mode": "dir", "path": str(self.paper)}, "select": {"group": "g1"}, "metrics": ["val_loss"]}
        write_bindings(self.ws_dir, binding)

    def req_full(
        self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            raw = None if body is None else json.dumps(body).encode()
            conn.request(method, path, body=raw, headers={"Content-Type": "application/json", **(headers or {})})
            resp = conn.getresponse()
            data = resp.read()
            ctype = resp.getheader("Content-Type") or ""
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            parsed = json.loads(data) if "json" in ctype and data else data.decode("utf-8")
            return resp.status, parsed, resp_headers
        finally:
            conn.close()

    def req(self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> tuple[int, Any]:
        status, parsed, _ = self.req_full(method, path, body, headers)
        return status, parsed

    def test_endpoints(self) -> None:
        status, listed = self.req("GET", "/api/sync/list")
        self.assertEqual(status, 200)
        self.assertEqual(listed["workspace"], "ws")
        self.assertEqual([b["id"] for b in listed["bindings"]], ["paper"])

        status, err = self.req("POST", "/api/sync/preview", {})
        self.assertEqual((status, err["ok"]), (400, False))
        self.assertIn("binding_id", err["error"])
        status, err = self.req("POST", "/api/sync/preview", {"binding_id": "ghost"})
        self.assertEqual(status, 404)

        status, preview = self.req("POST", "/api/sync/preview", {"binding_id": "paper"})
        self.assertEqual(status, 200)
        self.assertEqual(preview["summary"]["files"], 2)
        status, no_hash = self.req("POST", "/api/sync/push", {"binding_id": "paper"})
        self.assertEqual((status, no_hash["ok"]), (400, False))
        self.assertIn("expected_hash", no_hash["error"])
        status, stale = self.req("POST", "/api/sync/push", {"binding_id": "paper", "expected_hash": "f" * 64})
        self.assertEqual(status, 409)
        self.assertIn("Run the preview again", stale["error"])
        status, pushed = self.req("POST", "/api/sync/push", {"binding_id": "paper", "expected_hash": preview["hash"]})
        self.assertEqual((status, pushed["status"]), (200, "pushed"))
        self.assertTrue((self.paper / "epochdesk/macros/paper.tex").is_file())
        status, again = self.req("POST", "/api/sync/push", {"binding_id": "paper", "expected_hash": preview["hash"]})
        self.assertEqual(again["status"], "unchanged")

        status, _ = self.req("GET", "/api/sync/nope")
        self.assertEqual(status, 404)
        status, index = self.req("GET", "/api")
        self.assertIn("POST   /api/sync/push {binding_id, expected_hash, force?}", index["routes"])

    def test_sync_cors_restricts_origins(self) -> None:
        status, _body, hdrs = self.req_full("GET", "/api/sync/list")
        self.assertEqual(status, 200)
        self.assertNotIn("access-control-allow-origin", hdrs)
        self.assertEqual(hdrs.get("vary"), "Origin")

        loopback = f"http://127.0.0.1:{self.port}"
        status, _body, hdrs = self.req_full("GET", "/api/sync/list", headers={"Origin": loopback})
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("access-control-allow-origin"), loopback)
        status, _body, hdrs = self.req_full("OPTIONS", "/api/sync/push", headers={"Origin": "http://localhost:5173"})
        self.assertEqual(status, 204)
        self.assertEqual(hdrs.get("access-control-allow-origin"), "http://localhost:5173")

        for evil in ("https://evil.example", "http://127.0.0.1.evil.example", "null"):
            for method, path in (("GET", "/api/sync/list"), ("POST", "/api/sync/preview"), ("OPTIONS", "/api/sync/push")):
                status, _body, hdrs = self.req_full(method, path, {"binding_id": "paper"} if method == "POST" else None, headers={"Origin": evil})
                self.assertEqual(status, 403, (evil, method, path))
                self.assertNotIn("access-control-allow-origin", hdrs)

    def test_workspace_routing(self) -> None:
        status, listed = self.req("GET", "/api/sync/list", headers={"X-EpochDesk-Workspace": "other"})
        self.assertEqual(status, 200)
        self.assertEqual(listed["bindings"], [])
        self.assertEqual(Path(listed["path"]).parent.name, "other")
        status, listed = self.req("GET", "/api/sync/list?workspace=ws")
        self.assertEqual(len(listed["bindings"]), 1)

    def test_ui_assets_include_sync_panel(self) -> None:
        status, index = self.req("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('id="btnSync"', index)
        self.assertIn('<script src="/sync.js"></script>', index)
        status, script = self.req("GET", "/sync.js")
        self.assertEqual(status, 200)
        self.assertIn("SYNC_ACTIONS", script)

    def test_urllib_transport_against_local_server(self) -> None:
        resp = research_sync.urllib_transport("GET", self.base_url + "/api/sync/list", {}, None, 5.0)
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body["bindings"][0]["id"], "paper")
        missing = research_sync.urllib_transport("POST", self.base_url + "/api/sync/preview", {"Content-Type": "application/json"}, {"binding_id": "ghost"}, 5.0)
        self.assertEqual(missing.status, 404)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            closed_port = sock.getsockname()[1]
        with self.assertRaises(SyncError) as ctx:
            research_sync.urllib_transport("GET", f"http://127.0.0.1:{closed_port}/", {}, None, 2.0)
        self.assertEqual(ctx.exception.status, 502)

    def test_mcp_tools(self) -> None:
        rpc = epochdesk_mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {t["name"]: t for t in rpc["result"]["tools"]}
        for name in ("research_sync_list", "research_sync_preview", "research_sync_push"):
            self.assertIn("workspace", tools[name]["inputSchema"]["properties"])
        self.assertEqual(tools["research_sync_push"]["inputSchema"]["required"], ["binding_id", "expected_hash"])

        with mock.patch.object(epochdesk_mcp, "RESEARCH_URL", self.base_url):
            listed = epochdesk_mcp.call_tool("research_sync_list", {"workspace": "ws"})
            self.assertEqual([b["id"] for b in listed["bindings"]], ["paper"])
            unknown = epochdesk_mcp.call_tool("research_sync_list", {"workspace": "wss"})
            self.assertIn("Unknown research workspace 'wss'", unknown["error"])
            with self.assertRaises(ValueError):
                epochdesk_mcp.call_tool("research_sync_preview", {"workspace": "ws"})
            with self.assertRaises(ValueError):
                epochdesk_mcp.call_tool("research_sync_push", {"binding_id": "paper"})
            with self.assertRaises(ValueError):
                epochdesk_mcp.call_tool("research_sync_push", {"binding_id": "paper", "expected_hash": "  "})
            preview = epochdesk_mcp.call_tool("research_sync_preview", {"binding_id": "paper"})
            self.assertTrue(preview["ok"])
            stale = epochdesk_mcp.call_tool("research_sync_push", {"binding_id": "paper", "expected_hash": "0" * 64})
            self.assertEqual((stale["ok"], stale["status_code"]), (False, 409))
            pushed = epochdesk_mcp.call_tool("research_sync_push", {"binding_id": "paper", "expected_hash": preview["hash"], "workspace": "ws"})
            self.assertEqual(pushed["status"], "pushed")
            forced = epochdesk_mcp.call_tool("research_sync_push", {"binding_id": "paper", "expected_hash": preview["hash"], "force": True})
            self.assertEqual(forced["status"], "pushed")

    def test_mcp_push_sends_expected_payload(self) -> None:
        with mock.patch.object(epochdesk_mcp, "_research_request", return_value={"ok": True}) as req:
            epochdesk_mcp.call_tool("research_sync_push", {"binding_id": " paper ", "expected_hash": "abc", "force": "yes"})
        req.assert_called_once_with(
            "POST", "/api/sync/push", payload={"binding_id": "paper", "expected_hash": "abc", "force": False}, timeout=300.0, workspace=""
        )


if __name__ == "__main__":
    unittest.main()
