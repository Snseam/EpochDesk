"""Comprehensive offline unit & integration tests for Machine Auto-Monitoring & Subscriptions.

Covers `machine_monitor.py`, `colab_bridge.py` monitor snapshot, `ssh_bridge.py` batch status,
`research_server.py` `/api/monitor/*` loopback-protected endpoints, and `epochdesk_mcp.py` tools.
Zero real network or SSH calls are performed.
"""

from __future__ import annotations

import copy
import http.client
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import machine_monitor
import research_server
import ssh_bridge


def _make_gpu(
    idx: int = 0,
    *,
    util: int = 0,
    vram_used: int = 100,
    vram_total: int = 81920,
    temp: int = 45,
    procs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "index": idx,
        "name": "NVIDIA A100-SXM4-80GB",
        "util_pct": util,
        "vram_used_mb": vram_used,
        "vram_total_mb": vram_total,
        "temp_c": temp,
        "power_w": 50.0,
        "processes": list(procs or []),
    }


def _make_colab_snap(
    *,
    logged_in: bool = True,
    eligible_gpus: list[str] | None = None,
    sessions: list[dict[str, Any]] | None = None,
    gpus: list[dict[str, Any]] | None = None,
    paid_balance: float | None = 100.0,
    burn_rate: float = 10.05,
    active_assignments: int | None = None,
    disk_free_gb: float = 80.0,
    disk_total_gb: float = 200.0,
) -> dict[str, Any]:
    sess_list = list(sessions or [])
    snap: dict[str, Any] = {
        "ok": True,
        "logged_in": logged_in,
        "burn_rate_hourly": burn_rate,
        "active_assignments": len(sess_list) if active_assignments is None else active_assignments,
        "sessions": sess_list,
        "gpus": list(gpus or []),
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
    }
    if eligible_gpus is not None:
        snap["eligible_gpus"] = list(eligible_gpus)
    if paid_balance is not None:
        snap["paid_balance"] = paid_balance
    return snap


def _make_ssh_snap(
    alias: str,
    *,
    ok: bool = True,
    gpus: list[dict[str, Any]] | None = None,
    disk_free_gb: float = 100.0,
    disk_total_gb: float = 500.0,
    hourly_cost: float = 0.0,
    currency: str = "CNY",
    error: str = "",
) -> dict[str, Any]:
    if not ok:
        return {"ok": False, "host": alias, "connected": False, "error": error or "Connection refused"}
    return {
        "ok": True,
        "host": alias,
        "connected": True,
        "hostname": alias,
        "gpus": list(gpus or []),
        "disk_free_gb": disk_free_gb,
        "disk_total_gb": disk_total_gb,
        "hourly_cost": hourly_cost,
        "currency": currency,
    }


class MonitorBaseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mon_dir = Path(self._tmp.name) / "monitor"
        env_patch = mock.patch.dict(os.environ, {"EPOCHDESK_MONITOR_DIR": str(self.mon_dir)})
        env_patch.start()
        self.addCleanup(env_patch.stop)


class TestConfigAndPersistence(MonitorBaseTestCase):
    def test_default_config_and_atomic_save_permissions(self) -> None:
        cfg = machine_monitor.load_config()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["poll_interval_sec"], 30)
        self.assertEqual(cfg["cooldown_minutes"], 15)
        self.assertFalse(cfg["notifications"]["webhook_enabled"])
        self.assertEqual(cfg["notifications"]["webhook_url"], "")
        self.assertEqual(cfg["notifications"]["webhook_channel"], "feishu")
        self.assertEqual(cfg["rules"]["idle_util_pct"], 15.0)
        self.assertEqual(cfg["rules"]["idle_vram_pct"], 12.0)
        self.assertEqual(cfg["rules"]["idle_minutes"], 10.0)
        self.assertEqual(cfg["rules"]["temp_threshold_c"], 85.0)
        self.assertEqual(cfg["rules"]["colab_balance_floor_cu"], 20.0)

        cfg["colab"]["subscribed_gpus"] = ["g4", "G4", "h100"]
        cfg["ssh_hosts"] = ["autodl1", {"alias": "lab-a100", "enabled": True, "auto_connect": True}]
        payload = machine_monitor.save_config(cfg)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["config"]["colab"]["subscribed_gpus"], ["G4", "H100"])
        self.assertEqual(
            payload["config"]["ssh_hosts"],
            [
                {"alias": "autodl1", "enabled": True, "auto_connect": False},
                {"alias": "lab-a100", "enabled": True, "auto_connect": True},
            ],
        )
        mode = stat.S_IMODE(machine_monitor.config_path().stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_cli_subcommands_round_trip(self) -> None:
        def run_cli(*argv: str) -> tuple[int, dict[str, Any]]:
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = machine_monitor.main(list(argv))
            return rc, json.loads(buf.getvalue())

        rc, st = run_cli("state")
        self.assertEqual(rc, 0)
        for key in ("ok", "error", "config", "colab_snapshot", "ssh_snapshots", "alerts", "new_alerts", "actions", "unread_count", "last_poll_at"):
            self.assertIn(key, st)

        rc, p1 = run_cli("set_colab_gpu", "--gpu", "g4", "--subscribed", "true")
        self.assertEqual((rc, p1["config"]["colab"]["subscribed_gpus"]), (0, ["G4"]))
        rc, p2 = run_cli("set_ssh_host", "--alias", "autodl1", "--subscribed", "true")
        self.assertEqual((rc, [h["alias"] for h in p2["config"]["ssh_hosts"]]), (0, ["autodl1"]))
        rc, p3 = run_cli("watch_process", "--backend", "ssh", "--target", "autodl1", "--pid", "4321", "--gpu-index", "1", "--user", "root", "--cmd", "python train.py")
        self.assertEqual((rc, len(p3["config"]["watched_processes"])), (0, 1))
        self.assertEqual(p3["config"]["watched_processes"][0]["id"], "ssh:autodl1:4321")

        rc, p4 = run_cli("unwatch_process", "--id", "ssh:autodl1:4321")
        self.assertEqual((rc, p4["config"]["watched_processes"]), (0, []))
        rc, _ = run_cli("mark_colab_release")
        self.assertEqual(rc, 0)
        rc, _ = run_cli("clear_alerts")
        self.assertEqual(rc, 0)

    def test_parse_ts_python39_z_suffix_and_cli_stdin_env_secrets(self) -> None:
        ts = machine_monitor._parse_ts("2026-12-22T03:41:21Z")
        self.assertGreater(ts, 0.0)
        self.assertEqual(machine_monitor._iso_utc(ts), "2026-12-22T03:41:21Z")
        self.assertEqual(machine_monitor._parse_ts("2026-12-22T03:41:21z"), ts)

        # save_config --json - reads from stdin (keeps secrets off argv)
        cfg_in = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg_in["notifications"]["webhook_url"] = "https://open.feishu.cn/open-apis/bot/v2/hook/secret"
        out_buf = io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(json.dumps(cfg_in))),
            mock.patch("sys.stdout", out_buf),
        ):
            rc = machine_monitor.main(["save_config", "--json", "-"])
        self.assertEqual(rc, 0)
        saved = json.loads(out_buf.getvalue())
        self.assertEqual(saved["config"]["notifications"]["webhook_url"], cfg_in["notifications"]["webhook_url"])

        # test_webhook uses EPOCHDESK_WEBHOOK_URL env var when --url is omitted
        captured_urls: list[str] = []

        def fake_test_wh(url: str = "", channel: str = "") -> dict[str, Any]:
            captured_urls.append(url)
            return machine_monitor._build_payload(machine_monitor.load_config(), machine_monitor.load_state())

        wh_buf = io.StringIO()
        with (
            mock.patch.dict(os.environ, {"EPOCHDESK_WEBHOOK_URL": "https://hooks.slack.com/services/T1/B1/SEC"}),
            mock.patch.object(machine_monitor, "test_webhook", side_effect=fake_test_wh),
            mock.patch("sys.stdout", wh_buf),
        ):
            rc_wh = machine_monitor.main(["test_webhook", "--channel", "slack"])
        self.assertEqual(rc_wh, 0)
        self.assertEqual(captured_urls, ["https://hooks.slack.com/services/T1/B1/SEC"])

    def test_monitor_lock_closes_fd_if_flock_raises(self) -> None:
        if machine_monitor.fcntl is None:
            self.skipTest("fcntl unavailable")
        closed_flags: list[bool] = []
        real_open = Path.open

        def tracking_open(path_self: Path, *args: Any, **kwargs: Any):
            fh = real_open(path_self, *args, **kwargs)
            orig_close = fh.close

            def wrapped_close() -> None:
                closed_flags.append(True)
                orig_close()

            fh.close = wrapped_close  # type: ignore[method-assign]
            return fh

        with (
            mock.patch.object(Path, "open", tracking_open),
            mock.patch.object(machine_monitor.fcntl, "flock", side_effect=OSError("flock failed")),
            self.assertRaises(OSError),
            machine_monitor._monitor_lock(),
        ):
            pass
        self.assertEqual(closed_flags, [True])


