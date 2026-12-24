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
import concurrent.futures
import contextlib
import datetime
import importlib.metadata
import ipaddress
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import threading
import time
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


_VALID_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9._-]+$")
_URL_MS_RE = re.compile(r"^(?:https?://)?(?:www\.)?modelscope\.cn/(?:models|datasets)/(.+)$", flags=re.IGNORECASE)
_URL_HF_RE = re.compile(r"^(?:https?://)?(?:www\.)?(?:huggingface\.co|hf\.co|hf-mirror\.com)/(.+)$", flags=re.IGNORECASE)
_URL_SPLIT_RE = re.compile(r"[?#]")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MD_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_MULTI_NL_RE = re.compile(r"\n{3,}")
_PARAM_MOE_RE = re.compile(r"(?:^|[-_/ ])(\d+)\s*[xX]\s*(\d+(?:\.\d+)?)\s*([BMbm])(?:$|[-_/ .])")
_PARAM_SIMPLE_RE = re.compile(r"(?:^|[-_/ ])(\d+(?:\.\d+)?)\s*([BMbm])(?:$|[-_/ .])")
_GGUF_SHARD_RE = re.compile(r"-\d{5}-of-\d{5}\.gguf$")
_QUANT_4BIT_RE = re.compile(r"(?:^|[-_/ .])(awq|gptq|int4|4bit|bnb-4bit|nf4|w4a16|fp4|nvfp4|mxfp4)(?:$|[-_/ .])")
_QUANT_8BIT_RE = re.compile(r"(?:^|[-_/ .])(fp8|int8|8bit|w8a8|w8a16)(?:$|[-_/ .])")
_CUDA_VER_RE = re.compile(r"CUDA Version:\s*([0-9]+\.[0-9]+)")
_NVCC_REL_RE = re.compile(r"release\s+([0-9]+\.[0-9]+)")
_TORCH_CUDA_RE = re.compile(r"\+cu(\d{2})(\d)")
_SLUG_BAD_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SLUG_DOTS_RE = re.compile(r"\.+")

_CACHE_LOCK = threading.Lock()
_HF_HOST_FAIL_UNTIL: dict[str, float] = {}
_HF_HOST_FAIL_TTL = 300.0
_SEARCH_CACHE: dict[tuple[Any, ...], tuple[float, list[dict[str, Any]]]] = {}
_SEARCH_CACHE_TTL = 60.0
_SEARCH_CACHE_MAX = 64


def is_valid_repo_id(repo_id: str) -> bool:
    """Strictly validate an `owner/repo` identifier against path traversal and injection."""
    if not repo_id or not _VALID_REPO_ID_RE.match(repo_id):
        return False
    owner, repo = repo_id.split("/", 1)
    if ".." in owner or ".." in repo:
        return False
    return owner not in (".", "..") and repo not in (".", "..")


def normalize_repo_id(raw: str, source: str = "auto") -> tuple[str, str]:
    """Normalize a repo URL or owner/repo string and infer source ('huggingface' | 'modelscope').

    Returns `("", detected_source)` if the parsed repo ID fails strict validation.
    """
    s = (raw or "").strip()
    detected = source.lower().strip() if source and source.lower() != "auto" else ""
    if not s:
        return "", detected or "huggingface"

    url_ms = _URL_MS_RE.match(s)
    if url_ms:
        tail = _URL_SPLIT_RE.split(url_ms.group(1), maxsplit=1)[0].strip("/")
        parts = [p for p in tail.split("/") if p]
        cand = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else ""
        return (cand if is_valid_repo_id(cand) else ""), "modelscope"

    url_hf = _URL_HF_RE.match(s)
    if url_hf:
        tail = _URL_SPLIT_RE.split(url_hf.group(1), maxsplit=1)[0].strip("/")
        parts = [p for p in tail.split("/") if p]
        cand = f"{parts[0]}/{parts[1]}" if len(parts) >= 2 else ""
        return (cand if is_valid_repo_id(cand) else ""), "huggingface"

    cand = s.strip("/")
    if not is_valid_repo_id(cand):
        return "", detected or "huggingface"
    return cand, detected or "huggingface"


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


_ORIG_HTTP_JSON = _http_json


