"""`scripts/amd/novactl.sh doctor`: is this machine ready for the config, read only?

Every test builds a fake host: a home and models folder, a PCI folder in sysfs wrote by the test, a
fake /proc/net/tcp and fake Vulkan driver manifests. Nothing reads this machine's cards, ports or
Nova home.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONFIGS = ROOT / "nova_core" / "configs"
GB = 1024**3
HEADER = (
    "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt"
    "   uid  timeout inode\n"
)
# one listening socket, as /proc/net/tcp writes it
LISTENING = (
    "   0: 00000000:{port} 00000000:0000 0A 00000000:00000000 00:00000000 00000000"
    "  1000 0 4242 1 0000000000000000 100 0 0 10 0\n"
)


class Host:
    """a machine to check: every path doctor reads is under this test's folder"""

    def __init__(self, tmp_path: Path):
        from speakrail import manifest, resolver, show

        self.tmp = tmp_path
        self.home = tmp_path / "nova"
        self.home.mkdir()
        self.models = self.home / "models"
        self.pci = tmp_path / "pci"
        self.pci.mkdir()
        self.drivers = tmp_path / "drivers"
        self.proc = tmp_path / "net-tcp"
        self.proc.write_text(HEADER)
        self.proc6 = tmp_path / "net-tcp6"
        self.proc6.write_text(HEADER)
        self.icd = tmp_path / "icd"
        self.icd.mkdir()
        self.voices = tmp_path / "voices"
        for name in ("heart", "ivy", "michael", "george", "fenrir"):
            (self.voices / name).mkdir(parents=True)
            (self.voices / name / "reference.wav").write_bytes(b"RIFF")
        self.card()
        self.vulkan()
        self._manifest, self._resolver, self._show = manifest, resolver, show

    def card(
        self,
        slot="0000:03:00.0",
        *,
        vendor="0x1002",
        total_gb=16.0,
        used_gb=1.0,
        driver="amdgpu",
        cls="0x030000",
    ):
        folder = self.pci / slot
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "class").write_text(cls + "\n")
        (folder / "vendor").write_text(vendor + "\n")
        (folder / "mem_info_vram_total").write_text(str(int(total_gb * GB)))
        (folder / "mem_info_vram_used").write_text(str(int(used_gb * GB)))
        target = self.drivers / driver
        target.mkdir(parents=True, exist_ok=True)
        link = folder / "driver"
        if link.is_symlink():
            link.unlink()
        link.symlink_to(target)
        return folder

    def vulkan(self, name="radeon_icd.x86_64.json", library="libvulkan_radeon.so.1"):
        path = self.icd / name
        path.write_text(json.dumps({"ICD": {"library_path": library}}))
        return path

    def listen(self, port: int):
        self.proc.write_text(HEADER + LISTENING.format(port=f"{port:04X}"))

    def installed(self, name="amd-12b-48k"):
        """the files and environments of a shipped config, and the parsed config"""
        from speakrail.manifest import discover

        config = self._resolver.load_config(CONFIGS / f"{name}.toml")
        engines = discover()
        plan = self._show.show(config, engines, self.home, self.models, pci=self.pci)
        for role in plan["roles"].values():
            for need in role["needs"]:
                path = Path(need)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x")
                if need.startswith(str(self.home / "bin")):
                    path.chmod(0o755)
            if role["python"]:
                python = Path(role["python"])
                python.parent.mkdir(parents=True, exist_ok=True)
                python.write_bytes(b"x")
                python.chmod(0o755)
        tokenizer = Path(
            self._manifest.render(
                config.harness.get("tokenizer_dir", ""),
                {"models": str(self.models), "home": str(self.home)},
            )
        )
        tokenizer.mkdir(parents=True, exist_ok=True)
        (tokenizer / "tokenizer.json").write_text("{}")
        return config, engines, plan

    def check(self, config, engines, **changes):
        from speakrail import firstrun

        values = {
            "key": "k" * 32,
            "require_key": True,
            "ui_port": 8080,
            "voice": "",
            "nova_toml": self.tmp / "nova.toml",
            "pci": self.pci,
            "proc_net": (self.proc, self.proc6),
            "icd_dirs": [self.icd],
            "voices": self.voices,
        }
        values.update(changes)
        return firstrun.check(config, engines, self.home, self.models, **values)


