import ast
import io
import json
import os
import sys
import tempfile
import threading
import time
import typing
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import colab_bridge
import epochdesk_mcp
import local_gateway
import ssh_bridge


def _load_app_cost_guard_helpers():
    app_path = os.path.join(REPO_ROOT, "app.py")
    with open(app_path, "r", encoding="utf-8") as f:
        source = f.read()
    tree = ast.parse(source, filename=app_path)
    wanted = {"estimate_cu_burn_rate", "_evaluate_remote_cost_guard"}
    selected = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in wanted
    ]
    mod = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(mod)
    ns = {
        "time": time,
        "Optional": typing.Optional,
        "BOOT_TIME": 1000.0,
        "REMOTE_COST_GUARD_ENABLED": True,
        "REMOTE_SESSION_CU_CAP": 0.0,
        "REMOTE_BALANCE_FLOOR_CU": 0.0,
        "REMOTE_INITIAL_BALANCE_CU": -1.0,
        "REMOTE_MAX_UPTIME_MINUTES": 0,
    }
    exec(compile(mod, app_path, "exec"), ns)
    return ns


class TestGPUFallbackAndQueue(unittest.TestCase):
    def test_parse_gpu_priority_chain_dedupes_and_preserves_order(self):
        self.assertEqual(
            colab_bridge._parse_gpu_priority_chain("G4", "G4, A100 -> L4; invalid"),
            ["G4", "A100", "L4"],
        )
        self.assertEqual(
            colab_bridge._parse_gpu_priority_chain("H100", ""),
            ["H100"],
        )

    def test_allocate_with_fallback_falls_back_on_stockout(self):
        calls = []

        def fake_alloc(session_name, gpu):
            calls.append(gpu)
            if gpu == "G4":
                raise RuntimeError("G4 503 stockout")
            return mock.MagicMock(accelerator=gpu.upper())

        with mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=fake_alloc):
            sess = colab_bridge._allocate_session_with_fallback(
                "epochdesk", ["G4", "A100", "L4"], retry_rounds=1, retry_delay=0.01
            )
        self.assertEqual(calls, ["G4", "A100"])
        self.assertEqual(sess.accelerator, "A100")

    def test_allocate_with_fallback_queues_across_rounds(self):
        calls = []

        def fake_alloc(session_name, gpu):
            calls.append(gpu)
            if len(calls) < 3:
                raise RuntimeError(f"{gpu} stockout")
            return mock.MagicMock(accelerator=gpu.upper())

        with mock.patch.object(colab_bridge, "_allocate_fresh_session", side_effect=fake_alloc), \
             mock.patch.object(colab_bridge.time, "sleep", return_value=None) as mock_sleep:
            sess = colab_bridge._allocate_session_with_fallback(
                "epochdesk", ["G4", "A100"], retry_rounds=2, retry_delay=5.0
            )
        self.assertEqual(calls, ["G4", "A100", "G4"])
        self.assertEqual(sess.accelerator, "G4")
        mock_sleep.assert_called_once()


