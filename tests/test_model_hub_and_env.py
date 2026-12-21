"""Unit and regression tests for `model_hub.py`, `ssh_bridge.py`, `colab_bridge.py`, and `app.py`."""

from __future__ import annotations

import ast
import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import model_hub
import ssh_bridge


class ModelHubCoreAndSecurityTests(unittest.TestCase):
    def test_normalize_repo_id_hf_and_modelscope(self):
        self.assertEqual(
            model_hub.normalize_repo_id("https://huggingface.co/Qwen/Qwen3-8B/tree/main"),
            ("Qwen/Qwen3-8B", "huggingface"),
        )
        self.assertEqual(
            model_hub.normalize_repo_id("https://hf-mirror.com/unsloth/Qwen3-8B-GGUF?download=true#top"),
            ("unsloth/Qwen3-8B-GGUF", "huggingface"),
        )
        self.assertEqual(
            model_hub.normalize_repo_id("https://www.modelscope.cn/models/Qwen/Qwen2.5-7B-Instruct/files"),
            ("Qwen/Qwen2.5-7B-Instruct", "modelscope"),
        )
        # Scheme-less modelscope URL with query/fragment must resolve as modelscope
        self.assertEqual(
            model_hub.normalize_repo_id("modelscope.cn/models/Qwen/Qwen2.5-7B-Instruct?tab=files#readme"),
            ("Qwen/Qwen2.5-7B-Instruct", "modelscope"),
        )
        self.assertEqual(
            model_hub.normalize_repo_id("deepseek-ai/DeepSeek-R1", source="modelscope"),
            ("deepseek-ai/DeepSeek-R1", "modelscope"),
        )

    def test_repo_id_injection_and_traversal_rejected(self):
        bad_ids = [
            "Qwen/a}{__import__('os').system('id')",
            "../etc/passwd",
            "Qwen/..",
            "Qwen/.",
            "Qwen/foo..bar",
            "Qwen/repo?cmd=1",
            "Qwen/repo#frag",
            "Qwen/repo with space",
            "Qwen/repo'quote",
            'Qwen/repo"quote',
            "noslash",
            "",
            "https://huggingface.co/Qwen/bad{x}?a=1",
        ]
        for bad in bad_ids:
            clean, _ = model_hub.normalize_repo_id(bad)
            self.assertEqual(clean, "", f"Expected empty clean repo for {bad!r}")
            with self.assertRaises(ValueError, msg=f"Expected ValueError for {bad!r}"):
                model_hub.build_download_shell_script("huggingface", bad, "/tmp/models")

        for dotty in (".", "..", "...", "///", ""):
            slug = model_hub.slugify_repo(dotty)
            self.assertNotIn(slug, ("", ".", ".."))
            self.assertNotIn("..", slug)

        # Ensure py_body binds repo_id via json.dumps rather than raw f-string interpolation
        script, _ = model_hub.build_download_shell_script("huggingface", "Qwen/Qwen3-8B", "/data/models")
        self.assertIn('repo_id = "Qwen/Qwen3-8B"', script)
        self.assertIn('Downloading {repo_id} -> {dest}', script)

    def test_classify_vram_fit_tiers_and_dynamic_target(self):
        self.assertEqual(model_hub.classify_vram_fit(10.0)[0], "great")
        self.assertEqual(model_hub.classify_vram_fit(20.0)[0], "good")
        self.assertEqual(model_hub.classify_vram_fit(35.0)[0], "a100")
        self.assertEqual(model_hub.classify_vram_fit(70.0)[0], "heavy")
        st_g4, zh_g4, en_g4 = model_hub.classify_vram_fit(88.0)
        self.assertEqual(st_g4, "heavy")
        self.assertIn("G4", zh_g4)
        self.assertIn("G4", en_g4)
        self.assertEqual(model_hub.classify_vram_fit(120.0)[0], "too_large")

        # Dynamic 4x4090 (96GB) target
        self.assertEqual(model_hub.classify_vram_fit(40.0, target_vram_gb=96.0)[0], "great")
        self.assertEqual(model_hub.classify_vram_fit(75.0, target_vram_gb=96.0)[0], "good")
        self.assertEqual(model_hub.classify_vram_fit(95.0, target_vram_gb=96.0)[0], "too_large")

    def test_analyze_model_sizing_quant_moe_and_gguf_no_sum(self):
        # MoE 8x7B
        moe = model_hub.analyze_model_sizing({}, "mistralai/Mixtral-8x7B-Instruct-v0.1")
        self.assertEqual(moe["param_count"], 56_000_000_000)
        self.assertEqual(moe["param_label"], "56B")

        # FP8 vs AWQ/INT4 vs BF16 on 32B
        bf16 = model_hub.analyze_model_sizing({}, "Qwen/Qwen3-32B")
        fp8 = model_hub.analyze_model_sizing({}, "Qwen/Qwen3-32B-FP8")
        awq = model_hub.analyze_model_sizing({}, "Qwen/Qwen3-32B-AWQ")
        gptq = model_hub.analyze_model_sizing({}, "Qwen/Qwen3-32B-GPTQ-Int4")
        self.assertGreater(bf16["est_vram_gb"], fp8["est_vram_gb"])
        self.assertGreater(fp8["est_vram_gb"], awq["est_vram_gb"])
        self.assertEqual(awq["est_vram_gb"], gptq["est_vram_gb"])

        # Multi-variant GGUF repo without param count in name should NOT sum all variants
        gguf_entries = [
            ("model-Q2_K.gguf", 3.0),
            ("model-Q4_K_M.gguf", 5.0),
            ("model-Q6_K.gguf", 7.0),
            ("model-Q8_0.gguf", 9.0),
            ("mmproj-F16.gguf", 1.2),
        ]
        rep = model_hub._estimate_gguf_representative_gb(gguf_entries)
        self.assertEqual(rep, 5.0)

    def test_search_and_detail_modelscope_mocked_and_timestamps(self):
        def fake_http_json(url, **kwargs):
            if "dolphin/models" in url:
                return {
                    "Data": {
                        "Model": {
                            "Models": [
                                {
                                    "Path": "Qwen",
                                    "Name": "Qwen2.5-7B-Instruct",
                                    "Tasks": [{"Name": "text-generation"}],
                                    "Tags": ["llm"],
                                    "Stars": 520,
                                    "Downloads": 99999,
                                },
                                {
                                    "Path": "unsloth",
                                    "Name": "Qwen3-8B-GGUF",
                                    "Tasks": [],
                                    "Tags": ["gguf"],
                                    "Stars": 120,
                                    "Downloads": 5000,
                                },
                            ]
                        }
                    }
                }
            if url.endswith("/repo/files?Recursive=True"):
                return {
                    "Data": {
                        "Files": [
                            {"Path": "Qwen3-8B-Q4_K_M.gguf", "Size": int(5.2 * (1024**3))},
                            {"Path": "README.md", "Size": 1024},
                        ]
                    }
                }
            if url.endswith("/models/unsloth/Qwen3-8B-GGUF"):
                return {
                    "Data": {
                        "Path": "unsloth",
                        "Name": "Qwen3-8B-GGUF",
                        "License": "Apache-2.0",
                        "Framework": "GGUF",
                        "Stars": 120,
                        "Downloads": 5000,
                        "LastUpdatedTime": 1700000000000,  # ms epoch timestamp
                        "ReadMeContent": "# Qwen3-8B-GGUF\nFast local weights.",
                    }
                }
            if url.endswith("/models/overflow/HugeTs"):
                return {
                    "Data": {
                        "Path": "overflow",
                        "Name": "HugeTs",
                        "LastUpdatedTime": 10**20,  # out-of-range overflow timestamp
                    }
                }
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(model_hub, "_http_json", side_effect=fake_http_json):
            all_models = model_hub.search_models(source="modelscope", category="all", search_query="Qwen", limit=10)
            self.assertEqual(len(all_models), 2)
            self.assertEqual(all_models[0]["source"], "modelscope")
            self.assertEqual(all_models[0]["repo_id"], "Qwen/Qwen2.5-7B-Instruct")
            self.assertTrue(all_models[1]["is_gguf"])

            detail = model_hub.fetch_model_detail("modelscope", "unsloth/Qwen3-8B-GGUF", target_vram_gb=24.0)
            self.assertTrue(detail["ok"])
            self.assertEqual(detail["source"], "modelscope")
            self.assertEqual(detail["license"], "Apache-2.0")
            self.assertEqual(detail["last_modified"], "2023-11-14")
            self.assertEqual(len(detail["weight_files"]), 1)
            self.assertEqual(detail["weight_files"][0]["filename"], "Qwen3-8B-Q4_K_M.gguf")
            self.assertEqual(detail["weight_files"][0]["fit_status"], "great")

            # Overflowing timestamp must not crash
            overflow_detail = model_hub.fetch_model_detail("modelscope", "overflow/HugeTs")
            self.assertTrue(overflow_detail["ok"])
            self.assertEqual(overflow_detail["last_modified"], "")

    def test_detail_sums_all_weights_and_max_weight_files_zero_returns_all(self):
        files_55 = [{"Path": f"model-{i:05d}-of-00055.safetensors", "Size": 1024**3} for i in range(1, 56)]

        def fake_ms_json(url, **kwargs):
            if url.endswith("/repo/files?Recursive=True"):
                return {"Data": {"Files": files_55}}
            return {"Data": {"Path": "org", "Name": "ShardedModel"}}

        with patch.object(model_hub, "_http_json", side_effect=fake_ms_json):
            capped = model_hub.fetch_modelscope_model_detail("org/ShardedModel", max_weight_files=40)
            self.assertEqual(len(capped["weight_files"]), 40)
            self.assertAlmostEqual(capped["used_storage_gb"], 55.0, places=1)

            uncapped = model_hub.fetch_modelscope_model_detail("org/ShardedModel", max_weight_files=0)
            self.assertEqual(len(uncapped["weight_files"]), 55)
            self.assertAlmostEqual(uncapped["used_storage_gb"], 55.0, places=1)

        siblings_55 = [{"rfilename": f"model-{i:05d}-of-00055.safetensors", "size": 1024**3} for i in range(1, 56)]
        with (
            patch.object(model_hub, "_http_json", return_value={"id": "org/ShardedHF", "siblings": siblings_55}),
            patch.object(model_hub, "_http_text", return_value=""),
        ):
            hf_capped = model_hub.fetch_huggingface_model_detail("org/ShardedHF", max_weight_files=40)
            self.assertEqual(len(hf_capped["weight_files"]), 40)
            # Fallback storage uses all 55 GB, not just first 40 GB
            self.assertGreater(hf_capped["est_vram_gb"], 60.0)

            hf_all = model_hub.fetch_huggingface_model_detail("org/ShardedHF", max_weight_files=0)
            self.assertEqual(len(hf_all["weight_files"]), 55)

    def test_hf_endpoint_ssrf_validation_and_mirror_token_isolation(self):
        for bad_ep in (
            "http://hf-mirror.com",
            "https://localhost",
            "https://127.0.0.1",
            "https://127.1.2.3:8443",
            "https://[::1]",
            "https://169.254.169.254/latest",
            "https://0.0.0.0",
            "https://metadata.google.internal",
            "https://user:pass@hf-mirror.com",
            "https://hf-mirror.com?x=1",
        ):
            with self.assertRaises(ValueError, msg=f"Expected SSRF rejection for {bad_ep!r}"):
                model_hub.validate_hf_endpoint(bad_ep)

        self.assertEqual(model_hub.validate_hf_endpoint("https://hf-mirror.com/"), "https://hf-mirror.com")

        # Fallback from huggingface.co -> hf-mirror.com MUST NOT send Authorization header
        seen_calls: list[tuple[str, dict]] = []

        def fake_json_fallback(url, **kwargs):
            seen_calls.append((url, dict(kwargs.get("headers") or {})))
            if url.startswith("https://huggingface.co"):
                raise urllib.error.URLError("network unreachable")
            return {"id": "Qwen/Qwen3-8B", "siblings": []}

        readme_calls: list[tuple[str, dict]] = []

        def fake_text(url, **kwargs):
            readme_calls.append((url, dict(kwargs.get("headers") or {})))
            return "# Readme"

        with (
            patch.dict(os.environ, {"HF_ENDPOINT": ""}, clear=False),
            patch.object(model_hub, "_http_json", side_effect=fake_json_fallback),
            patch.object(model_hub, "_http_text", side_effect=fake_text),
        ):
            res = model_hub.fetch_huggingface_model_detail("Qwen/Qwen3-8B", token="hf_top_secret")
            self.assertTrue(res["ok"])

        self.assertEqual(len(seen_calls), 2)
        self.assertIn("Authorization", seen_calls[0][1])
        self.assertTrue(seen_calls[1][0].startswith("https://hf-mirror.com"))
        self.assertNotIn("Authorization", seen_calls[1][1])
        self.assertEqual(len(readme_calls), 1)
        self.assertNotIn("Authorization", readme_calls[0][1])

        # HTTP 401/403/404 MUST NOT blindly retry hf-mirror.com
        for status_code in (401, 403, 404):
            attempted_hosts: list[str] = []

            def fake_http_err(url, _code=status_code, _hosts=attempted_hosts, **kwargs):
                _hosts.append(url)
                raise urllib.error.HTTPError(url, _code, "err", {}, None)

            with (
                patch.dict(os.environ, {"HF_ENDPOINT": ""}, clear=False),
                patch.object(model_hub, "_http_json", side_effect=fake_http_err),
            ):
                res = model_hub.fetch_huggingface_model_detail("meta-llama/Llama-3-8B", token="")
            self.assertFalse(res["ok"])
            self.assertEqual(len(attempted_hosts), 1)
            self.assertIn(str(status_code), res["error"])

    def test_env_probe_local_inline_and_dedup_extras(self):
        local = model_hub.collect_local_env_info(
            extra_packages=["definitely-not-installed-xyz", "DEFINITELY-NOT-INSTALLED-XYZ"], backend="local"
        )
        self.assertTrue(local["ok"])
        self.assertTrue(local["python_version"])
        self.assertEqual(len(local["custom_libs"]), 1)
        self.assertEqual(local["custom_libs"][0]["version"], "not installed")

        snippet = model_hub.build_remote_env_probe_python(
            extra_packages=["definitely-not-installed-xyz", "Definitely-Not-Installed-XYZ"],
            backend="ssh",
            host="unit-test-host",
        )
        proc = subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True, check=True)
        parsed = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["backend"], "ssh")
        self.assertEqual(parsed["host"], "unit-test-host")
        self.assertEqual(len(parsed["custom_libs"]), 1)

    def test_download_script_hf_transfer_v1_compat_and_token_file_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            tok_path = os.path.join(td, "tok_secret")
            Path(tok_path).write_text("hf_real_secret_42\n", encoding="utf-8")
            os.chmod(tok_path, 0o600)

            script, dest = model_hub.build_download_shell_script(
                "huggingface",
                "unsloth/Qwen3-8B-GGUF",
                td,
                include_pattern="*Q4_K_M*.gguf",
                token="hf_SHOULD_BE_IGNORED",
                token_file=tok_path,
                hf_endpoint="https://hf-mirror.com",
            )
            self.assertEqual(dest, f"{td}/unsloth__Qwen3-8B-GGUF")
            self.assertIn("HF_ENDPOINT=https://hf-mirror.com", script)
            self.assertNotIn("export HF_HUB_ENABLE_HF_TRANSFER=1", script)
            self.assertNotIn("hf_SHOULD_BE_IGNORED", script)
            self.assertNotIn("export HF_TOKEN=", script)
            self.assertIn("trap ", script)
            self.assertIn("find_spec(\"hf_transfer\")", script)

            # Execute generated py_body against a fake huggingface_hub >= 1.0 (no resume_download param)
            fake_pkg_dir = os.path.join(td, "fake_site")
            os.makedirs(fake_pkg_dir, exist_ok=True)
            capture_json = os.path.join(td, "captured.json")
            Path(fake_pkg_dir, "huggingface_hub.py").write_text(
                "import json, os\n"
                "def snapshot_download(repo_id, local_dir, allow_patterns=None, revision=None, token=None):\n"
                f"    with open({capture_json!r}, 'w', encoding='utf-8') as f:\n"
                "        json.dump({'repo_id': repo_id, 'local_dir': local_dir, 'allow_patterns': allow_patterns, "
                "'token': token, 'hf_transfer': os.environ.get('HF_HUB_ENABLE_HF_TRANSFER', '')}, f)\n"
                "    return local_dir\n",
                encoding="utf-8",
            )
            env = dict(os.environ)
            env.pop("HF_HUB_ENABLE_HF_TRANSFER", None)
            env.pop("HF_TOKEN", None)
            env["PYTHONPATH"] = fake_pkg_dir
            # Run script with current python executable via sh -c (substitute python3 with sys.executable)
            run_script = script.replace("python3 -c ", f"{shlex.quote(sys.executable)} -c ")
            proc = subprocess.run(["bash", "-c", run_script], env=env, capture_output=True, text=True, check=True)
            self.assertIn("[EpochDesk][DONE]", proc.stdout)
            # Token file must have been unlinked immediately
            self.assertFalse(os.path.exists(tok_path))
            captured = json.loads(Path(capture_json).read_text(encoding="utf-8"))
            self.assertEqual(captured["repo_id"], "unsloth/Qwen3-8B-GGUF")
            self.assertEqual(captured["token"], "hf_real_secret_42")
            self.assertEqual(captured["hf_transfer"], "")

    def test_build_five_serve_engines_tilde_extra_args_ollama_and_gguf_finder(self):
        # Tilde expansion & extra_args injection safety
        vllm_cmd = model_hub.build_serve_shell_script(
            "vllm", "~/models/qwen", 8000, tensor_parallel=2, extra_args="--max-model-len 32768; $(id)"
        )
        self.assertIn('vllm serve "$HOME"/models/qwen', vllm_cmd)
        self.assertIn("--tensor-parallel-size 2", vllm_cmd)
        self.assertIn("'32768;' '$(id)'", vllm_cmd)
        with self.assertRaises(ValueError):
            model_hub.build_serve_shell_script("vllm", "/data/qwen", 8000, extra_args='--foo "unclosed')

        # llama.cpp explicit file & auto-GGUF finder
        llama_cmd = model_hub.build_serve_shell_script("llamacpp", "~/qwen-gguf", 8080, gguf_file="q4.gguf")
        self.assertIn('llama-server -m "$HOME"/qwen-gguf/q4.gguf', llama_cmd)

        with tempfile.TemporaryDirectory() as td:
            for fn in ("mmproj-F16.gguf", "imatrix.gguf", "m-00002-of-00003.gguf", "m-00001-of-00003.gguf", "z.gguf"):
                Path(td, fn).write_text("", encoding="utf-8")
            auto_cmd = model_hub.build_serve_shell_script("llamacpp", td, 8080)
            probe = auto_cmd.split("; test -n")[0] + '; printf "%s" "$GGUF"'
            picked = subprocess.check_output(["bash", "-c", probe], text=True)
            self.assertTrue(picked.endswith("m-00001-of-00003.gguf"), picked)

        # sglang tilde expansion
        sglang_cmd = model_hub.build_serve_shell_script("sglang", "~/qwen", 30000, tensor_parallel=4)
        self.assertIn('--model-path "$HOME"/qwen', sglang_cmd)
        self.assertIn("--tp 4", sglang_cmd)

        # ollama: no subshell parens, mktemp, readiness loop, trailing slash stripped, wait $OLLAMA_PID
        ollama_cmd = model_hub.build_serve_shell_script("ollama", "~/models/Qwen3-8B-GGUF/", 11434, gguf_file="q4.gguf")
        self.assertNotIn("(ollama serve", ollama_cmd)
        self.assertIn('OLLAMA_PID=$!', ollama_cmd)
        self.assertIn("mktemp", ollama_cmd)
        self.assertIn("ollama list", ollama_cmd)
        self.assertIn('wait "$OLLAMA_PID"', ollama_cmd)
        self.assertIn("ollama create qwen3-8b-gguf", ollama_cmd)
        self.assertIn('"$HOME"/models/Qwen3-8B-GGUF/q4.gguf', ollama_cmd)
        subprocess.run(["bash", "-n", "-c", ollama_cmd], check=True)

        # Execute Ollama + GGUF script with a fake ollama binary to verify $MODELFILE scoping and cleanup
        with tempfile.TemporaryDirectory() as fake_home:
            bin_dir = Path(fake_home, "bin")
            bin_dir.mkdir()
            record_file = Path(fake_home, "modelfile_captured.txt")
            fake_ollama = bin_dir / "ollama"
            fake_ollama.write_text(
                "#!/usr/bin/env bash\n"
                'case "$1" in\n'
                '  serve) sleep 0.6 ;;\n'
                '  list) exit 0 ;;\n'
                '  create) cat "$4" > ' + shlex.quote(str(record_file)) + ' ;;\n'
                'esac\n',
                encoding="utf-8",
            )
            fake_ollama.chmod(0o755)
            env = dict(os.environ)
            env["HOME"] = fake_home
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
            proc = subprocess.run(["bash", "-c", ollama_cmd], env=env, capture_output=True, text=True, check=True)
            self.assertIn("[EpochDesk] Ollama model ready: qwen3-8b-gguf", proc.stdout)
            captured_mf = record_file.read_text(encoding="utf-8").strip()
            self.assertEqual(captured_mf, f"FROM {fake_home}/models/Qwen3-8B-GGUF/q4.gguf")
            # Modelfile temp file must be cleaned up by EXIT trap
            leftover = list(Path(fake_home, ".cache", "epochdesk").glob("Modelfile_*"))
            self.assertEqual(leftover, [])

        # comfyui tilde expansion
        comfy_cmd = model_hub.build_serve_shell_script("comfyui", "~/models/wan", 8188, comfy_dir="~/ComfyUI")
        self.assertIn('cd "$HOME"/ComfyUI', comfy_cmd)
        self.assertIn('ln -sfn "$HOME"/models/wan', comfy_cmd)

        with self.assertRaises(ValueError):
            model_hub.build_serve_shell_script("unknown_engine", "/data/m", 9000)