def clean_readme_excerpt(raw_md: str, max_len: int = 1600) -> str:
    if not raw_md:
        return ""
    text = raw_md.strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()
    text = _HTML_TAG_RE.sub(" ", text)
    text = _MD_IMG_RE.sub("", text)
    text = _MULTI_NL_RE.sub("\n\n", text).strip()
    return text[:max_len]


def _extract_param_count_from_name(name: str) -> int:
    m_moe = _PARAM_MOE_RE.search(name)
    if m_moe:
        experts = int(m_moe.group(1))
        val = float(m_moe.group(2))
        unit = m_moe.group(3).upper()
        mult = 1_000_000_000 if unit == "B" else 1_000_000
        return int(experts * val * mult)
    m = _PARAM_SIMPLE_RE.search(name)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    if unit == "B":
        return int(val * 1_000_000_000)
    if unit == "M":
        return int(val * 1_000_000)
    return 0


def _estimate_gguf_representative_gb(gguf_entries: list[tuple[str, float]]) -> float:
    """Estimate single-variant size (GB) for a multi-quant GGUF repo without summing all variants."""
    groups: dict[str, float] = {}
    for fname, size_gb in gguf_entries:
        low = fname.lower()
        if size_gb <= 0 or "mmproj" in low or "imatrix" in low:
            continue
        key = _GGUF_SHARD_RE.sub(".gguf", low)
        groups[key] = groups.get(key, 0.0) + size_gb
    if not groups:
        return 0.0
    for marker in ("ud-q4_k_m", "q4_k_m", "q4_k_s", "iq4_xs", "q4_0", "q4"):
        for k, sz in groups.items():
            if marker in k:
                return round(sz, 2)
    ordered = sorted(groups.values())
    return round(ordered[len(ordered) // 2], 2)


def _infer_bytes_per_param(meta: dict[str, Any], repo_id: str, *, is_gguf: bool) -> float:
    if is_gguf:
        return 0.62
    rid_low = (repo_id or "").lower()
    tags_set = {str(t).lower() for t in (meta.get("tags") or [])}
    if _QUANT_4BIT_RE.search(rid_low) or (
        tags_set & {"awq", "gptq", "4-bit", "bitsandbytes"}
    ):
        return 0.62
    if _QUANT_8BIT_RE.search(rid_low) or (
        tags_set & {"fp8", "8-bit"}
    ):
        return 1.12
    return 2.15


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
        bytes_per_param = _infer_bytes_per_param(meta, repo_id, is_gguf=is_gguf)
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


def validate_hf_endpoint(hf_endpoint: str) -> str:
    """Validate optional custom HF endpoint: only https:// with non-loopback/non-metadata hosts."""
    raw = (hf_endpoint or "").strip().rstrip("/")
    if not raw:
        return ""
    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise ValueError(f"HF endpoint must use https:// (got {raw!r})")
    if parsed.username or parsed.password:
        raise ValueError("HF endpoint must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("HF endpoint must not include query or fragment")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"HF endpoint is missing a hostname: {raw!r}")
    if (
        host in ("localhost", "localhost.localdomain", "metadata", "metadata.google.internal")
        or host.endswith(".localhost")
    ):
        raise ValueError(f"HF endpoint host is not allowed: {host!r}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and (
        ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved
    ):
        raise ValueError(f"HF endpoint IP address is not allowed: {host!r}")
    return raw


def _hf_host_entries(hf_endpoint: str = "", *, has_token: bool = False) -> list[tuple[str, bool]]:
    """Return `(host_url, allow_bearer_token)` pairs.

    Bearer tokens are ONLY sent to `https://huggingface.co` or an explicitly configured
    valid `https://` endpoint — NEVER to the automatic `https://hf-mirror.com` fallback.
    """
    entries: list[tuple[str, bool]] = []
    explicit_raw = (hf_endpoint or os.environ.get("HF_ENDPOINT", "")).strip()
    if explicit_raw:
        ep = validate_hf_endpoint(explicit_raw)
        if ep:
            entries.append((ep, True))
    if not any(h == "https://huggingface.co" for h, _ in entries):
        entries.append(("https://huggingface.co", True))
    if not any(h == "https://hf-mirror.com" for h, _ in entries):
        entries.append(("https://hf-mirror.com", False))
    if _http_json is _ORIG_HTTP_JSON and len(entries) > 1 and not has_token:
        now = time.monotonic()
        with _CACHE_LOCK:
            healthy = [e for e in entries if _HF_HOST_FAIL_UNTIL.get(e[0], 0.0) <= now]
            unhealthy = [e for e in entries if _HF_HOST_FAIL_UNTIL.get(e[0], 0.0) > now]
        if healthy and unhealthy:
            entries = healthy + unhealthy
    return entries


def _mark_hf_host_failed(host: str) -> None:
    if _http_json is _ORIG_HTTP_JSON:
        with _CACHE_LOCK:
            _HF_HOST_FAIL_UNTIL[host] = time.monotonic() + _HF_HOST_FAIL_TTL


def _mark_hf_host_ok(host: str) -> None:
    if _http_json is _ORIG_HTTP_JSON:
        with _CACHE_LOCK:
            _HF_HOST_FAIL_UNTIL.pop(host, None)


def _hf_hosts(hf_endpoint: str = "") -> list[str]:
    return [host for host, _ in _hf_host_entries(hf_endpoint)]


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
    tok = (token or "").strip()
    cache_key = None
    if _http_json is _ORIG_HTTP_JSON and not tok:
        eff_ep = (hf_endpoint or os.environ.get("HF_ENDPOINT", "")).strip()
        cache_key = ("hf", cat, sq, lim, eff_ep, round(float(target_vram_gb or 0.0), 1))
        now = time.monotonic()
        with _CACHE_LOCK:
            cached = _SEARCH_CACHE.get(cache_key)
            if cached and cached[0] > now:
                return [dict(item) for item in cached[1]]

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

    host_entries = _hf_host_entries(hf_endpoint, has_token=bool(tok))

    def _fetch_qpath(qpath: str) -> list[Any] | None:
        for host, allow_auth in host_entries:
            req_headers = {"Authorization": f"Bearer {tok}"} if (tok and allow_auth) else {}
            try:
                data = _http_json(f"{host}{qpath}", headers=req_headers, timeout=10.0)
                if isinstance(data, list):
                    _mark_hf_host_ok(host)
                    return data
            except urllib.error.HTTPError as he:
                code = he.code
                if getattr(he, "fp", None) is not None:
                    with contextlib.suppress(Exception):
                        he.close()
                if code in (401, 403, 404) and (allow_auth or not tok):
                    break
                continue
            except (urllib.error.URLError, TimeoutError, OSError):
                _mark_hf_host_failed(host)
                continue
            except _HTTP_ERRORS:
                continue
        return None

    if len(qpaths) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(qpaths)) as pool:
            fetched_lists = list(pool.map(_fetch_qpath, qpaths))
    else:
        fetched_lists = [_fetch_qpath(qpaths[0])]

    results: list[dict[str, Any]] = []
    seen: set[str] = set()

    for arr in fetched_lists:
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
                break
        if len(results) >= lim:
            break

    if cache_key is not None and results:
        with _CACHE_LOCK:
            if len(_SEARCH_CACHE) >= _SEARCH_CACHE_MAX:
                _SEARCH_CACHE.pop(next(iter(_SEARCH_CACHE)))
            _SEARCH_CACHE[cache_key] = (time.monotonic() + _SEARCH_CACHE_TTL, [dict(r) for r in results])
    return results


def fetch_huggingface_model_detail(
    repo_id: str,
    token: str = "",
    hf_endpoint: str = "",
    target_vram_gb: float = 0.0,
    max_weight_files: int = 40,
) -> dict[str, Any]:
    clean_id, _ = normalize_repo_id(repo_id, source="huggingface")
    if not is_valid_repo_id(clean_id):
        return {"ok": False, "error": "Invalid HuggingFace Repo ID"}
    tok = (token or "").strip()
    try:
        host_entries = _hf_host_entries(hf_endpoint, has_token=bool(tok))
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    meta = None
    used_host = host_entries[0][0]
    used_allow_auth = host_entries[0][1]
    last_http_code = 0
    for host, allow_auth in host_entries:
        req_headers = {"Authorization": f"Bearer {tok}"} if (tok and allow_auth) else {}
        try:
            data = _http_json(f"{host}/api/models/{clean_id}?blobs=true", headers=req_headers, timeout=12.0)
            if isinstance(data, dict):
                _mark_hf_host_ok(host)
                meta = data
                used_host = host
                used_allow_auth = allow_auth
                break
        except urllib.error.HTTPError as he:
            last_http_code = he.code
            if getattr(he, "fp", None) is not None:
                with contextlib.suppress(Exception):
                    he.close()
            if last_http_code in (401, 403, 404) and (allow_auth or not tok):
                break
            continue
        except (urllib.error.URLError, TimeoutError, OSError):
            _mark_hf_host_failed(host)
            continue
        except _HTTP_ERRORS:
            continue
    if not meta:
        if last_http_code in (401, 403):
            if not tok:
                return {
                    "ok": False,
                    "error": (
                        f"Authentication required for gated/private HuggingFace repo {clean_id} "
                        f"(HTTP {last_http_code}). Please provide a HuggingFace token."
                    ),
                }
            return {
                "ok": False,
                "error": (
                    f"Access denied for HuggingFace repo {clean_id} (HTTP {last_http_code}). "
                    f"Accept the model license on huggingface.co and verify token permissions."
                ),
            }
        if last_http_code == 404:
            return {"ok": False, "error": f"HuggingFace repo not found: {clean_id} (HTTP 404)"}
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
    gguf_sizes: list[tuple[str, float]] = []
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
        if fl.endswith(".gguf"):
            gguf_sizes.append((fname, size_gb))
        if max_weight_files <= 0 or len(weight_files) < max_weight_files:
            vneed = round(size_gb * 1.12 + 1.0, 1) if size_gb > 0 else 0.0
            f_status, f_zh, f_en = classify_vram_fit(vneed, target_vram_gb=target_vram_gb)
            weight_files.append(
                {"filename": fname, "size_gb": size_gb, "fit_status": f_status, "fit_zh": f_zh, "fit_en": f_en}
            )

    if is_gguf:
        fallback_gb = _estimate_gguf_representative_gb(gguf_sizes)
    else:
        fallback_gb = round(total_w_gb, 2) if total_w_gb > 0 else used_storage_gb
    sizing = analyze_model_sizing(
        meta, rid, is_gguf=is_gguf, fallback_storage_gb=fallback_gb, target_vram_gb=target_vram_gb
    )

    readme = ""
    readme_headers = {"Authorization": f"Bearer {tok}"} if (tok and used_allow_auth) else {}
    with contextlib.suppress(*_HTTP_ERRORS):
        readme = clean_readme_excerpt(
            _http_text(f"{used_host}/{rid}/raw/main/README.md", headers=readme_headers, timeout=6.0)
        )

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
    max_weight_files: int = 40,
) -> dict[str, Any]:
    clean_id, _ = normalize_repo_id(repo_id, source="modelscope")
    if not is_valid_repo_id(clean_id):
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
    gguf_sizes: list[tuple[str, float]] = []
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
            fl = fname.lower()
            if not fl.endswith((".gguf", ".safetensors", ".bin", ".pth")):
                continue
            total_w_gb += size_gb
            if fl.endswith(".gguf"):
                gguf_sizes.append((fname, size_gb))
            if max_weight_files <= 0 or len(weight_files) < max_weight_files:
                vneed = round(size_gb * 1.12 + 1.0, 1) if size_gb > 0 else 0.0
                f_status, f_zh, f_en = classify_vram_fit(vneed, target_vram_gb=target_vram_gb)
                weight_files.append(
                    {"filename": fname, "size_gb": size_gb, "fit_status": f_status, "fit_zh": f_zh, "fit_en": f_en}
                )

    if is_gguf:
        fallback_gb = _estimate_gguf_representative_gb(gguf_sizes)
    else:
        fallback_gb = round(total_w_gb, 2) if total_w_gb > 0 else round(total_repo_gb, 2)
    sizing = analyze_model_sizing(
        {}, clean_id, is_gguf=is_gguf, fallback_storage_gb=fallback_gb, target_vram_gb=target_vram_gb
    )

    last_ts = meta.get("LastUpdatedTime") or meta.get("GmtModified") or ""
    last_mod = ""
    if isinstance(last_ts, (int, float)) and not isinstance(last_ts, bool) and last_ts > 0:
        ts_val = float(last_ts)
        if ts_val > 1e11:
            ts_val /= 1000.0
        with contextlib.suppress(OSError, OverflowError, ValueError):
            last_mod = datetime.datetime.fromtimestamp(
                ts_val, tz=datetime.timezone.utc  # noqa: UP017
            ).strftime("%Y-%m-%d")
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
    max_weight_files: int = 40,
) -> dict[str, Any]:
    clean_id, detected = normalize_repo_id(repo_id, source=source or "auto")
    if detected == "modelscope":
        return fetch_modelscope_model_detail(
            clean_id,
            token=token,
            target_vram_gb=target_vram_gb,
            max_weight_files=max_weight_files,
        )
    return fetch_huggingface_model_detail(
        clean_id,
        token=token,
        hf_endpoint=hf_endpoint,
        target_vram_gb=target_vram_gb,
        max_weight_files=max_weight_files,
    )


