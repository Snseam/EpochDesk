"""Offline unit tests for Single-GPU Queue, primary-vs-fallback priority, utcnow fix, boot detach, and monitor emit_alert.

100% offline with mocks: never touches any live Google Colab runtime or network.
"""

from __future__ import annotations

import ast
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

try:
    from colab_cli.client import (
        Accelerator,
        ColabRequestError,
        Shape,
        TooManyAssignmentsError,
        Variant,
    )
    from colab_cli.state import SessionState

    import colab_bridge
except ModuleNotFoundError:
    Accelerator = None  # type: ignore[assignment]
    ColabRequestError = None  # type: ignore[assignment]
    Shape = None  # type: ignore[assignment]
    TooManyAssignmentsError = None  # type: ignore[assignment]
    Variant = None  # type: ignore[assignment]
    SessionState = None  # type: ignore[assignment]
    colab_bridge = None  # type: ignore[assignment]

import machine_monitor

APP_PY_PATH = REPO_ROOT / "app.py"

EXPECTED_QUEUE_STATUS_KEYS = {
    "gpu",
    "state",
    "attempt",
    "elapsed_sec",
    "max_wait_sec",
    "interval_sec",
    "next_retry_in_sec",
    "blocked_by_412",
    "existing_sessions",
    "last_http_status",
    "last_error",
    "release_existing",
    "deploy_mode",
}


def _fake_assignment(
    endpoint: str,
    accel: Any,
    shape: Any = None,
    *,
    variant: Any = None,
    token: str = "tok_test",
    url: str = "https://8080-gpu.prod.r.colab.dev",
) -> mock.MagicMock:
    if shape is None and Shape is not None:
        shape = Shape.STANDARD
    if variant is None and Variant is not None:
        variant = Variant.GPU
    proxy = mock.MagicMock()
    proxy.token = token
    proxy.url = url
    proxy.expires_at.return_value = datetime.now(timezone.utc) + timedelta(seconds=3600)  # noqa: UP017
    a = mock.MagicMock()
    a.endpoint = endpoint
    a.accelerator = accel
    a.variant = variant
    a.machine_shape = shape
    a.runtime_proxy_info = proxy
    return a


def _fake_session(endpoint: str, accel: str, *, name: str = "epochdesk") -> SessionState:
    return SessionState(
        name=name,
        token="tok_" + accel.lower(),
        url=f"https://8080-{accel.lower()}.prod.r.colab.dev",
        endpoint=endpoint,
        session_id="sid_" + accel.lower(),
        variant=Variant.GPU.value,
        accelerator=accel,
        machine_shape=Shape.STANDARD.name,
    )


def _parse_queue_statuses(stdout_text: str) -> list[dict[str, Any]]:
    statuses: list[dict[str, Any]] = []
    for line in stdout_text.splitlines():
        if line.startswith("QUEUE_STATUS:"):
            raw = line[len("QUEUE_STATUS:") :]
            parsed = json.loads(raw)
            statuses.append(parsed)
    return statuses


class TestAppUtcnowFix(unittest.TestCase):
    def test_app_py_has_zero_datetime_utcnow_and_heartbeat_emits_no_deprecation_warning(self) -> None:
        source = APP_PY_PATH.read_text(encoding="utf-8")
        self.assertNotIn("utcnow", source)

        tree = ast.parse(source, filename=str(APP_PY_PATH))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                self.assertNotEqual(node.attr, "utcnow")

        hb_func = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "_send_jupyter_ws_execute_heartbeat"
        )
        mod = ast.Module(body=[hb_func], type_ignores=[])
        ast.fix_missing_locations(mod)

        sent_frames: list[bytes] = []

        class _FakeSock:
            def sendall(self, data: bytes) -> None:
                sent_frames.append(data)

        ns: dict[str, Any] = {
            "socket": socket,
            "uuid": uuid,
            "json": json,
            "datetime": datetime,
            "timezone": timezone,
            "_build_ws_masked_text_frame": lambda payload: payload.encode("utf-8"),
            "_drain_local_ws_frames": lambda sock, max_frames=32, poll_timeout=0.25: True,
        }
        exec(compile(mod, str(APP_PY_PATH), "exec"), ns)  # noqa: S102

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            ok = ns["_send_jupyter_ws_execute_heartbeat"](_FakeSock(), "sess_1")

        self.assertTrue(ok)
        self.assertEqual(len(sent_frames), 1)
        payload = json.loads(sent_frames[0].decode("utf-8"))
        date_str = payload["header"]["date"]
        self.assertTrue(date_str.endswith("Z"), f"Expected Z suffix, got {date_str!r}")
        dep_warnings = [w for w in caught if issubclass(w.category, DeprecationWarning)]
        self.assertEqual(dep_warnings, [])


