#!/usr/bin/env python3
"""
EpochDesk Unified Model Hub & Runtime Environment Probe (`model_hub.py`)

Shared across `app.py`, `colab_bridge.py`, `ssh_bridge.py`, and CLI invocations:
  - Dual-source model discovery & metadata inspection:
      * HuggingFace Hub (with automatic `hf-mirror.com` / custom `HF_ENDPOINT` fallback)
      * ModelScope 魔搭社区 (`modelscope.cn` OpenAPI)
  - Dynamic VRAM fit classification (T4 16G / L4 24G / A100 40G·80G / G4 96G / SSH multi-GPU)
  - Fast, zero-import-side-effect environment & library version probing (`importlib.metadata`)
  - Safe (`shlex.quote`) remote download & multi-engine serve script builders:
      * Download: HuggingFace (`huggingface_hub` + `hf_transfer`) & ModelScope (`modelscope` + `curl` fallback)
      * Serve: `vllm`, `llamacpp` (`llama-server`), `sglang`, `ollama`, `comfyui`
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import importlib.metadata
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

_HTTP_ERRORS = (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError)
_SUBPROC_ERRORS = (subprocess.SubprocessError, OSError, ValueError)


CORE_ML_PACKAGES: tuple[tuple[str, str], ...] = (
    ("torch", "torch"),
    ("triton", "triton"),
    ("flash-attn", "flash-attn"),
    ("xformers", "xformers"),
    ("torchvision", "torchvision"),
    ("torchaudio", "torchaudio"),
)

ECOSYSTEM_ML_PACKAGES: tuple[tuple[str, str], ...] = (
    ("transformers", "transformers"),
    ("diffusers", "diffusers"),
    ("accelerate", "accelerate"),
    ("peft", "peft"),
    ("bitsandbytes", "bitsandbytes"),
    ("vllm", "vllm"),
    ("sglang", "sglang"),
    ("deepspeed", "deepspeed"),
    ("llama-cpp-python", "llama-cpp-python"),
    ("huggingface-hub", "huggingface-hub"),
    ("modelscope", "modelscope"),
    ("datasets", "datasets"),
)

_UNSUPPORTED_HF_TAGS = {
    "sentence-similarity",
    "feature-extraction",
    "token-classification",
    "fill-mask",
    "text-classification",
    "zero-shot-classification",
    "object-detection",
    "image-classification",
    "image-segmentation",
    "depth-estimation",
    "automatic-speech-recognition",
    "text-to-speech",
    "audio-classification",
    "reinforcement-learning",
    "robotics",
    "tabular-classification",
    "tabular-regression",
}

_SUPPORTED_HF_TAGS = {
    "text-generation",
    "image-text-to-text",
    "visual-question-answering",
    "any-to-any",
    "text-to-image",
    "image-to-image",
    "text-to-video",
    "image-to-video",
    "video-text-to-text",
}


def normalize_repo_id(raw: str, source: str = "auto") -> tuple[str, str]:
    """Normalize a repo URL or owner/repo string and infer source ('huggingface' | 'modelscope')."""
    s = (raw or "").strip()
    detected = source.lower().strip() if source and source.lower() != "auto" else ""

    ms_match = re.match(
        r"^https?://(?:www\.)?modelscope\.cn/(?:models|datasets)/([^/\s]+/[^/\s?#]+)",
        s,
        flags=re.IGNORECASE,
    )
    if ms_match:
        return ms_match.group(1).strip("/"), "modelscope"

    hf_match = re.match(
        r"^https?://(?:www\.)?(?:huggingface\.co|hf\.co|hf-mirror\.com)/([^/\s]+/[^/\s?#]+)",
        s,
        flags=re.IGNORECASE,
    )
    if hf_match:
        return hf_match.group(1).strip("/"), "huggingface"

    s = re.sub(
        r"^(?:www\.)?(?:modelscope\.cn/models/|huggingface\.co/|hf\.co/|hf-mirror\.com/)",
        "",
        s,
        flags=re.IGNORECASE,
    )
    parts = [p for p in s.split("/") if p]
    clean = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else s
    return clean, detected or "huggingface"


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: float = 12.0,
) -> Any:
    req_headers = {"User-Agent": "EpochDesk/0.1.0", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _http_text(url: str, *, headers: dict[str, str] | None = None, timeout: float = 8.0, max_bytes: int = 32768) -> str:
    req_headers = {"User-Agent": "EpochDesk/0.1.0"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(max_bytes).decode("utf-8", errors="replace")


def clean_readme_excerpt(raw_md: str, max_len: int = 1600) -> str:
    if not raw_md:
        return ""
    text = raw_md.strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"!\[[^\]]*\]\([^)]+\)", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:max_len]


def _extract_param_count_from_name(name: str) -> int:
    m = re.search(r"(?:^|[-_/ ])(\d+(?:\.\d+)?)\s*([BMbm])(?:$|[-_/ .])", name)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "B":
        return int(val * 1_000_000_000)
    if unit == "M":
        return int(val * 1_000_000)
    return 0


def format_param_label(param_count: int) -> str:
    if param_count <= 0:
        return ""
    if param_count >= 1_000_000_000:
        b = param_count / 1_000_000_000.0
        return f"{b:.0f}B" if b >= 10 else f"{b:.1f}B"
    if param_count >= 1_000_000:
        return f"{param_count / 1_000_000.0:.0f}M"
    return f"{param_count}"


def classify_vram_fit(est_vram_gb: float, target_vram_gb: float = 0.0) -> tuple[str, str, str]:
    """Classify VRAM fit against dynamic target GPU(s) or standard Colab GPU tiers (up to G4 96G)."""
    if est_vram_gb <= 0:
        return "unknown", "显存待测", "VRAM TBD"
    if target_vram_gb > 0:
        usable = target_vram_gb * 0.90
        if est_vram_gb <= usable * 0.65:
            return "great", f"当前卡稳跑 (~{est_vram_gb:.0f}G)", f"Fits GPU (~{est_vram_gb:.0f}G)"
        if est_vram_gb <= usable:
            return "good", f"当前卡可跑 (~{est_vram_gb:.0f}G)", f"Fits Tight (~{est_vram_gb:.0f}G)"
        return "too_large", f"超当前显存 (~{est_vram_gb:.0f}G/{target_vram_gb:.0f}G)", f"Exceeds {target_vram_gb:.0f}G"

    if est_vram_gb <= 14.5:
        return "great", f"T4(16G)可跑 (~{est_vram_gb:.0f}G)", f"T4 16G Ready (~{est_vram_gb:.0f}G)"
    if est_vram_gb <= 22.5:
        return "good", f"L4(24G)可跑 (~{est_vram_gb:.0f}G)", f"L4 24G Ready (~{est_vram_gb:.0f}G)"
    if est_vram_gb <= 39.0:
        return "a100", f"需A100(40G) (~{est_vram_gb:.0f}G)", f"A100 40G (~{est_vram_gb:.0f}G)"
    if est_vram_gb <= 78.0:
        return "heavy", f"需A100/H100(80G) (~{est_vram_gb:.0f}G)", f"A100/H100 80G (~{est_vram_gb:.0f}G)"
    if est_vram_gb <= 93.0:
        return "heavy", f"需G4(96G) (~{est_vram_gb:.0f}G)", f"G4 96G Ready (~{est_vram_gb:.0f}G)"
    return "too_large", f"超单卡96G (~{est_vram_gb:.0f}G)", f">96G (~{est_vram_gb:.0f}G)"


def analyze_model_sizing(
    meta: dict[str, Any],
    repo_id: str,
    *,
    is_gguf: bool = False,
    fallback_storage_gb: float = 0.0,
    target_vram_gb: float = 0.0,
) -> dict[str, Any]:
    st = meta.get("safetensors") if isinstance(meta.get("safetensors"), dict) else {}
    param_count = int(st.get("total") or 0)
    if param_count <= 0:
        param_count = _extract_param_count_from_name(repo_id)
    param_label = format_param_label(param_count)

    est_vram = 0.0
    if param_count > 0:
        b = param_count / 1_000_000_000.0
        bytes_per_param = 0.62 if is_gguf else 2.15
        est_vram = round(b * bytes_per_param + 1.2, 1)
    elif fallback_storage_gb > 0:
        est_vram = round(fallback_storage_gb * 1.15 + 1.0, 1)

    status, zh, en = classify_vram_fit(est_vram, target_vram_gb=target_vram_gb)
    return {
        "param_count": param_count,
        "param_label": param_label,
        "est_vram_gb": est_vram,
        "deploy_status": status,
        "deploy_label_zh": zh,
        "deploy_label_en": en,
    }


def _hf_hosts(hf_endpoint: str = "") -> list[str]:
    hosts: list[str] = []
    ep = (hf_endpoint or os.environ.get("HF_ENDPOINT", "")).strip().rstrip("/")
    if ep.startswith(("http://", "https://")):
        hosts.append(ep)
    for h in ("https://huggingface.co", "https://hf-mirror.com"):
        if h not in hosts:
            hosts.append(h)
    return hosts


def search_huggingface_models(
    category: str = "all",
    search_query: str = "",
    limit: int = 12,
    token: str = "",
    hf_endpoint: str = "",
    target_vram_gb: float = 0.0,
) -> list[dict[str, Any]]:
    lim = max(1, min(30, int(limit or 12)))
    sq = (search_query or "").strip()
    cat = (category or "all").strip().lower()
    expand_qs = "&expand[]=safetensors&expand[]=gguf&expand[]=likes&expand[]=downloads&expand[]=pipeline_tag&expand[]=tags&expand[]=gated"
    search_qs = f"&search={urllib.parse.quote(sq)}" if sq else ""

    if cat == "gguf":
        qpaths = [f"/api/models?sort=trendingScore&direction=-1&filter=gguf&limit={lim * 2}{search_qs}{expand_qs}"]
    elif cat == "llm":
        qpaths = [f"/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-generation&limit={lim * 2}{search_qs}{expand_qs}"]
        if not sq:
            qpaths.append(f"/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-text-to-text&limit={lim}{expand_qs}")
    elif cat == "image_video":
        qpaths = [
            f"/api/models?sort=trendingScore&direction=-1&pipeline_tag=text-to-image&limit={lim}{search_qs}{expand_qs}",
            f"/api/models?sort=trendingScore&direction=-1&pipeline_tag=image-to-video&limit={lim}{search_qs}{expand_qs}",
        ]
    else:
        qpaths = [f"/api/models?sort=trendingScore&direction=-1&limit={lim * 2}{search_qs}{expand_qs}"]

    headers = {"Authorization": f"Bearer {token.strip()}"} if token and token.strip() else {}
    hosts = _hf_hosts(hf_endpoint)
    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    for qpath in qpaths:
        arr = None
        for host in hosts:
            with contextlib.suppress(*_HTTP_ERRORS):
                data = _http_json(f"{host}{qpath}", headers=headers, timeout=10.0)
                if isinstance(data, list):
                    arr = data
                    break
        if not arr:
            continue
        for obj in arr:
            if not isinstance(obj, dict):
                continue
            rid = str(obj.get("id") or obj.get("modelId") or "").strip()
            if "/" not in rid or rid in seen:
                continue
            seen.add(rid)
            ptag = str(obj.get("pipeline_tag") or "").lower()
            tags = [str(t).lower() for t in (obj.get("tags") or [])]
            is_gguf = ("gguf" in rid.lower()) or ("gguf" in tags)
            gated = obj.get("gated")
            is_gated = bool(gated) if isinstance(gated, bool) else (str(gated or "").lower() not in ("", "false", "0", "none"))
            if not sq and cat == "all" and not is_gguf:
                if ptag in _UNSUPPORTED_HF_TAGS:
                    continue
                if ptag and ptag not in _SUPPORTED_HF_TAGS:
                    continue
            if "video" in ptag or "text-to-video" in tags or "image-to-video" in tags:
                modality = "video_audio"
            elif "text-to-image" in ptag or "image-to-image" in ptag or ("diffusers" in tags and not is_gguf):
                modality = "image"
            else:
                modality = "llm_vlm"
            sizing = analyze_model_sizing(obj, rid, is_gguf=is_gguf, target_vram_gb=target_vram_gb)
            results.append(
                {
                    "source": "huggingface",
                    "repo_id": rid,
                    "name": rid.split("/")[-1],
                    "pipeline_tag": ptag or ("gguf" if is_gguf else "text-generation"),
                    "modality": modality,
                    "is_gguf": is_gguf,
                    "is_gated": is_gated,
                    "suggested_pattern": "*Q4_K_M*.gguf" if is_gguf else "",
                    "likes": int(obj.get("likes") or 0),
                    "downloads": int(obj.get("downloads") or 0),
                    **sizing,
                }
            )
            if len(results) >= lim:
                return results
    return results


def fetch_huggingface_model_detail(
    repo_id: str,
    token: str = "",
    hf_endpoint: str = "",
    target_vram_gb: float = 0.0,
) -> dict[str, Any]:
    clean_id, _ = normalize_repo_id(repo_id, source="huggingface")
    if "/" not in clean_id:
        return {"ok": False, "error": "Invalid HuggingFace Repo ID"}
    headers = {"Authorization": f"Bearer {token.strip()}"} if token and token.strip() else {}
    hosts = _hf_hosts(hf_endpoint)
    meta = None
    used_host = hosts[0]
    for host in hosts:
        with contextlib.suppress(*_HTTP_ERRORS):
            data = _http_json(f"{host}/api/models/{clean_id}?blobs=true", headers=headers, timeout=12.0)
            if isinstance(data, dict):
                meta = data
                used_host = host
                break
    if not meta:
        return {"ok": False, "error": f"Failed to inspect HuggingFace repo: {clean_id}"}

    rid = str(meta.get("id") or meta.get("modelId") or clean_id).strip()
    ptag = str(meta.get("pipeline_tag") or "").lower()
    tags = [str(t).lower() for t in (meta.get("tags") or [])]
    gguf_dict = meta.get("gguf") if isinstance(meta.get("gguf"), dict) else {}
    is_gguf = ("gguf" in rid.lower()) or ("gguf" in tags) or bool(gguf_dict)
    gated = meta.get("gated")
    is_gated = bool(gated) if isinstance(gated, bool) else (str(gated or "").lower() not in ("", "false", "0", "none"))
    if "video" in ptag or "text-to-video" in tags or "image-to-video" in tags:
        modality = "video_audio"
    elif "text-to-image" in ptag or "image-to-image" in ptag or ("diffusers" in tags and not is_gguf):
        modality = "image"
    else:
        modality = "llm_vlm"

    card_data = meta.get("cardData") if isinstance(meta.get("cardData"), dict) else {}
    cfg_data = meta.get("config") if isinstance(meta.get("config"), dict) else {}
    lic = card_data.get("license") or ""
    if isinstance(lic, list):
        lic = ", ".join(str(x) for x in lic)
    lic = str(lic or "Unspecified")
    base_model = card_data.get("base_model") or ""
    if isinstance(base_model, list):
        base_model = ", ".join(str(x) for x in base_model[:2])
    archs = cfg_data.get("architectures")
    arch = str(archs[0]) if isinstance(archs, list) and archs else str(gguf_dict.get("architecture") or cfg_data.get("model_type") or "")
    ctx_len = int(gguf_dict.get("context_length") or 0)
    used_storage_gb = round(float(meta.get("usedStorage") or 0.0) / (1024**3), 2)

    weight_files: list[dict[str, Any]] = []
    total_w_gb = 0.0
    for sib in meta.get("siblings") or []:
        if not isinstance(sib, dict):
            continue
        fname = str(sib.get("rfilename") or "").strip()
        fl = fname.lower()
        if not fl.endswith((".gguf", ".safetensors", ".bin", ".pth")):
            continue
        lfs = sib.get("lfs") if isinstance(sib.get("lfs"), dict) else {}
        fbytes = float(sib.get("size") or lfs.get("size") or 0.0)
        size_gb = round(fbytes / (1024**3), 2) if fbytes > 0 else 0.0
        total_w_gb += size_gb
        vneed = round(size_gb * 1.12 + 1.0, 1) if size_gb > 0 else 0.0
        f_status, f_zh, f_en = classify_vram_fit(vneed, target_vram_gb=target_vram_gb)
        weight_files.append(
            {"filename": fname, "size_gb": size_gb, "fit_status": f_status, "fit_zh": f_zh, "fit_en": f_en}
        )
        if len(weight_files) >= 40:
            break

    fallback_gb = total_w_gb if (not is_gguf and total_w_gb > 0) else used_storage_gb
    sizing = analyze_model_sizing(
        meta, rid, is_gguf=is_gguf, fallback_storage_gb=fallback_gb, target_vram_gb=target_vram_gb
    )

    readme = ""
    with contextlib.suppress(*_HTTP_ERRORS):
        readme = clean_readme_excerpt(_http_text(f"{used_host}/{rid}/raw/main/README.md", headers=headers, timeout=6.0))

    return {
        "ok": True,
        "source": "huggingface",
        "repo_id": rid,
        "name": rid.split("/")[-1],
        "author": str(meta.get("author") or rid.split("/")[0]),
        "pipeline_tag": ptag or ("gguf" if is_gguf else "text-generation"),
        "modality": modality,
        "is_gguf": is_gguf,
        "is_gated": is_gated,
        "license": lic,
        "base_model": str(base_model),
        "architecture": arch,
        "context_length": ctx_len,
        "languages": [],
        "likes": int(meta.get("likes") or 0),
        "downloads": int(meta.get("downloads") or 0),
        "last_modified": str(meta.get("lastModified") or "")[:10],
        "used_storage_gb": used_storage_gb,
        **sizing,
        "weight_files": weight_files,
        "readme_excerpt": readme,
    }


def _infer_modelscope_modality(tasks: list[str], repo_id: str, is_gguf: bool) -> tuple[str, str]:
    joined = " ".join(tasks).lower() + " " + repo_id.lower()
    if any(k in joined for k in ("text-to-video", "image-to-video", "video-generation", "wan2", "hunyuanvideo")):
        return "video_audio", "text-to-video"
    if any(k in joined for k in ("text-to-image", "image-to-image", "image-editing", "flux", "stable-diffusion", "qwen-image")) and not is_gguf:
        return "image", "text-to-image"
    if is_gguf:
        return "llm_vlm", "gguf"
    if any(k in joined for k in ("multimodal", "vision", "vl")):
        return "llm_vlm", "image-text-to-text"
    return "llm_vlm", "text-generation"


def search_modelscope_models(
    category: str = "all",
    search_query: str = "",
    limit: int = 12,
    token: str = "",
    target_vram_gb: float = 0.0,
) -> list[dict[str, Any]]:
    """Query ModelScope (魔搭社区) public model catalog API."""
    lim = max(1, min(30, int(limit or 12)))
    sq = (search_query or "").strip()
    cat = (category or "all").strip().lower()

    query_name = sq
    if cat == "gguf" and "gguf" not in query_name.lower():
        query_name = f"{query_name} GGUF".strip()

    criterion: list[dict[str, Any]] = []
    if cat == "llm":
        criterion.append({"category": "tasks", "predicate": "contains", "values": ["text-generation"]})
    elif cat == "image_video":
        criterion.append({"category": "tasks", "predicate": "contains", "values": ["text-to-image-synthesis"]})

    headers = {"Authorization": f"Bearer {token.strip()}"} if token and token.strip() else {}
    payload: dict[str, Any] = {
        "PageSize": lim * 2,
        "PageNumber": 1,
        "SortBy": "DownloadsCount" if not sq else "Default",
        "Target": "",
        "SingleCriterion": [],
        "Criterion": criterion,
    }
    if query_name:
        payload["Name"] = query_name

    models_raw: list[dict[str, Any]] = []
    with contextlib.suppress(*_HTTP_ERRORS):
        resp = _http_json(
            "https://www.modelscope.cn/api/v1/dolphin/models",
            method="PUT",
            headers=headers,
            payload=payload,
            timeout=12.0,
        )
        data_node = resp.get("Data") if isinstance(resp, dict) else {}
        model_node = data_node.get("Model") if isinstance(data_node, dict) else {}
        models_raw = model_node.get("Models") if isinstance(model_node, dict) else []

    if not models_raw:
        with contextlib.suppress(*_HTTP_ERRORS):
            qs = f"PageSize={lim * 2}&PageNumber=1"
            if query_name:
                qs += f"&Search={urllib.parse.quote(query_name)}"
            resp = _http_json(f"https://www.modelscope.cn/api/v1/models?{qs}", headers=headers, timeout=12.0)
            data_node = resp.get("Data") if isinstance(resp, dict) else {}
            if isinstance(data_node, dict):
                models_raw = data_node.get("Models") or []

    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for obj in models_raw or []:
        if not isinstance(obj, dict):
            continue
        owner = str(obj.get("Path") or obj.get("Organization") or "").strip()
        name = str(obj.get("Name") or "").strip()
        rid = f"{owner}/{name}" if owner and name else str(obj.get("ModelId") or "").strip()
        if "/" not in rid or rid in seen:
            continue
        seen.add(rid)
        tasks_list = [
            str(t.get("Name") or t) if isinstance(t, dict) else str(t)
            for t in (obj.get("Tasks") or [])
        ]
        tags_list = [str(t).lower() for t in (obj.get("Tags") or [])]
        is_gguf = ("gguf" in rid.lower()) or ("gguf" in tags_list)
        if cat == "gguf" and not is_gguf:
            continue
        modality, ptag = _infer_modelscope_modality(tasks_list, rid, is_gguf)
        sizing = analyze_model_sizing({}, rid, is_gguf=is_gguf, target_vram_gb=target_vram_gb)
        results.append(
            {
                "source": "modelscope",
                "repo_id": rid,
                "name": name or rid.split("/")[-1],
                "pipeline_tag": ptag,
                "modality": modality,
                "is_gguf": is_gguf,
                "is_gated": bool(obj.get("IsGated") or obj.get("NeedAgreeLicense")),
                "suggested_pattern": "*Q4_K_M*.gguf" if is_gguf else "",
                "likes": int(obj.get("Stars") or obj.get("Likes") or 0),
                "downloads": int(obj.get("Downloads") or 0),
                **sizing,
            }
        )
        if len(results) >= lim:
            break
    return results


def fetch_modelscope_model_detail(
    repo_id: str,
    token: str = "",
    target_vram_gb: float = 0.0,
) -> dict[str, Any]:
    clean_id, _ = normalize_repo_id(repo_id, source="modelscope")
    if "/" not in clean_id:
        return {"ok": False, "error": "Invalid ModelScope Repo ID"}
    headers = {"Authorization": f"Bearer {token.strip()}"} if token and token.strip() else {}
    try:
        meta_resp = _http_json(f"https://www.modelscope.cn/api/v1/models/{clean_id}", headers=headers, timeout=12.0)
        meta = meta_resp.get("Data") if isinstance(meta_resp, dict) else None
    except _HTTP_ERRORS as exc:
        return {"ok": False, "error": f"Failed to inspect ModelScope repo {clean_id}: {exc}"}
    if not isinstance(meta, dict):
        return {"ok": False, "error": f"ModelScope repo not found: {clean_id}"}

    tasks_list = [
        str(t.get("Name") or t) if isinstance(t, dict) else str(t)
        for t in (meta.get("Tasks") or [])
    ]
    tags_list = [str(t).lower() for t in (meta.get("Tags") or [])]
    is_gguf = ("gguf" in clean_id.lower()) or ("gguf" in tags_list)
    modality, ptag = _infer_modelscope_modality(tasks_list, clean_id, is_gguf)

    weight_files: list[dict[str, Any]] = []
    total_w_gb = 0.0
    total_repo_gb = 0.0
    with contextlib.suppress(*_HTTP_ERRORS):
        files_resp = _http_json(
            f"https://www.modelscope.cn/api/v1/models/{clean_id}/repo/files?Recursive=True",
            headers=headers,
            timeout=12.0,
        )
        files_data = files_resp.get("Data") if isinstance(files_resp, dict) else {}
        files_list = files_data.get("Files") if isinstance(files_data, dict) else []
        for fobj in files_list or []:
            if not isinstance(fobj, dict):
                continue
            fname = str(fobj.get("Path") or fobj.get("Name") or "").strip()
            fbytes = float(fobj.get("Size") or 0.0)
            size_gb = round(fbytes / (1024**3), 2) if fbytes > 0 else 0.0
            total_repo_gb += size_gb
            if not fname.lower().endswith((".gguf", ".safetensors", ".bin", ".pth")):
                continue
            total_w_gb += size_gb
            vneed = round(size_gb * 1.12 + 1.0, 1) if size_gb > 0 else 0.0
            f_status, f_zh, f_en = classify_vram_fit(vneed, target_vram_gb=target_vram_gb)
            weight_files.append(
                {"filename": fname, "size_gb": size_gb, "fit_status": f_status, "fit_zh": f_zh, "fit_en": f_en}
            )
            if len(weight_files) >= 40:
                break

    fallback_gb = total_w_gb if (not is_gguf and total_w_gb > 0) else round(total_repo_gb, 2)
    sizing = analyze_model_sizing(
        {}, clean_id, is_gguf=is_gguf, fallback_storage_gb=fallback_gb, target_vram_gb=target_vram_gb
    )

    last_ts = meta.get("LastUpdatedTime") or meta.get("GmtModified") or ""
    last_mod = ""
    if isinstance(last_ts, (int, float)) and last_ts > 0:
        last_mod = datetime.datetime.fromtimestamp(last_ts, tz=datetime.UTC).strftime("%Y-%m-%d")
    elif isinstance(last_ts, str):
        last_mod = last_ts[:10]

    readme_raw = str(meta.get("ReadMeContent") or meta.get("Description") or "")
    return {
        "ok": True,
        "source": "modelscope",
        "repo_id": clean_id,
        "name": str(meta.get("Name") or clean_id.split("/")[-1]),
        "author": str(meta.get("Path") or clean_id.split("/")[0]),
        "pipeline_tag": ptag,
        "modality": modality,
        "is_gguf": is_gguf,
        "is_gated": bool(meta.get("IsGated") or meta.get("NeedAgreeLicense")),
        "license": str(meta.get("License") or "Unspecified"),
        "base_model": "",
        "architecture": str(meta.get("Framework") or ptag),
        "context_length": 0,
        "languages": [],
        "likes": int(meta.get("Stars") or meta.get("Likes") or 0),
        "downloads": int(meta.get("Downloads") or 0),
        "last_modified": last_mod,
        "used_storage_gb": round(total_repo_gb, 2),
        **sizing,
        "weight_files": weight_files,
        "readme_excerpt": clean_readme_excerpt(readme_raw),
    }


def search_models(
    source: str = "huggingface",
    category: str = "all",
    search_query: str = "",
    limit: int = 12,
    token: str = "",
    hf_endpoint: str = "",
    target_vram_gb: float = 0.0,
) -> list[dict[str, Any]]:
    if (source or "").strip().lower() == "modelscope":
        return search_modelscope_models(
            category=category,
            search_query=search_query,
            limit=limit,
            token=token,
            target_vram_gb=target_vram_gb,
        )
    return search_huggingface_models(
        category=category,
        search_query=search_query,
        limit=limit,
        token=token,
        hf_endpoint=hf_endpoint,
        target_vram_gb=target_vram_gb,
    )


def fetch_model_detail(
    source: str,
    repo_id: str,
    token: str = "",
    hf_endpoint: str = "",
    target_vram_gb: float = 0.0,
) -> dict[str, Any]:
    clean_id, detected = normalize_repo_id(repo_id, source=source or "auto")
    if detected == "modelscope":
        return fetch_modelscope_model_detail(clean_id, token=token, target_vram_gb=target_vram_gb)
    return fetch_huggingface_model_detail(
        clean_id, token=token, hf_endpoint=hf_endpoint, target_vram_gb=target_vram_gb
    )


# MARK: - Fast, zero-import-torch environment & library version probe


def _pkg_version(dist_name: str) -> str:
    candidates = [dist_name, dist_name.replace("_", "-"), dist_name.replace("-", "_")]
    for cand in candidates:
        with contextlib.suppress(importlib.metadata.PackageNotFoundError, OSError, ValueError):
            ver = importlib.metadata.version(cand)
            if ver:
                return ver
    return ""


def _probe_nvidia_smi_meta() -> tuple[str, str, str]:
    """Return (driver_version, cuda_driver_version, compute_cap)."""
    driver = ""
    cuda_drv = ""
    compute_cap = ""
    if not shutil.which("nvidia-smi"):
        return driver, cuda_drv, compute_cap
    with contextlib.suppress(*_SUBPROC_ERRORS):
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version,compute_cap", "--format=csv,noheader"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=4,
        ).strip()
        first = out.splitlines()[0] if out else ""
        cols = [c.strip() for c in first.split(",")]
        if len(cols) >= 1 and cols[0] and cols[0].lower() != "[n/a]":
            driver = cols[0]
        if len(cols) >= 2 and cols[1] and cols[1].lower() != "[n/a]":
            compute_cap = cols[1]
    with contextlib.suppress(*_SUBPROC_ERRORS):
        banner = subprocess.check_output(
            ["nvidia-smi"], text=True, stderr=subprocess.DEVNULL, timeout=4
        )
        m = re.search(r"CUDA Version:\s*([0-9]+\.[0-9]+)", banner)
        if m:
            cuda_drv = m.group(1)
    return driver, cuda_drv, compute_cap


def _probe_nvcc_version() -> str:
    if not shutil.which("nvcc"):
        return ""
    with contextlib.suppress(*_SUBPROC_ERRORS):
        out = subprocess.check_output(["nvcc", "--version"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        m = re.search(r"release\s+([0-9]+\.[0-9]+)", out)
        if m:
            return m.group(1)
    return ""


def _parse_torch_cuda_from_version(torch_ver: str) -> str:
    m = re.search(r"\+cu(\d{2})(\d)", torch_ver or "")
    if m:
        return f"{m.group(1)}.{m.group(2)}"
    return ""


def _detect_os_pretty_name() -> str:
    if os.path.isfile("/etc/os-release"):
        with contextlib.suppress(OSError), open("/etc/os-release", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    return f"{platform.system()} {platform.release()}"


def _detect_serving_engines() -> list[str]:
    engines: list[str] = []
    if shutil.which("vllm") or _pkg_version("vllm"):
        engines.append("vllm")
    if shutil.which("llama-server") or shutil.which("llama-cli"):
        engines.append("llamacpp")
    if _pkg_version("sglang"):
        engines.append("sglang")
    if shutil.which("ollama"):
        engines.append("ollama")
    for p in ("~/ComfyUI", "/content/ComfyUI", "/workspace/ComfyUI", "/root/autodl-tmp/ComfyUI"):
        if os.path.isdir(os.path.expanduser(p)):
            engines.append("comfyui")
            break
    return engines


def _suggest_model_dir() -> str:
    if os.path.isdir("/content/drive/MyDrive"):
        return "/content/drive/MyDrive/EpochDesk_Models"
    if os.path.isdir("/root/autodl-tmp"):
        return "/root/autodl-tmp/models"
    if os.path.isdir("/workspace"):
        return "/workspace/models"
    return os.path.expanduser("~/EpochDesk_Models")


def collect_local_env_info(
    extra_packages: list[str] | None = None,
    *,
    backend: str = "colab",
    host: str = "",
) -> dict[str, Any]:
    driver, cuda_drv, compute_cap = _probe_nvidia_smi_meta()
    cuda_toolkit = _probe_nvcc_version()

    core_libs = []
    torch_ver = ""
    for label, dist in CORE_ML_PACKAGES:
        v = _pkg_version(dist)
        if v:
            core_libs.append({"name": label, "version": v})
            if label == "torch":
                torch_ver = v

    eco_libs = []
    for label, dist in ECOSYSTEM_ML_PACKAGES:
        v = _pkg_version(dist)
        if v:
            eco_libs.append({"name": label, "version": v})

    custom_libs = []
    seen_custom: set[str] = set()
    for raw_pkg in extra_packages or []:
        pkg = raw_pkg.strip()
        if not pkg or pkg.lower() in seen_custom:
            continue
        seen_custom.add(pkg.lower())
        v = _pkg_version(pkg)
        custom_libs.append({"name": pkg, "version": v or "not installed"})

    torch_cuda = _parse_torch_cuda_from_version(torch_ver)
    cc_float = 0.0
    try:
        cc_float = float(compute_cap) if compute_cap else 0.0
    except ValueError:
        cc_float = 0.0

    return {
        "ok": True,
        "backend": backend,
        "host": host or platform.node(),
        "driver_version": driver,
        "cuda_driver": cuda_drv,
        "cuda_toolkit": cuda_toolkit,
        "torch_cuda": torch_cuda,
        "cudnn_version": "",
        "compute_cap": compute_cap,
        "supports_bf16": cc_float >= 8.0,
        "supports_fp8": cc_float >= 8.9,
        "os_name": _detect_os_pretty_name(),
        "cpu_cores": os.cpu_count() or 0,
        "python_version": platform.python_version(),
        "conda_env": os.environ.get("CONDA_DEFAULT_ENV", ""),
        "core_libs": core_libs,
        "eco_libs": eco_libs,
        "custom_libs": custom_libs,
        "serving_engines": _detect_serving_engines(),
        "suggested_model_dir": _suggest_model_dir(),
        "hf_endpoint": os.environ.get("HF_ENDPOINT", ""),
        "hf_transfer_enabled": os.environ.get("HF_HUB_ENABLE_HF_TRANSFER", "") in ("1", "true", "True"),
        "probed_at": datetime.datetime.now().strftime("%H:%M:%S"),
    }


def build_remote_env_probe_python(extra_packages: list[str] | None = None, backend: str = "ssh", host: str = "") -> str:
    """Return a fast (<200ms) self-contained Python snippet that prints RemoteEnvironmentInfo JSON."""
    extras_json = json.dumps([p.strip() for p in (extra_packages or []) if p.strip()], ensure_ascii=False)
    core_json = json.dumps(list(CORE_ML_PACKAGES))
    eco_json = json.dumps(list(ECOSYSTEM_ML_PACKAGES))
    return f"""
