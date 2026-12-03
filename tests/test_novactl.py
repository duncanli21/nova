"""scripts/amd/novactl.sh, run under bash with a fake NOVA_HOME, VRAM reader and Nova CLI.

Nothing here starts an engine or touches a GPU: NOVACTL_NOVA records its arguments, NOVACTL_VRAM_CMD
prints a fixed reading, and fake `ss` and `ps` on PATH show no listener and no game.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NOVACTL = ROOT / "scripts" / "amd" / "novactl.sh"
GB = 10**9
# one call of the fake CLI per line, its arguments separated by a unit separator
SEP = "\x1f"
# what --cpu adds, as Nova's --param takes them (`${home}` is expanded by Nova, not the shell)
CPU_PARAMS = [
    "--param",
    "asr/audiocpp-amd:backend=cpu",
    "--param",
    "asr/audiocpp-amd:audiocpp_dir=${home}/bin/audiocpp-cpu",
    "--param",
    "asr/audiocpp-amd:threads=6",
    "--param",
    "llm/llamacpp-amd:bin_dir=${home}/bin/llamacpp-cpu",
    "--param",
    "llm/llamacpp-amd:ngl=0",
    "--param",
    "llm/llamacpp-amd:threads=8",
]
BUILDS = [
    "bin/audiocpp-cpu/audiocpp_server",
    "bin/audiocpp-vulkan/audiocpp_server",
    "bin/llamacpp-cpu/llama-server",
    "bin/llamacpp-vulkan/llama-server",
    # the engines' Python environments, as `novactl.sh install` (Nova's engine install) leaves them
    "envs/asr-audiocpp-amd/bin/python",
    "envs/llm-llamacpp-amd/bin/python",
    "envs/llm-llamacpp-amd-e4b/bin/python",
]
MODELS_12B = [
    "patched/gemma-4-12b-it-qat-q4_0/gemma-4-12b-it-qat-q4_0.gguf",
    "lora-gguf/speakrail-12b/speakrail-12b-lora-f16.gguf",
    "speakrail-12b/tokenizer/tokenizer.json",
    "voxtral/voxtral-mini-4b-realtime-2602-q4_k.gguf",
    "turn_head/turn_head.vxth",
    "turn_head/turn_head.vxth.json",
    "pocket/english/pocket-tts-english-q8_0.gguf",
    "pocket/english/embeddings/jane.safetensors",
]
MODELS_E4B = [
    "patched/gemma-4-e4b-it-qat-q4_0/gemma-4-E4B_q4_0-it.gguf",
    "lora-gguf/speakrail-e4b/speakrail-e4b-lora-f16.gguf",
    "speakrail-e4b/tokenizer/tokenizer.json",
    *MODELS_12B[3:],
]
BREEZE = [
    "bin/breeze-cpp/breeze-server",
    "models/breeze-cpp/breeze-tts-2-q8_0.gguf",
    "models/breeze-cpp/voices/nova.breeze",
]


class Host:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.home = tmp_path / "nova"
        self.calls = tmp_path / "nova-calls"
        self.used_gb = 1.0
        fakes = tmp_path / "fakes"
        fakes.mkdir()
        nova = fakes / "nova"
        nova.write_text(
            "#!/usr/bin/env bash\n"
            f'(IFS=$\'{SEP}\'; echo "$*") >> "{self.calls}"\n'
            'echo "fake: 3 of 3 passed"\n'
            'if [ "$1" = status ]; then\n'
            # its status says the engines are ready from the FAKE_NOVA_READY_AFTER-th call on
            f'  [ "$(grep -c "^status$" "{self.calls}")" -ge "${{FAKE_NOVA_READY_AFTER:-1}}" ] &&'
            ' echo "Engines   ready; 0 sessions open"\n'
            '  [ -n "${FAKE_NOVA_RC:-}" ] && exit "$FAKE_NOVA_RC"\n'
            # a server runs (0) while the unit is active, or one started outside it does; else 3
            f'  grep -q "^ActiveState=active$" "{tmp_path}/unit-state" && exit 0\n'
            f'  [ -e "{tmp_path}/outside-server" ] && exit 0\n'
            "  exit 3\n"
            "fi\n"
            f'[ "$1" = stop ] && rm -f "{tmp_path}/outside-server"\n'
            'exit "${FAKE_NOVA_RC:-0}"\n'
        )
        nova.chmod(0o755)
        # systemd, faked: each call recorded; the unit's state in a file; a start runs `serve` as
        # the Type=notify unit would (without the caller's per-run variables) and returns 0 with
        # the unit active, or fails with it failed and serve's exit code (FAKE_START_TIMEOUT: the
        # start times out, the unit left activating, as Restart= would have it)
        self.unit_state = tmp_path / "unit-state"
        self.unit_exec = tmp_path / "unit-exec"
        self.enabled = tmp_path / "unit-enabled"
        self.unit(active="inactive")
        units = {
            "systemctl": (
                'case " $* " in\n'
                f'  *" show "*) cat "{self.unit_state}" "{self.unit_exec}" ;;\n'
                f'  *" is-enabled "*) cat "{self.enabled}" 2>/dev/null || echo disabled ;;\n'
                f'  *" enable "*) echo enabled > "{self.enabled}" ;;\n'
                f'  *" disable "*) echo disabled > "{self.enabled}" ;;\n'
                '  *" start "*)\n'
                '    if [ -n "${FAKE_START_TIMEOUT:-}" ]; then\n'
                '      printf "LoadState=loaded\\nActiveState=activating\\nExecMainStatus=0\\n"'
                f' > "{self.unit_state}"\n'
                "      exit 1\n"
                "    fi\n"
                f'    env -u SRCTL_SET bash "{NOVACTL}" serve >> "{tmp_path}/serve.log" 2>&1\n'
                "    rc=$?\n"
                "    a=active; [ $rc = 0 ] || a=failed\n"
                '    printf "LoadState=loaded\\nActiveState=%s\\nExecMainStatus=%s\\n" $a $rc'
                f' > "{self.unit_state}"\n'
                "    exit $rc ;;\n"
                '  *" stop "*) sed -Ei "s/^ActiveState=(active|activating)$/ActiveState=inactive/"'
                f' "{self.unit_state}" ;;\n'
                "esac\n"
            ),
            "journalctl": 'echo "fake journal line"\n',
            "systemd-run": "",
        }
        for tool, body in units.items():
            fake = fakes / tool
            fake.write_text(
                "#!/usr/bin/env bash\n"
                f'(IFS=$\'{SEP}\'; echo "{tool}{SEP}$*") >> "{tmp_path}/systemd-calls"\n' + body
            )
            fake.chmod(0o755)
        # no listener and no game on the fake host
        for tool, out in (("ss", "State Recv-Q Send-Q Local Address:Port"), ("ps", "COMMAND")):
            fake = fakes / tool
            fake.write_text(f"#!/bin/sh\necho '{out}'\n")
            fake.chmod(0o755)
        self.fakes = fakes
        (tmp_path / "user").mkdir()
        # no GPU of this machine is ever read: no nvidia-smi and no DRM card unless a test fakes one
        (tmp_path / "no-drm").mkdir()

    def install(self, files=BUILDS + [f"models/{m}" for m in MODELS_12B]):
        for rel in files:
            p = self.home / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
            p.chmod(0o755)

    def run(self, *args, **env):
        e = {
            "PATH": f"{self.fakes}:{os.environ['PATH']}",
            "HOME": str(self.tmp / "user"),
            "TMPDIR": str(self.tmp),
            "NOVA_HOME": str(self.home),
            "NOVACTL_NOVA": str(self.fakes / "nova"),
            # the real `speakrail config show` (read-only) from this checkout, under this Python
            "NOVACTL_PYTHON": sys.executable,
            "NOVACTL_VRAM_CMD": f"echo {int(self.used_gb * GB)} {16 * GB}",
            "NOVACTL_NVIDIA_SMI": str(self.fakes / "no-nvidia-smi"),
            "NOVACTL_DRM": str(self.tmp / "no-drm"),
            **env,
        }
        e = {k: v for k, v in e.items() if v is not None}  # None: leave the variable unset
        return subprocess.run(
            ["bash", str(NOVACTL), *args],
            env=e,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def nova_calls(self) -> list[list[str]]:
        if not self.calls.exists():
            return []
        return [line.split(SEP) for line in self.calls.read_text().splitlines()]

    def runs(self) -> list[list[str]]:
        """the fake CLI's calls that start a server (`serve`'s run), not `up`'s status checks"""
        return [c for c in self.nova_calls() if c[0] != "status"]

    def unit(self, load="loaded", active="active", status=0, repo=ROOT):
        """the unit's state, and the checkout its ExecStart names (as systemctl show prints it)"""
        self.unit_state.write_text(
            f"LoadState={load}\nActiveState={active}\nExecMainStatus={status}\n"
        )
        novactl = f"{repo}/scripts/amd/novactl.sh"
        self.unit_exec.write_text(
            f"ExecStart={{ path={novactl} ; argv[]={novactl} serve ; ignore_errors=no ; }}\n"
        )

    def systemd_calls(self) -> list[list[str]]:
        """each call of the fake systemctl, journalctl and systemd-run: the tool, then its args"""
        calls = self.tmp / "systemd-calls"
        if not calls.exists():
            return []
        return [line.split(SEP) for line in calls.read_text().splitlines()]

    def changes(self) -> list[list[str]]:
        """the systemctl calls that change something (not show / is-enabled questions)"""
        return [
            c[1:]
            for c in self.systemd_calls()
            if c[0] == "systemctl" and c[2] not in ("show", "is-enabled")
        ]


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


