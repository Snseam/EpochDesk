"""Unit tests for `model_hub.py` and the new env/model-hub commands in `ssh_bridge.py`."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import model_hub
import ssh_bridge


def test_normalize_repo_id_hf_and_modelscope():
    assert model_hub.normalize_repo_id("https://huggingface.co/Qwen/Qwen3-8B/tree/main") == (
        "Qwen/Qwen3-8B",
        "huggingface",
    )
    assert model_hub.normalize_repo_id("https://hf-mirror.com/unsloth/Qwen3-8B-GGUF") == (
        "unsloth/Qwen3-8B-GGUF",
        "huggingface",
    )
    assert model_hub.normalize_repo_id("https://www.modelscope.cn/models/Qwen/Qwen2.5-7B-Instruct/files") == (
        "Qwen/Qwen2.5-7B-Instruct",
        "modelscope",
    )
    assert model_hub.normalize_repo_id("deepseek-ai/DeepSeek-R1", source="modelscope") == (
        "deepseek-ai/DeepSeek-R1",
        "modelscope",
    )


def test_classify_vram_fit_tiers_and_dynamic_target():
    assert model_hub.classify_vram_fit(10.0)[0] == "great"
    assert model_hub.classify_vram_fit(20.0)[0] == "good"
    assert model_hub.classify_vram_fit(35.0)[0] == "a100"
    assert model_hub.classify_vram_fit(70.0)[0] == "heavy"
    st_g4, zh_g4, en_g4 = model_hub.classify_vram_fit(88.0)
    assert st_g4 == "heavy"
    assert "G4" in zh_g4 and "G4" in en_g4
    assert model_hub.classify_vram_fit(120.0)[0] == "too_large"

    # Dynamic 4x4090 (96GB) target
    assert model_hub.classify_vram_fit(40.0, target_vram_gb=96.0)[0] == "great"
    assert model_hub.classify_vram_fit(75.0, target_vram_gb=96.0)[0] == "good"
    assert model_hub.classify_vram_fit(95.0, target_vram_gb=96.0)[0] == "too_large"


def test_search_and_detail_modelscope_mocked(monkeypatch):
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
                    "ReadMeContent": "# Qwen3-8B-GGUF\nFast local weights.",
                }
            }
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(model_hub, "_http_json", fake_http_json)

    all_models = model_hub.search_models(source="modelscope", category="all", search_query="Qwen", limit=10)
    assert len(all_models) == 2
    assert all_models[0]["source"] == "modelscope"
    assert all_models[0]["repo_id"] == "Qwen/Qwen2.5-7B-Instruct"
    assert all_models[1]["is_gguf"] is True

    detail = model_hub.fetch_model_detail("modelscope", "unsloth/Qwen3-8B-GGUF", target_vram_gb=24.0)
    assert detail["ok"] is True
    assert detail["source"] == "modelscope"
    assert detail["license"] == "Apache-2.0"
    assert len(detail["weight_files"]) == 1
    assert detail["weight_files"][0]["filename"] == "Qwen3-8B-Q4_K_M.gguf"
    assert detail["weight_files"][0]["fit_status"] == "great"


def test_env_probe_local_and_inline_script_execution():
    local = model_hub.collect_local_env_info(extra_packages=["pytest", "definitely-not-installed-xyz"], backend="local")
    assert local["ok"] is True
    assert local["python_version"]
    custom_map = {item["name"]: item["version"] for item in local["custom_libs"]}
    assert custom_map["definitely-not-installed-xyz"] == "not installed"

    snippet = model_hub.build_remote_env_probe_python(
        extra_packages=["definitely-not-installed-xyz"], backend="ssh", host="unit-test-host"
    )
    proc = subprocess.run([sys.executable, "-c", snippet], capture_output=True, text=True, check=True)
    parsed = json.loads(proc.stdout.strip().splitlines()[-1])
    assert parsed["ok"] is True
    assert parsed["backend"] == "ssh"
    assert parsed["host"] == "unit-test-host"
    assert parsed["python_version"]


def test_build_download_and_five_serve_engines():
    hf_script, hf_dest = model_hub.build_download_shell_script(
        "huggingface",
        "unsloth/Qwen3-8B-GGUF",
        "/root/autodl-tmp/models",
        include_pattern="*Q4_K_M*.gguf",
        token="hf_secret_123",
        hf_endpoint="https://hf-mirror.com",
    )
    assert hf_dest == "/root/autodl-tmp/models/unsloth__Qwen3-8B-GGUF"
    assert "HF_ENDPOINT=https://hf-mirror.com" in hf_script
    assert "HF_HUB_ENABLE_HF_TRANSFER=1" in hf_script
    assert "snapshot_download" in hf_script

    ms_script, ms_dest = model_hub.build_download_shell_script(
        "modelscope",
        "Qwen/Qwen2.5-7B-Instruct",
        "~/EpochDesk_Models",
        token="ms_tok_abc",
    )
    assert ms_dest == "~/EpochDesk_Models/Qwen__Qwen2.5-7B-Instruct"
    assert "MODELSCOPE_API_TOKEN=ms_tok_abc" in ms_script
    assert "modelscope.hub.snapshot_download" in ms_script

    # All 5 serving engines
    vllm_cmd = model_hub.build_serve_shell_script("vllm", "/data/qwen", 8000, tensor_parallel=2, extra_args="--max-model-len 32768")
    assert "vllm serve /data/qwen" in vllm_cmd and "--tensor-parallel-size 2" in vllm_cmd and "--max-model-len 32768" in vllm_cmd

    llama_cmd = model_hub.build_serve_shell_script("llamacpp", "/data/qwen-gguf", 8080, gguf_file="q4.gguf")
    assert "llama-server -m /data/qwen-gguf/q4.gguf" in llama_cmd and "--port 8080" in llama_cmd

    sglang_cmd = model_hub.build_serve_shell_script("sglang", "/data/qwen", 30000, tensor_parallel=4)
    assert "sglang.launch_server" in sglang_cmd and "--tp 4" in sglang_cmd

    ollama_cmd = model_hub.build_serve_shell_script("ollama", "/data/qwen-gguf", 11434, gguf_file="q4.gguf")
    assert "ollama create" in ollama_cmd and "OLLAMA_HOST" in ollama_cmd

    comfy_cmd = model_hub.build_serve_shell_script("comfyui", "/data/wan", 8188, comfy_dir="~/ComfyUI")
    assert "python3 main.py --listen 127.0.0.1 --port 8188" in comfy_cmd

    with pytest.raises(ValueError):
        model_hub.build_serve_shell_script("unknown_engine", "/data/m", 9000)


def test_ssh_bridge_env_download_serve_and_quoting(monkeypatch):
    calls = []

    def fake_exec_remote(alias, command, **kwargs):
        calls.append((alias, command, kwargs))
        if "importlib.metadata" in command:
            return {
                "ok": True,
                "stdout": json.dumps({"ok": True, "python_version": "3.12.3", "cuda_driver": "12.6", "core_libs": []}),
                "stderr": "",
            }
        if "os.walk(full)" in command:
            return {
                "ok": True,
                "stdout": json.dumps(
                    {
                        "ok": True,
                        "base_dir": "/root/autodl-tmp/models",
                        "models": [
                            {
                                "name": "Qwen/Qwen2.5-7B",
                                "path": "/root/autodl-tmp/models/Qwen__Qwen2.5-7B",
                                "size_gb": 14.2,
                                "file_count": 6,
                                "gguf_files": [],
                                "has_safetensors": True,
                            }
                        ],
                    }
                ),
                "stderr": "",
            }
        return {"ok": True, "stdout": "Started tmux session", "stderr": ""}

    monkeypatch.setattr(ssh_bridge, "exec_remote", fake_exec_remote)
    monkeypatch.setattr(
        ssh_bridge,
        "start_forward",
        lambda host, mode, lp, rp: {
            "ok": True,
            "forward": {"id": "fwd_test1", "host": host, "mode": mode, "local_port": lp, "remote_port": rp, "url": f"http://127.0.0.1:{lp}"},
        },
    )

    env_res = ssh_bridge.probe_remote_env("lab-a100", conda_env="torch26", extra_packages=["verl"])
    assert env_res["ok"] is True
    assert env_res["cuda_driver"] == "12.6"

    dl_res = ssh_bridge.download_model_remote(
        "lab-a100", source="modelscope", repo_id="Qwen/Qwen2.5-7B-Instruct", dest_dir="/root/autodl-tmp/models"
    )
    assert dl_res["ok"] is True
    assert dl_res["source"] == "modelscope"
    assert dl_res["tmux_session"].startswith("ed_dl_")

    list_res = ssh_bridge.list_local_models_remote("lab-a100", dest_dir="/root/autodl-tmp/models")
    assert list_res["ok"] is True
    assert len(list_res["models"]) == 1

    srv_res = ssh_bridge.serve_model_remote(
        "lab-a100",
        engine="vllm",
        model_path="/root/autodl-tmp/models/Qwen__Qwen2.5-7B",
        remote_port=8000,
        local_port=18000,
        cuda_devices="0,1",
        tensor_parallel=2,
        auto_forward=True,
    )
    assert srv_res["ok"] is True
    assert srv_res["forward_id"] == "fwd_test1"
    assert srv_res["local_url"] == "http://127.0.0.1:18000"
    assert "--tensor-parallel-size 2" in srv_res["command"]