# MARK: - Fast, zero-import-torch environment & library version probe


_PEP503_SEP_RE = re.compile(r"[-_.]+")


def _normalize_dist_key(name: str) -> str:
    return _PEP503_SEP_RE.sub("-", (name or "").strip()).lower()


def _build_installed_dist_map() -> dict[str, str]:
    dist_map: dict[str, str] = {}
    with contextlib.suppress(OSError, ValueError):
        for dist in importlib.metadata.distributions():
            with contextlib.suppress(OSError, ValueError, AttributeError):
                meta = getattr(dist, "metadata", None)
                raw_name = (meta.get("Name") if meta is not None else None) or getattr(dist, "name", "")
                ver = getattr(dist, "version", "") or ""
                if raw_name and ver:
                    key = _normalize_dist_key(str(raw_name))
                    if key not in dist_map:
                        dist_map[key] = str(ver)
    return dist_map


def _pkg_version(dist_name: str, dist_map: dict[str, str] | None = None) -> str:
    if dist_map is not None:
        return dist_map.get(_normalize_dist_key(dist_name), "")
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
        m = _CUDA_VER_RE.search(banner)
        if m:
            cuda_drv = m.group(1)
    return driver, cuda_drv, compute_cap


def _probe_nvcc_version() -> str:
    if not shutil.which("nvcc"):
        return ""
    with contextlib.suppress(*_SUBPROC_ERRORS):
        out = subprocess.check_output(["nvcc", "--version"], text=True, stderr=subprocess.DEVNULL, timeout=3)
        m = _NVCC_REL_RE.search(out)
        if m:
            return m.group(1)
    return ""