class TestColabRules(unittest.TestCase):
    def test_colab_gpu_availability_transition_cooldown_and_auto_wake(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["cooldown_minutes"] = 10
        cfg["colab"]["subscribed_gpus"] = ["H100", "G4"]
        cfg["colab"]["auto_wake_on_available"] = True
        state = machine_monitor.default_state()

        # T=1000: only T4 available -> no alert, no wake
        r1 = machine_monitor.evaluate_poll(cfg, state, _make_colab_snap(eligible_gpus=["T4"]), {}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])
        self.assertEqual(r1["actions"], [])

        # T=1030: G4 becomes available while active_assignments==0 -> alert + auto_wake
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], _make_colab_snap(eligible_gpus=["T4", "G4"]), {}, 1030.0)
        self.assertEqual([a["kind"] for a in r2["new_alerts"]], ["colab_gpu_available"])
        self.assertEqual(r2["new_alerts"][0]["level"], "info")
        self.assertEqual(r2["new_alerts"][0]["target"], "G4")
        self.assertEqual(r2["actions"], [{"action": "colab_auto_wake", "gpu": "G4"}])

        # T=1060: G4 stays available -> no duplicate alert, no duplicate wake
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], _make_colab_snap(eligible_gpus=["T4", "G4"]), {}, 1060.0)
        self.assertEqual(r3["new_alerts"], [])
        self.assertEqual(r3["actions"], [])

        # T=1090 -> T=1120: G4 flaps unavailable then available within 10m cooldown -> suppressed
        r4 = machine_monitor.evaluate_poll(cfg, r3["state"], _make_colab_snap(eligible_gpus=["T4"]), {}, 1090.0)
        r5 = machine_monitor.evaluate_poll(cfg, r4["state"], _make_colab_snap(eligible_gpus=["T4", "G4"]), {}, 1120.0)
        self.assertEqual(r5["new_alerts"], [])
        self.assertEqual(r5["actions"], [])

        # T=1700 (after 600s cooldown): both H100 and G4 available with active_assignments=1 -> alerts H100, no auto_wake
        r6 = machine_monitor.evaluate_poll(
            cfg, r4["state"], _make_colab_snap(eligible_gpus=["G4", "H100"], active_assignments=1), {}, 1700.0
        )
        self.assertEqual({a["target"] for a in r6["new_alerts"]}, {"G4", "H100"})
        self.assertEqual(r6["actions"], [])

        # T=2400: active_assignments=0 -> auto_wake respects subscription order (H100 before G4)
        r7 = machine_monitor.evaluate_poll(
            cfg, r6["state"], _make_colab_snap(eligible_gpus=["G4", "H100"], active_assignments=0), {}, 2400.0
        )
        self.assertEqual(r7["actions"], [{"action": "colab_auto_wake", "gpu": "H100"}])

    def test_colab_runtime_reclaimed_vs_expected_release(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        state = machine_monitor.default_state()
        sess = [{"name": "epochdesk", "endpoint": "m-s-abc", "accelerator": "G4", "variant": "GPU", "shape": "HIGH_RAM"}]

        r1 = machine_monitor.evaluate_poll(cfg, state, _make_colab_snap(sessions=sess), {}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])

        # Partial connected Colab payload without `sessions` key must not trigger false reclaim
        partial = {"ok": True, "logged_in": True, "connected": True, "active_assignments": 1, "paid_balance": 90.0}
        r_partial = machine_monitor.evaluate_poll(cfg, r1["state"], partial, {}, 1030.0)
        self.assertEqual(r_partial["new_alerts"], [])

        # Unexpected disappearance emits critical colab_runtime_reclaimed
        r2 = machine_monitor.evaluate_poll(cfg, r_partial["state"], _make_colab_snap(sessions=[]), {}, 1060.0)
        self.assertEqual([a["kind"] for a in r2["new_alerts"]], ["colab_runtime_reclaimed"])
        self.assertEqual(r2["new_alerts"][0]["level"], "critical")
        self.assertEqual(r2["new_alerts"][0]["target"], "G4")

        # Expected release suppresses alert and clears flag
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], _make_colab_snap(sessions=sess), {}, 1100.0)
        st_rel = copy.deepcopy(r3["state"])
        st_rel["colab_expected_release_until"] = 1200.0
        r4 = machine_monitor.evaluate_poll(cfg, st_rel, _make_colab_snap(sessions=[]), {}, 1150.0)
        self.assertEqual(r4["new_alerts"], [])
        self.assertEqual(r4["state"]["colab_expected_release_until"], 0.0)

    def test_colab_idle_and_balance_floor(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["rules"]["idle_minutes"] = 10
        cfg["rules"]["colab_balance_floor_cu"] = 25.0
        sess = [{"name": "ed", "endpoint": "m-s-1", "accelerator": "A100", "variant": "GPU", "shape": "HIGH_RAM"}]
        idle_gpu = [_make_gpu(0, util=2, vram_used=500, vram_total=40960)]
        busy_gpu = [_make_gpu(0, util=85, vram_used=20000, vram_total=40960)]

        r1 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), _make_colab_snap(sessions=sess, gpus=idle_gpu, paid_balance=50.0, burn_rate=11.77), {}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])

        # Busy resets idle timer
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], _make_colab_snap(sessions=sess, gpus=busy_gpu, paid_balance=50.0), {}, 1500.0)
        self.assertEqual(r2["state"]["colab_idle_since"], 0.0)

        # Idle again for 10 min + low balance
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], _make_colab_snap(sessions=sess, gpus=idle_gpu, paid_balance=50.0, burn_rate=11.77), {}, 2000.0)
        r4 = machine_monitor.evaluate_poll(cfg, r3["state"], _make_colab_snap(sessions=sess, gpus=idle_gpu, paid_balance=19.5, burn_rate=11.77), {}, 2600.0)
        kinds = {a["kind"]: a for a in r4["new_alerts"]}
        self.assertIn("gpu_idle", kinds)
        self.assertIn("11.77 CU/h", kinds["gpu_idle"]["body"])
        self.assertIn("colab_balance_low", kinds)

        # Omitted paid_balance must not trigger false colab_balance_low
        r5 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), _make_colab_snap(paid_balance=None), {}, 3000.0)
        self.assertEqual(r5["new_alerts"], [])

    def test_colab_transient_empty_sessions_and_idle_preservation_and_auto_wake_guard(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["rules"]["idle_minutes"] = 10
        cfg["colab"]["subscribed_gpus"] = ["G4"]
        cfg["colab"]["auto_wake_on_available"] = True
        sess = [{"name": "ed", "endpoint": "m-s-live", "accelerator": "G4", "variant": "GPU", "shape": "HIGH_RAM"}]
        idle_gpu = [_make_gpu(0, util=1, vram_used=100, vram_total=98304)]

        # T=1000: active session with idle GPU records endpoint & starts idle timer
        r1 = machine_monitor.evaluate_poll(
            cfg, machine_monitor.default_state(), _make_colab_snap(sessions=sess, gpus=idle_gpu), {}, 1000.0
        )
        self.assertEqual(r1["state"]["colab_idle_since"], 1000.0)
        self.assertEqual(r1["state"]["colab_active_endpoints"], {"m-s-live": "G4"})

        # T=1300: transient empty sessions while active_assignments > 0 must NOT fire reclaimed
        r2 = machine_monitor.evaluate_poll(
            cfg, r1["state"], _make_colab_snap(sessions=[], active_assignments=1, gpus=[]), {}, 1300.0
        )
        self.assertEqual(r2["new_alerts"], [])
        self.assertEqual(r2["state"]["colab_active_endpoints"], {"m-s-live": "G4"})
        # P1-11: transient empty gpus while active must preserve colab_idle_since
        self.assertEqual(r2["state"]["colab_idle_since"], 1000.0)

        # T=1620: probe recovers with idle GPU -> fires gpu_idle because 620s >= 600s
        r3 = machine_monitor.evaluate_poll(
            cfg, r2["state"], _make_colab_snap(sessions=sess, gpus=idle_gpu), {}, 1620.0
        )
        self.assertEqual([a["kind"] for a in r3["new_alerts"]], ["gpu_idle"])

        # P2: active_assignments==0 with non-empty sessions must NOT emit colab_auto_wake
        r4 = machine_monitor.evaluate_poll(
            cfg,
            machine_monitor.default_state(),
            _make_colab_snap(eligible_gpus=["G4"], sessions=sess, active_assignments=0),
            {},
            2000.0,
        )
        self.assertEqual(r4["actions"], [])

    def test_colab_non_numeric_fields_do_not_crash(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        bad_snap = {
            "ok": True,
            "logged_in": True,
            "active_assignments": "bogus",
            "paid_balance": "not-a-number",
            "burn_rate_hourly": "nan",
            "disk_free_gb": "bad",
            "disk_total_gb": "bad",
            "sessions": [],
            "gpus": [{"index": "x", "util_pct": "bad", "vram_used_mb": "bad", "vram_total_mb": "bad", "temp_c": "hot"}],
        }
        res = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), bad_snap, {}, 1000.0)
        self.assertEqual(res["new_alerts"], [])


