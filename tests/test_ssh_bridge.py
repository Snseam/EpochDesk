#!/usr/bin/env python3
"""Unit tests for Agentless SSH Compute Provider (`ssh_bridge.py`)."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ssh_bridge


def test_parse_ssh_config_with_include_and_wildcards(tmp_path):
    conf_d = tmp_path / "config.d"
    conf_d.mkdir()
    (conf_d / "lab.conf").write_text(
        """
Host lab-a100
    HostName 10.20.30.40
    User researcher
    Port 2222
    IdentityFile ~/.ssh/id_ed25519
    ProxyJump bastion.uni.edu
""",
        encoding="utf-8",
    )
    main_cfg = tmp_path / "config"
    main_cfg.write_text(
        f"""
Include {conf_d}/*.conf

Host *
    ServerAliveInterval 60

Host autodl-4090
    HostName region-3.autodl.com
    User root
    Port 31234
""",
        encoding="utf-8",
    )

    parsed = ssh_bridge._parse_ssh_config_file(main_cfg)
    aliases = [h["alias"] for h in parsed]
    assert "lab-a100" in aliases
    assert "autodl-4090" in aliases
    assert "*" not in aliases

    lab = next(h for h in parsed if h["alias"] == "lab-a100")
    assert lab["hostname"] == "10.20.30.40"
    assert lab["user"] == "researcher"
    assert lab["port"] == 2222
    assert lab["proxy_jump"] == "bastion.uni.edu"


def test_custom_hosts_merge_and_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_bridge, "APP_SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(ssh_bridge, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(ssh_bridge, "CUSTOM_HOSTS_FILE", tmp_path / "config" / "ssh_hosts.json")
    cfg = tmp_path / "ssh_config"
    cfg.write_text("Host uni-gpu\n  HostName 192.168.1.9\n  User alice\n", encoding="utf-8")
    monkeypatch.setenv("EPOCHDESK_SSH_CONFIG", str(cfg))

    rc = ssh_bridge.main(
        [
            "save_host",
            "--json",
            json.dumps(
                {
                    "alias": "vast-h100",
                    "hostname": "1.2.3.4",
                    "user": "root",
                    "port": 40022,
                    "hourly_cost": 2.4,
                    "currency": "USD",
                    "default_cwd": "/workspace",
                }
            ),
        ]
    )
    assert rc == 0
    hosts = ssh_bridge.list_hosts(str(cfg))
    aliases = {h["alias"]: h for h in hosts}
    assert "uni-gpu" in aliases
    assert "vast-h100" in aliases
    assert aliases["vast-h100"]["hourly_cost"] == 2.4
    assert aliases["vast-h100"]["currency"] == "USD"

    assert ssh_bridge.main(["delete_host", "--alias", "vast-h100"]) == 0
    hosts_after = {h["alias"] for h in ssh_bridge.list_hosts(str(cfg))}
    assert "vast-h100" not in hosts_after
    assert "uni-gpu" in hosts_after


def test_parse_remote_status_output_multigpu_tmux_slurm_conda():
    sample = """
===HOSTNAME===
gpu-node-08
===CWD===
/home/alice/projects/qwen
===GPUS===
0, GPU-aaaa, NVIDIA A100-SXM4-80GB, 94, 65200, 81920, 71, 315.4
1, GPU-bbbb, NVIDIA A100-SXM4-80GB, 0, 12, 81920, 34, 42.0
===GPU_PROCS===
GPU-aaaa, 42100, 64800, python3
===PS_USERS===
42100 alice python3 train_grpo.py --lr 5e-6
===MEM===
65536 524288
===DISK===
820 2000
===TMUX===
train_qwen\t2\t1
eval_bench\t1\t0
===SLURM===
99102\tgrpo_7b\tR\t03:15:20\tgpu08
===CONDA===
base
torch26
vllm
===END===
"""
    res = ssh_bridge.parse_remote_status_output("lab-a100", sample)
    assert res["ok"] is True
    assert res["hostname"] == "gpu-node-08"
    assert len(res["gpus"]) == 2
    assert res["gpus"][0]["util_pct"] == 94
    assert res["gpus"][0]["processes"][0]["user"] == "alice"
    assert "train_grpo.py" in res["gpus"][0]["processes"][0]["cmd"]
    assert res["gpus"][1]["processes"] == []
    assert res["ram_used_gb"] == 64.0
    assert res["ram_total_gb"] == 512.0
    assert res["disk_free_gb"] == 820.0
    assert len(res["tmux_sessions"]) == 2
    assert res["tmux_sessions"][0]["attached"] is True
    assert res["slurm_jobs"][0]["job_id"] == "99102"
    assert "torch26" in res["conda_envs"]


def test_build_remote_exec_script_and_control_path_length():
    script = ssh_bridge.build_remote_exec_script(
        "python train.py",
        cwd="/data/exp 1",
        conda_env="torch26",
        cuda_devices="1,3",
        tmux_session="run_a",
    )
    assert "CUDA_VISIBLE_DEVICES=1,3" in script
    assert "conda activate torch26" in script
    assert "tmux new-session -d -s run_a" in script

    sock = ssh_bridge._control_socket_path("a-very-long-hostname-alias-from-ssh-config.example.university.edu")
    assert len(sock.encode("utf-8")) < 100


def test_build_remote_exec_script_quotes_hostile_values_but_runs_user_command(tmp_path):
    workdir = tmp_path / "exp 1 $(touch pwned_cwd) it's \"q\""
    workdir.mkdir()
    cuda = "0;touch pwned_cuda"
    script = ssh_bridge.build_remote_exec_script(
        'printf "%s\\n" "$PWD" "$CUDA_VISIBLE_DEVICES"',
        cwd=str(workdir),
        cuda_devices=cuda,
    )

    res = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True)

    assert res.stdout.splitlines() == [str(workdir), cuda]
    assert not list(tmp_path.glob("pwned*"))
    assert not list(workdir.glob("pwned*"))


def test_build_remote_exec_script_quotes_tmux_session_and_conda_env():
    command = 'python train.py --name "a b" && echo "$(hostname)"'
    session = "run'; touch pwned; echo '"
    conda_env = "my env $(id)"
    script = ssh_bridge.build_remote_exec_script(command, conda_env=conda_env, tmux_session=session)

    tokens = shlex.split(script)
    assert tokens[:5] == ["tmux", "new-session", "-d", "-s", session]
    assert tokens[6:] == ["&&", "echo", f"Started tmux session: {session}"]
    assert shlex.split(tokens[5])[:2] == ["bash", "-lc"]
    inner = shlex.split(tokens[5])[2]
    assert f"conda activate {shlex.quote(conda_env)}" in inner
    assert inner.endswith(" && " + command)


def test_exec_remote_sends_script_as_one_remote_argument(tmp_path, monkeypatch):
    monkeypatch.setattr(ssh_bridge, "APP_SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(ssh_bridge, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(ssh_bridge, "CONTROL_DIR", tmp_path / "ctl")
    spec = {"alias": "gpu", "hostname": "gpu", "source": "ssh_config", "default_cwd": "", "default_conda": ""}
    monkeypatch.setattr(ssh_bridge, "get_host_spec", lambda alias: spec)
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, "ok\n", "")

    monkeypatch.setattr(ssh_bridge.subprocess, "run", fake_run)
    command = 'python train.py --tag "$(date +%s)"'
    res = ssh_bridge.exec_remote("gpu", command, cwd="/data/exp 1", cuda_devices="1,3")

    assert res["ok"] is True
    cmd = captured["cmd"]
    # ssh joins every argument after the target with spaces before the remote shell parses it.
    remote_line = " ".join(cmd[cmd.index("gpu") + 1:])
    expected = ssh_bridge.build_remote_exec_script(command, cwd="/data/exp 1", cuda_devices="1,3")
    assert shlex.split(remote_line) == ["bash", "-lc", expected]
    assert expected.endswith(" && " + command)


def test_main_exec_maps_flags_and_exit_code(monkeypatch, capsys):
    calls = []

    def fake_exec_remote(host, command, **kwargs):
        calls.append((host, command, kwargs))
        return {"ok": False, "host": host, "exit_code": 3, "stdout": "", "stderr": "boom"}

    monkeypatch.setattr(ssh_bridge, "exec_remote", fake_exec_remote)
    rc = ssh_bridge.main(
        ["exec", "--host", "gpu", "--cmd", "nvidia-smi", "--cwd", "/w", "--tmux", "s1", "--timeout", "30"]
    )

    assert rc == 1
    assert calls == [
        ("gpu", "nvidia-smi", {"cwd": "/w", "conda_env": "", "cuda_devices": "", "tmux_session": "s1", "timeout": 30})
    ]
    assert json.loads(capsys.readouterr().out)["stderr"] == "boom"