class TestRemoteCostGuardAndBalanceFloor(unittest.TestCase):
    def test_remote_cost_guard_session_cap_and_balance_floor(self):
        ns = _load_app_cost_guard_helpers()
        evaluate = ns["_evaluate_remote_cost_guard"]

        # G4 burns 10.05 CU/hr; after 1.5h -> 15.075 CU
        ns["BOOT_TIME"] = 1000.0
        ns["REMOTE_COST_GUARD_ENABLED"] = True
        ns["REMOTE_SESSION_CU_CAP"] = 15.0
        ns["REMOTE_BALANCE_FLOOR_CU"] = 0.0
        ns["REMOTE_INITIAL_BALANCE_CU"] = -1.0
        ns["REMOTE_MAX_UPTIME_MINUTES"] = 0

        self.assertIsNone(evaluate("NVIDIA RTX PRO 6000 Blackwell", now_ts=1000.0 + 3600.0))
        reason = evaluate("NVIDIA RTX PRO 6000 Blackwell", now_ts=1000.0 + 5400.0)
        self.assertIsNotNone(reason)
        self.assertIn("15.0 CU", reason)

        # Balance floor test: initial 60 CU, floor 50 CU -> after 1.1h (~11.055 CU) remaining ~48.94 <= 50
        ns["REMOTE_SESSION_CU_CAP"] = 0.0
        ns["REMOTE_BALANCE_FLOOR_CU"] = 50.0
        ns["REMOTE_INITIAL_BALANCE_CU"] = 60.0
        self.assertIsNone(evaluate("NVIDIA RTX PRO 6000 Blackwell", now_ts=1000.0 + 1800.0))
        floor_reason = evaluate("NVIDIA RTX PRO 6000 Blackwell", now_ts=1000.0 + 3960.0)
        self.assertIsNotNone(floor_reason)
        self.assertIn("余额底线", floor_reason)

        # Max uptime test
        ns["REMOTE_BALANCE_FLOOR_CU"] = 0.0
        ns["REMOTE_MAX_UPTIME_MINUTES"] = 30
        uptime_reason = evaluate("NVIDIA L4", now_ts=1000.0 + 1805.0)
        self.assertIsNotNone(uptime_reason)
        self.assertIn("30 分钟", uptime_reason)

    def test_cmd_wake_blocks_when_below_balance_floor(self):
        fake_info = mock.MagicMock(paid_compute_units_balance=42.5)
        fake_client = mock.MagicMock()
        fake_client.get_consumption_user_info.return_value = fake_info
        buf = io.StringIO()
        with mock.patch.object(colab_bridge, "_has_valid_token", return_value=True), \
             mock.patch.object(colab_bridge.state, "_client", fake_client), \
             mock.patch.dict(os.environ, {"EPOCHDESK_ADMIN_PASSWORD": "A" * 32, "EPOCHDESK_COST_GUARD_ENABLED": "1"}), \
             mock.patch("sys.stdout", buf):
            colab_bridge.cmd_wake("G4", os.path.join(REPO_ROOT, "app.py"), balance_floor_cu=50.0)
        out = buf.getvalue()
        self.assertIn("WAKE_ERROR:", out)
        self.assertIn("余额底线", out)


class TestExternalConfigsAndSkill(unittest.TestCase):
    def test_models_workflows_and_agent_skill_valid(self):
        models_path = os.path.join(REPO_ROOT, "config", "models.json")
        workflows_path = os.path.join(REPO_ROOT, "config", "comfyui_workflows.json")
        skill_path = os.path.join(REPO_ROOT, "config", "epochdesk_agent_skill.md")
        with open(models_path, "r", encoding="utf-8") as f:
            models = json.load(f)
        with open(workflows_path, "r", encoding="utf-8") as f:
            workflows = json.load(f)
        with open(skill_path, "r", encoding="utf-8") as f:
            skill_md = f.read()
        self.assertGreaterEqual(len(models), 7)
        self.assertTrue(all("id" in m and "repoId" in m and "modes" in m for m in models))
        self.assertGreaterEqual(len(workflows), 4)
        self.assertTrue(all("id" in w and "workflows" in w for w in workflows))
        self.assertIn("name: epochdesk-gpu", skill_md)
        self.assertIn("colab_exec", skill_md)
        self.assertIn("colab_stop_all", skill_md)