class SSHBridgeSecurityAndContractTests(unittest.TestCase):
    def test_remote_exec_script_tilde_conda_no_subshell_and_tmux_validation(self):
        script = ssh_bridge.build_remote_exec_script(
            "python3 train.py",
            cwd="~/projects/my exp",
            conda_env="torch26",
            cuda_devices="0,1",
            tmux_session="run_01",
        )
        self.assertIn('cd "$HOME"/', script)
        self.assertNotIn("(source ~/miniconda3", script)
        self.assertIn("{ for _c in", script)
        self.assertIn("conda activate torch26", script)
        subprocess.run(["bash", "-n", "-c", script], check=True)

        for bad_sess in ("bad;id", "bad'quote", "has space", "bad.dot", "a" * 65):
            with self.assertRaises(ValueError):
                ssh_bridge.build_remote_exec_script("echo hi", tmux_session=bad_sess)

        # Compound command with ';' must NOT run when cd fails
        fail_script = ssh_bridge.build_remote_exec_script(
            "export OLLAMA_HOST='127.0.0.1:19999'; echo SHOULD_NOT_RUN",
            cwd="/nonexistent_epochdesk_dir_xyz_99999",
        )
        res = subprocess.run(["bash", "-c", fail_script], check=False, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("SHOULD_NOT_RUN", res.stdout)

    def test_ssh_bridge_download_token_via_stdin_and_hash_collision_avoidance(self):
        exec_calls: list[tuple[str, str, dict]] = []
        subproc_calls: list[tuple[list[str], str]] = []

        def fake_exec_remote(alias, command, **kwargs):
            exec_calls.append((alias, command, kwargs))
            return {"ok": True, "stdout": "Started tmux session", "stderr": ""}

        def fake_subproc_run(cmd, **kwargs):
            subproc_calls.append((list(cmd), str(kwargs.get("input") or "")))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with (
            patch.dict(os.environ, {"EPOCHDESK_HUB_TOKEN": "hf_ultra_secret_token"}, clear=False),
            patch.object(ssh_bridge, "exec_remote", side_effect=fake_exec_remote),
            patch.object(ssh_bridge.subprocess, "run", side_effect=fake_subproc_run),
        ):
            res_a = ssh_bridge.download_model_remote(
                "lab-a100", source="huggingface", repo_id="orgA/SharedModel", dest_dir="/data/models"
            )
            res_b = ssh_bridge.download_model_remote(
                "lab-a100", source="huggingface", repo_id="orgB/SharedModel", dest_dir="/data/models"
            )

        self.assertTrue(res_a["ok"])
        self.assertTrue(res_b["ok"])
        self.assertNotEqual(res_a["tmux_session"], res_b["tmux_session"])
        self.assertTrue(res_a["tmux_session"].startswith("ed_dl_SharedModel_"))

        # Secret must ONLY appear in stdin of ssh bash -s upload, NEVER in argv or exec_remote commands
        self.assertEqual(len(subproc_calls), 2)
        for cmd_argv, stdin_data in subproc_calls:
            self.assertNotIn("hf_ultra_secret_token", " ".join(cmd_argv))
            self.assertIn("bash -s", cmd_argv)
            self.assertIn("umask 077", stdin_data)
            self.assertIn("chmod 600", stdin_data)
            self.assertIn("hf_ultra_secret_token", stdin_data)
        for _, cmd_str, _ in exec_calls:
            self.assertNotIn("hf_ultra_secret_token", cmd_str)

        # Invalid tmux_session rejected before touching remote host
        bad = ssh_bridge.download_model_remote(
            "lab-a100", source="huggingface", repo_id="orgA/Model", tmux_session="bad;rm"
        )
        self.assertFalse(bad["ok"])

    def test_ssh_bridge_serve_validation_forward_error_early_exit_and_use_defaults(self):
        # Validation failures
        self.assertFalse(
            ssh_bridge.serve_model_remote("lab", engine="vllm", model_path="", remote_port=8000)["ok"]
        )
        self.assertFalse(
            ssh_bridge.serve_model_remote("lab", engine="vllm", model_path="/m", remote_port=0)["ok"]
        )
        self.assertFalse(
            ssh_bridge.serve_model_remote("lab", engine="vllm", model_path="/m", remote_port=70000)["ok"]
        )
        self.assertFalse(
            ssh_bridge.serve_model_remote("lab", engine="vllm", model_path="/m", remote_port=8000, local_port=70000)["ok"]
        )
        self.assertFalse(
            ssh_bridge.serve_model_remote("lab", engine="vllm", model_path="/m", remote_port=8000, tmux_session="bad;x")["ok"]
        )

        # auto_forward=False -> empty local_url, forward_id, forward_error
        exec_calls: list[tuple[str, dict]] = []

        def fake_exec_ok(alias, command, **kwargs):
            exec_calls.append((command, kwargs))
            return {"ok": True, "stdout": "ok", "stderr": ""}

        with patch.object(ssh_bridge, "exec_remote", side_effect=fake_exec_ok):
            res_nofwd = ssh_bridge.serve_model_remote(
                "lab", engine="vllm", model_path="/data/qwen", remote_port=8000, auto_forward=False
            )
        self.assertTrue(res_nofwd["ok"])
        self.assertEqual(res_nofwd["local_url"], "")
        self.assertEqual(res_nofwd["forward_id"], "")
        self.assertEqual(res_nofwd["forward_error"], "")
        # Verify exact -t =<sess> in kill-session & has-session with use_defaults=False
        self.assertTrue(any("kill-session -t '=ed_srv_vllm_8000'" in c or "kill-session -t =ed_srv_vllm_8000" in c for c, _ in exec_calls))
        self.assertTrue(any("has-session -t '=ed_srv_vllm_8000'" in c or "has-session -t =ed_srv_vllm_8000" in c for c, _ in exec_calls))
        for cmd_str, kw in exec_calls:
            if "kill-session" in cmd_str or "has-session" in cmd_str:
                self.assertIs(kw.get("use_defaults"), False)

        # start_forward failure -> local_url == "" and forward_error populated (NEVER fake URL)
        with (
            patch.object(ssh_bridge, "exec_remote", side_effect=fake_exec_ok),
            patch.object(ssh_bridge, "start_forward", return_value={"ok": False, "error": "address already in use"}),
        ):
            res_fwdfail = ssh_bridge.serve_model_remote(
                "lab", engine="vllm", model_path="/data/qwen", remote_port=8000, local_port=18000, auto_forward=True
            )
        self.assertTrue(res_fwdfail["ok"])
        self.assertEqual(res_fwdfail["local_url"], "")
        self.assertEqual(res_fwdfail["forward_id"], "")
        self.assertEqual(res_fwdfail["forward_error"], "address already in use")

        # Process immediately exits (has-session fails) -> ok=False
        def fake_exec_early_exit(alias, command, **kwargs):
            if "has-session" in command:
                return {"ok": False, "stdout": "", "stderr": "can't find session"}
            return {"ok": True, "stdout": "", "stderr": ""}

        with patch.object(ssh_bridge, "exec_remote", side_effect=fake_exec_early_exit):
            res_dead = ssh_bridge.serve_model_remote(
                "lab", engine="vllm", model_path="/data/qwen", remote_port=8000, auto_forward=True
            )
        self.assertFalse(res_dead["ok"])
        self.assertEqual(res_dead["local_url"], "")

    def test_ssh_bridge_use_defaults_false_list_models_parse_error_and_save_host(self):
        seen_kwargs: list[dict] = []

        def fake_exec(alias, command, **kwargs):
            seen_kwargs.append({"command": command, **kwargs})
            if "os.walk(full)" in command:
                return {"ok": True, "stdout": "not-json-banner-only\n", "stderr": ""}
            return {"ok": True, "stdout": "pane line", "stderr": ""}

        with patch.object(ssh_bridge, "exec_remote", side_effect=fake_exec):
            lst = ssh_bridge.list_local_models_remote("lab", dest_dir="/data/models")
            tail = ssh_bridge.tmux_tail("lab", "sess1")
            stop = ssh_bridge.stop_serve_remote("lab", tmux_session="ed_srv_vllm_8000")
            bad_stop = ssh_bridge.stop_serve_remote("lab", tmux_session="bad;rm")

        self.assertFalse(lst["ok"])
        self.assertIn("parse", lst["error"].lower())
        self.assertTrue(tail["ok"])
        self.assertTrue(stop["ok"])
        self.assertFalse(bad_stop["ok"])
        for call in seen_kwargs:
            self.assertIs(call.get("use_defaults"), False)
            if "os.walk(full)" in call["command"]:
                py_code = shlex.split(call["command"])[2]
                self.assertIn("dirs[:] = [d for d in dirs if not d.startswith('.')]", py_code)

        # Verify py_scan genuinely prunes hidden directories like .cache/.huggingface
        with tempfile.TemporaryDirectory() as td:
            model_dir = Path(td) / "Qwen__Qwen3-8B"
            (model_dir / ".cache").mkdir(parents=True)
            (model_dir / ".cache" / "hidden.gguf").write_bytes(b"x" * 1024)
            (model_dir / "real.gguf").write_bytes(b"y" * 2048)
            captured_py: list[str] = []

            def capture_scan(alias, command, **kwargs):
                captured_py.append(shlex.split(command)[2])
                proc = subprocess.run([sys.executable, "-c", captured_py[-1]], capture_output=True, text=True, check=True)
                return {"ok": True, "stdout": proc.stdout, "stderr": proc.stderr}

            with patch.object(ssh_bridge, "exec_remote", side_effect=capture_scan):
                live_lst = ssh_bridge.list_local_models_remote("lab", dest_dir=td)
            self.assertTrue(live_lst["ok"])
            self.assertEqual(len(live_lst["models"]), 1)
            self.assertEqual(live_lst["models"][0]["gguf_files"], ["real.gguf"])
            self.assertEqual(live_lst["models"][0]["file_count"], 1)

        # _cmd_save_host must reject non-dict JSON payloads cleanly
        for bad_json in ("[]", '"hello"', "123", "{not-json"):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = ssh_bridge._cmd_save_host(SimpleNamespace(json=bad_json))
            self.assertEqual(rc, 1)
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])