@unittest.skipIf(colab_bridge is None, "colab_cli / colab_bridge dependencies not installed")
class TestDeployBootDetachAndTimeout(unittest.TestCase):
    def test_deploy_app_detaches_server_and_uses_240s_timeout(self) -> None:
        sess = _fake_session("gpu-g4-1", "G4")
        captured: dict[str, Any] = {}

        class _FakeRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                captured["code"] = code
                captured["timeout"] = timeout
                return [{"text": "WAKE_URL:https://demo1234.gradio.live\n"}]

            def stop(self) -> None:
                pass

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ColabRuntime", _FakeRT),
            mock.patch("sys.stdout", buf),
        ):
            res = colab_bridge._deploy_app_on_session(
                sess,
                str(APP_PY_PATH),
                "secret_pw_12345678901234567890",
                15,
                True,
                10.0,
                5.0,
                100.0,
                60,
            )

        self.assertTrue(res["ok"])
        self.assertEqual(res["url"], "https://demo1234.gradio.live")
        self.assertEqual(captured["timeout"], 240)
        self.assertIn("stdin=subprocess.DEVNULL", captured["code"])
        self.assertIn("start_new_session=True", captured["code"])
        self.assertIn("app_proc = subprocess.Popen(", captured["code"])
        self.assertIn("if app_proc.poll() is not None:", captured["code"])
        self.assertIn("for _ in range(55):", captured["code"])

    def test_deploy_app_no_redundant_retry_when_kernel_id_is_none(self) -> None:
        sess = _fake_session("gpu-g4-1", "G4")
        self.assertIsNone(sess.kernel_id)
        calls: list[dict[str, Any]] = []

        class _FailingRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                calls.append(kwargs)

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                raise RuntimeError("remote boot failed")

            def stop(self) -> None:
                pass

        with (
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ColabRuntime", _FailingRT),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaisesRegex(RuntimeError, "remote boot failed"),
        ):
            colab_bridge._deploy_app_on_session(
                sess,
                str(APP_PY_PATH),
                "secret_pw_12345678901234567890",
                15,
                True,
                10.0,
                5.0,
                100.0,
                60,
            )

        self.assertEqual(len(calls), 1)

    def test_deploy_app_retries_saved_kernel_on_non_timeout_but_not_on_timeout(self) -> None:
        # 1) Saved kernel + TimeoutError -> NO retry
        sess_to = _fake_session("gpu-g4-to", "G4")
        sess_to.kernel_id = "saved-kid-1"
        to_calls: list[dict[str, Any]] = []

        class _TimeoutRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                to_calls.append(kwargs)

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                raise TimeoutError("execute timed out")

            def stop(self) -> None:
                pass

        with (
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ColabRuntime", _TimeoutRT),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaises(TimeoutError),
        ):
            colab_bridge._deploy_app_on_session(
                sess_to, str(APP_PY_PATH), "pw_" + "x" * 28, None, True, 0.0, 0.0, 100.0, 0
            )
        self.assertEqual(len(to_calls), 1)

        # 2) Saved kernel + non-timeout RuntimeError -> retries once with kernel_id=None
        sess_retry = _fake_session("gpu-g4-retry", "G4")
        sess_retry.kernel_id = "stale-kid-2"
        retry_calls: list[dict[str, Any]] = []

        class _RetryOnceRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                retry_calls.append(kwargs)

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                if len(retry_calls) == 1:
                    raise RuntimeError("stale kernel 404")
                return [{"text": "WAKE_URL:https://recovered.gradio.live\n"}]

            def stop(self) -> None:
                pass

        with (
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ColabRuntime", _RetryOnceRT),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            res = colab_bridge._deploy_app_on_session(
                sess_retry, str(APP_PY_PATH), "pw_" + "x" * 28, None, True, 0.0, 0.0, 100.0, 0
            )
        self.assertTrue(res["ok"])
        self.assertEqual(len(retry_calls), 2)
        self.assertEqual(retry_calls[0]["kernel_id"], "stale-kid-2")
        self.assertIsNone(retry_calls[1]["kernel_id"])
        self.assertIsNone(retry_calls[1]["session_id"])

    def test_deploy_app_missing_url_and_error_emits_wake_error(self) -> None:
        sess = _fake_session("gpu-g4-empty", "G4")

        class _SilentRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                return [{"text": "plain output without markers\n"}]

            def stop(self) -> None:
                pass

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge, "_build_rclone_drive_conf", return_value=""),
            mock.patch.object(colab_bridge, "ColabRuntime", _SilentRT),
            mock.patch("sys.stdout", buf),
        ):
            res = colab_bridge._deploy_app_on_session(
                sess, str(APP_PY_PATH), "pw_" + "x" * 28, None, True, 0.0, 0.0, 100.0, 0
            )

        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "云端部署未返回隧道地址，请重试")
        self.assertIn("WAKE_ERROR: 云端部署未返回隧道地址，请重试", buf.getvalue())

    def test_setup_bare_guard_saves_kernel_callbacks_and_reports_errors(self) -> None:
        sess = _fake_session("gpu-h100-bare", "H100")
        captured_kwargs: dict[str, Any] = {}

        class _OkBareRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                captured_kwargs.update(kwargs)

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, str]]:
                captured_kwargs["on_kernel_started"]("kid-bare-1")
                captured_kwargs["on_session_started"]("sid-bare-1")
                return [{"text": "BARE_GUARD_ACTIVE\n"}]

            def stop(self) -> None:
                pass

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(consumption_rate_hourly=11.8)
        with (
            mock.patch.object(colab_bridge, "ColabRuntime", _OkBareRT),
            mock.patch.object(colab_bridge, "ContentsClient", return_value=mock.MagicMock()),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(colab_bridge.state.store, "add") as m_add,
        ):
            res_ok = colab_bridge._setup_bare_guard_on_session(sess, True, 10.0, 5.0, 100.0, 60)

        self.assertTrue(res_ok["ok"])
        self.assertTrue(res_ok["guard"]["active"])
        self.assertEqual(sess.kernel_id, "kid-bare-1")
        self.assertEqual(sess.session_id, "sid-bare-1")
        self.assertEqual(m_add.call_count, 2)

        # Error output from kernel -> returns ok=False and prints WAKE_ERROR
        class _ErrBareRT:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def execute_code(self, code: str, *, allow_stdin: bool = False, timeout: int = 0) -> list[dict[str, Any]]:
                return [{"output_type": "error", "ename": "RuntimeError", "evalue": "guard init failed"}]

            def stop(self) -> None:
                pass

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "ColabRuntime", _ErrBareRT),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            res_err = colab_bridge._setup_bare_guard_on_session(sess, True, 10.0, 5.0, 100.0, 60)

        self.assertFalse(res_err["ok"])
        self.assertFalse(res_err["guard_active"])
        self.assertIn("guard init failed", res_err["error"])
        self.assertIn("WAKE_ERROR:", buf.getvalue())