class TestLocalGatewayComfyAndMCP(unittest.TestCase):
    def test_gateway_http_status_and_config_update(self):
        gw = local_gateway.GatewayState(
            python_bin=sys.executable,
            bridge_script=os.path.join(REPO_ROOT, "colab_bridge.py"),
            app_py=os.path.join(REPO_ROOT, "app.py"),
            gpu="G4",
            fallback_gpus="A100,L4",
            retry_rounds=2,
            idle_minutes=15,
            comfy_port=8188,
        )
        server = ThreadingHTTPServer(("127.0.0.1", 0), local_gateway.make_handler(gw))
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            r = requests.get(f"http://127.0.0.1:{port}/gateway/status", timeout=5)
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertTrue(body["ok"])
            self.assertEqual(body["gpu"], "G4")
            self.assertEqual(body["fallback_gpus"], "A100,L4")
            self.assertEqual(body["comfy_port"], 8188)

            r2 = requests.post(
                f"http://127.0.0.1:{port}/gateway/config",
                json={"gpu": "A100", "idle_minutes": 25, "session_cu_cap": 40.0, "balance_floor_cu": 60.0},
                timeout=5,
            )
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["gpu"], "A100")
            self.assertEqual(r2.json()["idle_minutes"], 25)
            self.assertEqual(r2.json()["session_cu_cap"], 40.0)
            self.assertEqual(r2.json()["balance_floor_cu"], 60.0)
        finally:
            server.shutdown()
            server.server_close()

    def test_comfy_zero_gpu_idle_landing_and_proxy(self):
        # Mock upstream ComfyUI server
        class MockComfyUpstream(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                if self.path == "/system_stats":
                    payload = json.dumps({"system": {"os": "linux"}}).encode("utf-8")
                elif self.path == "/queue":
                    payload = json.dumps({"queue_running": [["job1"]], "queue_pending": []}).encode("utf-8")
                else:
                    payload = b"COMFY_CANVAS_OK"
                self.send_response(200)
                self.send_header("Content-Type", "application/json" if self.path in ("/system_stats", "/queue") else "text/plain")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        up_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockComfyUpstream)
        up_port = up_srv.server_address[1]
        threading.Thread(target=up_srv.serve_forever, daemon=True).start()

        gw = local_gateway.GatewayState(
            python_bin=sys.executable,
            bridge_script=os.path.join(REPO_ROOT, "colab_bridge.py"),
            app_py=os.path.join(REPO_ROOT, "app.py"),
            gpu="G4",
            idle_minutes=20,
        )
        comfy_srv = ThreadingHTTPServer(("127.0.0.1", 0), local_gateway.make_comfy_handler(gw))
        cport = comfy_srv.server_address[1]
        threading.Thread(target=comfy_srv.serve_forever, daemon=True).start()

        try:
            # 1) When asleep, browser GET / returns Zero-GPU-Idle wake landing page
            r_sleep = requests.get(f"http://127.0.0.1:{cport}/", headers={"Accept": "text/html"}, timeout=5)
            self.assertEqual(r_sleep.status_code, 200)
            self.assertIn("text/html", r_sleep.headers.get("Content-Type", ""))
            self.assertIn("EpochDesk ComfyUI", r_sleep.text)

            # 2) Once comfy_url is set, GET / transparently proxies to upstream ComfyUI
            gw.update_config({"comfy_url": f"http://127.0.0.1:{up_port}"})
            r_live = requests.get(f"http://127.0.0.1:{cport}/", headers={"Accept": "text/html"}, timeout=5)
            self.assertEqual(r_live.status_code, 200)
            self.assertEqual(r_live.text, "COMFY_CANVAS_OK")

            # 3) Queue-aware check detects active ComfyUI queue
            self.assertTrue(gw._check_comfy_queue_busy())
            self.assertEqual(gw.comfy_queue_running, 1)
        finally:
            comfy_srv.shutdown()
            comfy_srv.server_close()
            up_srv.shutdown()
            up_srv.server_close()

    def test_mcp_rpc_handshake_and_all_tools(self):
        init_resp = epochdesk_mcp.handle_rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "epochdesk-mcp")

        tools_resp = epochdesk_mcp.handle_rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
        for expected in (
            "colab_status",
            "ssh_hosts",
            "colab_accounts",
            "colab_wake",
            "colab_exec",
            "colab_upload",
            "colab_download",
            "colab_stop_all",
            "colab_gateway_info",
            "colab_list_models",
            "research_overview",
            "research_log_run",
            "research_query_runs",
            "research_idea",
            "research_publish_html",
            "research_export_latex",
        ):
            self.assertIn(expected, tool_names)

        with mock.patch.object(epochdesk_mcp, "USER_CONFIG_DIR", os.path.join(REPO_ROOT, "config")):
            list_resp = epochdesk_mcp.handle_rpc(
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "colab_list_models", "arguments": {}}}
            )
        self.assertFalse(list_resp["result"]["isError"])
        payload = json.loads(list_resp["result"]["content"][0]["text"])
        self.assertGreaterEqual(len(payload["models"]), 7)
        self.assertGreaterEqual(len(payload["comfyui_workflows"]), 4)

        # Verify colab_exec dispatch passes correct bridge args
        with mock.patch.object(
            epochdesk_mcp,
            "_run_bridge",
            return_value=(0, json.dumps({"ok": True, "exit_code": 0, "stdout": "GPU OK\n", "stderr": ""}), ""),
        ) as mock_run:
            exec_resp = epochdesk_mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "colab_exec", "arguments": {"command": "nvidia-smi", "mode": "shell", "account": "alice@example.com"}},
                }
            )
        self.assertFalse(exec_resp["result"]["isError"])
        exec_payload = json.loads(exec_resp["result"]["content"][0]["text"])
        self.assertTrue(exec_payload["ok"])
        self.assertEqual(exec_payload["stdout"], "GPU OK\n")
        called_args = mock_run.call_args[0][0]
        self.assertEqual(called_args[:3], ["--account", "alice@example.com", "exec"])

    def test_mcp_ssh_routing_and_research_tools(self):
        # 1) SSH routing for colab_exec / colab_status / ssh_hosts
        with mock.patch.object(
            epochdesk_mcp,
            "_run_ssh_bridge",
            return_value=(0, json.dumps({"ok": True, "exit_code": 0, "stdout": "H100\n", "stderr": ""}), ""),
        ) as mock_ssh:
            resp = epochdesk_mcp.handle_rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "colab_exec",
                        "arguments": {
                            "target": "ssh:lab-a100",
                            "command": "nvidia-smi",
                            "cwd": "/workspace",
                            "conda_env": "ml",
                            "cuda_devices": "0,1",
                            "tmux": "train1",
                        },
                    },
                }
            )
        self.assertFalse(resp["result"]["isError"])
        data = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(data["target"], "ssh:lab-a100")
        ssh_args = mock_ssh.call_args[0][0]
        self.assertEqual(ssh_args[:4], ["exec", "--host", "lab-a100", "--cmd"])
        self.assertIn("--cuda-devices", ssh_args)
        self.assertIn("--tmux", ssh_args)

        # 2) Research Cockpit HTTP tool routing
        calls = []

        def fake_research_req(method, path, *, params=None, payload=None, timeout=20.0, workspace=""):
            calls.append((method, path, params, payload, workspace))
            if path == "/api/workspaces":
                return {"ok": True, "workspaces": [{"name": "ppo-clip", "active": False}]}
            return {"ok": True, "method": method, "path": path}

        with mock.patch.object(epochdesk_mcp, "_research_request", side_effect=fake_research_req):
            epochdesk_mcp.call_tool("research_log_run", {"name": "exp1", "domain": "llm", "config": {"lr": 1e-4}, "seed": 3})
            epochdesk_mcp.call_tool("research_log_run", {"run_id": "run_1", "update": True, "status": "done", "metrics": {"loss": 0.9}})
            epochdesk_mcp.call_tool("research_query_runs", {"domain": "rl", "limit": 10, "workspace": "ppo-clip"})
            epochdesk_mcp.call_tool("research_idea", {"action": "create", "title": "RoPE scaling", "content": "$\\theta$"})
            epochdesk_mcp.call_tool("research_idea", {"action": "update", "idea_id": "idea_1", "status": "confirmed"})
            epochdesk_mcp.call_tool("research_publish_html", {"title": "Ablation", "html": "<h1>OK</h1>", "run_id": "run_1"})
            epochdesk_mcp.call_tool("research_export_latex", {"run_ids": ["run_1"], "metrics": ["loss"]})
            typo = epochdesk_mcp.call_tool("research_query_runs", {"workspace": "ppo_clip"})

        self.assertEqual([(c[0], c[1]) for c in calls], [
            ("POST", "/api/runs"),
            ("PATCH", "/api/runs/run_1"),
            ("GET", "/api/workspaces"),
            ("GET", "/api/runs"),
            ("POST", "/api/ideas"),
            ("PUT", "/api/ideas/idea_1"),
            ("POST", "/api/runs/run_1/reports"),
            ("POST", "/api/export/latex"),
            ("GET", "/api/workspaces"),
        ])
        self.assertEqual(calls[0][3]["config"], {"lr": 1e-4, "seed": 3})
        self.assertEqual(calls[1][3]["summary_metrics"], {"loss": 0.9})
        self.assertEqual(calls[3][4], "ppo-clip")
        self.assertNotIn("workspace", calls[3][2])
        self.assertFalse(typo["ok"])
        self.assertIn("ppo-clip", typo["error"])