class ColabBridgeAndAppContractTests(unittest.TestCase):
    def test_colab_download_code_canonical_paths_token_safety_and_timeout(self):
        # Import colab_bridge only if its optional deps are present; otherwise parse via AST fallback
        try:
            import colab_bridge
        except ImportError:
            self.skipTest("colab_bridge dependencies not installed in this Python interpreter")

        code, primary, fallback = colab_bridge._build_colab_model_download_code(
            model_hub,
            "huggingface",
            "Qwen/Qwen3-8B",
            token="hf_colab_secret_xyz",
            timeout=120,
        )
        self.assertEqual(primary, "/content/drive/MyDrive/EpochDesk_Models/Qwen/Qwen3-8B")
        self.assertEqual(fallback, "/content/EpochDesk_Models/Qwen/Qwen3-8B")
        self.assertIn("st_dev != os.stat('/content').st_dev", code)
        self.assertIn("subprocess.TimeoutExpired", code)
        self.assertIn("0o600", code)
        self.assertIn("os.unlink(_tok_file)", code)
        # Ensure the embedded shell commands do NOT contain the plaintext token
        tree = ast.parse(code)
        shell_assigns = [
            node for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "_shell" for t in node.targets)
        ]
        self.assertEqual(len(shell_assigns), 1)
        shell_src = ast.unparse(shell_assigns[0])
        self.assertNotIn("hf_colab_secret_xyz", shell_src)

        # Execute wrapped_code with mocked subprocess.run raising TimeoutExpired -> structured JSON & token file unlinked
        with tempfile.TemporaryDirectory() as fake_home:
            def fake_timeout(*args, **kwargs):
                raise subprocess.TimeoutExpired(cmd="dl", timeout=120, output="partial out", stderr="partial err")

            buf_timeout = io.StringIO()
            with (
                patch.dict(os.environ, {"HOME": fake_home}, clear=False),
                patch.object(subprocess, "run", side_effect=fake_timeout),
                contextlib.redirect_stdout(buf_timeout),
            ):
                exec(compile(code, "<colab_dl_test>", "exec"), {})  # noqa: S102
            dl_line = next(
                ln for ln in buf_timeout.getvalue().splitlines() if ln.startswith("__EPOCHDESK_DL_JSON__")
            )
            dl_res = json.loads(dl_line[len("__EPOCHDESK_DL_JSON__"):])
            self.assertFalse(dl_res["ok"])
            self.assertEqual(dl_res["exit_code"], 124)
            self.assertIn("timed out", dl_res["error"].lower())
            cache_dir = Path(fake_home) / ".cache" / "epochdesk"
            if cache_dir.exists():
                self.assertEqual(list(cache_dir.iterdir()), [])

        # Verify cmd_model_download reads EPOCHDESK_HUB_TOKEN, uses store_history=False, and surfaces error tracebacks
        captured_exec: dict = {}

        class FakeKC:
            def execute(self, code_str, **kwargs):
                captured_exec["code"] = code_str
                captured_exec["kwargs"] = kwargs
                return {
                    "status": "error",
                    "outputs": [
                        {
                            "output_type": "error",
                            "ename": "RuntimeError",
                            "evalue": "disk full",
                            "traceback": ["RuntimeError: disk full"],
                        }
                    ],
                }

        class FakeRuntime:
            def __init__(self, *args, **kwargs):
                captured_exec["history"] = kwargs.get("history")
                self.kernel_client = FakeKC()

            def stop(self):
                pass

        fake_session = SimpleNamespace(
            url="https://colab.example",
            token="rt_tok",
            name="s1",
            kernel_id="k1",
            session_id="sid1",
            accelerator="L4",
        )
        buf = io.StringIO()
        with (
            patch.dict(os.environ, {"EPOCHDESK_HUB_TOKEN": "hf_env_secret_777"}, clear=False),
            patch.object(colab_bridge, "_get_active_session_or_raise", return_value=fake_session),
            patch.object(colab_bridge, "ColabRuntime", FakeRuntime),
            contextlib.redirect_stdout(buf),
        ):
            colab_bridge.cmd_model_download("huggingface", "Qwen/Qwen3-8B")

        out_json = json.loads(buf.getvalue().strip())
        self.assertFalse(out_json["ok"])
        self.assertIn("disk full", out_json["error"])
        self.assertIsNone(captured_exec["history"])
        self.assertIs(captured_exec["kwargs"].get("store_history"), False)

        # cmd_env should skip invalid JSON lines without crashing
        class FakeEnvRuntime:
            def __init__(self, *args, **kwargs):
                pass

            def execute_code(self, *args, **kwargs):
                return [{"text": "{not valid json}\n{\"python_version\": \"3.12.0\"}\n"}]

            def stop(self):
                pass

        buf_env = io.StringIO()
        with (
            patch.object(colab_bridge, "_get_active_session_or_raise", return_value=fake_session),
            patch.object(colab_bridge, "ColabRuntime", FakeEnvRuntime),
            contextlib.redirect_stdout(buf_env),
        ):
            colab_bridge.cmd_env()
        env_json = json.loads(buf_env.getvalue().strip())
        self.assertTrue(env_json["ok"])
        self.assertEqual(env_json["python_version"], "3.12.0")

    def test_app_py_static_security_and_contract_checks(self):
        app_src = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        # Never mutate process-global os.environ["HF_ENDPOINT"]
        self.assertNotIn('os.environ["HF_ENDPOINT"] =', app_src)
        # X-Hub-Token header used for model_hub search/detail
        self.assertIn('request.headers.get("X-Hub-Token", "")', app_src)
        # _ENV_INFO_LOCK and PackageNotFoundError guard in /minimax_api/env_info
        self.assertIn("_ENV_INFO_LOCK = threading.Lock()", app_src)
        self.assertIn("importlib.metadata.PackageNotFoundError", app_src)
        # ModelScope source persisted and forwarded in select_model & load_model
        self.assertIn('"source": str(item.get("source") or "huggingface")', app_src)
        self.assertIn('"source": str(spec.get("source") or "huggingface")', app_src)
        self.assertIn("max_weight_files=0", app_src)
        # Secondary slugify fallback in _get_model_dirs & _find_existing_model_file
        self.assertIn("_repo_slug_subpath", app_src)
        self.assertIn("/content/EpochDesk_Models", app_src)


if __name__ == "__main__":
    unittest.main()