class TestSSHRulesAndProcessWatch(unittest.TestCase):
    def test_ssh_multigpu_idle_and_cost_limit(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["ssh_hosts"] = [{"alias": "autodl1", "enabled": True, "auto_connect": True}]
        cfg["rules"]["idle_minutes"] = 10
        cfg["rules"]["ssh_session_cost_limit"] = 20.0
        gpus = [
            _make_gpu(0, util=90, vram_used=60000, vram_total=81920),
            _make_gpu(1, util=0, vram_used=100, vram_total=81920),
        ]
        snap = _make_ssh_snap("autodl1", gpus=gpus, hourly_cost=12.0, currency="CNY")

        r1 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), None, {"autodl1": snap}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])
        self.assertEqual(r1["ssh_snapshots"]["autodl1"]["idle_gpu_count"], 1)

        # After 10 min -> GPU 1 idle alert mentioning GPU 1 and hourly rate
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], None, {"autodl1": snap}, 1605.0)
        idle_alerts = [a for a in r2["new_alerts"] if a["kind"] == "gpu_idle"]
        self.assertEqual(len(idle_alerts), 1)
        self.assertIn("GPU 1", idle_alerts[0]["body"])
        self.assertIn("12.00 CNY/h", idle_alerts[0]["body"])
        self.assertGreaterEqual(r2["ssh_snapshots"]["autodl1"]["idle_seconds"], 600.0)

        # After 2 hours -> estimated cost 24 CNY >= 20 CNY limit
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], None, {"autodl1": snap}, 8200.0)
        cost_alerts = [a for a in r3["new_alerts"] if a["kind"] == "cost_limit_exceeded"]
        self.assertEqual(len(cost_alerts), 1)
        self.assertGreaterEqual(r3["ssh_snapshots"]["autodl1"]["estimated_session_cost"], 20.0)

    def test_ssh_offline_consecutive_threshold_and_recovery(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["ssh_hosts"] = ["lab1"]
        cfg["rules"]["offline_consecutive_fails"] = 2
        fail = _make_ssh_snap("lab1", ok=False, error="timed out")
        ok_snap = _make_ssh_snap("lab1", ok=True, gpus=[_make_gpu(0, util=50, vram_used=20000)])

        r1 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), None, {"lab1": fail}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], None, {"lab1": fail}, 1030.0)
        self.assertEqual([a["kind"] for a in r2["new_alerts"]], ["host_offline"])
        self.assertEqual(r2["new_alerts"][0]["level"], "critical")

        # 3rd consecutive failure does not re-emit
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], None, {"lab1": fail}, 1060.0)
        self.assertEqual(r3["new_alerts"], [])

        # Recovery emits host_recovered
        r4 = machine_monitor.evaluate_poll(cfg, r3["state"], None, {"lab1": ok_snap}, 1090.0)
        self.assertEqual([a["kind"] for a in r4["new_alerts"]], ["host_recovered"])
        self.assertEqual(r4["new_alerts"][0]["level"], "info")

    def test_watched_process_exit_and_offline_suppression(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["ssh_hosts"] = ["lab1"]
        cfg["watched_processes"] = [
            {"backend": "ssh", "target": "lab1", "pid": 4200, "gpu_index": 0, "user": "alice", "cmd": "python train.py"},
            {"backend": "colab", "target": "G4", "pid": 9001, "gpu_index": 0, "user": "root", "cmd": "python eval.py"},
        ]
        ssh_alive = _make_ssh_snap("lab1", gpus=[_make_gpu(0, util=80, vram_used=40000, procs=[{"pid": 4200, "user": "alice", "mem_mb": 40000, "cmd": "python train.py"}])])
        colab_alive = _make_colab_snap(
            sessions=[{"name": "ed", "endpoint": "ep1", "accelerator": "G4", "variant": "GPU", "shape": "HIGH_RAM"}],
            gpus=[_make_gpu(0, util=80, vram_used=40000, procs=[{"pid": 9001, "user": "root", "mem_mb": 40000, "cmd": "python eval.py"}])],
        )

        r1 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), colab_alive, {"lab1": ssh_alive}, 1000.0)
        self.assertEqual(r1["new_alerts"], [])
        self.assertTrue(r1["state"]["process_states"]["ssh:lab1:4200"]["alive"])

        # Offline SSH host or empty GPUs must NEVER fire process_exited
        r_off = machine_monitor.evaluate_poll(
            cfg, r1["state"], colab_alive, {"lab1": _make_ssh_snap("lab1", ok=False)}, 1030.0
        )
        self.assertEqual([a for a in r_off["new_alerts"] if a["kind"] == "process_exited"], [])
        r_empty = machine_monitor.evaluate_poll(
            cfg, r1["state"], colab_alive, {"lab1": _make_ssh_snap("lab1", ok=True, gpus=[])}, 1060.0
        )
        self.assertEqual([a for a in r_empty["new_alerts"] if a["kind"] == "process_exited"], [])

        # Online with GPUs present and PIDs missing -> fires once per process
        ssh_gone = _make_ssh_snap("lab1", gpus=[_make_gpu(0, util=0, vram_used=100, procs=[])])
        colab_gone = _make_colab_snap(
            sessions=[{"name": "ed", "endpoint": "ep1", "accelerator": "G4", "variant": "GPU", "shape": "HIGH_RAM"}],
            gpus=[_make_gpu(0, util=0, vram_used=100, procs=[])],
        )
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], colab_gone, {"lab1": ssh_gone}, 1090.0)
        exits = [a for a in r2["new_alerts"] if a["kind"] == "process_exited"]
        self.assertEqual(len(exits), 2)
        self.assertFalse(r2["state"]["process_states"]["ssh:lab1:4200"]["alive"])

        # Next poll does not fire duplicate process_exited
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], colab_gone, {"lab1": ssh_gone}, 1120.0)
        self.assertEqual([a for a in r3["new_alerts"] if a["kind"] == "process_exited"], [])

    def test_overheat_hysteresis_and_disk_low(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["cooldown_minutes"] = 5
        cfg["ssh_hosts"] = ["gpu1"]
        cfg["rules"]["temp_threshold_c"] = 85.0
        cfg["rules"]["disk_min_free_gb"] = 10.0

        def snap_with(temp: int, disk_free: float = 50.0) -> dict[str, Any]:
            return _make_ssh_snap("gpu1", gpus=[_make_gpu(0, util=80, vram_used=30000, temp=temp)], disk_free_gb=disk_free, disk_total_gb=200.0)

        # 86C fires warning + disk 5GB fires disk_low
        r1 = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), None, {"gpu1": snap_with(86, 5.0)}, 1000.0)
        kinds1 = {a["kind"]: a for a in r1["new_alerts"]}
        self.assertEqual(kinds1["gpu_overheat"]["level"], "warning")
        self.assertIn("disk_low", kinds1)

        # Drops to 82C (within 5C hysteresis > 80C) then rises to 86C -> no re-alert
        r2 = machine_monitor.evaluate_poll(cfg, r1["state"], None, {"gpu1": snap_with(82)}, 1030.0)
        r3 = machine_monitor.evaluate_poll(cfg, r2["state"], None, {"gpu1": snap_with(86)}, 1060.0)
        self.assertEqual(r3["new_alerts"], [])

        # Drops to 79C (<= 80C) clears hysteresis; immediate spike within 5m cooldown suppressed; after cooldown alerts critical at 91C
        r4 = machine_monitor.evaluate_poll(cfg, r3["state"], None, {"gpu1": snap_with(79)}, 1090.0)
        r5 = machine_monitor.evaluate_poll(cfg, r4["state"], None, {"gpu1": snap_with(86)}, 1120.0)
        self.assertEqual(r5["new_alerts"], [])
        # P1-7: suppressed spike during cooldown must NOT latch overheat_active=True
        self.assertFalse(r5["state"]["ssh_hosts"]["gpu1"]["overheat_active"].get("0", False))
        # Once cooldown elapses, persistent 91C fires immediately WITHOUT needing another drop below 80C
        r7 = machine_monitor.evaluate_poll(cfg, r5["state"], None, {"gpu1": snap_with(91)}, 1500.0)
        self.assertEqual([a["kind"] for a in r7["new_alerts"]], ["gpu_overheat"])
        self.assertEqual(r7["new_alerts"][0]["level"], "critical")

    def test_synthetic_gpu_without_processes_never_fires_process_exited_and_unsubscribed_ssh_dropped(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["ssh_hosts"] = ["kept-host"]
        cfg["watched_processes"] = [
            {"backend": "colab", "target": "G4", "pid": 9001, "gpu_index": 0, "user": "root", "cmd": "train.py"},
            {"backend": "ssh", "target": "watched-only", "pid": 555, "gpu_index": 0, "user": "u", "cmd": "eval.py"},
        ]
        # Synthetic Colab GPU dict lacking `processes` key must NEVER fire process_exited
        synthetic_colab = {
            "ok": True,
            "logged_in": True,
            "connected": True,
            "active_assignments": 1,
            "sessions": [{"endpoint": "m-s-1", "accelerator": "G4"}],
            "gpus": [{"index": 0, "name": "G4", "util_pct": 0, "vram_used_mb": 100, "vram_total_mb": 98304}],
        }
        ssh_snaps = {
            "kept-host": _make_ssh_snap("kept-host", gpus=[_make_gpu(0, util=50, vram_used=20000)]),
            "unsubscribed-host": _make_ssh_snap("unsubscribed-host", gpus=[_make_gpu(0)]),
            "watched-only": _make_ssh_snap(
                "watched-only",
                gpus=[_make_gpu(0, util=50, vram_used=20000, procs=[{"pid": 555, "user": "u", "mem_mb": 20000, "cmd": "eval.py"}])],
            ),
        }
        res = machine_monitor.evaluate_poll(cfg, machine_monitor.default_state(), synthetic_colab, ssh_snaps, 1000.0)
        self.assertEqual([a for a in res["new_alerts"] if a["kind"] == "process_exited"], [])
        self.assertIn("kept-host", res["ssh_snapshots"])
        self.assertIn("watched-only", res["ssh_snapshots"])
        self.assertNotIn("unsubscribed-host", res["ssh_snapshots"])


class TestConnectedColabEnrichmentAndSSHAutoConnect(MonitorBaseTestCase):
    def test_connected_colab_refreshes_metadata_and_probes_for_watched_process(self) -> None:
        machine_monitor.watch_process("colab", "G4", 9001, gpu_index=0, user="root", cmd="python train.py")
        fake_cb = mock.MagicMock()
        fake_cb.get_monitor_snapshot.return_value = {
            "ok": True,
            "logged_in": True,
            "eligible_gpus": ["T4", "G4"],
            "eligible_tpus": ["V2-8"],
            "sessions": [{"name": "epochdesk", "endpoint": "m-s-real", "accelerator": "G4", "variant": "GPU", "shape": "HIGH_RAM"}],
            "active_assignments": 1,
        }
        fake_cb.probe_active_gpu_telemetry.return_value = {
            "gpus": [_make_gpu(0, util=40, vram_used=12000, vram_total=98304, temp=68, procs=[])],
            "disk_free_gb": 90.0,
            "disk_total_gb": 200.0,
        }
        # Connected Swift status: lacks real eligible_gpus/sessions and lacks `processes` on GPU
        connected_status = {
            "ok": True,
            "connected": True,
            "logged_in": True,
            "active_assignments": 1,
            "gpus": [{"index": 0, "name": "G4", "util_pct": 0, "vram_used_mb": 500, "vram_total_mb": 98304}],
        }
        with mock.patch.object(machine_monitor, "_import_local_module", return_value=fake_cb):
            payload = machine_monitor.run_poll(
                colab_status=connected_status,
                skip_colab_telemetry=False,
                ssh_snapshots_override={},
                now_ts=2000.0,
            )
        fake_cb.get_monitor_snapshot.assert_called_once()
        fake_cb.probe_active_gpu_telemetry.assert_called_once()
        snap = payload["colab_snapshot"]
        self.assertEqual(snap["eligible_gpus"], ["T4", "G4"])
        self.assertEqual(snap["sessions"][0]["endpoint"], "m-s-real")
        self.assertEqual(snap["gpus"][0]["temp_c"], 68)
        self.assertEqual([a["kind"] for a in payload["new_alerts"]], ["process_exited"])

    def test_collect_ssh_snapshots_splits_auto_connect_batches(self) -> None:
        cfg = copy.deepcopy(machine_monitor.DEFAULT_CONFIG)
        cfg["ssh_hosts"] = [
            {"alias": "auto1", "enabled": True, "auto_connect": True},
            {"alias": "passive1", "enabled": True, "auto_connect": False},
        ]
        calls: list[tuple[list[str], bool]] = []
        fake_sb = mock.MagicMock()

        def fake_batch(aliases: list[str], *, auto_connect: bool = True, timeout: int = 15) -> dict[str, Any]:
            calls.append((list(aliases), auto_connect))
            return {"ok": True, "results": {a: _make_ssh_snap(a) for a in aliases}}

        fake_sb.query_batch_status.side_effect = fake_batch
        with mock.patch.object(machine_monitor, "_import_local_module", return_value=fake_sb):
            res = machine_monitor._collect_ssh_snapshots(cfg)
        self.assertEqual(calls, [(["auto1"], True), (["passive1"], False)])
        self.assertEqual(set(res.keys()), {"auto1", "passive1"})


class TestWebhooks(MonitorBaseTestCase):
    def test_ssrf_validation_rejects_unsafe_urls(self) -> None:
        bad_urls = [
            "",
            "http://open.feishu.cn/hook",
            "https://user:pass@open.feishu.cn/hook",
            "https://localhost/hook",
            "https://sub.localhost/hook",
            "https://printer.local/hook",
            "https://127.0.0.1/hook",
            "https://[::1]/hook",
            "https://[::ffff:127.0.0.1]/hook",
            "https://169.254.169.254/latest/meta-data",
            "https://10.0.0.5/hook",
            "https://172.16.1.1/hook",
            "https://192.168.1.10/hook",
            "https://100.64.0.1/hook",
            "https://100.100.100.200/latest/meta-data",
            "https://[::ffff:100.64.0.1]/hook",
            "https://[64:ff9b::127.0.0.1]/hook",
            "https://[64:ff9b::10.0.0.1]/hook",
            "https://0.0.0.0/hook",
            "https://metadata.google.internal/computeMetadata/v1/",
            "https://2130706433/hook",
            "https://0x7f000001/hook",
            "https://0177.0.0.1/hook",
            "https://0o177.0.0.1/hook",
            "https://127.1/hook",
            "https://127.0.1/hook",
            "https://127.0.0.0x1/hook",
        ]
        for url in bad_urls:
            ok, _reason = machine_monitor.validate_webhook_url(url)
            self.assertFalse(ok, f"Expected rejection for {url}")

        for good in (
            "https://open.feishu.cn/open-apis/bot/v2/hook/abc123",
            "https://hooks.slack.com/services/T000/B000/XXXX",
        ):
            ok, reason = machine_monitor.validate_webhook_url(good)
            self.assertTrue(ok, f"Expected acceptance for {good}: {reason}")

    def test_webhook_redirect_dns_pinning_and_http_error_handling(self) -> None:
        # Redirect handler must unconditionally block ALL redirects (even HTTPS public)
        handler = machine_monitor._SafeWebhookRedirectHandler()
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(None, None, 302, "Found", {}, "https://open.feishu.cn/other")

        # Empty DNS resolution rejected
        with mock.patch("socket.getaddrinfo", return_value=[]), self.assertRaises(urllib.error.URLError):
            machine_monitor._resolve_validated_webhook_ips("open.feishu.cn", 443)

        # Mixed public + CGNAT/private DNS answer rejected (all returned IPs validated)
        mixed = [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("100.100.100.200", 443)),
        ]
        with mock.patch("socket.getaddrinfo", return_value=mixed), self.assertRaises(urllib.error.URLError):
            machine_monitor._resolve_validated_webhook_ips("open.feishu.cn", 443)

        # Single DNS lookup + direct connect to validated IP + TLS wrap with server_hostname
        fake_sock = mock.MagicMock()
        fake_tls_sock = mock.MagicMock()
        fake_ctx = mock.MagicMock()
        fake_ctx.wrap_socket.return_value = fake_tls_sock
        conn = machine_monitor._SafeWebhookHTTPSConnection("open.feishu.cn", 443, timeout=5, context=fake_ctx)
        with (
            mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]) as m_dns,
            mock.patch("socket.create_connection", return_value=fake_sock) as m_conn,
        ):
            conn.connect()
        self.assertEqual(m_dns.call_count, 1)
        m_conn.assert_called_once_with(("93.184.216.34", 443), timeout=5)
        fake_ctx.wrap_socket.assert_called_once_with(fake_sock, server_hostname="open.feishu.cn")
        self.assertIs(conn.sock, fake_tls_sock)

        # HTTPError cleanly returns status_code and closes error fp
        err_fp = mock.MagicMock()
        http_err = urllib.error.HTTPError(
            "https://open.feishu.cn/hook", 502, "Bad Gateway", {}, err_fp  # type: ignore[arg-type]
        )
        fake_opener = mock.MagicMock()
        fake_opener.open.side_effect = http_err
        with mock.patch("urllib.request.build_opener", return_value=fake_opener):
            res = machine_monitor._default_webhook_transport("https://open.feishu.cn/hook", {"x": 1}, 5.0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["status_code"], 502)
        err_fp.close.assert_called()

    def test_payload_formatting_and_disabled_by_default(self) -> None:
        alert = {
            "id": "mon_1",
            "level": "critical",
            "kind": "host_offline",
            "backend": "ssh",
            "target": "autodl1",
            "title": "SSH host autodl1 is offline",
            "body": "2 consecutive failures",
        }
        feishu = machine_monitor.format_webhook_payload(alert, "feishu")
        self.assertEqual(feishu["msg_type"], "interactive")
        self.assertEqual(feishu["card"]["header"]["template"], "red")

        slack = machine_monitor.format_webhook_payload(alert, "slack")
        self.assertIn("autodl1", slack["text"])
        self.assertEqual(len(slack["blocks"]), 2)

        generic = machine_monitor.format_webhook_payload(alert, "generic")
        self.assertEqual(generic["source"], "epochdesk")
        self.assertEqual(generic["event"], "host_offline")

        # Default config has webhook_enabled=False -> transport must NEVER be called
        sent: list[tuple[str, dict[str, Any]]] = []

        def fake_transport(url: str, payload: dict[str, Any], _timeout: float) -> dict[str, Any]:
            sent.append((url, payload))
            return {"ok": True, "status_code": 200}

        machine_monitor.set_colab_gpu("G4", True)
        machine_monitor.run_poll(
            colab_status=_make_colab_snap(eligible_gpus=["G4"]),
            skip_colab_telemetry=True,
            ssh_snapshots_override={},
            now_ts=1000.0,
            transport=fake_transport,
        )
        self.assertEqual(sent, [])

        # Enable webhook with valid HTTPS URL -> transport receives Feishu card
        cfg = machine_monitor.load_config()
        cfg["notifications"]["webhook_enabled"] = True
        cfg["notifications"]["webhook_url"] = "https://open.feishu.cn/open-apis/bot/v2/hook/test"
        cfg["colab"]["subscribed_gpus"] = ["H100"]
        machine_monitor.save_config(cfg)
        machine_monitor.run_poll(
            colab_status=_make_colab_snap(eligible_gpus=["H100"]),
            skip_colab_telemetry=True,
            ssh_snapshots_override={},
            now_ts=2000.0,
            transport=fake_transport,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][1]["msg_type"], "interactive")

        res = machine_monitor.test_webhook(transport=fake_transport)
        self.assertTrue(res["ok"])
        self.assertEqual(res["status_code"], 200)