@pytest.mark.parametrize("used_gb", [2.05, 3.0])
def test_a_desktop_alone_leaves_the_gpu_free(host, used_gb):
    """the guard's default is above a desktop's own VRAM, since only a game takes many GB"""
    host.install()
    host.used_gb = used_gb
    done = host.run("up")
    assert done.returncode == 0, done.stdout
    assert host.runs() == [["run", "--config", "amd-12b-48k", "--no-bench"]]


def test_up_refuses_on_busy_gpu(host):
    host.install()
    host.used_gb = 6.0
    done = host.run("up")
    assert done.returncode != 0
    assert "VRAM used 6.00 / 16.00 GB" in done.stdout
    assert "GPU busy (> 3.0 GB used)" in done.stdout
    assert host.nova_calls() == []


def test_up_starts_nova_on_a_free_gpu(host):
    host.install()
    done = host.run("up")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.runs() == [["run", "--config", "amd-12b-48k", "--no-bench"]]


def test_up_force_and_cpu_pass_the_guard(host):
    host.install()
    host.used_gb = 6.0
    forced = host.run("up", "--force")
    assert forced.returncode == 0, forced.stdout + forced.stderr
    cpu = host.run("up", "--cpu")
    assert cpu.returncode == 0, cpu.stdout + cpu.stderr
    assert [c[:3] for c in host.runs()] == [["run", "--config", "amd-12b-48k"]] * 2


def test_cpu_sets_the_cpu_params(host):
    host.install()
    done = host.run("up", "--cpu")
    assert done.returncode == 0, done.stdout + done.stderr
    # the CPU builds hold nothing on the GPU, so Nova's memory check is skipped with --force
    assert host.runs() == [["run", "--config", "amd-12b-48k", "--no-bench", *CPU_PARAMS, "--force"]]


def test_cpu_params_name_the_configs_llm(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B])
    done = host.run("up", "--cpu", "--config", "amd-e4b-48k")
    assert done.returncode == 0, done.stdout + done.stderr
    llm = [a for a in host.runs()[0] if a.startswith("llm/")]
    assert llm == [
        "llm/llamacpp-amd-e4b:bin_dir=${home}/bin/llamacpp-cpu",
        "llm/llamacpp-amd-e4b:ngl=0",
        "llm/llamacpp-amd-e4b:threads=8",
    ]


def test_up_refuses_with_a_build_or_model_missing_even_with_force(host):
    host.install(BUILDS)
    done = host.run("up", "--force")
    assert done.returncode == 1
    lora = host.home / "models/lora-gguf/speakrail-12b/speakrail-12b-lora-f16.gguf"
    assert f"[!!] missing {lora}" in done.stdout
    assert "NOT READY (setup)" in done.stdout
    assert host.nova_calls() == []


def test_preflight_reports_a_port_in_use(host):
    host.install()
    ss = host.fakes / "ss"
    listen = "LISTEN 0 4096 127.0.0.1:8002 users:((x))"
    ss.write_text(f'#!/bin/sh\ncase "$*" in *":8002"*) echo "{listen}";; esac\n')
    done = host.run("preflight")
    assert done.returncode == 1
    assert "[!!] port 8002 in use" in done.stdout


def test_preflight_ready(host):
    host.install()
    done = host.run("preflight")
    assert done.returncode == 0, done.stdout
    assert done.stdout.splitlines()[-1] == "  => READY"
    assert host.nova_calls() == []


def test_down_stops_the_service_and_status_and_logs_call_nova(host):
    host.unit(active="active")
    assert host.run("down").returncode == 0
    assert host.changes() == [["--user", "stop", "nova.service"]]
    # nothing runs outside the unit, so nothing else is stopped
    assert host.nova_calls() == [["status"]]
    assert host.run("status").returncode == 3  # Nova's own: not running
    assert host.run("logs", "asr-audiocpp-amd").returncode == 0
    assert host.nova_calls()[1:] == [["status"], ["logs", "asr-audiocpp-amd"]]


def test_down_also_stops_a_server_started_outside_the_service(host):
    """one `speakrail start` left running from before the service (novactl's old `up`)"""
    (host.tmp / "outside-server").touch()
    assert host.run("down").returncode == 0
    assert host.changes() == [["--user", "stop", "nova.service"]]
    assert host.nova_calls() == [["status"], ["stop"]]
    assert not (host.tmp / "outside-server").exists()


def test_down_before_the_service_is_installed_stops_the_old_server(host):
    host.unit(load="not-found", active="inactive")
    (host.tmp / "outside-server").touch()
    assert host.run("down").returncode == 0
    assert host.changes() == []
    assert host.nova_calls() == [["status"], ["stop"]]


def test_test_runs_the_configs_three_engines(host):
    done = host.run("test", "--cpu")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = host.nova_calls()
    assert [c[:3] for c in calls] == [
        ["engine", "test", "asr/audiocpp-amd"],
        ["engine", "test", "tts/pocket-linux"],
        ["engine", "test", "llm/llamacpp-amd"],
    ]
    # engine-level form: no ENGINE: prefix
    assert calls[0][3:] == [
        "--param",
        "backend=cpu",
        "--param",
        "audiocpp_dir=${home}/bin/audiocpp-cpu",
        "--param",
        "threads=6",
    ]
    assert calls[1][3:] == []
    assert "asr/audiocpp-amd: fake: 3 of 3 passed" in done.stdout


def test_verify_keeps_the_household_state_out(host, tmp_path):
    host.install()
    record = host.fakes / "nova"
    record.write_text(
        "#!/usr/bin/env bash\n"
        f'env | grep -E "^(SPEAKRAIL_|NOVA_PLUGIN_)" | sort > "{tmp_path}/verify-env"\n'
        f'(IFS=$\'{SEP}\'; echo "$*") >> "{host.calls}"\n'
    )
    done = host.run("verify", "--quick")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.nova_calls() == [["verify", "--config", "amd-12b-48k", "--quick"]]
    env = dict(line.split("=", 1) for line in (tmp_path / "verify-env").read_text().splitlines())
    scratch = Path(env["SPEAKRAIL_PLUGIN_DATA_DIR"]).parent
    assert scratch.parent == tmp_path
    assert env["SPEAKRAIL_PLUGIN_DATA_DIR"] == f"{scratch}/plugin_data"
    assert env["SPEAKRAIL_TASKS_FILE"] == f"{scratch}/tasks.json"
    assert env["SPEAKRAIL_SETTINGS"] == f"{scratch}/settings.json"
    assert "SPEAKRAIL_IMPROVE_DIR" not in env  # no longer read: the jobs are under plugin_data
    assert env["NOVA_PLUGIN_HOME_ASSISTANT_URL"] == ""


def test_verify_refuses_on_busy_gpu(host):
    host.install()
    host.used_gb = 6.0
    done = host.run("verify")
    assert done.returncode == 2
    assert host.nova_calls() == []


def test_bench_guards_then_runs_novas_bench(host):
    host.install()
    assert host.run("bench").returncode == 0
    assert host.nova_calls() == [["bench", "--config", "amd-12b-48k"]]
    assert host.run("bench", "--cpu").returncode == 2


def test_env_file_and_per_run_settings_reach_nova(host, tmp_path):
    env_file = tmp_path / "my.env"
    env_file.write_text("SPEAKRAIL_WAKE=nova\nUI_PORT=8188\n")
    record = host.fakes / "nova"
    record.write_text(f'#!/usr/bin/env bash\necho "$SPEAKRAIL_WAKE|$UI_PORT" > "{tmp_path}/seen"\n')
    done = host.run("status", NOVA_ENV_FILE=str(env_file), SRCTL_SET="SPEAKRAIL_WAKE=")
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "seen").read_text() == "|8188\n"


def test_unknown_command_prints_usage_exit_2(host):
    done = host.run("launch")
    assert done.returncode == 2
    assert "usage: novactl.sh" in done.stdout + done.stderr
    assert host.nova_calls() == []


def test_unknown_config_exit_2(host):
    done = host.run("up", "--config", "nvidia-12b-24gb")
    assert done.returncode == 2
    assert "unknown config nvidia-12b-24gb" in done.stdout + done.stderr
    assert host.nova_calls() == []


def test_no_old_fork_paths():
    text = NOVACTL.read_text()
    for needle in ("speakrail-port", "src/speakrail", "/home/", "~/voice", "$HOME/voice"):
        assert needle not in text, needle


# --- the guard fails closed ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "reader",
    [
        "true",  # prints nothing
        f"echo 1000 {16 * GB}; exit 3",  # fails after printing a reading
        f"echo N/A {16 * GB}",  # not a number
        "echo 1000",  # no total
    ],
)
def test_up_refuses_when_vram_unreadable(host, reader):
    host.install()
    done = host.run("up", NOVACTL_VRAM_CMD=reader)
    assert done.returncode == 2, done.stdout
    assert "  => GPU NOT FREE" in done.stdout
    assert host.nova_calls() == []


def test_up_refuses_on_a_threshold_that_is_not_a_number(host):
    host.install()
    host.used_gb = 9.0
    done = host.run("up", VRAM_MAX_USED_GB="abc")
    assert done.returncode == 2, done.stdout
    assert "VRAM_MAX_USED_GB=abc is not a number" in done.stdout
    assert host.nova_calls() == []


def test_bench_refuses_on_busy_gpu(host):
    host.install()
    host.used_gb = 6.0
    done = host.run("bench")
    assert done.returncode == 2
    assert host.nova_calls() == []


def _game(host):
    (host.fakes / "ps").write_text(
        "#!/bin/sh\necho 'COMMAND'\necho 'gamescope gamescope -- %command%'\n"
    )


@pytest.mark.parametrize("args", [["up"], ["up", "--cpu"], ["bench"], ["verify"]])
def test_a_running_game_counts_as_a_busy_gpu(host, args):
    host.install()
    _game(host)
    done = host.run(*args)
    assert done.returncode == 2, done.stdout
    assert "[!!] looks like a game is running" in done.stdout
    assert host.nova_calls() == []