@unittest.skipIf(colab_bridge is None, "colab_cli / colab_bridge dependencies not installed")
class TestAcquireTargetSessionPrimaryPriority(unittest.TestCase):
    def test_primary_match_reused_and_heterogeneous_orphans_released(self) -> None:
        a_a100 = _fake_assignment("gpu-a100-live", Accelerator.A100)
        a_t4 = _fake_assignment("gpu-t4-extra", Accelerator.T4)
        s_a100 = _fake_session("gpu-a100-live", "A100")

        with (
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"epochdesk": s_a100}, [a_a100, a_t4])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release", return_value=1) as m_unassign,
            mock.patch.object(colab_bridge.state.store, "add") as m_add,
            mock.patch("sys.stdout", io.StringIO()),
        ):
            res = colab_bridge._acquire_target_session("A100", fallback_gpus="T4,L4")

        self.assertEqual(res.endpoint, "gpu-a100-live")
        self.assertEqual(res.accelerator, "A100")
        m_add.assert_called_once()
        m_unassign.assert_called_once()
        self.assertEqual(m_unassign.call_args[0][0], ["gpu-t4-extra"])

    def test_fallback_only_session_is_not_reused_for_higher_tier_primary(self) -> None:
        a_t4 = _fake_assignment("gpu-t4-old", Accelerator.T4)
        s_t4 = _fake_session("gpu-t4-old", "T4")
        s_a100 = _fake_session("gpu-a100-fresh", "A100")

        with (
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"epochdesk": s_t4}, [a_t4])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release", return_value=1) as m_unassign,
            mock.patch.object(colab_bridge, "_allocate_session_with_fallback", return_value=s_a100) as m_fallback_alloc,
            mock.patch.object(colab_bridge.state, "prune_session"),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            res = colab_bridge._acquire_target_session("A100", fallback_gpus="T4,L4", retry_rounds=1, retry_delay=12.0)

        self.assertEqual(res.endpoint, "gpu-a100-fresh")
        self.assertEqual(res.accelerator, "A100")
        m_unassign.assert_called_once()
        self.assertIn("gpu-t4-old", m_unassign.call_args[0][0])
        self.assertEqual(m_unassign.call_args.kwargs.get("wait_s"), 8.0)
        m_fallback_alloc.assert_called_once_with("epochdesk", ["A100", "T4", "L4"], retry_rounds=1, retry_delay=12.0)

    def test_allocate_fresh_session_typed_errors_and_no_orphan_cleanup(self) -> None:
        a_t4 = _fake_assignment("gpu-t4-live", Accelerator.T4, Shape.STANDARD, variant=Variant.GPU)
        fake_client = mock.MagicMock()
        fake_client.assign.side_effect = TooManyAssignmentsError("412 limit")
        fake_client.list_assignments.return_value = [a_t4]

        with (
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(colab_bridge.state.store, "list", return_value={}),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaises(colab_bridge._QuotaLimit412Error) as ctx412,
        ):
            colab_bridge._allocate_fresh_session("epochdesk", "G4", max_attempts=1, allow_orphan_cleanup=False)

        self.assertIsInstance(ctx412.exception, RuntimeError)
        self.assertEqual(ctx412.exception.http_status, 412)
        self.assertEqual(len(ctx412.exception.existing_sessions), 1)
        self.assertEqual(ctx412.exception.existing_sessions[0]["endpoint"], "gpu-t4-live")
        self.assertEqual(ctx412.exception.existing_sessions[0]["accelerator"], "T4")
        fake_client.unassign.assert_not_called()

        # HTTP 400 -> _PlanIneligible400Error
        resp_400 = mock.MagicMock(status_code=400, reason="Bad Request")
        err_400 = ColabRequestError("400 Bad Request", None, resp_400)
        fake_client_400 = mock.MagicMock()
        fake_client_400.assign.side_effect = err_400
        fake_client_400.list_assignments.return_value = []
        with (
            mock.patch.object(colab_bridge.state, "_client", fake_client_400),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaises(colab_bridge._PlanIneligible400Error) as ctx400,
        ):
            colab_bridge._allocate_fresh_session("epochdesk", "G4", max_attempts=1)
        self.assertEqual(ctx400.exception.http_status, 400)

        # HTTP 503 -> _StockoutError
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)
        fake_client_503 = mock.MagicMock()
        fake_client_503.assign.side_effect = err_503
        fake_client_503.list_assignments.return_value = []
        with (
            mock.patch.object(colab_bridge.state, "_client", fake_client_503),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaises(colab_bridge._StockoutError) as ctx503,
        ):
            colab_bridge._allocate_fresh_session("epochdesk", "G4", max_attempts=1)
        self.assertEqual(ctx503.exception.http_status, 503)
        self.assertTrue(ctx503.exception.retryable)

        # stop_event interrupts retry wait cleanly
        ev = threading.Event()
        fake_client_cancel = mock.MagicMock()

        def _assign_503_then_set(*args: Any, **kwargs: Any) -> Any:
            ev.set()
            raise err_503

        fake_client_cancel.assign.side_effect = _assign_503_then_set
        fake_client_cancel.list_assignments.return_value = []
        with (
            mock.patch.object(colab_bridge.state, "_client", fake_client_cancel),
            mock.patch("sys.stdout", io.StringIO()),
            self.assertRaises(colab_bridge._QueueCancelledError),
        ):
            colab_bridge._allocate_fresh_session("epochdesk", "G4", max_attempts=3, stop_event=ev)