import datetime, importlib.metadata, json, os, platform, re, shutil, subprocess
def _pv(d):
    for c in (d, d.replace('_', '-'), d.replace('-', '_')):
        try:
            v = importlib.metadata.version(c)
            if v: return v
        except Exception:
            pass
    return ""
drv, cu_drv, cc = "", "", ""
if shutil.which("nvidia-smi"):
    try:
        o = subprocess.check_output(["nvidia-smi", "--query-gpu=driver_version,compute_cap", "--format=csv,noheader"], text=True, stderr=subprocess.DEVNULL, timeout=4).strip()
        if o:
            cols = [x.strip() for x in o.splitlines()[0].split(",")]
            if cols and cols[0].lower() != "[n/a]": drv = cols[0]
            if len(cols) > 1 and cols[1].lower() != "[n/a]": cc = cols[1]
    except Exception: pass
    try:
        b = subprocess.check_output(["nvidia-smi"], text=True, stderr=subprocess.DEVNULL, timeout=4)
        m = re.search(r"CUDA Version:\\s*([0-9]+\\.[0-9]+)", b)
        if m: cu_drv = m.group(1)
    except Exception: pass
nvcc = ""
if shutil.which("nvcc"):
    try:
        m = re.search(r"release\\s+([0-9]+\\.[0-9]+)", subprocess.check_output(["nvcc", "--version"], text=True, stderr=subprocess.DEVNULL, timeout=3))
        if m: nvcc = m.group(1)
    except Exception: pass