def _parse_torch_cuda_from_version(torch_ver: str) -> str:
    m = _TORCH_CUDA_RE.search(torch_ver or "")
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


def _detect_serving_engines(dist_map: dict[str, str] | None = None) -> list[str]:
    engines: list[str] = []
    if shutil.which("vllm") or _pkg_version("vllm", dist_map):
        engines.append("vllm")
    if shutil.which("llama-server") or shutil.which("llama-cli"):
        engines.append("llamacpp")
    if _pkg_version("sglang", dist_map):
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
    dist_map = _build_installed_dist_map()

    core_libs = []
    torch_ver = ""
    for label, dist in CORE_ML_PACKAGES:
        v = _pkg_version(dist, dist_map)
        if v:
            core_libs.append({"name": label, "version": v})
            if label == "torch":
                torch_ver = v

    eco_libs = []
    for label, dist in ECOSYSTEM_ML_PACKAGES:
        v = _pkg_version(dist, dist_map)
        if v:
            eco_libs.append({"name": label, "version": v})

    custom_libs = []
    seen_custom: set[str] = set()
    for raw_pkg in extra_packages or []:
        pkg = raw_pkg.strip()
        if not pkg or pkg.lower() in seen_custom:
            continue
        seen_custom.add(pkg.lower())
        v = _pkg_version(pkg, dist_map)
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
        "serving_engines": _detect_serving_engines(dist_map),
        "suggested_model_dir": _suggest_model_dir(),
        "hf_endpoint": os.environ.get("HF_ENDPOINT", ""),
        "hf_transfer_enabled": os.environ.get("HF_HUB_ENABLE_HF_TRANSFER", "") in ("1", "true", "True"),
        "probed_at": datetime.datetime.now().strftime("%H:%M:%S"),
    }


