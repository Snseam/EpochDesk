#!/usr/bin/env python3
"""End-to-end & unit tests for EpochDesk Research Cockpit (`research_server.py`, `research_sdk.py`, `research_ui/`)."""

import struct
import sys
import threading
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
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


def _make_fake_tfevents(records: list[tuple[int, str, float]]) -> bytes:
    """Build valid TFRecord Event protobuf bytes with scalar Summary values."""
    chunks = bytearray()
    for step, tag, val in records:
        tag_bytes = tag.encode("utf-8")
        # Summary.Value: field 1 (tag, wire 2), field 2 (simple_value, wire 5)
        val_msg = b"\x0a" + _varint(len(tag_bytes)) + tag_bytes + b"\x15" + struct.pack("<f", val)
        # Summary: field 1 (value, wire 2)
        summary_msg = b"\x0a" + _varint(len(val_msg)) + val_msg
        # Event: field 1 (wall_time, wire 1), field 2 (step, wire 0), field 5 (summary, wire 2)
        event_msg = (
            b"\x09" + struct.pack("<d", 1700000000.0 + step)
            + b"\x10" + _varint(step)
            + b"\x2a" + _varint(len(summary_msg)) + summary_msg
        )
        chunks.extend(struct.pack("<QI", len(event_msg), 0))
        chunks.extend(event_msg)
        chunks.extend(struct.pack("<I", 0))
    return bytes(chunks)


def test_lttb_downsampling_performance_and_bounds():
    pts = [(float(i), float((i % 100) / 10.0)) for i in range(50000)]
    t0 = time.time()
    ds = research_server.downsample_lttb(pts, 1500)
    elapsed = time.time() - t0
    assert len(ds) == 1500
    assert ds[0] == pts[0]
    assert ds[-1] == pts[-1]
    assert elapsed < 1.0


def test_multiseed_aggregation_mean_iqm_ci():
    s1 = [(0.0, 10.0), (100.0, 110.0)]
    s2 = [(0.0, 20.0), (100.0, 120.0)]
    s3 = [(0.0, 30.0), (100.0, 130.0)]
    s4 = [(0.0, 40.0), (100.0, 140.0)]
    band = research_server.aggregate_multiseed([s1, s2, s3, s4], num_points=11, mode="iqm")
    assert len(band) == 11
    assert abs(band[0]["mean"] - 25.0) < 1e-4
    assert abs(band[0]["iqm"] - 25.0) < 1e-4
    assert band[0]["iqm_fallback"] is False
    assert abs(band[-1]["mean"] - 125.0) < 1e-4
    assert band[-1]["high"] > band[-1]["center"] > band[-1]["low"]

    small_band = research_server.aggregate_multiseed([s1, s2, s3], num_points=11, mode="iqm")
    assert small_band[0]["iqm_fallback"] is True
    assert abs(small_band[0]["iqm"] - small_band[0]["mean"]) < 1e-6


def test_tfevents_scalar_parser():
    raw = _make_fake_tfevents([(10, "train/loss", 1.25), (20, "train/loss", 0.75)])
    parsed = research_server.parse_tfevents_scalars(raw)
    assert len(parsed) == 2
    assert parsed[0]["key"] == "train/loss"
    assert parsed[0]["step"] == 10
    assert abs(parsed[0]["value"] - 1.25) < 1e-5
    assert abs(parsed[1]["value"] - 0.75) < 1e-5


def test_stdout_regex_and_alerts():
    m, step, ep, alert = research_server.parse_stdout_metrics("epoch=2 step=120 loss=0.4521 lr=1.5e-4 grad_norm=1.2")
    assert step == 120
    assert ep == 2.0
    assert abs(m["loss"] - 0.4521) < 1e-6
    assert abs(m["lr"] - 1.5e-4) < 1e-9
    assert alert is None

    _, _, _, alert_oom = research_server.parse_stdout_metrics("torch.cuda.OutOfMemoryError: CUDA out of memory.")
    assert alert_oom == "oom"

    _, _, _, alert_nan = research_server.parse_stdout_metrics("step=200 loss=nan")
    assert alert_nan == "nan"