core_libs, torch_ver = [], ""
for lbl, dist in {core_json}:
    v = _pv(dist)
    if v:
        core_libs.append({{"name": lbl, "version": v}})
        if lbl == "torch": torch_ver = v
eco_libs = [{{"name": lbl, "version": v}} for lbl, dist in {eco_json} if (v := _pv(dist))]
custom_libs = [{{"name": p, "version": _pv(p) or "not installed"}} for p in {extras_json}]
m_cu = re.search(r"\\+cu(\\d{{2}})(\\d)", torch_ver)
torch_cuda = f"{{m_cu.group(1)}}.{{m_cu.group(2)}}" if m_cu else ""
cc_f = float(cc) if re.match(r"^[0-9]+(\\.[0-9]+)?$", cc) else 0.0
os_name = f"{{platform.system()}} {{platform.release()}}"
if os.path.isfile("/etc/os-release"):
    for ln in open("/etc/os-release", encoding="utf-8", errors="ignore"):
        if ln.startswith("PRETTY_NAME="):
            os_name = ln.split("=", 1)[1].strip().strip('"')
            break
engines = []
if shutil.which("vllm") or _pv("vllm"): engines.append("vllm")
if shutil.which("llama-server") or shutil.which("llama-cli"): engines.append("llamacpp")
if _pv("sglang"): engines.append("sglang")
if shutil.which("ollama"): engines.append("ollama")
for cp in ("~/ComfyUI", "/content/ComfyUI", "/workspace/ComfyUI", "/root/autodl-tmp/ComfyUI"):
    if os.path.isdir(os.path.expanduser(cp)):
        engines.append("comfyui")
        break