def build_remote_env_probe_python(extra_packages: list[str] | None = None, backend: str = "ssh", host: str = "") -> str:
    """Return a fast (<200ms) self-contained Python snippet that prints RemoteEnvironmentInfo JSON."""
    dedup_extras: list[str] = []
    seen_extras: set[str] = set()
    for raw_pkg in extra_packages or []:
        pkg = raw_pkg.strip()
        if pkg and pkg.lower() not in seen_extras:
            seen_extras.add(pkg.lower())
            dedup_extras.append(pkg)
    extras_json = json.dumps(dedup_extras, ensure_ascii=False)
    core_json = json.dumps(list(CORE_ML_PACKAGES))
    eco_json = json.dumps(list(ECOSYSTEM_ML_PACKAGES))
    return f"""
import datetime, importlib.metadata, json, os, platform, re, shutil, subprocess
_dists = {{}}
_pep503 = re.compile(r"[-_.]+")
try:
    for _d in importlib.metadata.distributions():
        try:
            _m = getattr(_d, "metadata", None)
            _n = (_m.get("Name") if _m is not None else None) or getattr(_d, "name", "")
            _v = getattr(_d, "version", "") or ""
            if _n and _v:
                _k = _pep503.sub("-", str(_n).strip()).lower()
                if _k not in _dists: _dists[_k] = str(_v)
        except Exception:
            pass
except Exception:
    pass
def _pv(d):
    return _dists.get(_pep503.sub("-", d.strip()).lower(), "")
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


def _quote_shell_path(p: str) -> str:
    """Quote a shell path while preserving leading `~` / `~/` expansion via `$HOME`."""
    s = (p or "").strip()
    if s == "~":
        return '"$HOME"'
    if s.startswith("~/"):
        return '"$HOME"/' + shlex.quote(s[2:])
    return shlex.quote(s)


def slugify_repo(repo_id: str) -> str:
    slug = _SLUG_BAD_RE.sub("__", (repo_id or "").strip().strip("/"))
    slug = slug.strip(".")
    if not slug or slug in (".", "..") or ".." in slug:
        slug = _SLUG_DOTS_RE.sub("_", slug).strip("_")
    return slug or "model"


def build_download_shell_script(
    source: str,
    repo_id: str,
    dest_dir: str,
    *,
    include_pattern: str = "",
    token: str = "",
    token_file: str = "",
    hf_endpoint: str = "",
    revision: str = "",
    use_repo_subpath: bool = False,
) -> tuple[str, str]:
    """Return (shell_script, resolved_target_path) for resumable HF or ModelScope download."""
    clean_repo, detected_src = normalize_repo_id(repo_id, source=source or "huggingface")
    if not is_valid_repo_id(clean_repo):
        raise ValueError(f"Invalid repository ID: {repo_id!r}")

    valid_endpoint = validate_hf_endpoint(hf_endpoint) if (detected_src == "huggingface" and hf_endpoint) else ""
    base_dir = (dest_dir or "~/EpochDesk_Models").rstrip("/")
    subpath = clean_repo if use_repo_subpath else slugify_repo(clean_repo)
    target_path = f"{base_dir}/{subpath}"
    patterns = [p.strip() for p in re.split(r"[,;\s]+", include_pattern or "") if p.strip()]
    tok_file_clean = (token_file or "").strip()
    tok_direct = "" if tok_file_clean else (token or "").strip()

    env_exports = ["export PYTHONUNBUFFERED=1"]
    if tok_file_clean:
        q_tf = _quote_shell_path(tok_file_clean)
        env_exports.append(f"trap {shlex.quote(f'rm -f {q_tf}')} EXIT INT TERM")

    if detected_src == "huggingface":
        if valid_endpoint:
            env_exports.append(f"export HF_ENDPOINT={shlex.quote(valid_endpoint)}")
        if tok_direct:
            env_exports.append(f"export HF_TOKEN={shlex.quote(tok_direct)}")
        py_body = f"""