class TestSSHBatchAndColabSnapshot(unittest.TestCase):
    def test_ssh_query_batch_status_parallel_and_auto_connect_failure(self) -> None:
        connected_hosts = {"h1"}

        def fake_is_connected(alias: str) -> bool:
            return alias in connected_hosts

        def fake_connect(alias: str, timeout: int = 12) -> dict[str, Any]:
            if alias == "h2":
                connected_hosts.add("h2")
                return {"ok": True, "host": alias, "connected": True}
            return {"ok": False, "host": alias, "connected": False, "error": "Permission denied"}

        def fake_status(alias: str, timeout: int = 15) -> dict[str, Any]:
            return {"ok": True, "host": alias, "connected": True, "gpus": []}

        with (
            mock.patch.object(ssh_bridge, "is_control_connected", side_effect=fake_is_connected),
            mock.patch.object(ssh_bridge, "connect_host", side_effect=fake_connect) as m_conn,
            mock.patch.object(ssh_bridge, "query_status", side_effect=fake_status),
        ):
            res = ssh_bridge.query_batch_status(["h1", " h2 ", "h1", "", "h3"], auto_connect=True, timeout=10)
            self.assertTrue(res["ok"])
            self.assertEqual(list(res["results"].keys()), ["h1", "h2", "h3"])
            self.assertTrue(res["results"]["h1"]["ok"])
            self.assertTrue(res["results"]["h2"]["ok"])
            self.assertFalse(res["results"]["h3"]["ok"])
            self.assertIn("Permission denied", res["results"]["h3"]["error"])
            self.assertEqual(m_conn.call_count, 2)

            # CLI batch_status with --no-auto-connect skips connect_host
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = ssh_bridge.main(["batch_status", "--hosts", "h1,h2", "--no-auto-connect", "--timeout", "8"])
            self.assertEqual(rc, 0)
            out = json.loads(buf.getvalue())
            self.assertTrue(out["ok"])
            self.assertEqual(set(out["results"].keys()), {"h1", "h2"})

    def test_ssh_option_injection_rejected_and_double_dash_enforced(self) -> None:
        bad_aliases = ["", "-oProxyCommand=id", "bad host", "bad\thost", "bad\nhost", "bad\x00host", "bad\x7fhost"]
        for bad in bad_aliases:
            with self.assertRaises(ValueError):
                ssh_bridge._validate_host_alias(bad)
        with mock.patch.object(ssh_bridge.subprocess, "run") as m_run:
            self.assertFalse(ssh_bridge.is_control_connected("-oProxyCommand=id"))
            self.assertFalse(ssh_bridge.connect_host("-oProxyCommand=id")["ok"])
            self.assertFalse(ssh_bridge.disconnect_host("-oProxyCommand=id")["ok"])
            self.assertFalse(ssh_bridge.query_status("-oProxyCommand=id")["ok"])
            self.assertFalse(ssh_bridge.exec_remote("-oProxyCommand=id", "id")["ok"])
            batch = ssh_bridge.query_batch_status(["-oProxyCommand=id", "bad host"])
            self.assertFalse(batch["results"]["-oProxyCommand=id"]["ok"])
            self.assertFalse(batch["results"]["bad host"]["ok"])
            m_run.assert_not_called()

        # Verify `--` immediately precedes target across SSH command builders
        spec = {"alias": "gpu1", "hostname": "gpu1", "source": "ssh_config", "hourly_cost": 0.0, "currency": "CNY"}
        seen_cmds: list[list[str]] = []

        def capture_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0, "===HOSTNAME===\ngpu1\n===END===\n", "")

        with (
            mock.patch.object(ssh_bridge, "get_host_spec", return_value=spec),
            mock.patch.object(ssh_bridge.os.path, "exists", return_value=True),
            mock.patch.object(ssh_bridge.subprocess, "run", side_effect=capture_run),
        ):
            ssh_bridge.is_control_connected("gpu1", spec)
            ssh_bridge.disconnect_host("gpu1")
            ssh_bridge.query_status("gpu1")
            ssh_bridge.exec_remote("gpu1", "echo hi")
        with (
            mock.patch.object(ssh_bridge, "get_host_spec", return_value=spec),
            mock.patch.object(ssh_bridge, "is_control_connected", return_value=False),
            mock.patch.object(ssh_bridge.subprocess, "run", side_effect=capture_run),
        ):
            ssh_bridge.connect_host("gpu1")
        self.assertEqual(len(seen_cmds), 5)
        for cmd in seen_cmds:
            idx = cmd.index("gpu1")
            self.assertEqual(cmd[idx - 1], "--", cmd)

    def test_colab_monitor_snapshot_ccu_info_and_telemetry_resilience(self) -> None:
        try:
            import colab_bridge
        except ImportError:
            self.skipTest("colab_bridge dependencies not installed in this Python interpreter")

        with mock.patch.object(colab_bridge, "_has_valid_token", return_value=False):
            logged_out = colab_bridge.get_monitor_snapshot()
            self.assertEqual(
                logged_out,
                {"ok": True, "logged_in": False, "eligible_gpus": [], "eligible_tpus": [], "sessions": [], "gpus": []},
            )

        raw_body = ")]}'\n" + json.dumps(
            {
                "currentBalance": 88.456,
                "consumptionRateHourly": 10.05,
                "assignmentsCount": 1,
                "eligibleGpus": ["t4", "L4", "g4"],
                "eligibleTpus": ["v2-8"],
            }
        )
        fake_resp = mock.MagicMock(ok=True, status_code=200, text=raw_body)
        fake_session = mock.MagicMock()
        fake_session.request.return_value = fake_resp
        fake_client = mock.MagicMock(colab_domain="https://colab.research.google.com", session=fake_session)
        fake_client._strip_xssi_prefix.side_effect = lambda s: s.removeprefix(")]}'\n")

        fake_assign = mock.MagicMock(
            endpoint="m-s-xyz",
            accelerator=mock.MagicMock(value="G4"),
            variant=mock.MagicMock(name="GPU"),
            machine_shape=mock.MagicMock(name="HIGH_RAM"),
        )
        fake_assign.variant.name = "GPU"
        fake_assign.machine_shape.name = "HIGH_RAM"
        fake_local = {"epochdesk": mock.MagicMock(name="epochdesk", endpoint="m-s-xyz", url="https://rt", token="tok", kernel_id="k1", session_id="s1")}
        fake_local["epochdesk"].name = "epochdesk"
        fake_telem = {"gpus": [_make_gpu(0, util=72, vram_used=40000, vram_total=98304)], "disk_free_gb": 95.5, "disk_total_gb": 200.0}
        fake_outputs = [{"text": "__EPOCHDESK_MON_JSON__" + json.dumps(fake_telem)}]

        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=(fake_local, [fake_assign])),
            mock.patch.object(colab_bridge, "_get_account_email", return_value="researcher@example.com"),
        ):
            with (
                mock.patch.object(colab_bridge, "ColabRuntime") as m_rt_cls,
                mock.patch.object(colab_bridge, "_execute_colab_code", return_value=fake_outputs) as m_exec,
            ):
                snap = colab_bridge.get_monitor_snapshot(include_gpu_telemetry=True)
                self.assertTrue(snap["ok"])
                self.assertEqual(snap["paid_balance"], 88.46)
                self.assertEqual(snap["eligible_gpus"], ["T4", "L4", "G4"])
                self.assertEqual(snap["eligible_tpus"], ["V2-8"])
                self.assertEqual(snap["gpus"][0]["util_pct"], 72)
                self.assertEqual(snap["disk_free_gb"], 95.5)
                self.assertIsNone(m_rt_cls.call_args.kwargs.get("history"))
                self.assertFalse(m_exec.call_args.kwargs.get("store_history"))
                # Existing kernel_id="k1" must NOT shut down the user kernel
                m_rt_cls.return_value.stop.assert_called_once_with(shutdown_kernel=False)

            # Adopted session with kernel_id=None MUST shut down ephemeral kernel on stop
            adopted_sess = mock.MagicMock(
                name="adopted", endpoint="m-s-xyz", url="https://rt", token="tok", kernel_id=None, session_id="s2"
            )
            with (
                mock.patch.object(colab_bridge, "ColabRuntime") as m_rt_adopted,
                mock.patch.object(colab_bridge, "_execute_colab_code", return_value=fake_outputs),
            ):
                colab_bridge._probe_colab_gpu_telemetry(adopted_sess)
                m_rt_adopted.return_value.stop.assert_called_once_with(shutdown_kernel=True)

            # Telemetry failure inside ColabRuntime must never break get_monitor_snapshot
            with mock.patch.object(colab_bridge, "ColabRuntime", side_effect=RuntimeError("ws boom")):
                snap_degraded = colab_bridge.get_monitor_snapshot(include_gpu_telemetry=True)
                self.assertTrue(snap_degraded["ok"])
                self.assertEqual(snap_degraded["gpus"], [])
                self.assertEqual(snap_degraded["eligible_gpus"], ["T4", "L4", "G4"])
                self.assertEqual(len(snap_degraded["sessions"]), 1)

            # Fallback to get_consumption_user_info when raw /tun/m/ccu-info fails
            fake_session.request.side_effect = RuntimeError("timeout")
            fake_client.get_consumption_user_info.return_value = mock.MagicMock(
                paid_compute_units_balance=42.0, consumption_rate_hourly=5.5, assignments_count=0
            )
            fb_ccu = colab_bridge._fetch_raw_ccu_info()
            self.assertEqual(fb_ccu["currentBalance"], 42.0)
            self.assertIsNone(fb_ccu["eligibleGpus"])
            self.assertIsNone(fb_ccu["eligibleTpus"])
            fb_snap = colab_bridge.get_monitor_snapshot(include_gpu_telemetry=False)
            self.assertNotIn("eligible_gpus", fb_snap)
            self.assertNotIn("eligible_tpus", fb_snap)
            buf_fb = io.StringIO()
            with mock.patch("sys.stdout", buf_fb):
                colab_bridge.cmd_auth_status()
            fb_auth = json.loads(buf_fb.getvalue())
            self.assertEqual(fb_auth["eligible_gpus"], [])
            self.assertEqual(fb_auth["eligible_tpus"], [])
            fake_session.request.side_effect = None

            # cmd_auth_status includes eligible_gpus and eligible_tpus
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                colab_bridge.cmd_auth_status()
            auth_out = json.loads(buf.getvalue())
            self.assertEqual(auth_out["eligible_gpus"], ["T4", "L4", "G4"])
            self.assertEqual(auth_out["eligible_tpus"], ["V2-8"])

    def test_colab_probe_code_namespace_isolation_and_stop_all_marks_release(self) -> None:
        try:
            import colab_bridge
        except ImportError:
            self.skipTest("colab_bridge dependencies not installed in this Python interpreter")

        ns: dict[str, Any] = {"gpus": "user_gpus", "r": 123, "os": "user_os", "_sf": "keep"}
        out_buf = io.StringIO()
        with (
            mock.patch("subprocess.run", side_effect=OSError("no nvidia-smi")),
            mock.patch("sys.stdout", out_buf),
        ):
            exec(colab_bridge._COLAB_MONITOR_PROBE_CODE, ns)  # noqa: S102 - verifying probe namespace isolation
        self.assertEqual(ns["gpus"], "user_gpus")
        self.assertEqual(ns["r"], 123)
        self.assertEqual(ns["os"], "user_os")
        self.assertEqual(ns["_sf"], "keep")
        self.assertNotIn("__epochdesk_mon_probe__", ns)
        self.assertIn("__EPOCHDESK_MON_JSON__", out_buf.getvalue())

        # cmd_stop_all calls machine_monitor.mark_colab_release() before unassigning
        call_order: list[str] = []
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(
            paid_compute_units_balance=50.0, consumption_rate_hourly=0.0, assignments_count=0
        )
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(
                machine_monitor, "mark_colab_release", side_effect=lambda *a, **k: call_order.append("mark_release")
            ),
            mock.patch.object(
                colab_bridge,
                "_unassign_endpoints_and_wait_quota_release",
                side_effect=lambda *a, **k: (call_order.append("unassign"), 0)[1],
            ),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            colab_bridge.cmd_stop_all()
        self.assertEqual(call_order, ["mark_release", "unassign"])