@pytest.fixture
def host(tmp_path, monkeypatch):
    from speakrail import firstrun

    # the machine under test has its venv; the interpreter running the tests may not (CI's has none)
    monkeypatch.setattr(firstrun, "_in_venv", lambda: True)
    return Host(tmp_path)


def rows_of(rows, area):
    return [row for row in rows if row.area.startswith(area)]


def statuses(rows):
    return {row.status for row in rows}


def test_a_ready_amd_machine_passes_every_check(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines)

    assert statuses(rows) == {firstrun.PASS}, [firstrun.line(r) for r in rows if r.status != "PASS"]
    assert firstrun.render(rows) == 0
    assert {row.area for row in rows} >= {"python", "settings", "config", "gpu", "vram", "ports"}


def test_a_missing_build_is_a_fail_naming_the_build(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    (host.home / "bin" / "audiocpp-vulkan" / "audiocpp_server").unlink()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "engine asr"
    assert "audiocpp_server" in row.what
    assert "docs/amd.md" in row.fix
    assert firstrun.render(rows) == 1


def test_a_missing_model_is_a_fail_naming_the_file_and_the_fetch_step(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    model = next(host.models.rglob("voxtral-mini-4b-realtime-2602-q4_k.gguf"))
    model.unlink()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "engine asr"
    assert "voxtral-mini-4b-realtime-2602-q4_k.gguf" in row.what
    assert "fetch_models.py" in row.fix


def test_a_missing_engine_environment_is_a_fail_with_the_install_command(host):
    from speakrail import firstrun

    config, engines, plan = host.installed()
    llm = Path(plan["roles"]["llm"]["python"])
    llm.unlink()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "env llm"
    assert "novactl.sh install" in row.fix


def test_no_vulkan_driver_is_a_fail_with_the_mesa_fix(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines, icd_dirs=[])

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "runtime"
    assert "mesa-vulkan-drivers" in row.fix


def test_a_card_too_small_for_the_peak_is_a_fail(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    host.card(total_gb=8.0, used_gb=0.5)
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "vram"
    assert "12.8" in row.what and "8.0" in row.what
    assert "amd-e4b-48k" in row.fix


def test_a_busy_card_is_a_warning_not_a_failure(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    host.card(total_gb=16.0, used_gb=5.0)
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.WARN]
    assert row.area == "vram"
    assert "--force" in row.fix
    assert firstrun.render(rows) == 0


def test_a_short_access_key_fails_and_says_how_to_make_one(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines, key="too-short")

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "access key"
    assert "SPEAKRAIL_ACCESS_KEY" in row.what
    assert "secrets.env" in row.fix
    assert "too-short" not in firstrun.line(row)


def test_a_key_not_required_passes_as_loopback_only(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines, key="", require_key=False)

    [row] = [r for r in rows if r.area == "access key"]
    assert row.status == firstrun.PASS
    assert "loopback" in row.what


def test_a_port_in_use_fails_with_a_free_one(host):
    from speakrail import firstrun

    config, engines, plan = host.installed()
    engine_port = plan["roles"]["asr"]["ports"]["main"]
    host.listen(engine_port)
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "ports"
    assert str(engine_port) in row.what
    assert str(engine_port + 100) in row.fix


def test_the_page_port_in_use_says_how_to_move_it(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    host.listen(8080)
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.FAIL]
    assert row.area == "ports"
    assert "ui_port" in row.fix


def test_no_nova_toml_is_a_warning_not_a_failure(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines, nova_toml=None)

    [row] = [r for r in rows if r.area == "settings"]
    assert row.status == firstrun.WARN
    assert "nova.example.toml" in row.fix
    assert firstrun.render(rows) == 0


def test_the_browser_sends_the_microphone(host):
    from speakrail import firstrun

    config, engines, _ = host.installed()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.area == "microphone"]
    assert row.status == firstrun.PASS
    assert "browser" in row.what


def test_a_breeze_layout_wants_its_saved_voice_and_shipped_voices(host):
    from speakrail import firstrun

    config, engines, plan = host.installed("amd-e4b-48k-breeze")
    saved = next(host.models.rglob("nova.breeze"))
    saved.unlink()
    rows = host.check(config, engines, voice="nova")

    fails = [r for r in rows if r.area == "breeze" and r.status == firstrun.FAIL]
    assert len(fails) == 1
    assert "nova.breeze" in fails[0].what
    assert "docs/amd.md" in fails[0].fix

    saved.write_bytes(b"x")
    rows = host.check(config, engines, voice="nova")
    assert statuses(rows) == {firstrun.PASS}

    # a voice that ships as a reference WAV is registered at start, not a saved file to look for
    rows = host.check(config, engines, voice="heart")
    assert statuses(rows) == {firstrun.PASS}, [firstrun.line(r) for r in rows if r.status != "PASS"]


def test_shipped_default_voices_missing_is_a_fail(host):
    from speakrail import firstrun

    config, engines, _ = host.installed("amd-e4b-48k-breeze")
    (host.voices / "fenrir" / "reference.wav").unlink()
    rows = host.check(config, engines, voice="nova")

    fails = [r for r in rows if r.area == "breeze" and r.status == firstrun.FAIL]
    assert len(fails) == 1
    assert "fenrir" in fails[0].what


def test_a_python_outside_a_venv_is_a_warning(host, monkeypatch):
    from speakrail import firstrun

    monkeypatch.setattr(firstrun, "_in_venv", lambda: False)
    config, engines, _ = host.installed()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.status == firstrun.WARN]
    assert row.area == "python" and "virtual environment" in row.what
    assert ".venv" in row.fix


def test_an_old_python_is_a_fail(host, monkeypatch):
    from speakrail import firstrun

    monkeypatch.setattr(firstrun, "MIN_PYTHON", (3, 13))
    config, engines, _ = host.installed()
    rows = host.check(config, engines)

    [row] = [r for r in rows if r.area == "python"]
    assert row.status == firstrun.FAIL
    assert ".venv/bin/python" in row.fix


def _run_doctor(home: Path, *args, toml: str = "") -> subprocess.CompletedProcess:
    (home / "user").mkdir(parents=True, exist_ok=True)
    if toml:
        (home / "nova.toml").write_text(toml)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(home / "user"),
        "NOVA_HOME": str(home),
        "PYTHONPATH": str(ROOT / "nova_core" / "src"),
    }
    if toml:
        env["NOVA_CONFIG"] = str(home / "nova.toml")
    return subprocess.run(
        [sys.executable, "-m", "speakrail.firstrun", *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_a_broken_nova_toml_is_one_fail_line_with_the_file(tmp_path):
    home = tmp_path / "nova"
    done = _run_doctor(home, "--config", "amd-12b-48k", toml="[assistant]\nname = \n")

    assert done.returncode == 1
    assert done.stdout.startswith("FAIL")
    assert str(home / "nova.toml") in done.stdout
    assert "Traceback" not in done.stderr
    assert "nova.toml" in done.stdout


def test_a_layout_file_that_is_not_there_is_a_fail_naming_it(tmp_path):
    home = tmp_path / "nova"
    done = _run_doctor(home, "--config", "amd-12b-48k", toml='layout_file = "missing.toml"\n')

    assert done.returncode == 1
    assert "FAIL  config" in done.stdout
    assert "missing.toml" in done.stdout


def test_a_config_that_does_not_exist_is_a_fail_with_the_known_ones(tmp_path):
    home = tmp_path / "nova"
    done = _run_doctor(home, "--config", "no-such-layout")

    assert done.returncode == 1
    assert "FAIL  config" in done.stdout
    assert "no-such-layout" in done.stdout and "amd-12b-48k" in done.stdout


def test_the_check_writes_nothing(host):
    config, engines, _ = host.installed()
    before = {
        str(p): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(host.tmp.rglob("*"))
        if p.is_file()
    }
    host.check(config, engines)
    after = {
        str(p): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(host.tmp.rglob("*"))
        if p.is_file()
    }
    assert before == after