import importlib.util, inspect, os, subprocess, sys
if importlib.util.find_spec("hf_transfer") is not None:
    os.environ.setdefault("HF_HUB_ENABLE_HF_TRANSFER", "1")
dest = os.path.expanduser({json.dumps(target_path)})
os.makedirs(dest, exist_ok=True)
tok = ""
tok_file = {json.dumps(tok_file_clean)}
if tok_file:
    tf = os.path.expanduser(tok_file)
    try:
        with open(tf, "r", encoding="utf-8") as _tfh:
            tok = _tfh.read().strip()
    except OSError:
        tok = ""
    finally:
        try:
            os.unlink(tf)
        except OSError:
            pass
if not tok:
    tok = (os.environ.get("HF_TOKEN") or os.environ.get("EPOCHDESK_HUB_TOKEN") or "").strip()
try:
    from huggingface_hub import snapshot_download
except ImportError:
    print("[EpochDesk] Installing huggingface_hub...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "huggingface_hub"])
    from huggingface_hub import snapshot_download
repo_id = {json.dumps(clean_repo)}
kwargs = dict(repo_id=repo_id, local_dir=dest)
if "resume_download" in inspect.signature(snapshot_download).parameters:
    kwargs["resume_download"] = True
if {json.dumps(patterns)}:
    kwargs["allow_patterns"] = {json.dumps(patterns)}
if {json.dumps(revision or "")}:
    kwargs["revision"] = {json.dumps(revision or "")}
if tok:
    kwargs["token"] = tok
print(f"[EpochDesk][HF] Downloading {{repo_id}} -> {{dest}}")
path = snapshot_download(**kwargs)
print(f"[EpochDesk][DONE] Ready at: {{path}}")
""".strip()
    else:
        if tok_direct:
            env_exports.append(f"export MODELSCOPE_API_TOKEN={shlex.quote(tok_direct)}")
        py_body = f"""
import os, subprocess, sys
dest = os.path.expanduser({json.dumps(target_path)})
os.makedirs(dest, exist_ok=True)
tok = ""
tok_file = {json.dumps(tok_file_clean)}
if tok_file:
    tf = os.path.expanduser(tok_file)
    try:
        with open(tf, "r", encoding="utf-8") as _tfh:
            tok = _tfh.read().strip()
    except OSError:
        tok = ""
    finally:
        try:
            os.unlink(tf)
        except OSError:
            pass
if not tok:
    tok = (os.environ.get("MODELSCOPE_API_TOKEN") or os.environ.get("EPOCHDESK_HUB_TOKEN") or "").strip()
try:
    from modelscope.hub.snapshot_download import snapshot_download
    from modelscope.hub.api import HubApi
except ImportError:
    print("[EpochDesk] Installing modelscope...")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "modelscope"])
    from modelscope.hub.snapshot_download import snapshot_download
    from modelscope.hub.api import HubApi