def test_latex_table_exporter_highlights_best_and_second():
    runs = [
        {"id": "r1", "name": "Base", "summary_metrics": {"val_loss": 1.40, "gsm8k": 0.70}},
        {"id": "r2", "name": "Ours_A", "summary_metrics": {"val_loss": 1.15, "gsm8k": 0.82}},
        {"id": "r3", "name": "Ours_B", "summary_metrics": {"val_loss": 1.22, "gsm8k": 0.78}},
    ]
    tex = research_server.generate_latex_table(runs, ["val_loss", "gsm8k"])
    assert r"\toprule" in tex
    assert r"\textbf{1.1500}" in tex  # lower loss is better
    assert r"\underline{1.2200}" in tex
    assert r"\textbf{0.8200}" in tex  # higher gsm8k is better
    assert r"\underline{0.7800}" in tex


def test_idea_markdown_roundtrip():
    md = research_server.render_idea_markdown(
        {
            "id": "IDEA-007",
            "title": "Test Hypothesis",
            "status": "testing",
            "domain": "rl",
            "priority": "high",
            "kill_test": "reward > 200",
            "papers": ["https://arxiv.org/abs/2402.03300"],
            "linked_runs": ["run_a"],
            "body": "Comparing @run_a against @run_b.",
        }
    )
    parsed = research_server.parse_idea_markdown(md, "IDEA-007")
    assert parsed["id"] == "IDEA-007"
    assert parsed["status"] == "testing"
    assert "run_a" in parsed["linked_runs"]
    assert "run_b" in parsed["linked_runs"]


