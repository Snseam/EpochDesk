"""Unit and HTTP integration tests for Phase B Reader APIs and MCP paper tools."""

from __future__ import annotations

import http.client
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path
from typing import Any, Self
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import epochdesk_mcp
import research_server


class _FakeURLResponse:
    """Minimal context-manager response object for mocking urllib opener.open."""

    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> bool:
        return False


class ReaderAPITestCase(unittest.TestCase):
    """End-to-end tests against a live ephemeral research_server instance."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws_root = self.root / "workspaces"
        self.outside = self.root / "outside"
        self.outside.mkdir(parents=True, exist_ok=True)

        self.httpd, self.store = research_server.create_server(
            host="127.0.0.1",
            port=0,
            workspace_root=self.ws_root,
            active_workspace="reader_ws",
        )
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.ws_dir = self.store.workspace_dir("reader_ws")
        self._thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _req(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        req_headers = dict(headers or {})
        raw_body = None
        if body is not None:
            raw_body = json.dumps(body).encode()
            req_headers.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=raw_body, headers=req_headers)
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, data
        finally:
            conn.close()

    def test_offline_editor_assets_are_served_without_html_fallback(self) -> None:
        assets = (
            "index.css", "index.min.js", "js/lute/lute.min.js", "js/i18n/zh_CN.js", "js/icons/ant.js",
            "css/content-theme/light.css", "css/content-theme/dark.css",
            "js/highlight.js/highlight.min.js", "js/highlight.js/styles/github.min.css",
            "js/highlight.js/styles/github-dark.min.css", "js/katex/katex.min.js", "js/katex/katex.min.css",
            "js/katex/fonts/KaTeX_Main-Regular.woff2",
        )
        for asset in assets:
            with self.subTest(asset=asset):
                status, headers, data = self._req("GET", f"/vendor/vditor/dist/{asset}")
                self.assertEqual(status, 200)
                self.assertNotIn("text/html", headers["content-type"])
                self.assertTrue(data)
                self.assertEqual(data, (research_server.UI_DIR / "vendor/vditor/dist" / asset).read_bytes())

    def test_tree_lists_only_pdf_md_and_dirs_and_respects_workspace(self) -> None:
        papers = self.ws_dir / "papers"
        sub = papers / "sub"
        sub.mkdir(parents=True, exist_ok=True)
        (papers / "a.pdf").write_bytes(b"%PDF-1.4\n")
        (papers / "a.pdf.annotations.json").write_text("{}", encoding="utf-8")
        (papers / "ignore.txt").write_text("nope", encoding="utf-8")
        (sub / "note.md").write_text("# hi", encoding="utf-8")

        secret = self.outside / "leak.pdf"
        secret.write_bytes(b"secret")
        os.symlink(secret, papers / "escape.pdf")

        status, _, data = self._req("GET", "/api/files/tree?dir=papers")
        self.assertEqual(status, 200)
        parsed = json.loads(data)
        self.assertTrue(parsed["ok"])
        paths = [e["path"] for e in parsed["entries"]]
        self.assertEqual(paths, ["papers/a.pdf", "papers/sub", "papers/sub/note.md"])

        # Per-request workspace header isolation
        self.store.ensure_workspace("other_ws")
        other_notes = self.store.workspace_dir("other_ws") / "notes"
        other_notes.mkdir(parents=True, exist_ok=True)
        (other_notes / "memo.md").write_text("other", encoding="utf-8")
        status2, _, data2 = self._req(
            "GET",
            "/api/files/tree?dir=notes",
            headers={"X-EpochDesk-Workspace": "other_ws"},
        )
        self.assertEqual(status2, 200)
        self.assertEqual([e["path"] for e in json.loads(data2)["entries"]], ["notes/memo.md"])

        bad_status, _, _ = self._req("GET", "/api/files/tree?dir=artifacts")
        self.assertEqual(bad_status, 400)

    def test_tree_survives_symlink_cycle(self) -> None:
        papers = self.ws_dir / "papers"
        papers.mkdir(parents=True, exist_ok=True)
        (papers / "a.pdf").write_bytes(b"%PDF-1.4\n")
        os.symlink(papers, papers / "loop")

        status, _, data = self._req("GET", "/api/files/tree?dir=papers")
        self.assertEqual(status, 200)
        paths = [e["path"] for e in json.loads(data)["entries"]]
        self.assertEqual(paths, ["papers/a.pdf", "papers/loop"])

    def test_raw_head_range_206_and_range_416(self) -> None:
        papers = self.ws_dir / "papers"
        papers.mkdir(parents=True, exist_ok=True)
        payload = bytes(range(100))
        (papers / "sample.pdf").write_bytes(payload)

        # HEAD request (required by PDF.js)
        st_head, h_head, b_head = self._req("HEAD", "/api/files/raw?path=papers/sample.pdf")
        self.assertEqual(st_head, 200)
        self.assertEqual(b_head, b"")
        self.assertEqual(h_head.get("accept-ranges"), "bytes")
        self.assertEqual(h_head.get("content-length"), "100")
        self.assertEqual(h_head.get("content-type"), "application/pdf")

        # Full GET
        st_full, h_full, b_full = self._req("GET", "/api/files/raw?path=papers/sample.pdf")
        self.assertEqual(st_full, 200)
        self.assertEqual(h_full.get("accept-ranges"), "bytes")
        self.assertEqual(b_full, payload)

        # Explicit Range 206
        st_206, h_206, b_206 = self._req(
            "GET",
            "/api/files/raw?path=papers/sample.pdf",
            headers={"Range": "bytes=10-19"},
        )
        self.assertEqual(st_206, 206)
        self.assertEqual(h_206.get("content-range"), "bytes 10-19/100")
        self.assertEqual(h_206.get("content-length"), "10")
        self.assertEqual(b_206, payload[10:20])

        # Open-ended Range 206
        st_open, h_open, b_open = self._req(
            "GET",
            "/api/files/raw?path=papers/sample.pdf",
            headers={"Range": "bytes=95-"},
        )
        self.assertEqual(st_open, 206)
        self.assertEqual(h_open.get("content-range"), "bytes 95-99/100")
        self.assertEqual(b_open, payload[95:])

        # Suffix Range 206
        st_suf, h_suf, b_suf = self._req(
            "GET",
            "/api/files/raw?path=papers/sample.pdf",
            headers={"Range": "bytes=-4"},
        )
        self.assertEqual(st_suf, 206)
        self.assertEqual(h_suf.get("content-range"), "bytes 96-99/100")
        self.assertEqual(b_suf, payload[-4:])

        # Out-of-bounds Range 416
        st_416, h_416, _ = self._req(
            "GET",
            "/api/files/raw?path=papers/sample.pdf",
            headers={"Range": "bytes=200-250"},
        )
        self.assertEqual(st_416, 416)
        self.assertEqual(h_416.get("content-range"), "bytes */100")

        # HEAD with out-of-bounds Range 416
        st_h416, _, b_h416 = self._req(
            "HEAD",
            "/api/files/raw?path=papers/sample.pdf",
            headers={"Range": "bytes=100-110"},
        )
        self.assertEqual(st_h416, 416)
        self.assertEqual(b_h416, b"")

    def test_path_traversal_and_symlink_escape_return_403(self) -> None:
        secret_file = self.outside / "secret.md"
        secret_file.write_text("top secret", encoding="utf-8")
        papers = self.ws_dir / "papers"
        papers.mkdir(parents=True, exist_ok=True)
        os.symlink(secret_file, papers / "link.md")
        os.symlink(self.outside, papers / "dir_link")

        forbidden_paths = [
            "../outside/secret.md",
            "papers/../../outside/secret.md",
            str(secret_file),
            "papers/link.md",
            "papers/dir_link/secret.md",
        ]
        for bad in forbidden_paths:
            q = urllib.parse.quote(bad, safe="")
            st_raw, _, _ = self._req("GET", f"/api/files/raw?path={q}")
            self.assertEqual(st_raw, 403, f"Expected 403 on raw for {bad}")
            st_md, _, _ = self._req("GET", f"/api/files/md?path={q}")
            self.assertEqual(st_md, 403, f"Expected 403 on md for {bad}")
            st_put, _, _ = self._req("PUT", f"/api/files/md?path={q}", body={"content": "x"})
            self.assertEqual(st_put, 403, f"Expected 403 on PUT md for {bad}")

    def test_markdown_create_read_update_and_conflict_409(self) -> None:
        # Reject non-.md extension
        st_bad, _, _ = self._req("PUT", "/api/files/md?path=notes/a.txt", body={"content": "hi"})
        self.assertEqual(st_bad, 400)

        # Create new file
        st_create, _, d_create = self._req(
            "PUT",
            "/api/files/md?path=notes/exp.md",
            body={"content": "# First draft\n", "base_mtime": None},
        )
        self.assertEqual(st_create, 200)
        mtime1 = json.loads(d_create)["mtime"]

        # Read back
        st_get, _, d_get = self._req("GET", "/api/files/md?path=notes/exp.md")
        self.assertEqual(st_get, 200)
        got = json.loads(d_get)
        self.assertEqual(got["content"], "# First draft\n")
        self.assertAlmostEqual(got["mtime"], mtime1, places=4)

        # Conflict 409 on stale base_mtime
        st_409, _, d_409 = self._req(
            "PUT",
            "/api/files/md?path=notes/exp.md",
            body={"content": "# Overwrite\n", "base_mtime": mtime1 - 10.0},
        )
        self.assertEqual(st_409, 409)
        err_body = json.loads(d_409)
        self.assertFalse(err_body["ok"])
        self.assertAlmostEqual(err_body["current_mtime"], mtime1, places=4)

        # Matching base_mtime succeeds
        st_ok, _, d_ok = self._req(
            "PUT",
            "/api/files/md?path=notes/exp.md",
            body={"content": "# Updated\n", "base_mtime": mtime1},
        )
        self.assertEqual(st_ok, 200)
        self.assertTrue(json.loads(d_ok)["ok"])
        _, _, d_get2 = self._req("GET", "/api/files/md?path=notes/exp.md")
        self.assertEqual(json.loads(d_get2)["content"], "# Updated\n")

    def test_annotations_roundtrip_and_validation(self) -> None:
        # Empty default when no sidecar file exists
        st0, _, d0 = self._req("GET", "/api/papers/annotations?path=papers/paper1.pdf")
        self.assertEqual(st0, 200)
        body0 = json.loads(d0)
        self.assertEqual(body0, {"ok": True, "version": 1, "pdf": "papers/paper1.pdf", "items": []})

        items = [
            {
                "id": "ann_1",
                "page": 3,
                "kind": "highlight",
                "rects": [[0.1, 0.2, 0.5, 0.04]],
                "text": "Attention is all you need",
                "note": "Core thesis",
                "color": "#fde047",
                "created_at": "2026-12-18T00:00:00Z",
            },
            {
                "id": "ann_2",
                "page": 5,
                "kind": "note",
                "rects": [[0.2, 0.6, 0.3, 0.1]],
                "text": "",
                "note": "Check Table 1 baseline",
                "color": "#93c5fd",
                "created_at": "2026-12-18T00:05:00Z",
            },
        ]
        st_put, _, d_put = self._req(
            "PUT",
            "/api/papers/annotations?path=papers/paper1.pdf",
            body={"items": items},
        )
        self.assertEqual(st_put, 200)
        self.assertEqual(json.loads(d_put)["items"], items)
        self.assertTrue((self.ws_dir / "papers" / "paper1.pdf.annotations.json").is_file())

        st_get, _, d_get = self._req("GET", "/api/papers/annotations?path=papers/paper1.pdf")
        self.assertEqual(st_get, 200)
        self.assertEqual(json.loads(d_get)["items"], items)

        # Reject out-of-range rect coordinate
        st_bad, _, _ = self._req(
            "PUT",
            "/api/papers/annotations?path=papers/paper1.pdf",
            body={"items": [{"page": 1, "kind": "highlight", "rects": [[0.0, 0.0, 1.5, 0.1]]}]},
        )
        self.assertEqual(st_bad, 400)

    def test_download_arxiv_skips_duplicate_and_enforces_host_and_size(self) -> None:
        fake_meta = {
            "ok": True,
            "arxiv_id": "2402.03300",
            "url": "https://arxiv.org/abs/2402.03300",
            "title": "DeepSeekMath: Pushing the Limits",
            "authors": ["Zhihong Shao", "Peiyi Wang"],
            "published": "2024-02-05",
            "summary": "We introduce GRPO for mathematical reasoning.",
        }
        fake_pdf = b"%PDF-1.4\nfake-arxiv-pdf-bytes\n%%EOF\n"
        opener_mock = mock.MagicMock()
        opener_mock.open.side_effect = lambda *_a, **_kw: _FakeURLResponse(fake_pdf)

        with (
            mock.patch.object(research_server.urllib.request, "build_opener", return_value=opener_mock),
            mock.patch.object(research_server, "fetch_arxiv_metadata", return_value=fake_meta) as meta_mock,
        ):
            # Disallowed host rejected
            st_host, _, _ = self._req(
                "POST",
                "/api/papers/download_arxiv",
                body={"url": "https://evil.example.com/pdf/2402.03300.pdf"},
            )
            self.assertEqual(st_host, 400)

            # First download fetches PDF and creates .md skeleton
            st1, _, d1 = self._req(
                "POST",
                "/api/papers/download_arxiv",
                body={"url": "https://arxiv.org/abs/2402.03300"},
            )
            self.assertEqual(st1, 200)
            res1 = json.loads(d1)
            self.assertEqual(res1["path"], "papers/2402.03300.pdf")
            self.assertEqual(res1["md_path"], "papers/2402.03300.md")
            self.assertEqual(res1["title"], "DeepSeekMath: Pushing the Limits")
            self.assertEqual(opener_mock.open.call_count, 1)
            self.assertEqual(meta_mock.call_count, 1)

            md_file = self.ws_dir / "papers" / "2402.03300.md"
            self.assertIn("DeepSeekMath: Pushing the Limits", md_file.read_text(encoding="utf-8"))
            self.assertIn("We introduce GRPO", md_file.read_text(encoding="utf-8"))

            # Edit note and call download again -> PDF download skipped, note preserved
            md_file.write_text("# Custom Title\n\nMy private notes.", encoding="utf-8")
            st2, _, d2 = self._req("POST", "/api/papers/download_arxiv", body={"id": "2402.03300"})
            self.assertEqual(st2, 200)
            self.assertEqual(opener_mock.open.call_count, 1)
            self.assertEqual(json.loads(d2)["title"], "Custom Title")
            self.assertIn("My private notes.", md_file.read_text(encoding="utf-8"))

        # Enforce size limit (413)
        big_opener = mock.MagicMock()
        big_opener.open.return_value = _FakeURLResponse(b"X" * 2048)
        with (
            mock.patch.object(research_server, "ARXIV_MAX_BYTES", 1024),
            mock.patch.object(research_server.urllib.request, "build_opener", return_value=big_opener),
        ):
            st_big, _, _ = self._req("POST", "/api/papers/download_arxiv", body={"id": "2501.00001"})
            self.assertEqual(st_big, 413)
            self.assertFalse((self.ws_dir / "papers" / "2501.00001.pdf").exists())

    def test_mcp_list_papers_and_read_paper_notes(self) -> None:
        papers = self.ws_dir / "papers"
        papers.mkdir(parents=True, exist_ok=True)
        (papers / "alpha.pdf").write_bytes(b"%PDF-1.4\nalpha")
        (papers / "alpha.md").write_text("# Alpha Notes\n\nKey takeaway.", encoding="utf-8")
        (papers / "beta.pdf").write_bytes(b"%PDF-1.4\nbeta")

        self._req(
            "PUT",
            "/api/papers/annotations?path=papers/alpha.pdf",
            body={"items": [{"id": "a1", "page": 2, "kind": "highlight", "rects": [[0.1, 0.1, 0.2, 0.05]], "text": "Eq 2"}]},
        )

        with mock.patch.object(epochdesk_mcp, "RESEARCH_URL", self.base_url):
            listed = epochdesk_mcp.call_tool("research_list_papers", {"workspace": "reader_ws"})
            self.assertTrue(listed["ok"])
            self.assertEqual(listed["total"], 2)
            by_name = {p["name"]: p for p in listed["papers"]}
            self.assertTrue(by_name["alpha.pdf"]["has_notes"])
            self.assertEqual(by_name["alpha.pdf"]["annotation_count"], 1)
            self.assertFalse(by_name["beta.pdf"]["has_notes"])
            self.assertEqual(by_name["beta.pdf"]["annotation_count"], 0)

            read_alpha = epochdesk_mcp.call_tool(
                "research_read_paper_notes",
                {"workspace": "reader_ws", "path": "papers/alpha.pdf"},
            )
            self.assertTrue(read_alpha["ok"])
            self.assertTrue(read_alpha["has_notes"])
            self.assertIn("Key takeaway.", read_alpha["notes"])
            self.assertEqual(read_alpha["annotation_count"], 1)
            self.assertEqual(read_alpha["annotations"][0]["text"], "Eq 2")

            read_beta = epochdesk_mcp.call_tool(
                "research_read_paper_notes",
                {"workspace": "reader_ws", "path": "beta.pdf"},
            )
            self.assertTrue(read_beta["ok"])
            self.assertFalse(read_beta["has_notes"])
            self.assertEqual(read_beta["notes"], "")
            self.assertEqual(read_beta["annotations"], [])

            # Verify JSON-RPC tools/list exposes both tools
            rpc = epochdesk_mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
            names = {t["name"] for t in rpc["result"]["tools"]}
            self.assertIn("research_list_papers", names)
            self.assertIn("research_read_paper_notes", names)


class ArxivSummaryTruncationTest(unittest.TestCase):
    @staticmethod
    def _atom(summary: str) -> bytes:
        return (
            '<feed xmlns="http://www.w3.org/2005/Atom"><entry>'
            "<title>Paper</title>"
            f"<summary>{summary}</summary>"
            "<published>2024-02-05T00:00:00Z</published>"
            "<author><name>A. Author</name></author>"
            "</entry></feed>"
        ).encode()

    def _fetch_summary(self, summary: str) -> str:
        with mock.patch.object(
            research_server.urllib.request, "urlopen", return_value=_FakeURLResponse(self._atom(summary))
        ):
            meta = research_server.fetch_arxiv_metadata("2402.03300")
        self.assertTrue(meta["ok"])
        return str(meta["summary"])

    def test_long_summary_is_cut_at_a_word_boundary_with_ellipsis(self) -> None:
        words = [f"word{i:03d}" for i in range(120)]
        full = " ".join(words)
        summary = self._fetch_summary(full)
        self.assertTrue(summary.endswith("…"))
        # 75 words take 599 chars; a 76th would end past 600.
        self.assertEqual(summary[:-1], " ".join(words[:75]))

    def test_short_summary_is_left_untouched(self) -> None:
        self.assertEqual(self._fetch_summary("We introduce GRPO."), "We introduce GRPO.")

    def test_truncate_at_word_edges(self) -> None:
        exact = "a" * 595 + " bcde"
        self.assertEqual(research_server._truncate_at_word(exact, 600), exact)
        self.assertEqual(research_server._truncate_at_word("x" * 700, 600), "x" * 600 + "…")
        self.assertEqual(research_server._truncate_at_word("a" * 600 + " tail", 600), "a" * 600 + "…")

        # Pure CJK (exact limit and over limit)
        cjk_exact = "中" * 600
        self.assertEqual(research_server._truncate_at_word(cjk_exact, 600), cjk_exact)
        self.assertEqual(research_server._truncate_at_word("中" * 700, 600), "中" * 600 + "…")

        # Early space before long CJK or long URL must not collapse to a tiny stub
        early_cjk = "摘要 " + "中" * 700
        self.assertEqual(research_server._truncate_at_word(early_cjk, 600), early_cjk[:600] + "…")
        early_url = "See https://example.com/" + "a" * 700
        self.assertEqual(research_server._truncate_at_word(early_url, 600), early_url[:600] + "…")

        # Leading spaces and newlines/tabs when called directly
        self.assertEqual(research_server._truncate_at_word("   " + "x" * 700, 600), "x" * 600 + "…")
        self.assertEqual(research_server._truncate_at_word("   " + "a" * 600, 600), "a" * 600)
        self.assertEqual(research_server._truncate_at_word("   ", 600), "")
        self.assertEqual(research_server._truncate_at_word("alpha\nbeta\tgamma " + "z" * 20, 12), "alpha beta…")


if __name__ == "__main__":
    unittest.main()