class TestMonitorHttpAndMcp(MonitorBaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.httpd, self.store = research_server.create_server(
            host="127.0.0.1", port=0, workspace_root=Path(self._tmp.name) / "ws", active_workspace="ws"
        )
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: [c.close() for c in self.store._conns.values()])
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def _req(
        self, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
    ) -> tuple[int, Any, dict[str, str]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            raw = None if body is None else json.dumps(body).encode("utf-8")
            conn.request(method, path, body=raw, headers={"Content-Type": "application/json", **(headers or {})})
            resp = conn.getresponse()
            data = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            parsed = json.loads(data) if data else {}
            return resp.status, parsed, hdrs
        finally:
            conn.close()

    def test_http_endpoints_and_loopback_cors(self) -> None:
        status, state, hdrs = self._req("GET", "/api/monitor/state")
        self.assertEqual(status, 200)
        self.assertTrue(state["ok"])
        self.assertNotIn("access-control-allow-origin", hdrs)
        self.assertEqual(hdrs.get("vary"), "Origin")

        # Loopback origin allowed
        loopback = f"http://127.0.0.1:{self.port}"
        status, _, hdrs = self._req("GET", "/api/monitor/state", headers={"Origin": loopback})
        self.assertEqual((status, hdrs.get("access-control-allow-origin")), (200, loopback))

        # Non-loopback origins strictly rejected with 403
        for evil in ("https://evil.example", "http://127.0.0.1.evil.example", "null"):
            for method, path in (("GET", "/api/monitor/state"), ("POST", "/api/monitor/config"), ("OPTIONS", "/api/monitor/poll")):
                st_code, _, err_hdrs = self._req(method, path, {} if method == "POST" else None, headers={"Origin": evil})
                self.assertEqual(st_code, 403, (evil, method, path))
                self.assertNotIn("access-control-allow-origin", err_hdrs)

        # Subscribe, poll, ack, webhook test validation
        status, sub1, _ = self._req("POST", "/api/monitor/subscribe", {"kind": "colab_gpu", "gpu": "G4", "subscribed": True})
        self.assertEqual((status, sub1["config"]["colab"]["subscribed_gpus"]), (200, ["G4"]))

        status, polled, _ = self._req(
            "POST",
            "/api/monitor/poll",
            {"colab_status": _make_colab_snap(eligible_gpus=["G4"]), "skip_colab_telemetry": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(polled["unread_count"], 1)

        status, acked, _ = self._req("POST", "/api/monitor/alerts/ack", {})
        self.assertEqual((status, acked["unread_count"]), (200, 0))

        status, bad_wh, _ = self._req("POST", "/api/monitor/webhook/test", {"url": "http://127.0.0.1/hook"})
        self.assertEqual((status, bad_wh["ok"]), (400, False))

        # Subscribe SSH host defaults auto_connect=True, parses string booleans, and rejects bad aliases
        st_bad_alias, bad_alias_body, _ = self._req(
            "POST", "/api/monitor/subscribe", {"kind": "ssh_host", "alias": "-oProxyCommand=id", "subscribed": True}
        )
        self.assertEqual((st_bad_alias, bad_alias_body["ok"]), (400, False))
        st_bad_proc, bad_proc_body, _ = self._req(
            "POST",
            "/api/monitor/subscribe",
            {"kind": "watch_process", "backend": "ssh", "target": "-oProxyCommand=id", "pid": 123},
        )
        self.assertEqual((st_bad_proc, bad_proc_body["ok"]), (400, False))
        st_ok_ssh, ssh_sub, _ = self._req(
            "POST", "/api/monitor/subscribe", {"kind": "ssh_host", "alias": "autodl1", "subscribed": "true"}
        )
        self.assertEqual(st_ok_ssh, 200)
        self.assertEqual(ssh_sub["config"]["ssh_hosts"], [{"alias": "autodl1", "enabled": True, "auto_connect": True}])
        st_unsub, ssh_unsub, _ = self._req(
            "POST", "/api/monitor/subscribe", {"kind": "ssh_host", "alias": "autodl1", "subscribed": "false"}
        )
        self.assertEqual((st_unsub, ssh_unsub["config"]["ssh_hosts"]), (200, []))

        status, idx, _ = self._req("GET", "/api")
        self.assertEqual(status, 200)
        self.assertTrue(any("/api/monitor/state" in r for r in idx["routes"]))

    def test_mcp_monitor_tools(self) -> None:
        try:
            import epochdesk_mcp
        except ImportError:
            self.skipTest("epochdesk_mcp dependencies not installed in this Python interpreter")

        rpc = epochdesk_mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        tools = {t["name"]: t for t in rpc["result"]["tools"]}
        self.assertEqual(len(tools), 25)
        for name in ("monitor_status", "monitor_subscribe", "monitor_alerts", "mesh_peers"):
            self.assertIn(name, tools)

        # P1-8: Before any poll, ssh_snapshots is a list ([]) and last_poll_at is a str ("")
        init_status = epochdesk_mcp.call_tool("monitor_status", {})
        self.assertIsInstance(init_status["ssh_snapshots"], list)
        self.assertEqual(init_status["ssh_snapshots"], [])
        self.assertIsInstance(init_status["last_poll_at"], str)
        self.assertEqual(init_status["last_poll_at"], "")

        # P1-8: Configure secret webhook_url and verify monitor_subscribe redacts it
        cfg = machine_monitor.load_config()
        cfg["notifications"]["webhook_url"] = "https://open.feishu.cn/open-apis/bot/v2/hook/topsecret"
        machine_monitor.save_config(cfg)

        r1 = epochdesk_mcp.call_tool("monitor_subscribe", {"kind": "colab_gpu", "gpu": "H100", "subscribed": True})
        self.assertTrue(r1["ok"])
        self.assertIn("H100", r1["config"]["colab"]["subscribed_gpus"])
        self.assertNotIn("webhook_url", r1["config"]["notifications"])
        self.assertTrue(r1["config"]["notifications"]["webhook_configured"])

        r2 = epochdesk_mcp.call_tool("monitor_subscribe", {"kind": "ssh_host", "alias": "lab-a100", "subscribed": True})
        self.assertEqual([h["alias"] for h in r2["config"]["ssh_hosts"]], ["lab-a100"])
        self.assertNotIn("webhook_url", r2["config"]["notifications"])

        r3 = epochdesk_mcp.call_tool(
            "monitor_subscribe",
            {"kind": "watch_process", "backend": "ssh", "target": "lab-a100", "pid": 777, "gpu_index": 0, "cmd": "train.py"},
        )
        self.assertEqual(r3["config"]["watched_processes"][0]["id"], "ssh:lab-a100:777")

        # Seed an alert via offline poll, then test monitor_status & monitor_alerts
        machine_monitor.run_poll(
            colab_status=_make_colab_snap(eligible_gpus=["H100"]),
            skip_colab_telemetry=True,
            ssh_snapshots_override={"lab-a100": _make_ssh_snap("lab-a100", gpus=[_make_gpu(0, util=50, vram_used=20000, procs=[{"pid": 777, "user": "u", "mem_mb": 20000, "cmd": "train.py"}])])},
            now_ts=5000.0,
        )
        status = epochdesk_mcp.call_tool("monitor_status", {})
        self.assertTrue(status["ok"])
        self.assertEqual(status["unread_count"], 1)
        self.assertEqual(status["ssh_snapshots"][0]["alias"], "lab-a100")

        listed = epochdesk_mcp.call_tool("monitor_alerts", {"action": "list", "unread_only": True})
        self.assertEqual(listed["total"], 1)
        aid = listed["alerts"][0]["id"]

        acked = epochdesk_mcp.call_tool("monitor_alerts", {"action": "ack", "alert_id": aid})
        self.assertEqual(acked["unread_count"], 0)

        unwatched = epochdesk_mcp.call_tool("monitor_subscribe", {"kind": "unwatch_process", "process_id": "ssh:lab-a100:777"})
        self.assertEqual(unwatched["config"]["watched_processes"], [])


if __name__ == "__main__":
    unittest.main()