if tok:
    try:
        HubApi().login(tok)
    except Exception as e:
        print(f"[EpochDesk][ModelScope] Token login warning: {{e}}")
repo_id = {json.dumps(clean_repo)}
kwargs = dict(model_id=repo_id, local_dir=dest)
if {json.dumps(patterns)}:
    kwargs["allow_patterns"] = {json.dumps(patterns)}
if {json.dumps(revision or "")}:
    kwargs["revision"] = {json.dumps(revision or "")}
print(f"[EpochDesk][ModelScope] Downloading {{repo_id}} -> {{dest}}")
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
    if not (1 <= port_i <= 65535):
        raise ValueError(f"Invalid port: {port_i} (must be 1-65535)")
    tp = max(1, int(tensor_parallel or 1))
    extra = (extra_args or "").strip()
    extra_tokens = shlex.split(extra) if extra else []
    extra_suffix = (" " + " ".join(shlex.quote(t) for t in extra_tokens)) if extra_tokens else ""

    if eng == "vllm":
        q_path = _quote_shell_path(model_path)
        return (
            f"vllm serve {q_path} --host {q_host} --port {port_i} "
            f"--tensor-parallel-size {tp} --trust-remote-code{extra_suffix}"
        )

    if eng == "llamacpp":
        target_file = (
            os.path.join(model_path, gguf_file)
            if (gguf_file and not os.path.isabs(gguf_file) and not gguf_file.startswith("~"))
            else (gguf_file or model_path)
        )
        if not target_file.lower().endswith(".gguf"):
            q_dir = _quote_shell_path(model_path)
            return (
                f'GGUF=$(find {q_dir} -maxdepth 2 -type f -iname "*.gguf" '
                f'! -iname "*mmproj*" ! -iname "*imatrix*" '
                f"| awk '{{p = ($0 ~ /00001-of-[0-9]+\\.gguf$/) ? 0 : 1; print p \"\\t\" $0}}' "
                f"| sort | head -n 1 | cut -f2-); "
                f'test -n "$GGUF" && llama-server -m "$GGUF" --host {q_host} --port {port_i} -ngl 999 -c 32768{extra_suffix}'
            )
        return f"llama-server -m {_quote_shell_path(target_file)} --host {q_host} --port {port_i} -ngl 999 -c 32768{extra_suffix}"

    if eng == "sglang":
        q_path = _quote_shell_path(model_path)
        return (
            f"python3 -m sglang.launch_server --model-path {q_path} "
            f"--host {q_host} --port {port_i} --tp {tp} --trust-remote-code{extra_suffix}"
        )

    if eng == "ollama":
        if gguf_file:
            target_file = (
                os.path.join(model_path, gguf_file)
                if (not os.path.isabs(gguf_file) and not gguf_file.startswith("~"))
                else gguf_file
            )
            base_name = os.path.basename((model_path or "").rstrip("/")) or os.path.basename(target_file)
            model_tag = re.sub(r"[^a-z0-9._-]+", "-", base_name.lower()).strip("-") or "epochdesk-model"
            q_target = _quote_shell_path(target_file)
            q_tag = shlex.quote(model_tag)
            ready_msg = shlex.quote(f"[EpochDesk] Ollama model ready: {model_tag}")
            return (
                f"export OLLAMA_HOST={shlex.quote(f'{host}:{port_i}')} && "
                f'mkdir -p "$HOME/.cache/epochdesk" && '
                f'OLLAMA_LOG=$(mktemp "$HOME/.cache/epochdesk/ollama_log_XXXXXX") && '
                f'MODELFILE=$(mktemp "$HOME/.cache/epochdesk/Modelfile_XXXXXX") && '
                f'{{ ollama serve >"$OLLAMA_LOG" 2>&1 & OLLAMA_PID=$!; '
                f"trap 'kill \"$OLLAMA_PID\" 2>/dev/null || true; rm -f \"$MODELFILE\"' EXIT INT TERM; "
                f'i=0; while [ "$i" -lt 30 ]; do ollama list >/dev/null 2>&1 && break; '
                f'kill -0 "$OLLAMA_PID" 2>/dev/null || break; sleep 0.5; i=$((i+1)); done; '
                f"printf 'FROM %s\\n' {q_target} > \"$MODELFILE\" && "
                f'ollama create {q_tag} -f "$MODELFILE" && '
                f'echo {ready_msg} && wait "$OLLAMA_PID"; }}'
            )
        return f"export OLLAMA_HOST={shlex.quote(f'{host}:{port_i}')}; ollama serve{extra_suffix}"

    if eng == "comfyui":
        cdir = (comfy_dir or "~/ComfyUI").strip()
        q_cdir = _quote_shell_path(cdir)
        link_cmd = ""
        if model_path and model_path.strip():
            q_mpath = _quote_shell_path(model_path.strip())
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
    eff_token = getattr(args, "token", "") or os.environ.get("EPOCHDESK_HUB_TOKEN", "")
    if args.cmd == "search":
        models = search_models(
            source=args.source,
            category=args.category,
            search_query=args.query,
            limit=args.limit,
            token=eff_token,
            hf_endpoint=args.hf_endpoint,
            target_vram_gb=args.target_vram_gb,
        )
        print(json.dumps({"ok": True, "source": args.source, "models": models}, ensure_ascii=False))
        return 0
    if args.cmd == "detail":
        res = fetch_model_detail(
            source=args.source,
            repo_id=args.repo_id,
            token=eff_token,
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
