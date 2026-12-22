"""Unit and HTTP integration tests for zero-code active training probing (`live_probe.py`)."""

from __future__ import annotations

import base64
import json
import struct
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import live_probe
import research_sdk
import research_server


def _varint(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _make_tfevents_v1(records: list[tuple[int, str, float]]) -> bytes:
    chunks = bytearray()
    for step, tag, val in records:
        tag_b = tag.encode("utf-8")
        val_msg = b"\x0a" + _varint(len(tag_b)) + tag_b + b"\x15" + struct.pack("<f", val)
        summary_msg = b"\x0a" + _varint(len(val_msg)) + val_msg
        event_msg = (
            b"\x09" + struct.pack("<d", 1700000000.0 + step)
            + b"\x10" + _varint(step)
            + b"\x2a" + _varint(len(summary_msg)) + summary_msg
        )
        chunks.extend(struct.pack("<QI", len(event_msg), 0))
        chunks.extend(event_msg)
        chunks.extend(struct.pack("<I", 0))
    return bytes(chunks)


def _make_tfevents_v2_tensor(step: int, tag: str, val: float) -> bytes:
    """Build a TF2/PyTorch TensorProto scalar summary (field 8) record."""
    tag_b = tag.encode("utf-8")
    # TensorProto: field 1 dtype=DT_FLOAT(1), field 4 tensor_content=4-byte float32
    content = struct.pack("<f", val)
    tensor_msg = b"\x08\x01" + b"\x22" + _varint(len(content)) + content
    # Summary.Value: field 1 tag, field 8 tensor (0x42 = (8<<3)|2)
    val_msg = b"\x0a" + _varint(len(tag_b)) + tag_b + b"\x42" + _varint(len(tensor_msg)) + tensor_msg
    summary_msg = b"\x0a" + _varint(len(val_msg)) + val_msg
    event_msg = (
        b"\x09" + struct.pack("<d", 1700000000.0 + step)
        + b"\x10" + _varint(step)
        + b"\x2a" + _varint(len(summary_msg)) + summary_msg
    )
    return struct.pack("<QI", len(event_msg), 0) + event_msg + struct.pack("<I", 0)


# ---------------------------------------------------------------------------
# Incremental Parser Tests
# ---------------------------------------------------------------------------


def test_parse_tfevents_incremental_handles_partial_tail_and_v2_tensor():
    rec1 = _make_tfevents_v1([(10, "train/loss", 2.5)])
    rec2 = _make_tfevents_v2_tensor(20, "train/loss", 1.25)
    full = rec1 + rec2

    # Cut right in the middle of rec2 to simulate a concurrent flush
    partial = full[: len(rec1) + 7]
    items1, consumed1 = live_probe.parse_tfevents_incremental(partial)
    assert len(items1) == 1
    assert items1[0]["step"] == 10.0
    assert abs(items1[0]["value"] - 2.5) < 1e-5
    assert consumed1 == len(rec1)

    # Next poll starts from consumed1 and parses rec2 cleanly
    items2, consumed2 = live_probe.parse_tfevents_incremental(full[consumed1:])
    assert len(items2) == 1
    assert items2[0]["step"] == 20.0
    assert abs(items2[0]["value"] - 1.25) < 1e-5
    assert consumed2 == len(rec2)


def test_parse_trainer_state_incremental():
    doc1 = {
        "log_history": [
            {"loss": 1.8, "learning_rate": 2e-5, "epoch": 0.5, "step": 50},
            {"eval_loss": 1.6, "epoch": 1.0, "step": 100},
        ]
    }
    items1, seen1 = live_probe.parse_trainer_state(json.dumps(doc1).encode(), 0)
    assert seen1 == 2
    assert len(items1) == 2
    assert items1[0]["step"] == 50.0
    assert items1[0]["metrics"]["loss"] == 1.8
    assert items1[1]["metrics"]["eval_loss"] == 1.6

    doc2 = {
        "log_history": doc1["log_history"] + [{"loss": 1.2, "grad_norm": 0.7, "epoch": 1.5, "step": 150}]
    }
    items2, seen2 = live_probe.parse_trainer_state(json.dumps(doc2).encode(), seen1)
    assert seen2 == 3
    assert len(items2) == 1
    assert items2[0]["step"] == 150.0
    assert items2[0]["metrics"]["grad_norm"] == 0.7


def test_parse_jsonl_incremental_wandb_and_partial_line():
    raw = (
        b'{"_step": 10, "_timestamp": 1700000010, "train/loss": 0.9, "nested": {"acc": 0.75}, "flag": true}\n'
        b'{"_step": 20, "train/loss": 0.6'  # incomplete trailing line
    )
    items1, consumed1, lc1, alerts1 = live_probe.parse_jsonl_incremental(raw, 0)
    assert len(items1) == 1
    assert items1[0]["step"] == 10.0
    assert items1[0]["metrics"] == {"train/loss": 0.9, "nested/acc": 0.75}
    assert consumed1 == raw.find(b"\n") + 1
    assert lc1 == 10
    assert alerts1 == []

    rest = raw[consumed1:] + b', "eval/loss": 0.55}\n'
    items2, consumed2, lc2, _ = live_probe.parse_jsonl_incremental(rest, lc1)
    assert len(items2) == 1
    assert items2[0]["step"] == 20.0
    assert items2[0]["metrics"]["eval/loss"] == 0.55
    assert consumed2 == len(rest)
    assert lc2 == 20


def test_parse_csv_incremental_ultralytics_padded_and_sparse():
    chunk1 = b"   epoch,   train/box_loss,   val/box_loss\n   1,   1.42,   \n"
    items1, c1, header1, lc1 = live_probe.parse_csv_incremental(chunk1, None, 0)
    assert header1 == ["epoch", "train/box_loss", "val/box_loss"]
    assert len(items1) == 1
    assert items1[0]["step"] == 1.0
    assert items1[0]["metrics"] == {"train/box_loss": 1.42}
    assert c1 == len(chunk1)

    chunk2 = b"   2,   1.10,   1.25\n"
    items2, c2, header2, _ = live_probe.parse_csv_incremental(chunk2, header1, lc1)
    assert header2 == header1
    assert len(items2) == 1
    assert items2[0]["step"] == 2.0
    assert items2[0]["metrics"] == {"train/box_loss": 1.10, "val/box_loss": 1.25}
    assert c2 == len(chunk2)


def test_parse_stdout_incremental_hf_dict_ansi_and_alerts():
    raw = (
        b"\x1b[32mEpoch 1/3 | step=10 loss=1.45 lr=3e-4\x1b[0m\n"
        b"{'loss': 1.12, 'grad_norm': 0.85, 'learning_rate': 2.5e-05, 'epoch': 0.5}\n"
        b"[10:19:09] n_layers=64, n_heads=64, head_dim=128, depths={'d25': 15, 'd50': 31}\n"
        b"[10:39:53] [EVAL] 40/353 done (20.7m elapsed) | last m1=6.0 m2=7.5 m3=6.0\n"
        b"[10:50:00] SAVED | eval_a=0.6645 eval_b=0.7703 (\xce\x94score=-0.2061) | mean_attn=0.0492\n"
        b"model-00001.safetensors: 100%|####| 4.97G/4.97G [19:18<00:00, 8.05MB/s]\n"
        b"torch.cuda.OutOfMemoryError: CUDA out of memory.\n"
    )
    items, consumed, lc, alerts, tail = live_probe.parse_stdout_incremental(raw, 0)
    assert consumed == len(raw)
    assert len(items) == 4
    assert items[0]["step"] == 10.0
    assert items[0]["metrics"]["loss"] == 1.45
    assert items[1]["step"] == 11.0
    assert items[1]["metrics"]["loss"] == 1.12
    assert items[1]["metrics"]["grad_norm"] == 0.85
    # Model architecture banner with embedded depths={...} must be ignored
    assert all("d25" not in it["metrics"] for it in items)
    # Custom research key=value + progress_pct extracted cleanly
    assert items[2]["step"] == 40.0
    assert items[2]["metrics"]["m1"] == 6.0
    assert items[2]["metrics"]["m2"] == 7.5
    assert abs(items[2]["metrics"]["progress_pct"] - 11.33) < 0.02
    assert abs(items[3]["metrics"]["eval_a"] - 0.6645) < 1e-5
    assert abs(items[3]["metrics"]["mean_attn"] - 0.0492) < 1e-5
    assert lc == 41
    assert any(a["kind"] == "oom" for a in alerts)
    # tqdm download bar excluded from clean tail preview
    assert all("safetensors" not in ln for ln in tail)


def test_parse_tmux_snapshot_deduplicates_overlap():
    snap1 = "starting...\nstep=1 loss=2.0\nstep=2 loss=1.5\n"
    items1, tail1, lc1, _, _ = live_probe.parse_tmux_snapshot(snap1, [], 0)
    assert [i["step"] for i in items1] == [1.0, 2.0]

    snap2 = "step=1 loss=2.0\nstep=2 loss=1.5\nstep=3 loss=1.1\n"
    items2, tail2, lc2, _, _ = live_probe.parse_tmux_snapshot(snap2, tail1, lc1)
    assert [i["step"] for i in items2] == [3.0]
    assert items2[0]["metrics"]["loss"] == 1.1
    assert lc2 == 3
    assert tail2[-1] == "step=3 loss=1.1"


# ---------------------------------------------------------------------------
# End-to-End Manager + HTTP API Integration Tests (Offline Fake SSH Backend)
# ---------------------------------------------------------------------------


class FakeRemoteHost:
    """In-memory fake remote Linux GPU box for deterministic probe testing."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.alive_pids: set[int] = {12345, 12346}
        self.processes: list[dict[str, Any]] = []
        self.tmux_text: str = ""
        self.now_ts: float = 1700001000.0

    def handle_python(self, host: str, script: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        if "nvidia-smi" in script:
            return {
                "ok": True,
                "hostname": f"{host}.local",
                "probed_at": self.now_ts,
                "gpus": [
                    {
                        "index": 0,
                        "name": "NVIDIA A800-SXM4-80GB",
                        "util_pct": 98,
                        "vram_used_mb": 37190,
                        "vram_total_mb": 81920,
                        "temp_c": 74,
                        "power_w": 393.0,
                    }
                ],
                "processes": self.processes,
            }

        mode = payload.get("mode", "file")
        path = str(payload.get("path", ""))
        pid = int(payload.get("pid", 0) or 0)
        pid_alive = (pid in self.alive_pids) if pid > 0 else None

        if mode == "resolve":
            if path in self.files:
                return {"ok": True, "path": path, "kind": live_probe.infer_artifact_kind(path)}
            # Directory match
            prefix = path.rstrip("/") + "/"
            for fp in sorted(self.files):
                if fp.startswith(prefix):
                    return {"ok": True, "path": fp, "kind": live_probe.infer_artifact_kind(fp)}
            return {"ok": False, "error": f"Remote path not found: {path}"}

        if mode == "tmux":
            return {"ok": True, "text": self.tmux_text, "pid_alive": pid_alive}

        if path not in self.files:
            return {"ok": True, "exists": False, "pid_alive": pid_alive, "b64": "", "size": 0, "mtime": 0.0, "offset": 0, "has_more": False}

        data = self.files[path]
        if mode == "whole":
            return {
                "ok": True,
                "exists": True,
                "changed": True,
                "size": len(data),
                "mtime": self.now_ts,
                "pid_alive": pid_alive,
                "b64": base64.b64encode(data).decode("ascii"),
            }

        offset = int(payload.get("offset", 0) or 0)
        reset = False
        if len(data) < offset:
            offset = 0
            reset = True
        max_b = int(payload.get("max_bytes", 262144) or 262144)
        chunk = data[offset : offset + max_b]
        return {
            "ok": True,
            "exists": True,
            "reset": reset,
            "size": len(data),
            "mtime": self.now_ts,
            "offset": offset,
            "bytes_read": len(chunk),
            "has_more": (offset + len(chunk)) < len(data),
            "pid_alive": pid_alive,
            "b64": base64.b64encode(chunk).decode("ascii") if chunk else "",
        }


def test_probe_auto_discover_auto_attach_incremental_tail_and_auto_finish(tmp_path):
    store = research_server.ResearchStore(tmp_path, active_workspace="ws_probe")
    fake = FakeRemoteHost()
    tfev_path = "/workspace/runs/exp1/events.out.tfevents.1700"
    fake.files[tfev_path] = _make_tfevents_v1([(10, "train/loss", 2.1), (20, "train/loss", 1.7)])
    fake.processes = [
        {
            "pid": 12345,
            "gpu_indices": [0],
            "gpu_name": "NVIDIA A800-SXM4-80GB",
            "mem_mb": 30512,
            "user": "root",
            "elapsed_sec": 600,
            "cmd": "python3 train_sft.py --output_dir /workspace/runs/exp1",
            "short_name": "train_sft.py",
            "cwd": "/workspace",
            "category": "training",
            "tmux_target": "",
            "artifacts": [
                {"kind": "tfevents", "path": tfev_path, "size": len(fake.files[tfev_path]), "mtime": fake.now_ts, "source": "fd", "score": 125}
            ],
            "best_artifact": {"kind": "tfevents", "path": tfev_path, "size": len(fake.files[tfev_path]), "mtime": fake.now_ts, "source": "fd", "score": 125},
        },
        {
            # Inference server should NOT be auto-attached
            "pid": 12346,
            "gpu_indices": [0],
            "gpu_name": "NVIDIA A800-SXM4-80GB",
            "mem_mb": 6678,
            "user": "root",
            "elapsed_sec": 3600,
            "cmd": "python3 -m vllm.entrypoints.openai.api_server --port 8000",
            "short_name": "api_server",
            "cwd": "/workspace",
            "category": "service",
            "tmux_target": "",
            "artifacts": [
                {"kind": "stdout_log", "path": "/workspace/vllm.log", "size": 500, "mtime": fake.now_ts, "source": "fd1", "score": 85}
            ],
            "best_artifact": {"kind": "stdout_log", "path": "/workspace/vllm.log", "size": 500, "mtime": fake.now_ts, "source": "fd1", "score": 85},
        },
    ]

    deps = live_probe.ProbeDeps(
        list_connected_hosts=lambda: ["gpu-lab"],
        run_remote_python=fake.handle_python,
        now=lambda: fake.now_ts,
    )
    mgr = live_probe.LiveProbeManager(store, deps=deps, auto_start=False)

    # 1. Scan discovers both processes, auto-attaches ONLY training process 12345
    scan = mgr.scan_all_connected(ws_name="ws_probe")
    assert scan["ok"] is True
    assert len(scan["watchers"]) == 1
    w = scan["watchers"][0]
    assert w["pid"] == 12345
    assert w["points_ingested"] == 2
    assert w["artifact_kind"] == "tfevents"

    run = store.get_run(w["run_id"], ws_name="ws_probe")
    assert run is not None
    assert run["status"] == "running"
    assert run["domain"] == "llm"
    assert "auto-probe" in run["tags"]
    assert abs(run["summary_metrics"]["train/loss"] - 1.7) < 1e-5

    # 2. Append new tfevents record and poll incrementally — only 1 new point ingested
    fake.files[tfev_path] += _make_tfevents_v1([(30, "train/loss", 1.15)])
    poll_res = mgr.poll_watcher(w["id"], ws_name="ws_probe")
    assert poll_res["ok"] is True
    assert poll_res["ingested"] == 1
    run = store.get_run(w["run_id"], ws_name="ws_probe")
    assert abs(run["summary_metrics"]["train/loss"] - 1.15) < 1e-5

    # 3. Re-scanning must not duplicate the watcher
    scan2 = mgr.scan_host("gpu-lab", ws_name="ws_probe")
    assert scan2["auto_attached"] == []
    assert len(mgr.get_status(ws_name="ws_probe")["watchers"]) == 1

    # 4. Process exits -> after 2 idle polls, watcher stops and run finishes as "done"
    fake.alive_pids.discard(12345)
    p1 = mgr.poll_watcher(w["id"], ws_name="ws_probe")
    assert p1["finished"] is None
    p2 = mgr.poll_watcher(w["id"], ws_name="ws_probe")
    assert p2["finished"] == "done"
    run = store.get_run(w["run_id"], ws_name="ws_probe")
    assert run["status"] == "done"


def test_probe_http_endpoints_manual_dir_attach_ignore_and_origin_guard(tmp_path):
    httpd, store = research_server.create_server(
        host="127.0.0.1",
        port=0,
        workspace_root=tmp_path,
        active_workspace="ws_http",
        start_probe=False,
    )
    fake = FakeRemoteHost()
    log_path = "/workspace/runs/my_run/trainer_log.jsonl"
    fake.files[log_path] = (
        b'{"current_steps": 10, "loss": 1.9, "lr": 1e-4, "epoch": 0.2}\n'
        b'{"current_steps": 20, "loss": 1.3, "lr": 9e-5, "epoch": 0.4}\n'
    )

    store.probe_manager = live_probe.LiveProbeManager(
        store,
        deps=live_probe.ProbeDeps(
            list_connected_hosts=lambda: ["gpu-lab"],
            run_remote_python=fake.handle_python,
            now=lambda: fake.now_ts,
        ),
        auto_start=False,
    )

    port = httpd.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Cross-origin browser request to /api/probe/* must be rejected with 403
        bad_req = urllib.request.Request(
            f"{base_url}/api/probe/status",
            headers={"Origin": "https://evil.example"},
        )
        try:
            urllib.request.urlopen(bad_req, timeout=5)
            raise AssertionError("Expected HTTP 403 for non-loopback Origin")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403

        # 2. Telemetry with temp_c & power_w persists cleanly
        tel = research_sdk._http_json(
            f"{base_url}/api/telemetry",
            method="POST",
            payload={
                "source": "ssh",
                "host": "gpu-lab",
                "gpu_name": "NVIDIA A800-SXM4-80GB",
                "gpu_util": 99.0,
                "vram_used_gb": 36.3,
                "vram_total_gb": 80.0,
                "temp_c": 74.0,
                "power_w": 393.0,
                "hourly_cost": 5.59,
                "currency": "CNY",
            },
        )
        assert tel["ok"] is True
        assert tel["tick"]["temp_c"] == 74.0
        assert tel["tick"]["power_w"] == 393.0

        recent = research_sdk._http_json(f"{base_url}/api/telemetry?limit=5")
        assert recent["ticks"][-1]["temp_c"] == 74.0
        assert recent["ticks"][-1]["power_w"] == 393.0

        # 3. Manual attach by remote directory auto-resolves trainer_log.jsonl
        att = research_sdk._http_json(
            f"{base_url}/api/probe/attach",
            method="POST",
            payload={"host": "gpu-lab", "remote_path": "/workspace/runs/my_run"},
        )
        assert att["ok"] is True
        w = att["watcher"]
        assert w["artifact_kind"] == "trainer_log"
        assert w["remote_path"] == log_path
        assert w["points_ingested"] == 4  # 2 steps * (loss, lr)

        # 4. Config toggle + detach + ignore endpoints
        cfg = research_sdk._http_json(
            f"{base_url}/api/probe/config",
            method="POST",
            payload={"auto_track": False, "poll_interval_sec": 10},
        )
        assert cfg["auto_track"] is False
        assert cfg["poll_interval_sec"] == 10

        det = research_sdk._http_json(
            f"{base_url}/api/probe/detach",
            method="POST",
            payload={"watcher_id": w["id"], "mark_done": True},
        )
        assert det["ok"] is True

        ig = research_sdk._http_json(
            f"{base_url}/api/probe/ignore",
            method="POST",
            payload={"host": "gpu-lab", "pid": 12346},
        )
        assert ig["ok"] is True
        assert any(x["pid"] == 12346 for x in ig["ignored"])

        # 5. UI serves probe.js cleanly
        js = urllib.request.urlopen(f"{base_url}/probe.js", timeout=5).read().decode("utf-8")
        assert "probePanelHtml" in js
    finally:
        store.stop_probe()
        httpd.shutdown()
        httpd.server_close()