class TestP1PortForwardingAndMultiAccount(unittest.TestCase):
    def test_parse_forward_specs(self):
        self.assertEqual(
            colab_bridge._parse_forward_specs(["17860:7860", "18188:28188,16006:6006", "17860:7860"]),
            [(17860, 7860), (18188, 28188), (16006, 6006)],
        )
        self.assertEqual(colab_bridge._parse_forward_specs(["8888"]), [(8888, 8888)])
        with self.assertRaises(ValueError):
            colab_bridge._parse_forward_specs(["80:7860"])
        with self.assertRaises(ValueError):
            colab_bridge._parse_forward_specs([])

    def test_forward_ssh_cmd_mixes_local_and_reverse(self):
        cmd = colab_bridge._build_forward_ssh_cmd("/usr/bin/ssh", "/tmp/key", "", [(16006, 6006)], [(8790, 8790)])
        self.assertEqual(cmd[cmd.index("-L") + 1], "127.0.0.1:16006:127.0.0.1:6006")
        self.assertEqual(cmd[cmd.index("-R") + 1], "127.0.0.1:8790:127.0.0.1:8790")
        self.assertEqual(cmd[-1], "root@colab-runtime")

    def test_interactive_ssh_argv_quotes_remote_script_as_one_argument(self):
        spec = {"alias": "gpu", "hostname": "gpu", "source": "ssh_config", "default_cwd": "", "default_conda": ""}
        with mock.patch.object(ssh_bridge, "get_host_spec", return_value=spec):
            argv = ssh_bridge.build_interactive_ssh_argv(
                "gpu", cwd="/data/exp 1", conda_env="torch26", cuda_devices="1,3"
            )
            plain = ssh_bridge.build_interactive_ssh_argv("gpu")
            tmux = ssh_bridge.build_interactive_ssh_argv("gpu", remote_cmd="tmux attach -t run_a")
        self.assertIn("ControlMaster=auto", argv)
        self.assertEqual(argv[-3:-1], ["-t", "gpu"])
        remote = argv[-1]
        self.assertTrue(remote.startswith("bash -lc '"))
        self.assertIn("/data/exp 1", remote)
        self.assertIn("CUDA_VISIBLE_DEVICES=1,3", remote)
        self.assertIn("--rcfile", remote)
        self.assertIn("conda activate torch26", remote)
        self.assertIn('exec "${SHELL:-bash}" -l', plain[-1])
        self.assertTrue(tmux[-1].endswith("tmux attach -t run_a'"))

    def test_reverse_forward_refuses_when_cockpit_is_down(self):
        with mock.patch.object(colab_bridge, "_is_local_port_open", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "research_server.py"):
                colab_bridge._require_reverse_targets_listening([(8790, 8790)])

    def test_forward_watches_stdin_only_when_parent_passed_a_pipe(self):
        read_fd, write_fd = os.pipe()
        try:
            with os.fdopen(read_fd) as pipe_in, mock.patch.object(sys, "stdin", pipe_in):
                self.assertTrue(colab_bridge._stdin_is_parent_pipe())
        finally:
            os.close(write_fd)
        with open(os.devnull) as devnull, mock.patch.object(sys, "stdin", devnull):
            self.assertFalse(colab_bridge._stdin_is_parent_pipe())

    def test_normalize_remote_contents_path(self):
        self.assertEqual(colab_bridge._normalize_remote_contents_path("/content/train.py"), "content/train.py")
        self.assertEqual(colab_bridge._normalize_remote_contents_path("outputs/res.mp4"), "content/outputs/res.mp4")
        self.assertEqual(colab_bridge._normalize_remote_contents_path("content/a/b.txt"), "content/a/b.txt")

    def test_multi_account_register_list_switch_and_status(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            fake_default_tok = os.path.join(tmpdir, "default_token.json")
            with mock.patch.object(colab_bridge, "ACCOUNTS_STORE_DIR", os.path.join(tmpdir, "accounts")), \
                 mock.patch.object(colab_bridge, "TOKEN_CONFIG_PATH", fake_default_tok), \
                 mock.patch.object(colab_bridge._colab_auth, "TOKEN_CONFIG_PATH", fake_default_tok):
                e1 = colab_bridge._register_account_token("alice@example.com", '{"token":"t1","refresh_token":"r1"}', label="Alice")
                e2 = colab_bridge._register_account_token("bob@example.com", '{"token":"t2","refresh_token":"r2"}', label="Bob")
                self.assertEqual(e1["email"], "alice@example.com")
                self.assertEqual(e2["label"], "Bob")

                # Mock _query_single_account_status to verify parallel aggregation
                def fake_q(entry, active_email):
                    em = entry["email"]
                    return {
                        "email": em,
                        "label": entry.get("label", ""),
                        "active": em == active_email,
                        "ok": True,
                        "paid_balance": 120.5 if em == "alice@example.com" else 80.25,
                        "burn_rate_hourly": 10.05 if em == "alice@example.com" else 0.0,
                        "active_assignments": 1 if em == "alice@example.com" else 0,
                        "sessions": [],
                        "error": "",
                    }

                buf = io.StringIO()
                with mock.patch.object(colab_bridge, "_ensure_current_account_registered", return_value="alice@example.com"), \
                     mock.patch.object(colab_bridge, "_query_single_account_status", side_effect=fake_q), \
                     mock.patch("sys.stdout", buf):
                    colab_bridge.cmd_accounts_status()

                res = json.loads(buf.getvalue().strip())
                self.assertTrue(res["ok"])
                self.assertAlmostEqual(res["total_balance"], 200.75, places=2)
                self.assertAlmostEqual(res["total_burn_rate"], 10.05, places=2)
                self.assertEqual(res["total_active_vms"], 1)
                self.assertEqual(len(res["accounts"]), 2)

                # Remove Bob
                buf2 = io.StringIO()
                with mock.patch.object(colab_bridge, "_ensure_current_account_registered", return_value="alice@example.com"), \
                     mock.patch("sys.stdout", buf2):
                    colab_bridge.cmd_account_remove("bob@example.com")
                rm_res = json.loads(buf2.getvalue().strip())
                self.assertTrue(rm_res["ok"])
                self.assertEqual(rm_res["remaining_count"], 1)


if __name__ == "__main__":
    unittest.main()