@unittest.skipIf(colab_bridge is None, "colab_cli / colab_bridge dependencies not installed")
class TestCmdQueueStrictSingleGPU(unittest.TestCase):
    def test_queue_retries_503_strictly_same_gpu_and_deploys_app(self) -> None:
        s_g4 = _fake_session("gpu-g4-won", "G4")
        alloc_calls: list[tuple[str, str, dict[str, Any]]] = []

        def fake_alloc(session_name: str, gpu_type: str, **kwargs: Any) -> SessionState:
            alloc_calls.append((session_name, gpu_type, kwargs))
            if len(alloc_calls) < 3:
                raise colab_bridge._StockoutError(f"{gpu_type} busy", http_status=503)
            return s_g4

        def fake_deploy(*args: Any, **kwargs: Any) -> dict[str, Any]:
            print("WAKE_URL:https://queued-g4.gradio.live", flush=True)
            return {"ok": True, "url": "https://queued-g4.gradio.live", "error": ""}

        fake_ev = mock.MagicMock()
        fake_ev.is_set.return_value = False
        fake_ev.wait.return_value = False

        fake_info = mock.MagicMock(paid_compute_units_balance=120.0, consumption_rate_hourly=10.05)
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = fake_info

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=fake_alloc),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_deploy_app_on_session", side_effect=fake_deploy) as m_deploy,
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.dict(os.environ, {"EPOCHDESK_ADMIN_PASSWORD": "pw_" + "a" * 30}),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("g4", interval=20.0, max_wait=30.0, deploy_mode="app", stop_event=fake_ev)

        out = buf.getvalue()
        statuses = _parse_queue_statuses(out)
        self.assertGreaterEqual(len(statuses), 6)
        for st in statuses:
            self.assertEqual(set(st.keys()), EXPECTED_QUEUE_STATUS_KEYS)
            self.assertEqual(st["gpu"], "G4")
            self.assertEqual(st["deploy_mode"], "app")
            self.assertFalse(st["release_existing"])

        # Strict single-GPU: every single attempt was G4 with max_attempts=1, allow_orphan_cleanup=False
        self.assertEqual(len(alloc_calls), 3)
        self.assertTrue(all(g == "G4" for _, g, _ in alloc_calls))
        self.assertTrue(all(kw["max_attempts"] == 1 and kw["allow_orphan_cleanup"] is False for _, _, kw in alloc_calls))

        states = [s["state"] for s in statuses]
        self.assertEqual(states[-3:], ["acquired", "deploying", "ready"])
        self.assertEqual(statuses[-1]["attempt"], 3)
        self.assertIn("WAKE_GPU:G4", out)
        self.assertIn("WAKE_URL:https://queued-g4.gradio.live", out)
        m_deploy.assert_called_once()

    def test_queue_bare_mode_works_without_password_and_emits_bare_ready(self) -> None:
        s_h100 = _fake_session("gpu-h100-bare", "H100")
        bare_res = {
            "ok": True,
            "session": "epochdesk",
            "gpu": "H100",
            "accelerator": "H100",
            "burn_rate_hourly": 11.8,
            "balance_cu": 150.0,
            "guard": {"active": True, "session_cu_cap": 0.0, "balance_floor_cu": 0.0, "max_uptime_minutes": 0},
            "workdir": "/content/research",
            "next": "colab_bridge.py exec",
        }
        fake_info = mock.MagicMock(paid_compute_units_balance=150.0, consumption_rate_hourly=11.8)
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = fake_info

        buf = io.StringIO()
        env_clean = {k: v for k, v in os.environ.items() if k != "EPOCHDESK_ADMIN_PASSWORD"}
        with (
            mock.patch.dict(os.environ, env_clean, clear=True),
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", return_value=s_h100),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_setup_bare_guard_on_session", return_value=bare_res) as m_bare,
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("H100", interval=30.0, max_wait=15.0, deploy_mode="bare")

        out = buf.getvalue()
        statuses = _parse_queue_statuses(out)
        self.assertEqual([s["state"] for s in statuses][-3:], ["acquired", "deploying", "ready"])
        self.assertEqual(statuses[-1]["deploy_mode"], "bare")
        bare_lines = [ln for ln in out.splitlines() if ln.startswith("WAKE_BARE_READY:")]
        self.assertEqual(len(bare_lines), 1)
        bare_payload = json.loads(bare_lines[0][len("WAKE_BARE_READY:") :])
        self.assertTrue(bare_payload["ok"])
        self.assertEqual(bare_payload["accelerator"], "H100")
        m_bare.assert_called_once()

    def test_queue_412_with_release_existing_false_never_kills_vm_and_reports_sessions(self) -> None:
        a_t4 = _fake_assignment("gpu-t4-running-1", Accelerator.T4, Shape.STANDARD, variant=Variant.GPU)
        s_t4 = _fake_session("gpu-t4-running-1", "T4")

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=80.0)
        fake_client.assign.side_effect = TooManyAssignmentsError("412 too many assignments")
        fake_client.list_assignments.return_value = [a_t4]

        ev = threading.Event()
        wait_calls: list[float] = []

        def fake_wait(timeout: float) -> bool:
            wait_calls.append(timeout)
            ev.set()
            return True

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"epochdesk": s_t4}, [a_t4])),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(colab_bridge.state.store, "list", return_value={"epochdesk": s_t4}),
            mock.patch.object(ev, "wait", side_effect=fake_wait),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("G4", interval=30.0, max_wait=60.0, release_existing=False, deploy_mode="bare", stop_event=ev)

        fake_client.unassign.assert_not_called()
        statuses = _parse_queue_statuses(buf.getvalue())
        blocked = [s for s in statuses if s["state"] == "blocked_412"]
        self.assertEqual(len(blocked), 1)
        b = blocked[0]
        self.assertTrue(b["blocked_by_412"])
        self.assertEqual(b["last_http_status"], 412)
        self.assertEqual(b["next_retry_in_sec"], 30)
        self.assertFalse(b["release_existing"])
        self.assertEqual(len(b["existing_sessions"]), 1)
        self.assertEqual(b["existing_sessions"][0]["endpoint"], "gpu-t4-running-1")
        self.assertEqual(b["existing_sessions"][0]["accelerator"], "T4")
        self.assertEqual(statuses[-1]["state"], "cancelled")
        self.assertEqual(wait_calls, [30.0])

    def test_queue_release_existing_true_releases_non_matching_before_queueing(self) -> None:
        a_t4 = _fake_assignment("gpu-t4-old-1", Accelerator.T4)
        s_t4 = _fake_session("gpu-t4-old-1", "T4")
        s_a100 = _fake_session("gpu-a100-new-1", "A100")

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=90.0)

        bare_res = {"ok": True, "session": "epochdesk", "gpu": "A100", "accelerator": "A100"}
        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"epochdesk": s_t4}, [a_t4])),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release", return_value=1) as m_unassign,
            mock.patch.object(colab_bridge, "_allocate_fresh_session", return_value=s_a100) as m_alloc,
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_setup_bare_guard_on_session", return_value=bare_res),
            mock.patch.object(colab_bridge.state, "prune_session"),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("A100", interval=30.0, max_wait=60.0, release_existing=True, deploy_mode="bare")

        m_unassign.assert_called_once()
        self.assertIn("gpu-t4-old-1", m_unassign.call_args[0][0])
        self.assertEqual(m_unassign.call_args.kwargs.get("wait_s"), 8.0)
        self.assertTrue(m_alloc.call_args.kwargs["allow_orphan_cleanup"])
        statuses = _parse_queue_statuses(buf.getvalue())
        self.assertEqual(statuses[-1]["state"], "ready")
        self.assertTrue(statuses[-1]["release_existing"])

    def test_queue_adopts_healthy_matching_gpu_without_killing_other_vm(self) -> None:
        a_a100 = _fake_assignment("gpu-a100-healthy", Accelerator.A100)
        a_t4 = _fake_assignment("gpu-t4-other", Accelerator.T4)
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)
        bare_res = {"ok": True, "session": "epochdesk", "gpu": "A100", "accelerator": "A100"}

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [a_a100, a_t4])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_allocate_fresh_session") as m_alloc,
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release") as m_unassign,
            mock.patch.object(colab_bridge, "_setup_bare_guard_on_session", return_value=bare_res),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("A100", interval=30.0, max_wait=60.0, release_existing=False, deploy_mode="bare")

        m_alloc.assert_not_called()
        m_unassign.assert_not_called()
        statuses = _parse_queue_statuses(buf.getvalue())
        self.assertEqual([s["state"] for s in statuses], ["acquired", "deploying", "ready"])
        self.assertEqual([s["attempt"] for s in statuses], [1, 1, 1])

    def test_queue_deploy_failure_emits_error_and_never_ready(self) -> None:
        s_g4 = _fake_session("gpu-g4-fail-deploy", "G4")
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", return_value=s_g4),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(
                colab_bridge,
                "_deploy_app_on_session",
                return_value={"ok": False, "url": "", "error": "云端部署未返回隧道地址，请重试"},
            ),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.dict(os.environ, {"EPOCHDESK_ADMIN_PASSWORD": "pw_" + "z" * 28}),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("G4", interval=20.0, max_wait=30.0, deploy_mode="app")

        statuses = _parse_queue_statuses(buf.getvalue())
        states = [s["state"] for s in statuses]
        self.assertEqual(states[-1], "error")
        self.assertNotIn("ready", states)
        self.assertIn("隧道地址", statuses[-1]["last_error"])

        # Bare mode failure also emits error and never ready / WAKE_BARE_READY
        buf_bare = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", return_value=s_g4),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(
                colab_bridge,
                "_setup_bare_guard_on_session",
                return_value={"ok": False, "guard_active": False, "error": "guard init failed"},
            ),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf_bare),
        ):
            colab_bridge.cmd_queue("G4", interval=20.0, max_wait=30.0, deploy_mode="bare")

        out_bare = buf_bare.getvalue()
        bare_statuses = _parse_queue_statuses(out_bare)
        self.assertEqual(bare_statuses[-1]["state"], "error")
        self.assertNotIn("ready", [s["state"] for s in bare_statuses])
        self.assertNotIn("WAKE_BARE_READY:", out_bare)

    def test_queue_cancel_after_fresh_allocation_releases_only_new_vm_not_adopted(self) -> None:
        # Case 1: Cancelled right after fresh allocation (while an existing T4 VM is also running)
        a_t4 = _fake_assignment("gpu-t4-existing", Accelerator.T4)
        s_t4 = _fake_session("gpu-t4-existing", "T4", name="existing_t4")
        s_g4_fresh = _fake_session("gpu-g4-brand-new", "G4", name="existing_t4")
        ev1 = threading.Event()

        def alloc_then_cancel(*args: Any, **kwargs: Any) -> SessionState:
            ev1.set()
            return s_g4_fresh

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)
        buf1 = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({"existing_t4": s_t4}, [a_t4])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=alloc_then_cancel),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release", return_value=1) as m_unassign,
            mock.patch.object(colab_bridge.state, "prune_session") as m_prune,
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf1),
        ):
            colab_bridge.cmd_queue("G4", interval=30.0, max_wait=60.0, release_existing=False, deploy_mode="bare", stop_event=ev1)

        m_unassign.assert_called_once_with(["gpu-g4-brand-new"], wait_s=5.0)
        m_prune.assert_called_once_with("existing_t4")
        out1 = buf1.getvalue()
        self.assertIn("排队已取消，已自动释放刚分配的新实例以防误扣费", out1)
        self.assertEqual(_parse_queue_statuses(out1)[-1]["state"], "cancelled")

        # Case 2: Cancelled during _wait_for_runtime_ready after fresh allocation
        ev2 = threading.Event()
        wait_stop_events: list[Any] = []

        def fake_wait_ready(sess: SessionState, timeout_s: int = 45, stop_event: Any = None) -> bool:
            wait_stop_events.append(stop_event)
            ev2.set()
            return False

        buf2 = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", return_value=s_g4_fresh),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", side_effect=fake_wait_ready),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release", return_value=1) as m_unassign2,
            mock.patch.object(colab_bridge.state, "prune_session") as m_prune2,
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf2),
        ):
            colab_bridge.cmd_queue("G4", interval=30.0, max_wait=60.0, deploy_mode="bare", stop_event=ev2)

        self.assertEqual(wait_stop_events, [ev2])
        m_unassign2.assert_called_once_with(["gpu-g4-brand-new"], wait_s=5.0)
        m_prune2.assert_called_once_with("existing_t4")
        self.assertEqual(_parse_queue_statuses(buf2.getvalue())[-1]["state"], "cancelled")

        # Case 3: Step 2 adopted existing VM cancelled -> NEVER unassigns the adopted VM!
        a_g4 = _fake_assignment("gpu-g4-adopted", Accelerator.G4)
        ev3 = threading.Event()

        def wait_ready_adopt_then_cancel(sess: SessionState, timeout_s: int = 45, stop_event: Any = None) -> bool:
            ev3.set()
            return True

        buf3 = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [a_g4])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", side_effect=wait_ready_adopt_then_cancel),
            mock.patch.object(colab_bridge, "_unassign_endpoints_and_wait_quota_release") as m_unassign3,
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf3),
        ):
            colab_bridge.cmd_queue("G4", interval=30.0, max_wait=60.0, deploy_mode="bare", stop_event=ev3)

        m_unassign3.assert_not_called()
        self.assertEqual(_parse_queue_statuses(buf3.getvalue())[-1]["state"], "cancelled")

    def test_wait_for_runtime_ready_honors_stop_event(self) -> None:
        sess = _fake_session("gpu-g4-wait", "G4")
        ev = threading.Event()

        def fail_once_then_cancel(*args: Any, **kwargs: Any) -> Any:
            ev.set()
            raise colab_bridge.requests.exceptions.ConnectionError("not ready yet")

        t0 = time.monotonic()
        with mock.patch.object(colab_bridge.requests, "get", side_effect=fail_once_then_cancel):
            ready = colab_bridge._wait_for_runtime_ready(sess, timeout_s=30, stop_event=ev)
        self.assertFalse(ready)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_queue_rotates_shape_start_idx_across_attempts(self) -> None:
        assigned_shapes: list[Any] = []
        resp_503 = mock.MagicMock(status_code=503, reason="Service Unavailable")
        err_503 = ColabRequestError("503 Service Unavailable", None, resp_503)
        proxy = mock.MagicMock(token="tok_g4", url="https://8080-g4.prod.r.colab.dev")
        proxy.expires_at.return_value = datetime.now(timezone.utc) + timedelta(seconds=3600)  # noqa: UP017
        assign_ok = mock.MagicMock(endpoint="gpu-g4-rotated", runtime_proxy_info=proxy)

        def fake_assign(nbh: Any, *, variant: Any = None, accelerator: Any = None, shape: Any = None) -> Any:
            assigned_shapes.append(shape)
            if len(assigned_shapes) < 3:
                raise err_503
            return assign_ok

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)
        fake_client.assign.side_effect = fake_assign
        fake_client.list_assignments.return_value = []

        fake_ev = mock.MagicMock()
        fake_ev.is_set.return_value = False
        fake_ev.wait.return_value = False

        bare_res = {"ok": True, "session": "epochdesk", "gpu": "G4", "accelerator": "G4"}
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_setup_bare_guard_on_session", return_value=bare_res),
            mock.patch.object(colab_bridge.state.store, "add"),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", io.StringIO()),
        ):
            colab_bridge.cmd_queue("G4", interval=15.0, max_wait=60.0, deploy_mode="bare", stop_event=fake_ev)

        # G4 candidates are [None, Shape.HIGH_RAM] -> attempts 1, 2, 3 alternate None, HIGH_RAM, None
        self.assertEqual(assigned_shapes, [None, Shape.HIGH_RAM, None])

    def test_queue_412_no_flicker_on_retry_pre_probe_and_log_wording(self) -> None:
        s_g4 = _fake_session("gpu-g4-win", "G4")
        sess_summary = [{"name": "epochdesk", "endpoint": "gpu-t4-busy", "accelerator": "T4", "variant": "GPU", "shape": "STANDARD"}]
        call_num = [0]

        def fake_alloc(*args: Any, **kwargs: Any) -> SessionState:
            call_num[0] += 1
            if call_num[0] == 1:
                raise colab_bridge._QuotaLimit412Error("412 quota", existing_sessions=sess_summary)
            if call_num[0] == 2:
                raise colab_bridge._StockoutError("503 busy", http_status=503)
            return s_g4

        fake_ev = mock.MagicMock()
        fake_ev.is_set.return_value = False
        fake_ev.wait.return_value = False
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)
        bare_res = {"ok": True, "session": "epochdesk", "gpu": "G4", "accelerator": "G4"}

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=fake_alloc),
            mock.patch.object(colab_bridge, "_wait_for_runtime_ready", return_value=True),
            mock.patch.object(colab_bridge, "_setup_bare_guard_on_session", return_value=bare_res),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("G4", interval=20.0, max_wait=60.0, release_existing=False, deploy_mode="bare", stop_event=fake_ev)

        out = buf.getvalue()
        statuses = _parse_queue_statuses(out)
        # Attempt 1 pre-probe (False) -> Attempt 1 blocked_412 (True) -> Attempt 2 pre-probe (MUST STAY True!) -> Attempt 2 post-probe 503 (False)
        a2_statuses = [s for s in statuses if s["attempt"] == 2]
        self.assertGreaterEqual(len(a2_statuses), 2)
        self.assertTrue(a2_statuses[0]["blocked_by_412"])
        self.assertEqual(a2_statuses[0]["existing_sessions"], sess_summary)
        self.assertFalse(a2_statuses[1]["blocked_by_412"])
        self.assertIn("默认不自动释放旧实例", out)

        # Verify release_existing=True wording on 412
        ev_rel = threading.Event()

        def wait_cancel(timeout: float) -> bool:
            ev_rel.set()
            return True

        buf_rel = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(
                colab_bridge,
                "_allocate_fresh_session",
                side_effect=colab_bridge._QuotaLimit412Error("412 quota", existing_sessions=[]),
            ),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(ev_rel, "wait", side_effect=wait_cancel),
            mock.patch("sys.stdout", buf_rel),
        ):
            colab_bridge.cmd_queue("G4", interval=20.0, max_wait=60.0, release_existing=True, deploy_mode="bare", stop_event=ev_rel)
        self.assertIn("当前账号并发配额已满（可能有其他浏览器/会话占用实例）", buf_rel.getvalue())

    def test_queue_400_plan_ineligible_stops_with_error_state(self) -> None:
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)
        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(
                colab_bridge,
                "_allocate_fresh_session",
                side_effect=colab_bridge._PlanIneligible400Error("HTTP 400 ineligible"),
            ) as m_alloc,
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf),
        ):
            colab_bridge.cmd_queue("H100", interval=30.0, max_wait=60.0, deploy_mode="bare")

        m_alloc.assert_called_once()
        out = buf.getvalue()
        statuses = _parse_queue_statuses(out)
        self.assertEqual(statuses[-1]["state"], "error")
        self.assertEqual(statuses[-1]["last_http_status"], 400)
        self.assertIn("WAKE_ERROR: HTTP 400 ineligible", out)

    def test_queue_respects_max_wait_timeout(self) -> None:
        clock = [1000.0]

        def fake_monotonic() -> float:
            return clock[0]

        ev = threading.Event()

        def fake_wait(timeout: float) -> bool:
            clock[0] += timeout
            return False

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)

        buf = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(
                colab_bridge,
                "_allocate_fresh_session",
                side_effect=colab_bridge._StockoutError("G4 out of capacity", http_status=503),
            ),
            mock.patch.object(colab_bridge.time, "monotonic", side_effect=fake_monotonic),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch.object(ev, "wait", side_effect=fake_wait),
            mock.patch("sys.stdout", buf),
        ):
            # 1 minute max_wait, 25s interval -> 3 attempts (0s, 25s, 50s), then remaining 10s -> timeout at 60s
            colab_bridge.cmd_queue("G4", interval=25.0, max_wait=1.0, deploy_mode="bare", stop_event=ev)

        out = buf.getvalue()
        statuses = _parse_queue_statuses(out)
        self.assertEqual(statuses[-1]["state"], "timeout")
        self.assertEqual(statuses[-1]["max_wait_sec"], 60)
        self.assertEqual(statuses[-1]["elapsed_sec"], 60)
        self.assertEqual(statuses[-1]["attempt"], 3)
        self.assertIn("WAKE_ERROR: 单机型排队超时", out)

    def test_queue_respects_stop_event_cancellation_immediately(self) -> None:
        ev = threading.Event()
        entered_attempt = threading.Event()

        def fake_alloc(*args: Any, **kwargs: Any) -> SessionState:
            entered_attempt.set()
            raise colab_bridge._StockoutError("busy", http_status=503)

        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)

        buf = io.StringIO()

        def _worker() -> None:
            with (
                mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
                mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
                mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=fake_alloc),
                mock.patch.object(colab_bridge.state, "_client", fake_client),
                mock.patch("sys.stdout", buf),
            ):
                colab_bridge.cmd_queue("G4", interval=60.0, max_wait=60.0, deploy_mode="bare", stop_event=ev)

        t0 = time.monotonic()
        th = threading.Thread(target=_worker, daemon=True)
        th.start()
        self.assertTrue(entered_attempt.wait(timeout=2.0))
        time.sleep(0.05)
        ev.set()
        th.join(timeout=2.0)
        elapsed = time.monotonic() - t0

        self.assertFalse(th.is_alive())
        self.assertLess(elapsed, 1.5)
        statuses = _parse_queue_statuses(buf.getvalue())
        self.assertEqual(statuses[-1]["state"], "cancelled")

    def test_queue_cli_dispatch_and_interval_clamping(self) -> None:
        with mock.patch.object(colab_bridge, "cmd_queue") as m_queue:
            colab_bridge.main(
                [
                    "queue",
                    "--gpu",
                    "A100",
                    "--interval",
                    "45",
                    "--max-wait",
                    "30",
                    "--release-existing",
                    "--deploy-mode",
                    "bare",
                    "--session-cu-cap",
                    "25.5",
                    "--balance-floor-cu",
                    "10.0",
                    "--max-uptime-minutes",
                    "90",
                ]
            )
        m_queue.assert_called_once()
        self.assertEqual(m_queue.call_args[0][0], "A100")
        kw = m_queue.call_args.kwargs
        self.assertEqual(kw["interval"], 45.0)
        self.assertEqual(kw["max_wait"], 30.0)
        self.assertTrue(kw["release_existing"])
        self.assertEqual(kw["deploy_mode"], "bare")
        self.assertEqual(kw["session_cu_cap"], 25.5)
        self.assertEqual(kw["balance_floor_cu"], 10.0)
        self.assertEqual(kw["max_uptime_minutes"], 90)

        # Verify interval clamping [10.0, 600.0]
        ev = threading.Event()
        ev.set()
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = mock.MagicMock(paid_compute_units_balance=100.0)

        buf_lo = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf_lo),
        ):
            colab_bridge.cmd_queue("G4", interval=2.0, max_wait=0, deploy_mode="bare", stop_event=ev)
        self.assertEqual(_parse_queue_statuses(buf_lo.getvalue())[-1]["interval_sec"], 10)

        buf_hi = io.StringIO()
        with (
            mock.patch.object(colab_bridge, "_has_valid_token", return_value=True),
            mock.patch.object(colab_bridge, "_safe_sync_sessions", return_value=({}, [])),
            mock.patch.object(colab_bridge.state, "_client", fake_client),
            mock.patch("sys.stdout", buf_hi),
        ):
            colab_bridge.cmd_queue("G4", interval=999.0, max_wait=0, deploy_mode="bare", stop_event=ev)
        self.assertEqual(_parse_queue_statuses(buf_hi.getvalue())[-1]["interval_sec"], 600)