sdir = "/content/drive/MyDrive/EpochDesk_Models" if os.path.isdir("/content/drive/MyDrive") else ("/root/autodl-tmp/models" if os.path.isdir("/root/autodl-tmp") else ("/workspace/models" if os.path.isdir("/workspace") else os.path.expanduser("~/EpochDesk_Models")))
print(json.dumps({{
    "ok": True, "backend": {json.dumps(backend)}, "host": {json.dumps(host)} or platform.node(),
    "driver_version": drv, "cuda_driver": cu_drv, "cuda_toolkit": nvcc, "torch_cuda": torch_cuda,
    "cudnn_version": "", "compute_cap": cc, "supports_bf16": cc_f >= 8.0, "supports_fp8": cc_f >= 8.9,
    "os_name": os_name, "cpu_cores": os.cpu_count() or 0, "python_version": platform.python_version(),
    "conda_env": os.environ.get("CONDA_DEFAULT_ENV", ""), "core_libs": core_libs, "eco_libs": eco_libs,
    "custom_libs": custom_libs, "serving_engines": engines, "suggested_model_dir": sdir,
    "hf_endpoint": os.environ.get("HF_ENDPOINT", ""), "hf_transfer_enabled": os.environ.get("HF_HUB_ENABLE_HF_TRANSFER", "") in ("1", "true", "True"),
    "probed_at": datetime.datetime.now().strftime("%H:%M:%S")
}}, ensure_ascii=False))
""".strip()


# MARK: - Safe Remote Download & Multi-Engine Serve Builders


def slugify_repo(repo_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "__", repo_id.strip().strip("/")) or "model"


def build_download_shell_script(
    source: str,
    repo_id: str,
    dest_dir: str,
    *,
    include_pattern: str = "",
    token: str = "",
    hf_endpoint: str = "",
    revision: str = "",
) -> tuple[str, str]:
    """Return (shell_script, resolved_target_path) for resumable HF or ModelScope download."""
    clean_repo, detected_src = normalize_repo_id(repo_id, source=source or "huggingface")
    base_dir = (dest_dir or "~/EpochDesk_Models").rstrip("/")
    target_path = f"{base_dir}/{slugify_repo(clean_repo)}"
    patterns = [p.strip() for p in re.split(r"[,;\s]+", include_pattern or "") if p.strip()]

    env_exports = ["export PYTHONUNBUFFERED=1"]
    if detected_src == "huggingface":
        if hf_endpoint and hf_endpoint.strip():
            env_exports.append(f"export HF_ENDPOINT={shlex.quote(hf_endpoint.strip().rstrip('/'))}")
        if token and token.strip():
            env_exports.append(f"export HF_TOKEN={shlex.quote(token.strip())}")
        env_exports.append("export HF_HUB_ENABLE_HF_TRANSFER=1")
        py_body = f"""