@pytest.mark.parametrize("args", [["up"], ["bench"], ["verify"]])
def test_a_busy_gpu_and_a_missing_model_still_refuse(host, args):
    host.install(BUILDS)
    host.used_gb = 9.0
    done = host.run(*args)
    assert done.returncode == 1, done.stdout
    assert "fix setup first" in done.stdout
    assert host.nova_calls() == []


def test_verify_refuses_a_missing_model_on_a_free_gpu(host):
    host.install(BUILDS)
    done = host.run("verify")
    assert done.returncode == 1
    assert host.nova_calls() == []


@pytest.mark.parametrize("cmd", ["up", "verify", "test", "preflight"])
def test_cpu_is_refused_for_breeze(host, cmd):
    host.install()
    host.used_gb = 12.0
    done = host.run(cmd, "--cpu", "--config", "amd-e4b-48k-breeze")
    assert done.returncode == 2
    assert "breeze-cpp has no CPU build" in done.stdout + done.stderr
    assert host.nova_calls() == []


# --- settings ------------------------------------------------------------------------------------


def _models_elsewhere(host, tmp_path) -> Path:
    models = tmp_path / "my models"
    host.install(BUILDS)
    for rel in MODELS_12B:
        p = models / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    return models


def test_models_dir_from_the_env_file_wins(host, tmp_path):
    models = _models_elsewhere(host, tmp_path)
    host.home.mkdir(exist_ok=True)
    (host.home / "nova.env").write_text(f'MODELS_DIR="{models}"\n')
    done = host.run("preflight")
    assert done.returncode == 0, done.stdout
    assert done.stdout.splitlines()[-1] == "  => READY"


def test_models_dir_from_srctl_set_wins(host, tmp_path):
    models = tmp_path / "models2"
    host.install(BUILDS)
    for rel in MODELS_12B:
        p = models / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x")
    done = host.run("preflight", SRCTL_SET=f"MODELS_DIR={models}")
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("how", ["SPEAKRAIL_HOME", "json"])
def test_home_comes_from_where_nova_takes_it(host, tmp_path, how):
    host.install()
    env = {"NOVA_HOME": None}
    if how == "SPEAKRAIL_HOME":
        env["SPEAKRAIL_HOME"] = str(host.home)
    else:
        cfg = tmp_path / "config.json"
        cfg.write_text(json.dumps({"home": str(host.home)}))
        env["SPEAKRAIL_CONFIG"] = str(cfg)
    done = host.run("preflight", **env)
    assert done.returncode == 0, done.stdout
    assert done.stdout.splitlines()[-1] == "  => READY"


def test_nova_home_beats_speakrail_home(host, tmp_path):
    host.install()
    done = host.run("preflight", SPEAKRAIL_HOME=str(tmp_path / "other"))
    assert done.returncode == 0, done.stdout


def test_the_default_home_is_dot_nova(host):
    done = host.run("preflight", NOVA_HOME=None)
    assert f"missing build {host.tmp}/user/.nova/bin/audiocpp-cpu/audiocpp_server" in done.stdout


# --- verify's fake agents -----------------------------------------------------------------------


def test_verify_runs_the_agents_against_fakes(host, tmp_path):
    host.install()
    seen = tmp_path / "agent-env"
    (host.fakes / "nova").write_text(
        "#!/usr/bin/env bash\n"
        f'env | grep -E "^NOVA_PLUGIN_(HERMES|CLAUDE_CODE|FIREWORKS)_" | sort > "{seen}"\n'
        f'echo "which-hermes=$(command -v hermes) which-claude=$(command -v claude)" >> "{seen}"\n'
        f'"$NOVA_PLUGIN_HERMES_COMMAND" -z "a task" > "{tmp_path}/hermes-out"\n'
        f'"$NOVA_PLUGIN_CLAUDE_CODE_COMMAND" -p "a task" > "{tmp_path}/claude-out"\n'
        'hermes chat -q "by name"\n'
        f'(IFS=$\'{SEP}\'; echo "$*") >> "{host.calls}"\n'
    )
    done = host.run("verify")
    assert done.returncode == 0, done.stdout + done.stderr
    lines = seen.read_text().splitlines()
    env = dict(line.split("=", 1) for line in lines[:-1])
    assert env["NOVA_PLUGIN_FIREWORKS_ENABLED"] == "false"
    assert env["NOVA_PLUGIN_HERMES_STOP_ON_CANCEL"] == "false"
    fakes = Path(env["NOVA_PLUGIN_HERMES_COMMAND"]).parent
    assert fakes.parent.parent == tmp_path  # inside verify's scratch folder
    assert env["NOVA_PLUGIN_CLAUDE_CODE_COMMAND"] == f"{fakes}/claude"
    assert lines[-1] == f"which-hermes={fakes}/hermes which-claude={fakes}/claude"
    # no enable switch of hermes or claude_code is touched: nova.toml decides, as live
    assert "NOVA_PLUGIN_HERMES_ENABLED" not in env
    assert "NOVA_PLUGIN_CLAUDE_CODE_ENABLED" not in env
    for out in ("hermes-out", "claude-out"):
        result = json.loads((tmp_path / out).read_text().splitlines()[-1])
        assert result["type"] == "result"
        assert result["subtype"] == "success"
    assert done.stdout.splitlines()[-1] == "fake agent calls: 3"


def test_verify_says_no_fake_agent_was_called(host):
    host.install()
    done = host.run("verify")
    assert done.stdout.splitlines()[-1] == "fake agent calls: 0"


def test_verify_keeps_novas_exit_code(host):
    host.install()
    done = host.run("verify", FAKE_NOVA_RC="4")
    assert done.returncode == 4
    assert done.stdout.splitlines()[-1] == "fake agent calls: 0"


# --- exit codes and arguments -------------------------------------------------------------------


def test_status_keeps_novas_exit_code(host):
    done = host.run("status", FAKE_NOVA_RC="3")
    assert done.returncode == 3
    done = host.run("status", NOVACTL_VRAM_CMD="true", FAKE_NOVA_RC="0")
    assert done.returncode == 0


def test_test_fails_when_an_engine_fails(host):
    done = host.run("test", FAKE_NOVA_RC="1")
    assert done.returncode == 1
    assert len(host.nova_calls()) == 3


def test_config_without_a_value_prints_usage_exit_2(host):
    done = host.run("up", "--config")
    assert done.returncode == 2
    assert "usage: novactl.sh" in done.stdout
    assert "unbound" not in done.stderr


def test_help_prints_usage(host):
    done = host.run("help")
    assert done.returncode == 0
    assert done.stdout.startswith("usage: novactl.sh")
    assert "SPEAKRAIL_HOME" in done.stdout
    assert "doctor" in done.stdout
    assert host.nova_calls() == []


def test_doctor_says_how_to_make_the_python_it_needs(host):
    """doctor is the first-run check, so a missing .venv is a FAIL line with the command, not a
    shell error: this one is answered before any Python is imported"""
    done = host.run("doctor", NOVACTL_PYTHON=str(host.tmp / "no-such-python"))
    assert done.returncode == 1
    assert done.stdout.startswith("FAIL  python")
    assert "venv" in done.stdout and "pip install" in done.stdout
    assert host.nova_calls() == []


@pytest.mark.parametrize("readme", ["README.md", "nova_core/README.md"])
def test_the_readme_amd_section_is_short(readme):
    text = (ROOT / readme).read_text()
    start = text.index("## AMD (Linux, Vulkan)")
    rest = text[start:].split("\n## ", 1)[0].rstrip("\n")
    # the root README also says how live runs as a service (novactl service-install, autostart,
    # what the service sees of the environment)
    assert len(rest.splitlines()) <= (23 if readme == "README.md" else 15)
    assert "docs/amd.md" in rest
    assert "novactl.sh help" not in rest or "help)" in NOVACTL.read_text()


def test_the_configuration_guide_says_the_restart_drops_another_env_file():
    """RESTART_ENV does not carry NOVA_ENV_FILE, so a restarted novactl reads the default"""
    text = " ".join((ROOT / "docs/configuration.md").read_text().split())
    assert (
        "novactl's `NOVA_ENV_FILE`, which names a settings file other than `$NOVA_HOME/nova.env`,"
        " is not among them: if you use the drawer's restart with novactl, keep its settings in"
        " the default `$NOVA_HOME/nova.env`."
    ) in text


# --- final review --------------------------------------------------------------------------------


def _record_env(host, tmp_path, *names) -> Path:
    """the fake CLI also writes NAME=value of each named variable, one call per line; its status
    (up's wait) only says the engines are ready"""
    seen = tmp_path / "seen-env"
    shown = " ".join(f"{n}=${{{n}-unset}}" for n in names)
    (host.fakes / "nova").write_text(
        "#!/usr/bin/env bash\n"
        '[ "$1" = status ] && { echo "Engines   ready"; exit 0; }\n'
        f'echo "{shown}" >> "{seen}"\n'
        f'(IFS=$\'{SEP}\'; echo "$*") >> "{host.calls}"\n'
    )
    return seen


@pytest.mark.parametrize(
    ("config", "llm"),
    [("amd-12b-48k", "llm/llamacpp-amd"), ("amd-e4b-48k", "llm/llamacpp-amd-e4b")],
)
def test_preflight_names_a_missing_engine_environment(host, config, llm):
    host.install([b for b in BUILDS if not b.startswith("envs/")])
    done = host.run("preflight", "--config", config)
    assert done.returncode == 1
    for engine in ("asr/audiocpp-amd", llm):
        env = host.home / "envs" / engine.replace("/", "-") / "bin/python"
        assert (
            f"[!!] {engine} is not installed: no {env}"
            f" (scripts/amd/novactl.sh install --config {config})"
        ) in done.stdout
    assert "  => NOT READY (setup)" in done.stdout


