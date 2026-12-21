"""Tests for repo ID handling in fetch_hf_model_detail_core."""

import ast
import json
import os
import re
import types
import typing
import unittest
from typing import Any

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_PY_PATH = os.path.join(REPO_ROOT, "app.py")


def _load_detail_helpers(requested_urls: list[str]) -> dict[str, Any]:
    with open(APP_PY_PATH, "r", encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=APP_PY_PATH)
    wanted = {"_normalize_hf_repo_and_pattern", "fetch_hf_model_detail_core"}
    selected = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)

    def fake_urlopen(url, timeout=None):
        requested_urls.append(url)
        raise OSError("network disabled in tests")

    fake_urllib = types.SimpleNamespace(
        request=types.SimpleNamespace(
            Request=lambda url, headers=None: url,
            urlopen=fake_urlopen,
        )
    )
    ns = {
        "os": os,
        "re": re,
        "json": json,
        "urllib": fake_urllib,
    }
    ns.update({name: getattr(typing, name) for name in ("Any", "Dict", "List", "Optional", "Tuple")})
    exec(compile(mod, APP_PY_PATH, "exec"), ns)  # noqa: S102 -- runs functions sliced from this repo's app.py
    return ns


class FetchHFModelDetailRepoIdTest(unittest.TestCase):
    def setUp(self):
        self.requested_urls: list[str] = []
        helpers = _load_detail_helpers(self.requested_urls)
        self.normalize = helpers["_normalize_hf_repo_and_pattern"]
        self.fetch = helpers["fetch_hf_model_detail_core"]

    def test_url_input_is_reduced_to_owner_and_name(self):
        result = self.fetch("https://huggingface.co/Qwen/Qwen3-8B/tree/main")

        self.assertFalse(result["ok"])
        self.assertEqual(result["repo_id"], "Qwen/Qwen3-8B")
        self.assertEqual(
            self.requested_urls,
            [
                "https://huggingface.co/api/models/Qwen/Qwen3-8B?blobs=true",
                "https://hf-mirror.com/api/models/Qwen/Qwen3-8B?blobs=true",
            ],
        )

    def test_url_with_query_and_fragment_is_normalized(self):
        for raw in (
            "https://huggingface.co/Qwen/Qwen3-8B?tab=readme",
            "https://huggingface.co/Qwen/Qwen3-8B/tree/main?download=true",
            "https://huggingface.co/Qwen/Qwen3-8B#model-card",
            "https://huggingface.co/Qwen/Qwen3-8B/blob/main/README.md#L10",
        ):
            self.requested_urls.clear()
            with self.subTest(raw=raw):
                result = self.fetch(raw)
                self.assertFalse(result["ok"])
                self.assertEqual(result["repo_id"], "Qwen/Qwen3-8B")
                self.assertEqual(
                    self.requested_urls,
                    [
                        "https://huggingface.co/api/models/Qwen/Qwen3-8B?blobs=true",
                        "https://hf-mirror.com/api/models/Qwen/Qwen3-8B?blobs=true",
                    ],
                )

    def test_blob_url_strips_query_before_extracting_pattern(self):
        repo_id, pattern = self.normalize(
            "https://huggingface.co/Qwen/Qwen3-8B/resolve/main/model.gguf?download=true#top"
        )
        self.assertEqual(repo_id, "Qwen/Qwen3-8B")
        self.assertEqual(pattern, "model.gguf")

    def test_schemeless_hf_hosts_are_normalized(self):
        for raw in (
            "huggingface.co/Qwen/Qwen3-8B",
            "hf.co/Qwen/Qwen3-8B",
            "www.hf-mirror.com/Qwen/Qwen3-8B/tree/main",
        ):
            self.requested_urls.clear()
            with self.subTest(raw=raw):
                result = self.fetch(raw)
                self.assertEqual(result["repo_id"], "Qwen/Qwen3-8B")
                self.assertEqual(
                    self.requested_urls,
                    [
                        "https://huggingface.co/api/models/Qwen/Qwen3-8B?blobs=true",
                        "https://hf-mirror.com/api/models/Qwen/Qwen3-8B?blobs=true",
                    ],
                )

    def test_plain_repo_id_is_used_as_is(self):
        result = self.fetch("  unsloth/Qwen3-8B-GGUF  ")

        self.assertEqual(result["repo_id"], "unsloth/Qwen3-8B-GGUF")

    def test_invalid_inputs_are_rejected_before_any_request(self):
        invalid_inputs = [
            "Qwen3-8B",
            "",
            "   ",
            "https://modelscope.cn/models/Qwen/Qwen3-8B",
            "https://example.com/Qwen/Qwen3-8B",
            "ftp://huggingface.co/Qwen/Qwen3-8B",
            "../../etc/passwd",
            "../Qwen3-8B",
            "Qwen/..",
            "./Qwen3-8B",
            "Qwen/.",
            "Qwen/Qwen3 8B",
            "Qwen/Qwen3%2F..",
        ]
        for raw in invalid_inputs:
            self.requested_urls.clear()
            with self.subTest(raw=raw):
                result = self.fetch(raw)
                self.assertEqual(result, {"ok": False, "error": "Invalid HuggingFace Repo ID"})
                self.assertEqual(self.requested_urls, [])


if __name__ == "__main__":
    unittest.main()