import os, sys, subprocess
dest = os.path.expanduser({json.dumps(target_path)})
os.makedirs(dest, exist_ok=True)
try:
    from huggingface_hub import snapshot_download
except ImportError:
    print("[EpochDesk] Installing huggingface_hub...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub"])
    from huggingface_hub import snapshot_download
kwargs = dict(repo_id={json.dumps(clean_repo)}, local_dir=dest, resume_download=True)
if {json.dumps(patterns)}:
    kwargs["allow_patterns"] = {json.dumps(patterns)}
if {json.dumps(revision or "")}:
    kwargs["revision"] = {json.dumps(revision or "")}
tok = os.environ.get("HF_TOKEN") or None
if tok:
    kwargs["token"] = tok
print(f"[EpochDesk][HF] Downloading {clean_repo} -> {{dest}}")
path = snapshot_download(**kwargs)
print(f"[EpochDesk][DONE] Ready at: {{path}}")
""".strip()
    else:
        if token and token.strip():
            env_exports.append(f"export MODELSCOPE_API_TOKEN={shlex.quote(token.strip())}")
        py_body = f"""
import os, sys, subprocess
dest = os.path.expanduser({json.dumps(target_path)})
os.makedirs(dest, exist_ok=True)
try:
    from modelscope.hub.snapshot_download import snapshot_download
    from modelscope.hub.api import HubApi