def test_up_refuses_without_the_engine_environments(host):
    host.install(
        [b for b in BUILDS if b != "envs/llm-llamacpp-amd/bin/python"]
        + [f"models/{m}" for m in MODELS_12B]
    )
    done = host.run("up")
    assert done.returncode == 1
    assert host.nova_calls() == []


@pytest.mark.parametrize(
    ("config", "engines"),
    [
        ("amd-12b-48k", ["asr/audiocpp-amd", "tts/pocket-linux", "llm/llamacpp-amd"]),
        ("amd-e4b-48k", ["asr/audiocpp-amd", "tts/pocket-linux", "llm/llamacpp-amd-e4b"]),
        ("amd-e4b-48k-breeze", ["asr/audiocpp-amd", "tts/breeze-cpp", "llm/llamacpp-amd-e4b"]),
    ],
)
def test_install_runs_novas_engine_install_for_the_configs_engines(host, config, engines):
    host.used_gb = 12.0  # installing uses no GPU, so a busy one does not stop it
    done = host.run("install", "--config", config)
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.nova_calls() == [["engine", "install", e] for e in engines]


def test_install_fails_when_an_engine_install_fails(host):
    done = host.run("install", FAKE_NOVA_RC="1")
    assert done.returncode == 1
    assert len(host.nova_calls()) == 3


def test_breeze_speaks_with_nova_whatever_the_env_file_says(host, tmp_path):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B] + BREEZE)
    host.home.mkdir(exist_ok=True)
    (host.home / "nova.env").write_text("VOICE=anna\n")
    seen = _record_env(host, tmp_path, "VOICE")
    assert host.run("up", "--config", "amd-e4b-48k-breeze").returncode == 0
    assert host.run("up", "--config", "amd-e4b-48k").returncode == 0
    assert seen.read_text().splitlines() == ["VOICE=nova", "VOICE=anna"]


def _load_places(data_dir: Path):
    """the places plugin as core loads it, with a Google key and `data_dir` as its data folder"""
    from speakrail.plugin_api.testing import FakeContext, load_plugin

    folder = ROOT / "plugins" / "places"
    for name in [n for n in sys.modules if n.startswith("nova_plugins.places")]:
        del sys.modules[name]
    plugin = load_plugin(folder, data_dir=data_dir, secrets={"GOOGLE_MAPS_API_KEY": "k"})
    ctx = FakeContext.for_plugin(folder, data_dir=data_dir, secrets={"GOOGLE_MAPS_API_KEY": "k"})
    sys.modules["nova_plugins.places.service"].get(ctx).app = ctx
    return plugin, sys.modules["nova_plugins.places.quota"]


def test_verify_turns_googles_paid_places_calls_off(host, tmp_path):
    host.install()
    kept = tmp_path / "kept"
    (host.fakes / "nova").write_text(
        "#!/usr/bin/env bash\n"
        f'cp -r "$SPEAKRAIL_PLUGIN_DATA_DIR/places" "{kept}"\n'
        f'(IFS=$\'{SEP}\'; echo "$*") >> "{host.calls}"\n'
    )
    done = host.run("verify")
    assert done.returncode == 0, done.stdout + done.stderr
    counter = kept / "google-quota.json"
    with pytest.raises(json.JSONDecodeError):
        json.loads(counter.read_text())
    try:
        _, quota = _load_places(kept)
        # the plugin's own fail-closed path: an unreadable counter stops every Google SKU
        assert quota.FREE_CAPS
        assert not any(quota.allow(sku) for sku in quota.FREE_CAPS)
    finally:
        for name in [n for n in sys.modules if n.startswith("nova_plugins.places")]:
            del sys.modules[name]


def test_the_google_key_changes_no_tool_or_prompt_text(tmp_path):
    """why the counter, not a blank key: the key changes nothing the model sees, but an empty
    variable cannot blank a key in secrets.env (config._secrets keeps only non-empty ones)"""
    try:
        with_key, _ = _load_places(tmp_path)
        for name in [n for n in sys.modules if n.startswith("nova_plugins.places")]:
            del sys.modules[name]
        from speakrail.plugin_api.testing import load_plugin

        without = load_plugin(ROOT / "plugins" / "places", data_dir=tmp_path)
        assert {n: t.spec for n, t in with_key.tools.items()} == {
            n: t.spec for n, t in without.tools.items()
        }
        assert with_key.prompt_facts == [] and without.prompt_facts == []
    finally:
        for name in [n for n in sys.modules if n.startswith("nova_plugins.places")]:
            del sys.modules[name]


def test_up_remembers_its_config_and_a_bare_up_reuses_it(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B])
    assert host.run("up", "--config", "amd-e4b-48k").returncode == 0
    assert (host.home / "run" / "novactl-config").read_text() == "amd-e4b-48k\n"
    # the settings drawer's restart: down, then up with no arguments
    assert host.run("down").returncode == 0
    assert host.run("up").returncode == 0
    calls = host.runs()
    assert calls[0][:3] == calls[1][:3] == ["run", "--config", "amd-e4b-48k"]


def test_a_cpu_up_is_remembered_and_a_bare_up_comes_back_on_the_cpu(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B])
    assert host.run("up", "--cpu", "--config", "amd-e4b-48k").returncode == 0
    assert (host.home / "run" / "novactl-config").read_text() == "amd-e4b-48k\ncpu\n"
    # the settings drawer's restart: down, then up with no arguments
    host.used_gb = 6.0  # the CPU path skips the VRAM check, so a busy GPU does not stop it
    assert host.run("down").returncode == 0
    again = host.run("up")
    assert again.returncode == 0, again.stdout
    calls = host.runs()
    assert calls[1] == calls[0]
    assert calls[0][-1] == "--force" and "llm/llamacpp-amd-e4b:ngl=0" in calls[0]


def test_an_up_that_names_its_config_without_cpu_forgets_the_cpu(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B])
    assert host.run("up", "--cpu", "--config", "amd-e4b-48k").returncode == 0
    assert host.run("up", "--config", "amd-e4b-48k").returncode == 0
    assert (host.home / "run" / "novactl-config").read_text() == "amd-e4b-48k\n"
    assert host.run("up").returncode == 0
    assert host.runs()[2] == ["run", "--config", "amd-e4b-48k", "--no-bench"]


def test_a_bare_bench_after_a_cpu_up_says_why_it_refuses_and_what_to_pass(host):
    host.install()
    assert host.run("up", "--cpu").returncode == 0
    done = host.run("bench")
    assert done.returncode == 2
    assert done.stdout.strip() == (
        "bench is a GPU measurement, and the last good `up` ran with --cpu:"
        " pass --config amd-12b-48k to bench it on the GPU"
    )
    assert host.runs()[1:] == []


def test_a_failed_start_is_not_remembered(host):
    """the try goes to its own file for serve; the last good config stays for a bare `up`, the
    drawer's restart, a crash restart and autostart"""
    host.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B])
    assert host.run("up", "--cpu").returncode == 0
    run_dir = host.home / "run"
    assert (run_dir / "novactl-config").read_text() == "amd-12b-48k\ncpu\n"
    assert host.run("up", "--config", "amd-e4b-48k", FAKE_NOVA_RC="1").returncode == 1
    assert host.runs()[1][:3] == ["run", "--config", "amd-e4b-48k"]
    assert (run_dir / "novactl-config").read_text() == "amd-12b-48k\ncpu\n"
    assert not (run_dir / "novactl-start").exists()
    assert host.run("up").returncode == 0
    assert host.runs()[2] == host.runs()[0]


def test_a_good_start_becomes_the_last_good_config(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B])
    _remember(host, "amd-12b-48k")
    assert host.run("up", "--config", "amd-e4b-48k").returncode == 0
    assert (host.home / "run" / "novactl-config").read_text() == "amd-e4b-48k\n"
    assert not (host.home / "run" / "novactl-start").exists()
    # a crash restart or autostart: serve with no try pending runs the last good one
    assert host.run("serve").returncode == 0
    assert host.runs()[1][:3] == ["run", "--config", "amd-e4b-48k"]


def test_without_a_remembered_config_up_runs_the_12b(host):
    host.install()
    assert host.run("up").returncode == 0
    assert host.runs()[0][:3] == ["run", "--config", "amd-12b-48k"]


def config_line(done) -> str:
    """the one line novactl says about the config it chose"""
    lines = [line for line in done.stderr.splitlines() if line.startswith("novactl: config ")]
    assert len(lines) == 1, done.stderr
    return lines[0]


def test_up_runs_the_layout_nova_toml_names_over_the_remembered_config(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B])
    done = host.run("up")
    assert done.returncode == 0
    assert config_line(done) == (
        "novactl: config amd-12b-48k: "
        "the default; nothing is remembered and nova.toml names no layout"
    )
    (host.home / "nova.toml").write_text('layout = "amd-e4b-48k"\n')
    done = host.run("up")
    assert done.returncode == 0
    assert host.runs()[1][:3] == ["run", "--config", "amd-e4b-48k"]
    assert config_line(done) == (
        "novactl: config amd-e4b-48k: nova.toml names it (layout or layout_file); "
        "the remembered last good config amd-12b-48k is not used"
    )
    # the same one remembered is not worth a remark about the remembered one
    done = host.run("up")
    assert config_line(done) == (
        "novactl: config amd-e4b-48k: nova.toml names it (layout or layout_file)"
    )
    # nova.toml names none any more: the remembered one is used, and the line says so
    (host.home / "nova.toml").write_text("")
    done = host.run("up")
    assert host.runs()[3][:3] == ["run", "--config", "amd-e4b-48k"]
    assert config_line(done) == (
        "novactl: config amd-e4b-48k: the last good start's; nova.toml names no layout"
    )
    # --config speaks for itself
    done = host.run("up", "--config", "amd-12b-48k")
    assert "novactl: config " not in done.stderr and host.runs()[4][:3] == [
        "run",
        "--config",
        "amd-12b-48k",
    ]


