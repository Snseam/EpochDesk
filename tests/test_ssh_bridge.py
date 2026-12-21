"""Unit tests for Agentless SSH Compute Provider (`ssh_bridge.py`)."""

import json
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
    hostile_session = "run'; touch pwned; echo '"
    conda_env = "my env $(id)"
    # Strict tmux session validation rejects injection characters up front
    try:
        ssh_bridge.build_remote_exec_script(command, conda_env=conda_env, tmux_session=hostile_session)
    except ValueError:
        pass
    else:
        raise AssertionError("Expected ValueError for hostile tmux_session")

    session = "run_01"
    script = ssh_bridge.build_remote_exec_script(command, conda_env=conda_env, tmux_session=session)
    tokens = shlex.split(script)
    assert tokens[:5] == ["tmux", "new-session", "-d", "-s", session]
    assert tokens[6:] == ["&&", "echo", f"Started tmux session: {session}"]
    assert shlex.split(tokens[5])[:2] == ["bash", "-lc"]
    inner = shlex.split(tokens[5])[2]
    assert f"conda activate {shlex.quote(conda_env)}" in inner
    assert inner.endswith(f" && {{ {command}\n}}")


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
    assert expected.endswith(f" && {{ {command}\n}}")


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


def test_build_remote_exec_script_missing_cwd_with_conda_does_not_run_command(tmp_path):
    missing = tmp_path / "does_not_exist"
    marker = tmp_path / "ran.marker"
    script = ssh_bridge.build_remote_exec_script(
        f"touch {shlex.quote(str(marker))}",
        cwd=str(missing),
        conda_env="torch26",
    )

    res = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=False)

    assert res.returncode != 0
    assert not marker.exists()


def test_build_remote_exec_script_sources_conda_in_current_shell(tmp_path):
    conda_sh = tmp_path / "miniconda3" / "etc" / "profile.d" / "conda.sh"
    conda_sh.parent.mkdir(parents=True)
    conda_sh.write_text(
        'conda() { [ "$1" = "activate" ] && export EPOCHDESK_TEST_ENV="$2"; }\n',
        encoding="utf-8",
    )
    workdir = tmp_path / "work"
    workdir.mkdir()
    script = ssh_bridge.build_remote_exec_script(
        'printf "%s\\n" "$EPOCHDESK_TEST_ENV"',
        cwd=str(workdir),
        conda_env="my env",
    )

    res = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    )

    assert res.stdout.strip() == "my env"


def test_main_save_host_rejects_invalid_json_and_missing_alias(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ssh_bridge, "APP_SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(ssh_bridge, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(ssh_bridge, "CUSTOM_HOSTS_FILE", tmp_path / "config" / "ssh_hosts.json")

    rc_bad = ssh_bridge.main(["save_host", "--json", "{not-json"])
    out_bad = json.loads(capsys.readouterr().out)
    assert rc_bad == 1
    assert out_bad["ok"] is False
    assert "Invalid JSON" in out_bad["error"]

    rc_non_obj = ssh_bridge.main(["save_host", "--json", "[]"])
    out_non_obj = json.loads(capsys.readouterr().out)
    assert rc_non_obj == 1
    assert out_non_obj["ok"] is False
    assert "Invalid JSON" in out_non_obj["error"]

    rc_no_alias = ssh_bridge.main(["save_host", "--json", json.dumps({"hostname": "1.2.3.4"})])
    out_no_alias = json.loads(capsys.readouterr().out)
    assert rc_no_alias == 1
    assert out_no_alias == {"ok": False, "error": "alias is required"}


def test_main_hosts_lists_hosts_with_connection_state(monkeypatch, capsys):
    fake_hosts = [
        {"alias": "lab-a100", "hostname": "10.0.0.1", "source": "ssh_config"},
        {"alias": "vast-h100", "hostname": "1.2.3.4", "source": "custom"},
    ]
    monkeypatch.setattr(ssh_bridge, "list_hosts", lambda: [dict(h) for h in fake_hosts])
    monkeypatch.setattr(ssh_bridge, "is_control_connected", lambda alias, _spec=None: alias == "lab-a100")

    rc = ssh_bridge.main(["hosts"])
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["ok"] is True
    by_alias = {h["alias"]: h for h in payload["hosts"]}
    assert by_alias["lab-a100"]["connected"] is True
    assert by_alias["vast-h100"]["connected"] is False


def test_main_forward_list_returns_all_and_filtered_by_host(monkeypatch, capsys):
    sample_fwds = [
        {"id": "fwd_1", "host": "lab-a100", "mode": "local", "local_port": 8888, "remote_port": 8888, "pid": 111},
        {"id": "fwd_2", "host": "vast-h100", "mode": "local", "local_port": 6006, "remote_port": 6006, "pid": 222},
    ]
    monkeypatch.setattr(ssh_bridge, "_load_forwards", lambda: list(sample_fwds))

    rc_all = ssh_bridge.main(["forward_list"])
    out_all = json.loads(capsys.readouterr().out)
    assert rc_all == 0
    assert out_all == {"ok": True, "forwards": sample_fwds}

    rc_one = ssh_bridge.main(["forward_list", "--host", "vast-h100"])
    out_one = json.loads(capsys.readouterr().out)
    assert rc_one == 0
    assert out_one == {"ok": True, "forwards": [sample_fwds[1]]}


def test_main_shell_argv_returns_single_quoted_remote_command(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ssh_bridge, "APP_SUPPORT_DIR", tmp_path)
    monkeypatch.setattr(ssh_bridge, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(ssh_bridge, "CONTROL_DIR", tmp_path / "ctl")
    spec = {"alias": "gpu", "hostname": "gpu", "source": "ssh_config", "default_cwd": "", "default_conda": ""}
    monkeypatch.setattr(ssh_bridge, "get_host_spec", lambda _alias: spec)

    rc = ssh_bridge.main(
        [
            "shell_argv",
            "--host",
            "gpu",
            "--cwd",
            "/data/exp 1",
            "--conda-env",
            "torch26",
            "--cuda-devices",
            "0,1",
            "--remote-cmd",
            "nvidia-smi",
        ]
    )
    payload = json.loads(capsys.readouterr().out)

    assert rc == 0
    assert payload["ok"] is True
    assert payload["host"] == "gpu"
    argv = payload["argv"]
    assert argv[0] == "ssh"
    assert "-t" in argv
    remote_tokens = shlex.split(argv[-1])
    assert remote_tokens[:2] == ["bash", "-lc"]
    assert "cd '/data/exp 1'" in remote_tokens[2]
    assert "CUDA_VISIBLE_DEVICES=0,1" in remote_tokens[2]
    assert "conda activate torch26" in remote_tokens[2]
    assert remote_tokens[2].endswith("nvidia-smi")