except ImportError:
    print("[EpochDesk] Installing modelscope...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "modelscope"])
    from modelscope.hub.snapshot_download import snapshot_download
    from modelscope.hub.api import HubApi
tok = os.environ.get("MODELSCOPE_API_TOKEN") or ""
if tok:
    try:
        HubApi().login(tok)
    except Exception as e:
        print(f"[EpochDesk][ModelScope] Token login warning: {{e}}")
kwargs = dict(model_id={json.dumps(clean_repo)}, local_dir=dest)
if {json.dumps(patterns)}:
    kwargs["allow_patterns"] = {json.dumps(patterns)}
if {json.dumps(revision or "")}:
    kwargs["revision"] = {json.dumps(revision or "")}
print(f"[EpochDesk][ModelScope] Downloading {clean_repo} -> {{dest}}")
path = snapshot_download(**kwargs)
print(f"[EpochDesk][DONE] Ready at: {{path}}")
""".strip()

    script = "; ".join(env_exports) + f"; python3 -c {shlex.quote(py_body)}"
    return script, target_path


def build_serve_shell_script(
    engine: str,
    model_path: str,
    port: int,
    *,
    host: str = "127.0.0.1",
    tensor_parallel: int = 1,
    gguf_file: str = "",
    comfy_dir: str = "~/ComfyUI",
    extra_args: str = "",
) -> str:
    """Build a safe launch command for vLLM, llama.cpp, SGLang, Ollama, or ComfyUI."""
    eng = (engine or "vllm").strip().lower()
    q_host = shlex.quote(host or "127.0.0.1")
    port_i = int(port)
    tp = max(1, int(tensor_parallel or 1))
    extra = (extra_args or "").strip()
    extra_suffix = f" {extra}" if extra else ""

    if eng == "vllm":
        q_path = shlex.quote(model_path)
        return (
            f"vllm serve {q_path} --host {q_host} --port {port_i} "
            f"--tensor-parallel-size {tp} --trust-remote-code{extra_suffix}"
        )

    if eng == "llamacpp":
        target_file = os.path.join(model_path, gguf_file) if (gguf_file and not os.path.isabs(gguf_file)) else (gguf_file or model_path)
        if not target_file.lower().endswith(".gguf"):
            q_dir = shlex.quote(model_path)
            return (
                f'GGUF=$(find {q_dir} -maxdepth 2 -name "*.gguf" | head -n 1); '
                f'test -n "$GGUF" && llama-server -m "$GGUF" --host {q_host} --port {port_i} -ngl 999 -c 32768{extra_suffix}'
            )
        return f"llama-server -m {shlex.quote(target_file)} --host {q_host} --port {port_i} -ngl 999 -c 32768{extra_suffix}"

    if eng == "sglang":
        q_path = shlex.quote(model_path)
        return (
            f"python3 -m sglang.launch_server --model-path {q_path} "
            f"--host {q_host} --port {port_i} --tp {tp} --trust-remote-code{extra_suffix}"
        )

    if eng == "ollama":
        if gguf_file:
            target_file = os.path.join(model_path, gguf_file) if not os.path.isabs(gguf_file) else gguf_file
            model_tag = re.sub(r"[^a-z0-9._-]+", "-", os.path.basename(model_path).lower()).strip("-") or "epochdesk-model"
            return (
                f"export OLLAMA_HOST={shlex.quote(f'{host}:{port_i}')}; "
                f"(ollama serve >/tmp/epochdesk_ollama.log 2>&1 &); sleep 2; "
                f"printf 'FROM %s\\n' {shlex.quote(target_file)} > /tmp/Modelfile.{model_tag} && "
                f"ollama create {shlex.quote(model_tag)} -f /tmp/Modelfile.{model_tag} && "
                f"echo '[EpochDesk] Ollama model ready: {model_tag}' && wait"
            )
        return f"export OLLAMA_HOST={shlex.quote(f'{host}:{port_i}')}; ollama serve{extra_suffix}"

    if eng == "comfyui":
        cdir = (comfy_dir or "~/ComfyUI").strip()
        q_cdir = shlex.quote(cdir)
        link_cmd = ""
        if model_path and model_path.strip():
            q_mpath = shlex.quote(model_path.strip())
            link_cmd = (
                f"mkdir -p {q_cdir}/models/checkpoints && "
                f"ln -sfn {q_mpath} {q_cdir}/models/checkpoints/epochdesk_linked 2>/dev/null || true; "
            )
        return f"{link_cmd}cd {q_cdir} && python3 main.py --listen {q_host} --port {port_i}{extra_suffix}"

    raise ValueError(f"Unsupported serving engine: {engine}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EpochDesk Unified Model Hub & Env Probe CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_search = sub.add_parser("search")
    p_search.add_argument("--source", default="huggingface", choices=["huggingface", "modelscope"])
    p_search.add_argument("--category", default="all")
    p_search.add_argument("--query", default="")
    p_search.add_argument("--limit", type=int, default=12)
    p_search.add_argument("--token", default="")
    p_search.add_argument("--hf-endpoint", default="")
    p_search.add_argument("--target-vram-gb", type=float, default=0.0)

    p_detail = sub.add_parser("detail")
    p_detail.add_argument("--source", default="auto")
    p_detail.add_argument("--repo-id", required=True)
    p_detail.add_argument("--token", default="")
    p_detail.add_argument("--hf-endpoint", default="")
    p_detail.add_argument("--target-vram-gb", type=float, default=0.0)

    p_env = sub.add_parser("env")
    p_env.add_argument("--extra-packages", default="")
    p_env.add_argument("--backend", default="local")
    p_env.add_argument("--host", default="")

    args = parser.parse_args(argv)
    if args.cmd == "search":
        models = search_models(
            source=args.source,
            category=args.category,
            search_query=args.query,
            limit=args.limit,
            token=args.token,
            hf_endpoint=args.hf_endpoint,
            target_vram_gb=args.target_vram_gb,
        )
        print(json.dumps({"ok": True, "source": args.source, "models": models}, ensure_ascii=False))
        return 0
    if args.cmd == "detail":
        res = fetch_model_detail(
            source=args.source,
            repo_id=args.repo_id,
            token=args.token,
            hf_endpoint=args.hf_endpoint,
            target_vram_gb=args.target_vram_gb,
        )
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if args.cmd == "env":
        extras = [p.strip() for p in args.extra_packages.split(",") if p.strip()]
        res = collect_local_env_info(extra_packages=extras, backend=args.backend, host=args.host)
        print(json.dumps(res, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