def test_a_layout_file_of_nova_toml_wins_over_the_remembered_config_too(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B])
    _remember(host, "amd-12b-48k")
    shipped = (ROOT / "nova_core" / "configs" / "amd-e4b-48k.toml").read_text()
    mine = host.tmp / "mine.toml"
    mine.write_text(shipped.replace('name = "amd-e4b-48k"', 'name = "my-private"', 1))
    (host.home / "nova.toml").write_text(f'layout_file = "{mine}"\n')
    done = host.run("up")
    assert host.runs()[0][:3] == ["run", "--config", "my-private"], done.stderr
    assert config_line(done).startswith("novactl: config my-private: nova.toml names it (")


def test_a_layout_that_nova_toml_cannot_name_stops_up_with_the_reason(host):
    host.install()
    (host.home / "nova.toml").write_text('layout = "no-such-layout"\n')
    done = host.run("up")
    assert done.returncode == 1
    assert "layout names no preset 'no-such-layout'" in done.stdout
    assert host.nova_calls() == []


def test_a_remembered_name_that_is_no_config_is_refused(host):
    (host.home / "run").mkdir(parents=True)
    (host.home / "run" / "novactl-config").write_text("rm -rf\n")
    done = host.run("up")
    assert done.returncode == 2
    assert "unknown config rm -rf" in done.stdout
    assert host.nova_calls() == []


@pytest.mark.parametrize(
    ("config", "ports"),
    [
        ("amd-12b-48k", [8000, 8002, 8090, 8765, 8091, 8080]),
        ("amd-e4b-48k", [8000, 8002, 8090, 8765, 8091, 8080]),
        ("amd-e4b-48k-breeze", [8000, 8002, 8090, 8765, 8137, 8080]),
    ],
)
def test_preflight_checks_each_port_the_config_uses(host, config, ports):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B] + BREEZE)
    for port in [*ports, 9999]:
        listen = f"LISTEN 0 4096 127.0.0.1:{port} users:((x))"
        (host.fakes / "ss").write_text(
            f'#!/bin/sh\ncase "$*" in *":{port}") echo "{listen}";; esac\n'
        )
        done = host.run("preflight", "--config", config)
        if port == 9999:
            assert done.returncode == 0, done.stdout
        else:
            assert done.returncode == 1, (port, done.stdout)
            assert f"[!!] port {port} in use" in done.stdout


def test_preflight_checks_the_ui_port_from_the_settings(host):
    host.install()
    listen = "LISTEN 0 4096 127.0.0.1:8180 users:((x))"
    (host.fakes / "ss").write_text(f'#!/bin/sh\ncase "$*" in *":8180") echo "{listen}";; esac\n')
    done = host.run("preflight", UI_PORT="8180")
    assert done.returncode == 1
    assert "[!!] port 8180 in use" in done.stdout


def test_status_ends_with_the_vram_line(host):
    host.used_gb = 3.25
    done = host.run("status")
    assert done.stdout.splitlines()[-1] == "VRAM used 3.25 GB"


@pytest.mark.parametrize(
    ("process", "game"),
    [
        ("gamescope gamescope -W 2560 -- %command%", True),
        ("wine64-preloader Z:\\games\\x.exe", True),
        ("reaper reaper SteamLaunch AppId=1245620 -- steam_app_1245620", True),
        ("python3 /steam/common/Proton 9.0/proton waitforexitandrun /g/x.exe", True),
        ("protonmail-bri /usr/bin/protonmail-bridge --noninteractive", False),
        ("protonvpn-app /usr/bin/protonvpn-app", False),
        ("thunderbird /usr/lib/thunderbird --proton-theme", False),
    ],
)
def test_the_game_check_matches_games_only(host, process, game):
    host.install()
    (host.fakes / "ps").write_text(f"#!/bin/sh\necho 'COMMAND'\necho '{process}'\n")
    done = host.run("preflight")
    assert done.returncode == (2 if game else 0), done.stdout
    assert ("looks like a game is running" in done.stdout) == game


def _card(drm: Path, name: str, vendor: str, total: int, used: int) -> None:
    dev = drm / name / "device"
    dev.mkdir(parents=True)
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "mem_info_vram_total").write_text(f"{total}\n")
    (dev / "mem_info_vram_used").write_text(f"{used}\n")


def test_the_vram_reader_takes_the_largest_amd_card_as_detect_does(host, tmp_path):
    host.install()
    drm = tmp_path / "drm"
    _card(drm, "card0", "0x1002", 2 * 2**30, 1 * 2**30)  # an iGPU's carve-out
    _card(drm, "card1", "0x1002", 16 * 2**30, 1 * 2**30)
    _card(drm, "card2", "0x1002", 12 * 2**30, 9 * 2**30)  # later, smaller and busy
    _card(drm, "card3", "0x10de", 24 * 2**30, 20 * 2**30)  # not AMD
    (drm / "card1-DP-1").mkdir()  # a connector, not a card
    done = host.run("preflight", NOVACTL_VRAM_CMD=None, NOVACTL_DRM=str(drm))
    assert done.returncode == 0, done.stdout
    assert f"VRAM used {2**30 / 1e9:.2f} / {16 * 2**30 / 1e9:.2f} GB" in done.stdout


def test_the_vram_reader_skips_a_card_of_exactly_8_gib(host, tmp_path):
    host.install()
    drm = tmp_path / "drm"
    _card(drm, "card0", "0x1002", 8 * 2**30, 0)
    done = host.run("preflight", NOVACTL_VRAM_CMD=None, NOVACTL_DRM=str(drm))
    assert done.returncode == 2
    assert "no VRAM reading" in done.stdout


# --- novactl against the manifests ----------------------------------------------------------------
UI_PORT = 8080  # Nova's own UI port when the settings name none (novactl's UI_PORT_DEFAULT)


def manifest_needs(host, config: str, cli: list[str]) -> tuple[set[str], set[int]]:
    """the files the config's engines need and the ports they use, rendered as Nova would with the
    `--param engine:key=value` arguments novactl passed it"""
    from speakrail.manifest import discover, ports_of, render, values_for
    from speakrail.resolver import discover_configs

    engines = discover([ROOT / "nova_core" / "engines"])
    setup = discover_configs([ROOT / "nova_core" / "configs"])[config]
    given = [cli[i + 1] for i, arg in enumerate(cli) if arg == "--param"]
    files, ports = set(), set()
    for engine_id in setup.engines.values():
        engine = engines[engine_id]
        overrides = dict(setup.params.get(engine_id, {}))
        for item in given:
            target, _, kv = item.partition(":")
            if target == engine_id:
                key, _, value = kv.partition("=")
                overrides[key] = value
        values = values_for(engine, host.home, host.home / "models", host.tmp / "run", overrides)
        files |= {render(need, values, engine_id) for need in engine.needs}
        ports |= set(ports_of(engine, values).values())
    return files, ports


def preflight_checks(host, config: str, cpu: bool) -> tuple[set[str], set[int]]:
    """the files and ports preflight looks at: on an empty home it names every file it checks"""
    asked = host.tmp / "ss-asked"
    (host.fakes / "ss").write_text(f'#!/bin/sh\necho "$*" >> "{asked}"\n')
    done = host.run("preflight", "--config", config, *(["--cpu"] if cpu else []))
    files = {
        line.split("missing ", 1)[1].removeprefix("build ").strip()
        for line in done.stdout.splitlines()
        if "[!!] missing " in line
    }
    ports = {int(line.rsplit(":", 1)[1]) for line in asked.read_text().splitlines()}
    return files, ports


@pytest.mark.parametrize(
    ("config", "cpu"),
    [
        ("amd-12b-48k", False),
        ("amd-12b-48k", True),
        ("amd-e4b-48k", False),
        ("amd-e4b-48k", True),
        ("amd-e4b-48k-breeze", False),  # --cpu is refused for Breeze
    ],
)
def test_preflight_checks_what_the_configs_manifests_need(tmp_path, config, cpu):
    for name in ("start", "empty"):
        (tmp_path / name).mkdir()
    starter = Host(tmp_path / "start")
    starter.install(BUILDS + [f"models/{m}" for m in MODELS_12B + MODELS_E4B] + BREEZE)
    started = starter.run("up", "--config", config, *(["--cpu"] if cpu else []))
    assert started.returncode == 0, started.stdout
    empty = Host(tmp_path / "empty")
    need_files, need_ports = manifest_needs(empty, config, starter.runs()[0])
    checked_files, checked_ports = preflight_checks(empty, config, cpu)
    assert checked_files == need_files
    assert checked_ports == need_ports | {UI_PORT}


# --- a personal config on two GPUs ---------------------------------------------------------------
# the owner's layout C, generically: the recognizer on audio.cpp's CUDA build on the NVIDIA card,
# the rest on the Radeon; a config of one's own in <home>/configs
TWO_CARDS = """
name = "amd-12b-two-cards"
status = "experimental"
platform = "amd"
memory_peak_gib = 11.0
[engines]
asr = "asr/audiocpp-amd"
tts = "tts/pocket-linux"
llm = "llm/llamacpp-amd"
[params."asr/audiocpp-amd"]
audiocpp_dir = "${home}/bin/audiocpp-cuda"
backend = "cuda"
[gpu]
asr = "%s"
[gpu_peak_gib]
"%s" = 1.9
"""
CUDA_BUILD = "bin/audiocpp-cuda/audiocpp_server"
MIB = 2**20


def two_cards(host, card="nvidia", files=None) -> None:
    if files is None:
        files = BUILDS + [CUDA_BUILD] + [f"models/{m}" for m in MODELS_12B]
    host.install(files)
    (host.home / "configs").mkdir(parents=True, exist_ok=True)
    (host.home / "configs" / "amd-12b-two-cards.toml").write_text(TWO_CARDS % (card, card))