def test_full_http_server_sdk_demo_and_wrap(tmp_path):
    httpd, store = research_server.create_server(
        host="127.0.0.1",
        port=0,
        workspace_root=tmp_path,
        active_workspace="unit_ws",
    )
    port = httpd.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()

    try:
        # 1. Health & static HTML UI
        health = research_sdk._http_json(f"{base_url}/health")
        assert health["ok"] is True
        html_home = urllib.request.urlopen(f"{base_url}/", timeout=5).read().decode("utf-8")
        assert "EpochDesk" in html_home

        # 2. Seed all 4 domains via demo helper
        demo = research_sdk.seed_demo_data(base_url)
        assert demo["llm_runs"] == 3
        assert demo["rl_runs"] == 6
        assert demo["sys_runs"] == 4

        # 3. Verify results.tsv auto-sync
        tsv_path = tmp_path / "unit_ws" / "results.tsv"
        assert tsv_path.is_file()
        assert "llm_grpo_cosine" in tsv_path.read_text(encoding="utf-8")

        # 4. Verify Diff engine (only changed hyperparams + git.diff)
        diff = research_sdk._http_json(f"{base_url}/api/diff?run_ids=llm_sft_baseline,llm_grpo_cosine")
        assert "lr" in diff["changed_config"]
        assert "batch_size" in diff["common_config"]
        assert "+scheduler = 'cosine_warmup'" in diff["git_diffs"]["llm_grpo_cosine"]

        # 5. Verify RL multi-seed grouped metrics API
        rl_m = research_sdk._http_json(f"{base_url}/api/metrics?group_by=group_id&agg=mean_std&x_axis=env_step")
        assert any(g["group_id"] == "grpo_shaped" and g["n_seeds"] == 3 for g in rl_m["grouped"])

        # 6. Verify HTML report served via /artifacts/
        reps = research_sdk._http_json(f"{base_url}/api/reports")["reports"]
        assert len(reps) >= 1
        rep_html = urllib.request.urlopen(reps[0]["url"], timeout=5).read().decode("utf-8")
        assert "Flamegraph" in rep_html

        # 7. Verify heuristic GPU/IO bottleneck telemetry diagnosis
        for _ in range(5):
            tel = research_sdk._http_json(
                f"{base_url}/api/telemetry",
                method="POST",
                payload={"source": "ssh", "gpu_name": "A100", "gpu_util": 12.0, "vram_used_gb": 50.0, "vram_total_gb": 80.0},
            )
        assert tel["tick"]["diagnosis"]["status"] == "io_bottleneck"

        # 8. Verify CSV import
        imp = research_sdk._http_json(
            f"{base_url}/api/import",
            method="POST",
            payload={"format": "csv", "run_name": "csv_test", "content": "step,loss,acc\n1,0.9,0.5\n2,0.5,0.8\n"},
        )
        assert imp["ok"] is True
        assert imp["ingested_points"] == 4
        assert imp["run"]["compute_source"] == "import"
        assert imp["run"]["status"] == "done"
        assert imp["run"]["duration_sec"] == 0.0  # CSV has no wall_time, so duration stays unknown

        # 9. Verify zero-code-change CLI wrap
        rc = research_sdk.wrap_command(
            [sys.executable, "-c", "print('step=1 loss=0.88'); print('step=2 loss=0.41')"],
            name="wrapped_mock",
            domain="llm",
            server_url=base_url,
        )
        assert rc == 0
        # No --project: the run is routed to the "default" workspace, not to whatever the UI shows.
        runs = research_sdk._http_json(f"{base_url}/api/runs?q=wrapped_mock&workspace=default")["runs"]
        assert len(runs) == 1
        assert runs[0]["status"] == "done"
        assert abs(runs[0]["summary_metrics"]["loss"] - 0.41) < 1e-5
        # 10. Verify bilingual i18n assets are served cleanly
        index_html = urllib.request.urlopen(f"{base_url}/", timeout=5).read().decode("utf-8")
        assert '<script src="/i18n.js"></script>' in index_html
        assert 'data-i18n-en="Live"' in index_html
        assert 'data-i18n-en="Runs"' in index_html
        assert 'data-i18n-en="Papers"' in index_html
        i18n_js = urllib.request.urlopen(f"{base_url}/i18n.js", timeout=5).read().decode("utf-8")
        assert "window.setEpochDeskLang" in i18n_js

        # 11. Verify transparent HTTP gzip compression on large responses when requested
        import gzip as _gzip
        req = urllib.request.Request(f"{base_url}/app.js", headers={"Accept-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.headers.get("Content-Encoding") == "gzip"
            raw_js = _gzip.decompress(resp.read()).decode("utf-8")
            assert "renderLiveView" in raw_js
    finally:
        httpd.shutdown()
        httpd.server_close()



def test_single_step_ci_matches_multistep_sample_statistics():
    series = [[(0, 1.0)], [(0, 3.0)]]
    one = research_server.aggregate_multiseed(series, mode="ci95")[0]
    two = research_server.aggregate_multiseed([[(0, 1.0), (1, 1.0)], [(0, 3.0), (1, 3.0)]], mode="ci95")[0]
    assert one == two
    assert (one["low"], one["high"], one["std"]) == (-10.706, 14.706, 1.414214)
    assert research_server.aggregate_multiseed([[(4, 3.0)]], mode="ci95")[0]["low"] == 3.0


def test_telemetry_isolates_devices_and_workspaces_and_masks_legacy_email(tmp_path):
    store = research_server.ResearchStore(tmp_path)
    tick = {"source": "ssh", "host": "lab", "gpu_name": "A", "gpu_util": 10, "vram_used_gb": 5, "vram_total_gb": 8}
    for _ in range(4):
        store.record_telemetry(tick)
        store.record_telemetry({**tick, "host": "second", "gpu_util": 99})
    assert store.get_recent_telemetry()["diagnosis"]["status"] == "healthy"
    assert store.record_telemetry(tick)["diagnosis"]["status"] == "io_bottleneck"
    assert store.record_telemetry({**tick, "gpu_name": "B"})["diagnosis"]["status"] == "ok"
    assert store.record_telemetry(tick, ws_name="other")["diagnosis"]["status"] == "ok"
    for _ in range(4):
        masked = store.record_telemetry({**tick, "source": "colab", "host": "sample@example.invalid", "gpu_util": 0})
    assert masked["host"] == "colab" and masked["gpu_util"] is None
    assert masked["diagnosis"]["status"] == "healthy"
    conn = store._get_conn()
    assert not conn.execute("SELECT 1 FROM hardware_ticks WHERE host LIKE '%@%'").fetchone()
    conn.execute("UPDATE hardware_ticks SET host='legacy@example.invalid', gpu_util=0 WHERE source='colab'")
    recent = store.get_recent_telemetry()
    assert "@" not in str(recent) and recent["ticks"][-1]["gpu_util"] is None