class TestMachineMonitorEmitAlert(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.mon_dir = Path(self._tmp.name) / "monitor"
        env_patch = mock.patch.dict(os.environ, {"EPOCHDESK_MONITOR_DIR": str(self.mon_dir)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_emit_alert_cli_persists_sanitizes_and_respects_webhook_disabled(self) -> None:
        webhook_calls: list[Any] = []

        def fake_transport(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
            webhook_calls.append((url, payload))
            return {"ok": True, "status": 200}

        # Default config has webhook_enabled=False
        buf = io.StringIO()
        with (
            mock.patch.object(machine_monitor, "_default_webhook_transport", side_effect=fake_transport),
            mock.patch("sys.stdout", buf),
        ):
            rc = machine_monitor.main(
                [
                    "emit_alert",
                    "--kind",
                    "colab_queue_blocked_412",
                    "--level",
                    "warning",
                    "--backend",
                    "colab",
                    "--target",
                    "G4",
                    "--title",
                    "Queue G4 Blocked (412)",
                    "--body",
                    "Existing T4 active",
                ]
            )

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["unread_count"], 1)
        self.assertEqual(len(payload["new_alerts"]), 1)
        self.assertEqual(len(payload["alerts"]), 1)
        alert = payload["alerts"][0]
        self.assertEqual(alert["kind"], "colab_queue_blocked_412")
        self.assertEqual(alert["level"], "warning")
        self.assertEqual(alert["backend"], "colab")
        self.assertEqual(alert["target"], "G4")
        self.assertEqual(alert["title"], "Queue G4 Blocked (412)")
        self.assertEqual(alert["body"], "Existing T4 active")
        self.assertEqual(webhook_calls, [])

        # Persisted on disk across reloads
        reloaded = machine_monitor.get_state_payload()
        self.assertEqual(len(reloaded["alerts"]), 1)
        self.assertEqual(reloaded["alerts"][0]["id"], alert["id"])

        # Level "success" is preserved; truly invalid level coerces to "info", invalid backend -> "system"
        success_alert = machine_monitor.emit_alert(
            kind="colab_queue_ready",
            level="success",
            backend="unknown_backend",
            target="G4",
            title="Ready!",
            body="All good",
            transport=fake_transport,
        )
        self.assertEqual(success_alert["new_alerts"][0]["level"], "success")
        self.assertEqual(success_alert["new_alerts"][0]["backend"], "system")
        self.assertEqual(len(success_alert["alerts"]), 2)
        self.assertEqual(webhook_calls, [])

        bogus_alert = machine_monitor.emit_alert(
            kind="colab_queue_misc",
            level="not_a_real_level",
            backend="colab",
            target="G4",
            title="Fallback Level",
            body="Coerced to info",
            transport=fake_transport,
        )
        self.assertEqual(bogus_alert["new_alerts"][0]["level"], "info")

        # When webhook_enabled=True with valid URL, transport IS invoked
        cfg = machine_monitor.load_config()
        cfg["notifications"]["webhook_enabled"] = True
        cfg["notifications"]["webhook_url"] = "https://hooks.slack.com/services/T1/B1/TEST"
        cfg["notifications"]["webhook_channel"] = "slack"
        machine_monitor.save_config(cfg)

        machine_monitor.emit_alert(
            kind="colab_queue_ready",
            level="success",
            backend="colab",
            target="G4",
            title="G4 Ready",
            body="Deployed",
            transport=fake_transport,
        )
        self.assertEqual(len(webhook_calls), 1)
        self.assertEqual(webhook_calls[0][0], "https://hooks.slack.com/services/T1/B1/TEST")

    def test_emit_alert_cli_json_stdin_and_leading_hyphen_strings(self) -> None:
        json_in = {
            "kind": "colab_queue_ready",
            "level": "success",
            "backend": "colab",
            "target": "G4",
            "title": "- G4 Ready",
            "body": "- Allocated after 2 attempts",
        }
        buf = io.StringIO()
        with (
            mock.patch("sys.stdin", io.StringIO(json.dumps(json_in))),
            mock.patch("sys.stdout", buf),
        ):
            rc = machine_monitor.main(["emit_alert", "--json", "-"])

        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["ok"])
        alert = payload["new_alerts"][0]
        self.assertEqual(alert["level"], "success")
        self.assertEqual(alert["title"], "- G4 Ready")
        self.assertEqual(alert["body"], "- Allocated after 2 attempts")

        # Also works via --flag=value with leading hyphen
        buf2 = io.StringIO()
        with mock.patch("sys.stdout", buf2):
            rc2 = machine_monitor.main(
                [
                    "emit_alert",
                    "--kind=colab_queue_acquired",
                    "--level=success",
                    "--backend=colab",
                    "--target=A100",
                    "--title=- A100 Acquired",
                    "--body=- Deploying now",
                ]
            )
        self.assertEqual(rc2, 0)
        alert2 = json.loads(buf2.getvalue())["new_alerts"][0]
        self.assertEqual(alert2["level"], "success")
        self.assertEqual(alert2["title"], "- A100 Acquired")
        self.assertEqual(alert2["body"], "- Deploying now")

        # Missing kind/title returns rc=1 and ok=False
        buf3 = io.StringIO()
        with mock.patch("sys.stdout", buf3):
            rc3 = machine_monitor.main(["emit_alert", "--level=success"])
        self.assertEqual(rc3, 1)
        self.assertFalse(json.loads(buf3.getvalue())["ok"])


@unittest.skipIf(colab_bridge is None, "colab_cli / colab_bridge dependencies not installed")
class TestColabBridgeCliExitCode(unittest.TestCase):
    def test_invalid_cli_flag_exits_nonzero(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(REPO_ROOT / "colab_bridge.py"), "--invalid-cli-flag-xyz"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_run_cli_preserves_exit_codes(self) -> None:
        exit_codes: list[int] = []

        def fake_exit(code: int) -> None:
            exit_codes.append(code)

        with (
            mock.patch.object(colab_bridge.os, "_exit", side_effect=fake_exit),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            colab_bridge.run_cli(["--nonexistent-option-abc"])
        self.assertEqual(exit_codes, [2])

        exit_codes.clear()
        with (
            mock.patch.object(colab_bridge, "main", side_effect=RuntimeError("boom")),
            mock.patch.object(colab_bridge.os, "_exit", side_effect=fake_exit),
            mock.patch("sys.stderr", io.StringIO()),
        ):
            colab_bridge.run_cli(["auth_status"])
        self.assertEqual(exit_codes, [1])


if __name__ == "__main__":
    unittest.main()