def nvidia_smi(host, rows: str, code: int = 0) -> dict:
    """a fake nvidia-smi printing these rows (bus id, used MiB, total MiB) for any query"""
    fake = host.fakes / "nvidia-smi"
    fake.write_text(f"#!/bin/sh\nprintf '%s' '{rows}'\nexit {code}\n")
    fake.chmod(0o755)
    return {"NOVACTL_NVIDIA_SMI": str(fake)}


def radeon(drm: Path, used: int = GB) -> dict:
    """the main card through a fake DRM folder, so the VRAM readers are the real ones"""
    _card(drm, "card1", "0x1002", 16 * 2**30, used)
    return {"NOVACTL_VRAM_CMD": None, "NOVACTL_DRM": str(drm)}


def test_preflight_checks_a_personal_configs_files_from_its_manifests(host):
    two_cards(host, files=BUILDS)
    done = host.run("preflight", "--config", "amd-12b-two-cards", **radeon(host.tmp / "drm"))
    assert done.returncode == 1
    assert f"[!!] missing build {host.home}/{CUDA_BUILD}" in done.stdout
    assert "audiocpp-vulkan" not in done.stdout


def test_preflight_reads_each_gpus_vram_and_the_configs_peak_there(host):
    two_cards(host)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "00000000:02:00.0, 512, 8192\n")
    done = host.run("preflight", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 0, done.stdout
    main = f"VRAM used {GB / 1e9:.2f} / {16 * 2**30 / 1e9:.2f} GB"
    assert f"{main} (amd-12b-two-cards peaks at ~11.0 GiB)" in done.stdout
    assert (
        f"VRAM used {512 * MIB / 1e9:.2f} / {8192 * MIB / 1e9:.2f} GB on the GPU nvidia"
        " (amd-12b-two-cards peaks at ~1.9 GiB there)"
    ) in done.stdout


@pytest.mark.parametrize("cmd", ["up", "verify", "bench"])
def test_a_busy_second_gpu_stops_what_starts_engines(host, cmd):
    two_cards(host)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "00000000:02:00.0, 3000, 8192\n")
    done = host.run(cmd, "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU nvidia busy (> 3.0 GB used)" in done.stdout
    assert host.nova_calls() == []


def test_a_per_card_limit_applies_to_that_card_only(host):
    two_cards(host)
    (host.home / "nova.toml").write_text(
        "[gpu_guard]\nmax_used_gb = 3.0\n[gpu_guard.max_used_gb_by_gpu]\nnvidia = 1.0\n"
    )
    env = radeon(host.tmp / "drm", used=int(2.5 * GB)) | nvidia_smi(
        host, "00000000:02:00.0, 1024, 8192\n"
    )
    done = host.run("up", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU nvidia busy (> 1.0 GB used)" in done.stdout
    assert "GPU busy" not in done.stdout


def test_the_all_gpu_limit_applies_to_every_card(host):
    two_cards(host)
    (host.home / "nova.toml").write_text("[gpu_guard]\nmax_used_gb = 2.0\n")
    env = radeon(host.tmp / "drm", used=int(2.5 * GB)) | nvidia_smi(
        host, "00000000:02:00.0, 512, 8192\n"
    )
    done = host.run("up", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU busy (> 2.0 GB used)" in done.stdout


def test_the_first_card_is_named_by_its_vendor_in_the_guard(host):
    two_cards(host)
    (host.home / "nova.toml").write_text(
        "[gpu_guard.max_used_gb_by_gpu]\namd = 1.0\nnvidia = 3.0\n"
    )
    env = radeon(host.tmp / "drm", used=int(2.5 * GB)) | nvidia_smi(
        host, "00000000:02:00.0, 512, 8192\n"
    )
    done = host.run("up", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU busy (> 1.0 GB used)" in done.stdout


def test_the_environment_limit_wins_over_the_configs(host):
    two_cards(host)
    (host.home / "nova.toml").write_text(
        "[gpu_guard]\nmax_used_gb = 0.5\n[gpu_guard.max_used_gb_by_gpu]\nnvidia = 0.5\n"
    )
    env = radeon(host.tmp / "drm", used=int(2.5 * GB)) | nvidia_smi(
        host, "00000000:02:00.0, 1024, 8192\n"
    )
    done = host.run("up", "--config", "amd-12b-two-cards", VRAM_MAX_USED_GB="4", **env)
    assert done.returncode == 0, done.stdout


def test_a_bad_gpu_guard_limit_stops_the_start(host):
    two_cards(host)
    (host.home / "nova.toml").write_text("[gpu_guard]\nmax_used_gb = 0\n")
    done = host.run("up", "--config", "amd-12b-two-cards", **radeon(host.tmp / "drm"))
    assert done.returncode == 1, done.stdout
    assert "gpu_guard.max_used_gb must be a number greater than 0" in done.stdout


def test_each_gpu_has_the_same_threshold(host):
    two_cards(host)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "00000000:02:00.0, 3000, 8192\n")
    done = host.run("up", "--config", "amd-12b-two-cards", VRAM_MAX_USED_GB="4", **env)
    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize(
    "card, rows, code",
    [
        ("nvidia", "", 9),
        ("nvidia", "", 0),
        ("nvidia", "00000000:02:00.0, [N/A], 8192\n", 0),
        ("02:00.0", "", 9),
        ("intel", "00000000:02:00.0, 100, 8192\n", 0),
    ],
    ids=[
        "nvidia-smi fails",
        "it lists no card",
        "not a number",
        "a slot while nvidia-smi fails",
        "a vendor novactl cannot read",
    ],
)
def test_a_second_gpu_without_a_reading_counts_as_busy(host, card, rows, code):
    two_cards(host, card)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, rows, code)
    done = host.run("up", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 2, done.stdout
    assert f"[!!] no VRAM reading from the GPU {card}" in done.stdout
    assert host.nova_calls() == []


def test_two_gpus_of_the_vendor_a_config_names_ask_for_its_pci_slot(host):
    two_cards(host)
    rows = "00000000:02:00.0, 100, 8192\n00000000:05:00.0, 100, 8192\n"
    env = radeon(host.tmp / "drm") | nvidia_smi(host, rows)
    done = host.run("preflight", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 1, done.stdout
    assert (
        "[!!] no VRAM reading from the GPU nvidia"
        " (2 NVIDIA GPUs here: name the one in [gpu] by its PCI slot)"
    ) in done.stdout
    assert "  => NOT READY (setup)" in done.stdout


@pytest.mark.parametrize(
    "card, rows",
    [
        ("nvidia", "00000000:02:00.0, 100, 8192\n00000000:05:00.0, 100, 8192\n"),
        ("02:00.0", "00000000:05:00.0, 100, 8192\n"),
    ],
    ids=["two cards for one vendor name", "no card at the slot"],
)
def test_a_gpu_the_config_names_wrongly_is_setup_to_fix_not_a_busy_gpu(host, card, rows):
    """a supervisor retries a busy GPU (2) for half an hour; a config mistake must show at once"""
    two_cards(host, card)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, rows)
    done = host.run("up", "--force", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 1, done.stdout
    assert "fix setup first" in done.stdout
    assert host.nova_calls() == []


def test_the_missing_card_at_a_slot_is_named(host):
    two_cards(host, "02:00.0")
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "00000000:05:00.0, 100, 8192\n")
    done = host.run("preflight", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 1, done.stdout
    assert (
        "[!!] no VRAM reading from the GPU 02:00.0 (no AMD or NVIDIA GPU at 0000:02:00.0)"
    ) in done.stdout


def test_a_reason_without_the_setup_marker_still_counts_as_busy(host):
    two_cards(host)
    reader = (
        f"case $1 in main) echo {GB} {16 * GB};; *) echo 'why: 2 NVIDIA GPUs here'; exit 1;; esac"
    )
    done = host.run("preflight", "--config", "amd-12b-two-cards", NOVACTL_VRAM_CMD=reader)
    assert done.returncode == 2, done.stdout
    assert "[!!] no VRAM reading from the GPU nvidia (2 NVIDIA GPUs here)" in done.stdout
    assert "  => GPU NOT FREE" in done.stdout


def test_a_setup_reason_and_a_busy_gpu_report_the_setup(host):
    """setup (1) wins over busy (2) as everywhere in preflight: --force must not start it"""
    two_cards(host)
    reader = (
        f"case $1 in main) echo {6 * GB} {16 * GB};;"
        " *) echo 'setup: 2 NVIDIA GPUs here'; exit 1;; esac"
    )
    done = host.run("up", "--force", "--config", "amd-12b-two-cards", NOVACTL_VRAM_CMD=reader)
    assert done.returncode == 1, done.stdout
    assert "[!!] no VRAM reading from the GPU nvidia (2 NVIDIA GPUs here)" in done.stdout
    assert "[!!] GPU busy (> 3.0 GB used)" in done.stdout


def test_a_second_gpu_named_by_pci_slot_is_read_there(host):
    two_cards(host, "02:00.0")
    rows = "00000000:01:00.0, 6000, 8192\n00000000:02:00.0, 512, 8192\n"
    env = radeon(host.tmp / "drm") | nvidia_smi(host, rows)
    done = host.run("up", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 0, done.stdout
    assert "on the GPU 02:00.0 (amd-12b-two-cards peaks at ~1.9 GiB there)" in done.stdout


def test_a_second_amd_gpu_by_pci_slot_is_read_from_its_drm_card(host):
    two_cards(host, "0000:0b:00.0")
    drm = host.tmp / "drm"
    env = radeon(drm)
    device = host.tmp / "pci" / "0000:0b:00.0"
    device.mkdir(parents=True)
    (device / "vendor").write_text("0x1002\n")
    (device / "mem_info_vram_total").write_text(f"{12 * 2**30}\n")
    (device / "mem_info_vram_used").write_text(f"{3.5 * GB:.0f}\n")
    (drm / "card2").mkdir()
    (drm / "card2" / "device").symlink_to(device)
    done = host.run("up", "--config", "amd-12b-two-cards", **env, **nvidia_smi(host, "", 9))
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU 0000:0b:00.0 busy (> 3.0 GB used)" in done.stdout


def test_the_vram_fake_is_asked_for_each_gpu_by_name(host):
    two_cards(host)
    reader = f"case $1 in main) echo {GB} {16 * GB};; nvidia) echo {3.5 * GB:.0f} {8 * GB};; esac"
    done = host.run("up", "--config", "amd-12b-two-cards", NOVACTL_VRAM_CMD=reader)
    assert done.returncode == 2, done.stdout
    assert "[!!] GPU nvidia busy (> 3.0 GB used)" in done.stdout
    assert "[!!] GPU busy" not in done.stdout


def test_cpu_skips_every_gpus_vram_check_and_needs_the_cpu_builds(host):
    two_cards(host)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "", 9)
    done = host.run("up", "--cpu", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 0, done.stdout
    assert host.runs() == [
        ["run", "--config", "amd-12b-two-cards", "--no-bench", *CPU_PARAMS, "--force"]
    ]


def test_install_and_test_take_a_personal_configs_engines(host):
    two_cards(host)
    assert host.run("install", "--config", "amd-12b-two-cards").returncode == 0
    assert host.run("test", "--config", "amd-12b-two-cards").returncode == 0
    calls = host.nova_calls()
    assert [c[:3] for c in calls] == [
        ["engine", "install", "asr/audiocpp-amd"],
        ["engine", "install", "tts/pocket-linux"],
        ["engine", "install", "llm/llamacpp-amd"],
        ["engine", "test", "asr/audiocpp-amd"],
        ["engine", "test", "tts/pocket-linux"],
        ["engine", "test", "llm/llamacpp-amd"],
    ]
    # the config's own params, so it is the CUDA build that is tested
    assert calls[3][3:] == [
        "--param",
        "audiocpp_dir=${home}/bin/audiocpp-cuda",
        "--param",
        "backend=cuda",
    ]


def test_test_gives_each_engine_the_shipped_configs_params(host):
    assert host.run("test", "--config", "amd-12b-48k").returncode == 0
    llm = host.nova_calls()[2]
    assert llm[:3] == ["engine", "test", "llm/llamacpp-amd"]
    assert llm[3:5] == ["--param", "lora_slots=2"]
    assert host.nova_calls()[0][3:] == []


def test_the_commands_that_start_nothing_need_no_config(host):
    (host.home / "run").mkdir(parents=True)
    (host.home / "run" / "novactl-config").write_text("no-such-config\n")
    for args in (["down"], ["status"], ["logs"]):
        assert host.run(*args, FAKE_NOVA_RC="0").returncode == 0, args
    assert host.nova_calls() == [["status"], ["stop"], ["status"]]


# --- failures that are setup, and the lines each check stands on ---------------------------------


def test_a_config_that_cannot_be_read_is_a_setup_error(host):
    host.install()
    (host.home / "configs").mkdir(parents=True)
    (host.home / "configs" / "mine.toml").write_text("name = \n")
    done = host.run("up", "--config", "amd-12b-48k")
    assert done.returncode == 1, done.stdout
    assert "mine.toml" in done.stdout
    assert host.nova_calls() == []


def test_a_python_that_does_not_run_is_a_setup_error_that_says_so(host):
    host.install()
    done = host.run("up", NOVACTL_PYTHON=str(host.tmp / "no-python"))
    assert done.returncode == 1, done.stdout
    reason = done.stdout.split("config amd-12b-48k:", 1)[1].strip()
    assert "no-python" in reason
    assert host.nova_calls() == []


def test_a_hung_nvidia_smi_is_cut_off_and_counts_as_no_reading(host):
    two_cards(host)
    fake = host.fakes / "slow-nvidia-smi"
    fake.write_text("#!/bin/sh\nsleep 20\necho '00000000:02:00.0, 100, 8192'\n")
    fake.chmod(0o755)
    env = radeon(host.tmp / "drm") | {"NOVACTL_NVIDIA_SMI": str(fake)}
    done = host.run(
        "preflight", "--config", "amd-12b-two-cards", NOVACTL_NVIDIA_SMI_TIMEOUT_S="1", **env
    )
    assert done.returncode == 2, done.stdout
    assert "[!!] no VRAM reading from the GPU nvidia" in done.stdout


def test_a_build_that_cannot_run_is_missing(host):
    two_cards(host)
    (host.home / CUDA_BUILD).chmod(0o644)
    env = radeon(host.tmp / "drm") | nvidia_smi(host, "00000000:02:00.0, 100, 8192\n")
    done = host.run("preflight", "--config", "amd-12b-two-cards", **env)
    assert done.returncode == 1, done.stdout
    assert f"[!!] missing build {host.home}/{CUDA_BUILD}" in done.stdout


def test_a_slot_whose_drm_card_is_not_amd_is_not_read_from_amdgpu(host):
    two_cards(host, "0000:0b:00.0")
    drm = host.tmp / "drm"
    env = radeon(drm)
    device = host.tmp / "pci" / "0000:0b:00.0"
    device.mkdir(parents=True)
    (device / "vendor").write_text("0x10de\n")
    (device / "mem_info_vram_total").write_text(f"{12 * 2**30}\n")
    (device / "mem_info_vram_used").write_text(f"{GB // 10}\n")
    (drm / "card2").mkdir()
    (drm / "card2" / "device").symlink_to(device)
    done = host.run("preflight", "--config", "amd-12b-two-cards", **env, **nvidia_smi(host, "", 9))
    assert done.returncode == 2, done.stdout
    assert "[!!] no VRAM reading from the GPU 0000:0b:00.0" in done.stdout


def test_a_card_named_amd_is_the_main_card(host):
    two_cards(host, "amd")
    done = host.run("preflight", "--config", "amd-12b-two-cards", **radeon(host.tmp / "drm"))
    assert done.returncode == 0, done.stdout
    assert "on the GPU amd (amd-12b-two-cards peaks at ~1.9 GiB there)" in done.stdout


# --- serve: the foreground start a service runs --------------------------------------------------


def _remember(host, *lines):
    (host.home / "run").mkdir(parents=True, exist_ok=True)
    (host.home / "run" / "novactl-config").write_text("".join(f"{x}\n" for x in lines))


def test_serve_execs_the_run_with_the_remembered_config_and_cpu(host, tmp_path):
    host.install()
    _remember(host, "amd-12b-48k", "cpu")
    seen = tmp_path / "seen"
    (host.fakes / "nova").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$PPID $PYTHONUNBUFFERED" > "{seen}"\n'
        f'(IFS=$\'{SEP}\'; echo "$*") >> "{host.calls}"\n'
    )
    done = host.run("serve")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.nova_calls() == [
        ["run", "--config", "amd-12b-48k", "--no-bench", *CPU_PARAMS, "--force"]
    ]
    # exec'd (through nice), not run as a child: systemd's main PID is the server's own; and the
    # journal gets each line as it is said
    assert seen.read_text().split() == [str(os.getpid()), "1"]


def test_serve_without_a_remembered_config_runs_the_12b(host):
    host.install()
    done = host.run("serve")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.nova_calls() == [["run", "--config", "amd-12b-48k", "--no-bench"]]


def test_serve_on_a_busy_gpu_exits_2_and_starts_nothing(host):
    host.install()
    _remember(host, "amd-12b-48k")
    host.used_gb = 6.0
    done = host.run("serve")
    assert done.returncode == 2, done.stdout
    assert "GPU not free; refusing" in done.stdout
    assert host.nova_calls() == []


# --- live Nova as a systemd user service ---------------------------------------------------------

START = ["--user", "start", "nova.service"]
UNIT_ON_DISK = Path("user/.config/systemd/user/nova.service")


def test_up_starts_the_service_and_checks_that_nova_is_ready(host):
    """the start returns once the server said READY=1 (Type=notify); Nova's status confirms it"""
    host.install()
    done = host.run("up")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.changes() == [["--user", "reset-failed", "nova.service"], START]
    assert host.nova_calls() == [["run", "--config", "amd-12b-48k", "--no-bench"], ["status"]]
    assert "Engines   ready" in done.stdout


def test_up_on_a_busy_gpu_exits_2_without_calling_systemctl(host):
    host.install()
    host.used_gb = 6.0
    assert host.run("up").returncode == 2
    assert host.systemd_calls() == []


def test_up_without_the_unit_says_how_to_install_it(host):
    host.install()
    host.unit(load="not-found", active="inactive")
    done = host.run("up")
    assert done.returncode == 1
    assert "nova.service is not installed: scripts/amd/novactl.sh service-install" in done.stdout
    assert host.changes() == []


GAVE_UP = [START, ["--user", "stop", "nova.service"]]


@pytest.mark.parametrize(
    ("env", "code", "said"),
    [
        ({"FAKE_NOVA_RC": "1"}, 1, "nova.service did not become ready (exit 1)"),
        # exit 2 (a busy GPU, or speakrail run's own refusal) stays 2, as `up` returned it before
        ({"FAKE_NOVA_RC": "2"}, 2, "nova.service stopped with exit 2"),
        # TimeoutStartSec ran out; Restart= would try again
        ({"FAKE_START_TIMEOUT": "1"}, 1, "nova.service did not become ready (exit 0)"),
        # started, but Nova's own status does not say ready
        ({"FAKE_NOVA_READY_AFTER": "99"}, 1, "nova.service started, but Nova's status does not"),
    ],
)
def test_up_that_gives_up_stops_the_service_and_shows_the_journal(host, env, code, said):
    """so systemd does not keep trying by itself, and the GPU is free again"""
    host.install()
    done = host.run("up", **env)
    assert done.returncode == code
    assert said in done.stdout
    assert host.changes()[-2:] == GAVE_UP
    state = host.unit_state.read_text()
    assert "ActiveState=active\n" not in state and "ActiveState=activating\n" not in state
    assert done.stdout.splitlines()[-1] == "fake journal line"
    assert ["journalctl", "--user", "-u", "nova.service", "-n", "30", "--no-pager"] in (
        host.systemd_calls()
    )
    assert not (host.home / "run" / "novactl-config").exists()


@pytest.mark.parametrize("cmd", ["up", "down", "restart"])
def test_the_service_of_another_checkout_is_not_driven_from_this_one(host, cmd):
    host.install()
    host.unit(active="active", repo="/elsewhere/nova")
    done = host.run(cmd)
    assert done.returncode == 1
    assert f"nova.service runs /elsewhere/nova, not this checkout ({ROOT})." in done.stdout
    assert f"scripts/amd/novactl.sh service-install, from {ROOT}" in done.stdout
    assert host.changes() == []
    assert host.runs() == []


def test_status_names_both_checkouts_when_they_differ(host):
    host.unit(active="active", repo="/elsewhere/nova")
    done = host.run("status", NOVACTL_VRAM_CMD="true")
    assert done.returncode == 0
    assert f"Checkout  /elsewhere/nova (this novactl is {ROOT})" in done.stdout.splitlines()


def test_up_force_reaches_the_services_guard_for_that_start_only(host):
    host.install()
    host.used_gb = 6.0
    assert host.run("up", "--force").returncode == 0
    assert not (host.home / "run" / "novactl-force").exists()
    # an automatic restart on the busy GPU: refused, so it stays down
    assert host.run("serve").returncode == 2
    assert len(host.runs()) == 1


def test_up_hands_its_per_run_settings_to_the_service(host, tmp_path):
    host.install()
    host.home.mkdir(exist_ok=True)
    (host.home / "nova.env").write_text("SPEAKRAIL_WAKE=nova\n")
    seen = _record_env(host, tmp_path, "SPEAKRAIL_WAKE")
    assert host.run("up", SRCTL_SET="SPEAKRAIL_WAKE=").returncode == 0
    assert host.run("up").returncode == 0
    assert seen.read_text().splitlines() == ["SPEAKRAIL_WAKE=", "SPEAKRAIL_WAKE=nova"]


def test_restart_stops_then_starts_with_the_remembered_config(host):
    host.install(BUILDS + [f"models/{m}" for m in MODELS_E4B])
    _remember(host, "amd-e4b-48k")
    host.unit(active="active")
    done = host.run("restart")
    assert done.returncode == 0, done.stdout
    assert host.changes() == [
        ["--user", "stop", "nova.service"],
        ["--user", "reset-failed", "nova.service"],
        START,
    ]
    assert host.runs() == [["run", "--config", "amd-e4b-48k", "--no-bench"]]


@pytest.mark.parametrize(
    ("unit", "enabled", "lines"),
    [
        (
            ("loaded", "active", 0),
            "enabled",
            ["Service   nova.service active", f"Checkout  {ROOT}", "Autostart on"],
        ),
        (
            ("loaded", "failed", 2),
            "disabled",
            ["Service   nova.service failed (exit 2)", f"Checkout  {ROOT}", "Autostart off"],
        ),
        (
            ("not-found", "inactive", 0),
            None,
            ["Service   nova.service is not installed (scripts/amd/novactl.sh service-install)"],
        ),
    ],
)
def test_status_shows_the_services_state_and_autostart(host, unit, enabled, lines):
    host.unit(*unit)
    if enabled:
        host.enabled.write_text(enabled + "\n")
    done = host.run("status", FAKE_NOVA_RC="3", NOVACTL_VRAM_CMD="true")
    assert done.returncode == 3
    assert done.stdout.splitlines()[-len(lines) :] == lines


def test_logs_without_a_name_show_the_services_journal(host):
    done = host.run("logs", "-f")
    assert done.returncode == 0
    assert host.systemd_calls() == [
        ["journalctl", "--user", "-u", "nova.service", "-n", "40", "--no-pager", "-f"]
    ]
    # the server's old log file (`speakrail start`'s) is the journal now
    assert host.run("logs", "speakrail").returncode == 0
    assert host.systemd_calls()[-1][-1] == "--no-pager"
    assert host.nova_calls() == []


def _repo_copy(tmp_path) -> Path:
    """novactl.sh and the unit template in a checkout of their own, so the unit names it"""
    repo = tmp_path / "my checkout"
    (repo / "scripts" / "amd").mkdir(parents=True)
    for name in ("novactl.sh", "nova.service.in"):
        (repo / "scripts" / "amd" / name).write_text((NOVACTL.parent / name).read_text())
    return repo


def test_service_install_writes_and_enables_a_unit_for_this_checkout(host, tmp_path):
    repo = _repo_copy(tmp_path)
    # a folder of the installing shell's own (an agent's stand-in tools, say)
    stand_in = tmp_path / "stand-in-bin"
    stand_in.mkdir()
    done = subprocess.run(
        ["bash", str(repo / "scripts" / "amd" / "novactl.sh"), "service-install"],
        env={
            "PATH": f"{stand_in}:{host.fakes}:/usr/bin:/bin",
            "HOME": str(tmp_path / "user"),
            "NOVA_HOME": str(host.home),
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    unit = (tmp_path / UNIT_ON_DISK).read_text()
    assert f'ExecStart="{repo}/scripts/amd/novactl.sh" serve\n' in unit
    assert f'\nEnvironment="NOVA_HOME={host.home}"\n' in unit
    # no PATH of the shell that installed it: serve builds the server's
    assert "PATH=" not in unit and str(stand_in) not in unit
    for line in (
        # ready when the server says READY=1, at its ready line
        "Type=notify",
        "NotifyAccess=main",
        "TimeoutStartSec=1800",
        # the server stops the harness, then the engines; the rest is killed after
        "KillMode=mixed",
        "TimeoutStopSec=120",
        "Restart=on-failure",
        "RestartSec=10",
        "RestartPreventExitStatus=2",
        "WantedBy=default.target",
        "StartLimitBurst=5",
        'Environment="NOVA_SERVICE_UNIT=%n"',
    ):
        assert f"\n{line}\n" in unit
    # the GPU check is serve's, the main process: an ExecStartPre's exit would not stop a restart
    assert "\nExecStartPre=" not in unit
    assert "@" not in unit
    assert host.changes() == [["--user", "daemon-reload"], ["--user", "enable", "nova.service"]]
    assert "autostart on" in done.stdout
    assert done.stdout.splitlines()[-1] == "start it with: scripts/amd/novactl.sh up"


def test_service_install_over_a_running_nova_says_to_restart_it(host):
    """the running server keeps the unit it started with; `up` would refuse while it runs"""
    host.unit(active="active")
    done = host.run("service-install")
    assert done.returncode == 0, done.stdout
    assert done.stdout.splitlines()[-1] == (
        "Nova is running: restart it with: scripts/amd/novactl.sh restart"
    )


def test_serve_gives_the_server_novas_and_the_users_tool_folders_first(host, tmp_path):
    host.install()
    seen = _record_env(host, tmp_path, "PATH")
    assert host.run("serve").returncode == 0
    path = seen.read_text().strip().removeprefix("PATH=")
    assert path.startswith(f"{host.home}/bin:{tmp_path}/user/.local/bin:")


def test_service_install_without_autostart_does_not_enable(host, tmp_path):
    done = host.run("service-install", "--no-autostart", XDG_CONFIG_HOME=str(tmp_path / "xdg"))
    assert done.returncode == 0, done.stdout
    assert (tmp_path / "xdg" / "systemd" / "user" / "nova.service").is_file()
    assert host.changes() == [["--user", "daemon-reload"]]
    assert "autostart off" in done.stdout


def test_service_install_refuses_a_path_systemd_would_read_otherwise(host, tmp_path):
    done = host.run("service-install", NOVA_HOME=str(tmp_path / "100%"))
    assert done.returncode == 1
    assert not (tmp_path / UNIT_ON_DISK).exists()
    assert host.changes() == []


def test_service_remove_disables_stops_and_deletes_the_unit(host, tmp_path):
    assert host.run("service-install").returncode == 0
    done = host.run("service-remove")
    assert done.returncode == 0
    assert not (tmp_path / UNIT_ON_DISK).exists()
    assert host.changes()[2:] == [
        ["--user", "disable", "--now", "nova.service"],
        ["--user", "daemon-reload"],
    ]


def test_the_unit_template_names_no_machine_path():
    text = (NOVACTL.parent / "nova.service.in").read_text()
    assert "/home/" not in text and "~" not in text.replace("~/.config", "")
    assert "@REPO@" in text and "@NOVA_HOME@" in text and "@START_TIMEOUT_S@" in text


@pytest.mark.parametrize(
    ("args", "change", "said"),
    [
        (["on"], ["--user", "enable", "nova.service"], "autostart: on"),
        (["off"], ["--user", "disable", "nova.service"], "autostart: off"),
        (["status"], None, "autostart: off"),
        ([], None, "autostart: off"),
    ],
)
def test_autostart_only_enables_or_disables(host, args, change, said):
    done = host.run("autostart", *args)
    assert done.returncode == 0, done.stdout
    assert done.stdout.splitlines() == [said]
    # never starts or stops Nova
    assert host.changes() == ([change] if change else [])
    assert host.nova_calls() == []


def test_autostart_without_the_unit_says_how_to_install_it(host):
    host.unit(load="not-found", active="inactive")
    done = host.run("autostart", "on")
    assert done.returncode == 1
    assert done.stdout.strip() == (
        "nova.service is not installed: scripts/amd/novactl.sh service-install"
    )
    assert host.changes() == []
