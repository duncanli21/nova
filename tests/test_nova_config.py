import json
import logging
import os
import pwd
import re
import subprocess
import sys
from dataclasses import fields
from pathlib import Path

import pytest
from speakrail import config, nova_config

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "config" / "nova.example.toml"
KINDS = {f.name: f.type for f in fields(config.Config)}
MAPPED = {field for keys in nova_config.SECTIONS.values() for field in keys.values()}


def write(path: Path, text: str) -> Path:
    path.write_text(text)
    return path


def read(path: Path) -> dict:
    return nova_config.read(path, KINDS)


def uncommented_example() -> str:
    """The example with every `# key = value` line switched on, up to the plugins sketch.

    The layout keys are not `[section]` settings: `nova_config.read` leaves them to the layout
    reader, so the sketch of them is dropped here.
    """
    shipped = EXAMPLE.read_text().split("\n# Plugins are turned on")[0]
    shipped = re.sub(r"(?m)^# (?:layout|layout_file) = .*\n", "", shipped)
    shipped = re.sub(r"(?ms)^# \[layout_override[^\]]*\]\n(?:# [^\n]*\n)*", "", shipped)
    return re.sub(r"(?m)^# ([a-z_]+ = )", r"\1", shipped)


def test_the_example_sketches_every_shipped_plugin_table_with_the_manifest_defaults():
    import tomllib

    shipped = EXAMPLE.read_text().split("\n# Plugins are turned on")[1].split("\n\n", 1)[1]
    tables = tomllib.loads(re.sub(r"(?m)^# (\[|[a-z_]+ = )", r"\1", shipped))
    manifests = [
        tomllib.loads(path.read_text())
        for path in sorted((ROOT / "plugins").glob("[!_]*/plugin.toml"))
    ]
    assert tables == {"plugins": {m["name"]: {"enabled": True, **m["config"]} for m in manifests}}


def test_the_example_says_the_table_order_sets_the_prompt_order():
    intro = EXAMPLE.read_text().split("\n# Plugins are turned on")[1].split("\n\n", 1)[0]
    assert "order of the tables sets the order of the plugins' tools and facts in the prompt" in (
        " ".join(intro.replace("\n# ", " ").split())
    )


def test_example_file_sets_nothing_as_it_ships():
    assert read(EXAMPLE) == {}
    assert nova_config.read_plugins(EXAMPLE) == {}


def test_example_keys_parse_to_the_defaults(tmp_path):
    defaults = config.Config()
    path = write(tmp_path / "all.toml", uncommented_example())
    assert read(path) == {field: getattr(defaults, field) for field in MAPPED}


def test_every_mapped_key_is_in_the_example_with_a_comment():
    documented: dict[str, set[str]] = {}
    section, previous = "", ""
    for line in uncommented_example().splitlines():
        if header := re.fullmatch(r"\[([a-z_]+)\]", line):
            section = header.group(1)
        elif key := re.match(r"([a-z_]+) = ", line):
            assert previous.startswith("#"), f"[{section}] {key.group(1)} has no comment"
            documented.setdefault(section, set()).add(key.group(1))
        previous = line
    # [gpu_guard] is read by read_gpu_guard: its per-card table takes any card a layout names, so
    # no list of keys compares with it; its block is checked by the test below instead.
    documented.pop(nova_config.GPU_GUARD)
    assert documented == {s: set(keys) for s, keys in nova_config.SECTIONS.items()}


def test_the_example_gpu_guard_block_is_one_all_and_one_per_card_limit(tmp_path):
    path = write(tmp_path / "all.toml", uncommented_example())
    assert nova_config.read_gpu_guard(path) == {
        "max_used_gb": 3.0,
        "max_used_gb_by_gpu": {"nvidia": 1.0},
    }


def test_every_mapped_field_exists_on_config_and_none_is_tuned():
    fields_mapped = [field for keys in nova_config.SECTIONS.values() for field in keys.values()]
    assert len(fields_mapped) == len(set(fields_mapped))
    assert set(fields_mapped) <= set(KINDS)
    assert not set(fields_mapped) & (config.TUNED | config.SETTINGS_ONLY)


def test_unknown_section_and_unknown_key_are_named_in_the_error(tmp_path):
    bad_section = write(tmp_path / "a.toml", "[nonsense]\nx = 1\n")
    with pytest.raises(ValueError, match=re.escape(f"{bad_section}: unknown section [nonsense]")):
        read(bad_section)
    bad_key = write(tmp_path / "b.toml", "[audio]\nvolume = 1\n")
    with pytest.raises(ValueError, match=re.escape(f"{bad_key}: unknown setting audio.volume")):
        read(bad_key)


def test_wrong_type_is_rejected_with_section_dot_key(tmp_path):
    for text, name in (
        ('[stack]\nui_port = "80"\n', "stack.ui_port"),
        ("[audio]\nduck_gain = true\n", "audio.duck_gain"),
        ("[logging]\nsession_audio = 1\n", "logging.session_audio"),
        ("[assistant]\nvoice = 3\n", "assistant.voice"),
    ):
        path = write(tmp_path / "bad.toml", text)
        with pytest.raises(ValueError, match=rf"bad\.toml: {re.escape(name)} must be"):
            read(path)


def test_an_integer_is_accepted_for_a_float_and_broken_toml_names_the_file(tmp_path):
    ok = read(write(tmp_path / "ok.toml", "[audio]\nduck_gain = 1\n"))
    assert ok == {"duck_gain": 1.0} and isinstance(ok["duck_gain"], float)
    broken = write(tmp_path / "broken.toml", "[audio\n")
    with pytest.raises(ValueError, match=re.escape(f"{broken}:")):
        read(broken)


def test_the_gpu_guard_defaults_to_three_gb(tmp_path):
    assert config.gpu_guard(str(tmp_path), env={}) == {
        "max_used_gb": 3.0,
        "max_used_gb_by_gpu": {},
    }


def test_the_gpu_guard_takes_one_limit_and_a_limit_per_card(tmp_path):
    write(
        tmp_path / "nova.toml",
        "[gpu_guard]\nmax_used_gb = 4\n[gpu_guard.max_used_gb_by_gpu]\nnvidia = 1.5\n",
    )
    guard = config.gpu_guard(str(tmp_path), env={})
    assert guard["max_used_gb"] == 4.0
    assert isinstance(guard["max_used_gb"], float)
    assert guard["max_used_gb_by_gpu"] == {"nvidia": 1.5}


def test_read_leaves_the_gpu_guard_to_its_own_reader(tmp_path):
    path = write(tmp_path / "nova.toml", "[gpu_guard]\nmax_used_gb = 4\n")
    assert read(path) == {}


@pytest.mark.parametrize(
    "text, says",
    [
        ("[gpu_guard]\nmax_used_gb = 0\n", "nova.toml: gpu_guard.max_used_gb must be"),
        ("[gpu_guard]\nmax_used_gb = -1.5\n", "nova.toml: gpu_guard.max_used_gb must be"),
        ('[gpu_guard]\nmax_used_gb = "3"\n', "nova.toml: gpu_guard.max_used_gb must be"),
        ("[gpu_guard]\nmax_used_gb = true\n", "nova.toml: gpu_guard.max_used_gb must be"),
        (
            "[gpu_guard.max_used_gb_by_gpu]\nnvidia = 0\n",
            "nova.toml: gpu_guard.max_used_gb_by_gpu.nvidia must be",
        ),
        (
            '[gpu_guard]\nmax_used_gb_by_gpu = "nvidia"\n',
            "nova.toml: gpu_guard.max_used_gb_by_gpu must be",
        ),
        ("[gpu_guard]\nmax_speed_gb = 3\n", "unknown setting gpu_guard.max_speed_gb"),
    ],
    ids=[
        "zero",
        "negative",
        "text",
        "a bool",
        "a card at zero",
        "a card list that is not a table",
        "an unknown key",
    ],
)
def test_a_bad_gpu_guard_setting_names_the_key(tmp_path, text, says):
    write(tmp_path / "nova.toml", text)
    with pytest.raises(ValueError) as raised:
        config.gpu_guard(str(tmp_path), env={})
    assert says in str(raised.value)


def test_a_negative_gpu_guard_limit_is_not_echoed(tmp_path):
    write(tmp_path / "nova.toml", "[gpu_guard]\nmax_used_gb = -1.5\n")
    with pytest.raises(ValueError) as raised:
        config.gpu_guard(str(tmp_path), env={})
    assert "-1.5" not in str(raised.value)


def test_file_overrides_defaults_and_env_overrides_file(tmp_path):
    write(tmp_path / "nova.toml", '[assistant]\npersona = "toml"\nhome_city = "Oslo"\n')
    json_file = write(tmp_path / "base.json", json.dumps({"persona": "json", "voice": "v"}))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(json_file)}
    loaded = config.load(env=env)
    assert (loaded.persona, loaded.home_city, loaded.voice) == ("toml", "Oslo", "v")
    assert config.load(env={**env, "PERSONA": "env"}).persona == "env"
    assert config.load(env={**env, "PERSONA": ""}).persona == ""


def test_the_platform_pin_comes_from_the_stack_table_and_NOVA_PLATFORM_wins(tmp_path):
    write(tmp_path / "nova.toml", '[stack]\nplatform = "amd"\n')
    env = {"NOVA_HOME": str(tmp_path)}
    assert config.load(env=env).platform == "amd"
    assert config.load(env={**env, "NOVA_PLATFORM": "cuda"}).platform == "cuda"
    assert config.load(env={"NOVA_HOME": str(tmp_path / "none")}).platform == ""


def test_an_unknown_platform_is_refused_naming_the_key_and_the_platforms(tmp_path):
    write(tmp_path / "nova.toml", '[stack]\nplatform = "nvidia"\n')
    env = {"NOVA_HOME": str(tmp_path)}
    names = "stack.platform (NOVA_PLATFORM) must be empty or one of amd, apple, cuda"
    with pytest.raises(ValueError, match=re.escape(names)) as refused:
        config.load(env=env)
    assert "nvidia" not in str(refused.value)
    with pytest.raises(ValueError, match=re.escape(names)):
        config.load(env={**env, "NOVA_PLATFORM": "rocm"})
    assert config.load(env={**env, "NOVA_PLATFORM": "cuda"}).platform == "cuda"


def test_a_platform_of_the_homes_own_can_be_pinned(tmp_path):
    folder = tmp_path / "platforms" / "mine"
    folder.mkdir(parents=True)
    write(folder / "platform.toml", 'name = "mine"\n')
    assert config.load(env={"NOVA_HOME": str(tmp_path), "NOVA_PLATFORM": "mine"}).platform == "mine"


# a value that looks like a key, so a message that quotes the file is caught
SECRET = "sk-live-4f9a8b7c6d5e"
NOT_TOML = "is not valid TOML: Invalid value (at line 2, column 9)"
BAD_PLATFORM_FILES = [
    (f'name = "mine"\ntoken = {SECRET}\n', NOT_TOML),
    (f'token = "{SECRET}"\n', "has no `name`"),
    (f'name = ["{SECRET}"]\n', "`name` must be text"),
]
BAD_IDS = ["not TOML", "no name", "a name that is not text"]


def bad_platform(home: Path, text: str) -> Path:
    folder = home / "platforms" / "mine"
    folder.mkdir(parents=True)
    return write(folder / "platform.toml", text)


@pytest.mark.parametrize("text, what", BAD_PLATFORM_FILES, ids=BAD_IDS)
def test_a_malformed_platform_file_is_named_without_its_values(tmp_path, text, what):
    path = bad_platform(tmp_path, text)
    with pytest.raises(ValueError) as refused:
        config.load(env={"NOVA_HOME": str(tmp_path), "NOVA_PLATFORM": "mine"})
    assert str(refused.value) == f"{path} {what}"
    assert SECRET not in str(refused.value)


@pytest.mark.parametrize("text, what", BAD_PLATFORM_FILES, ids=BAD_IDS)
def test_detection_names_a_malformed_platform_file_too(tmp_path, text, what):
    from speakrail import hardware

    path = bad_platform(tmp_path, text)
    roots = [tmp_path / "platforms"]
    with pytest.raises(ValueError) as refused:
        hardware.detect(roots, pin="")
    assert str(refused.value) == f"{path} {what}"
    with pytest.raises(ValueError) as refused:
        hardware.platform_module("x", roots)
    assert str(refused.value) == f"{path} {what}"


def test_a_malformed_platform_file_at_start_is_an_error_line_not_a_traceback(tmp_path):
    path = bad_platform(tmp_path / "home", f'name = "mine"\ntoken = {SECRET}\n')
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "NOVA_HOME": str(tmp_path / "home"),
        "NOVA_PLATFORM": "mine",
        "PYTHONPATH": str(ROOT / "nova_core" / "src"),
    }
    done = subprocess.run(
        [sys.executable, "-m", "speakrail", "config", "show", "--config", "x"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=tmp_path,
    )
    # 1 is setup to fix; to novactl and the self-improve supervisor 2 means a busy GPU, retried
    assert done.returncode == 1
    assert done.stdout == f"Error   {path} {NOT_TOML}\n"
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("command", ["run", "bench", "verify"])
def test_a_platform_file_without_a_name_is_setup_to_fix_not_a_busy_gpu(
    tmp_path, cfg, capsys, command, monkeypatch
):
    import argparse

    # `run` refuses a short access key before it reads the platform: this test is about the platform
    monkeypatch.setenv("SPEAKRAIL_ACCESS_KEY", "a-made-up-key-of-more-than-24-characters")

    from speakrail import run, verify

    path = bad_platform(tmp_path, 'memory_kind = "VRAM"\n')
    # pinned, so the shipped platforms are read but never asked to detect this machine
    cfg(home=str(tmp_path), platform="mine")
    args = argparse.Namespace(
        config=None, force=False, use_installed=False, set=None, param=None, no_bench=True
    )
    args.quick, args.tapes, args.out = True, None, None
    main = {"run": run.main, "bench": run.bench_main, "verify": verify.main}[command]
    assert main(args) == 1
    assert f"{path} has no `name`" in capsys.readouterr().out


def test_empty_env_for_an_empty_is_default_field_keeps_the_file_value(tmp_path):
    write(tmp_path / "nova.toml", "[audio]\nduck_gain = 0.3\n[wake]\ntimeout_s = 20\n")
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_DUCK_GAIN": "", "SPEAKRAIL_WAKE_TIMEOUT_S": " "}
    loaded = config.load(env=env)
    assert (loaded.duck_gain, loaded.wake_timeout_s) == (0.3, 20.0)


def test_settings_json_still_wins(tmp_path):
    write(tmp_path / "nova.toml", "[audio]\nduck_gain = 0.3\n")
    write(tmp_path / "settings.json", json.dumps({"duck_gain": 0.9}))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_DUCK_GAIN": "0.4"}
    assert config.load(env=env).duck_gain == 0.9


def test_no_file_is_fine_and_missing_NOVA_CONFIG_is_an_error(tmp_path):
    assert config.load(env={"NOVA_HOME": str(tmp_path)}).home == str(tmp_path)
    missing = tmp_path / "elsewhere.toml"
    with pytest.raises(ValueError, match=re.escape(str(missing))):
        config.load(env={"NOVA_HOME": str(tmp_path), "NOVA_CONFIG": str(missing)})
    write(tmp_path / "nova.toml", '[assistant]\npersona = "in home"\n')
    chosen = write(tmp_path / "chosen.toml", '[assistant]\npersona = "chosen"\n')
    loaded = config.load(env={"NOVA_HOME": str(tmp_path), "NOVA_CONFIG": str(chosen)})
    assert loaded.persona == "chosen"


def test_a_broken_nova_toml_stops_load_naming_the_setting(tmp_path):
    write(tmp_path / "nova.toml", '[stack]\nui_port = "80"\n')
    with pytest.raises(ValueError, match=r"nova\.toml: stack\.ui_port must be int"):
        config.load(env={"NOVA_HOME": str(tmp_path)})


def test_duck_gate_defaults(tmp_path):
    loaded = config.load(env={"NOVA_HOME": str(tmp_path)})
    assert (loaded.duck_frames, loaded.duck_tau, loaded.duck_word_s) == (2, 0.99, 1.5)


def test_duck_gate_values_come_from_nova_toml(tmp_path):
    write(tmp_path / "nova.toml", "[audio]\nduck_frames = 3\nduck_tau = 0.95\nduck_word_s = 2.5\n")
    loaded = config.load(env={"NOVA_HOME": str(tmp_path)})
    assert (loaded.duck_frames, loaded.duck_tau, loaded.duck_word_s) == (3, 0.95, 2.5)


@pytest.mark.parametrize(
    "line, why",
    [
        ("duck_frames = 0", "audio.duck_frames must be an integer of at least 1"),
        ("duck_frames = 1.5", "audio.duck_frames must be int"),
        ("duck_tau = 0", "audio.duck_tau must be greater than 0 and at most 1"),
        ("duck_tau = 1.01", "audio.duck_tau must be greater than 0 and at most 1"),
        ("duck_word_s = 0", "audio.duck_word_s must be greater than 0"),
    ],
)
def test_duck_gate_values_are_checked(tmp_path, line, why):
    write(tmp_path / "nova.toml", f"[audio]\n{line}\n")
    with pytest.raises(ValueError, match=re.escape(why)):
        config.load(env={"NOVA_HOME": str(tmp_path)})


def test_plugins_tables_are_returned_raw_and_ignored_by_read(tmp_path):
    path = write(
        tmp_path / "nova.toml",
        "[audio]\nduck_gain = 0.2\n[plugins.example]\nenabled = true\nlevel = 3\n"
        '[plugins.other.nested]\nx = "y"\n',
    )
    assert read(path) == {"duck_gain": 0.2}
    assert nova_config.read_plugins(path) == {
        "example": {"enabled": True, "level": 3},
        "other": {"nested": {"x": "y"}},
    }
    assert nova_config.read_plugins(write(tmp_path / "none.toml", "")) == {}


def test_the_process_home_is_not_the_real_one():
    real = Path(pwd.getpwuid(os.getuid()).pw_dir)
    assert Path.home() != real and Path(os.path.expanduser("~")) != real


def test_the_example_file_has_no_long_lines():
    assert [
        n for n, line in enumerate(EXAMPLE.read_text().splitlines(), 1) if len(line) > 100
    ] == []


def test_a_json_home_moves_nova_toml_and_settings_json_together(tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    write(other / "nova.toml", '[assistant]\npersona = "other"\n')
    write(other / "settings.json", json.dumps({"duck_gain": 0.9}))
    base = write(tmp_path / "base.json", json.dumps({"home": str(other)}))
    loaded = config.load(env={"SPEAKRAIL_CONFIG": str(base)})
    assert (loaded.home, loaded.persona, loaded.duck_gain) == (str(other), "other", 0.9)


def test_the_home_is_chosen_in_one_order_and_an_empty_variable_is_unset(tmp_path):
    new, legacy, from_json = tmp_path / "new", tmp_path / "legacy", tmp_path / "json"
    base = write(tmp_path / "base.json", json.dumps({"home": str(from_json)}))
    env = {"SPEAKRAIL_CONFIG": str(base), "SPEAKRAIL_HOME": str(legacy), "NOVA_HOME": str(new)}
    assert config.load(env=env).home == str(new)
    assert config.load(env={**env, "NOVA_HOME": ""}).home == str(legacy)
    assert config.load(env={**env, "NOVA_HOME": "", "SPEAKRAIL_HOME": ""}).home == str(from_json)
    assert config.load(env={"SPEAKRAIL_HOME": ""}).home == config.Config().home


def test_nova_toml_cannot_set_home(tmp_path):
    path = write(tmp_path / "nova.toml", '[stack]\nhome = "/x"\n')
    with pytest.raises(ValueError, match=r"unknown setting stack\.home"):
        read(path)


def test_plugins_that_is_not_a_table_stops_load_naming_the_key(tmp_path):
    write(tmp_path / "nova.toml", "plugins = 3\n")
    env = {"NOVA_HOME": str(tmp_path)}
    with pytest.raises(ValueError, match=r"nova\.toml: plugins must be a table"):
        config.load(env=env)
    with pytest.raises(ValueError, match=r"plugins must be a table"):
        nova_config.read_plugins(tmp_path / "nova.toml")


def test_a_file_that_is_not_utf8_is_an_error_naming_it(tmp_path):
    path = tmp_path / "nova.toml"
    path.write_bytes(b'[assistant]\npersona = "\xff"\n')
    with pytest.raises(ValueError, match=re.escape(f"{path}:")):
        config.load(env={"NOVA_HOME": str(tmp_path)})


SECRETS = """# a comment
FILE_ONLY_KEY=from-file
  SPACED_KEY = padded value
QUOTED_KEY="in quotes"
export EXPORTED_KEY=exported
BOTH_KEY=file-loses
EMPTY_ENV_KEY=file-wins
"""


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CFG", config.load(env={"NOVA_HOME": str(tmp_path)}))
    return tmp_path


def secrets_file(home: Path, mode: int = 0o600, text: str = SECRETS) -> Path:
    path = write(home / "secrets.env", text)
    path.chmod(mode)
    return path


def warnings_of(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def test_secret_comes_from_the_file_env_wins_and_os_environ_is_untouched(home, monkeypatch):
    secrets_file(home)
    before = dict(os.environ)
    assert config.secret("FILE_ONLY_KEY") == "from-file"
    assert config.secret("SPACED_KEY") == "padded value"
    assert config.secret("QUOTED_KEY") == "in quotes"
    assert config.secret("EXPORTED_KEY") == "exported"
    assert config.secret("ABSENT_KEY") == ""
    monkeypatch.setenv("BOTH_KEY", "from-env")
    assert config.secret("BOTH_KEY") == "from-env"
    assert {k: v for k, v in os.environ.items() if k != "BOTH_KEY"} == before


def test_secret_and_secret_values_agree_and_an_empty_variable_never_wins(home, monkeypatch):
    secrets_file(home)
    monkeypatch.setenv("EMPTY_ENV_KEY", "")
    monkeypatch.setenv("BOTH_KEY", "from-env")
    found = config.secret_values(re.compile(r"_KEY$"))
    assert found["EMPTY_ENV_KEY"] == config.secret("EMPTY_ENV_KEY") == "file-wins"
    assert found["BOTH_KEY"] == config.secret("BOTH_KEY") == "from-env"
    assert found["FILE_ONLY_KEY"] == "from-file"


def test_secrets_are_found_in_the_one_home_even_when_only_the_json_file_names_it(
    tmp_path, monkeypatch
):
    other = tmp_path / "other"
    other.mkdir()
    secrets_file(other)
    base = write(tmp_path / "base.json", json.dumps({"home": str(other)}))
    monkeypatch.setattr(config, "CFG", config.load(env={"SPEAKRAIL_CONFIG": str(base)}))
    assert config.secret("FILE_ONLY_KEY") == "from-file"


def test_no_secrets_file_is_fine(home):
    assert config.secret("FILE_ONLY_KEY") == ""


def test_loose_permissions_on_secrets_file_warn_once(home, caplog):
    path = secrets_file(home, 0o644)
    with caplog.at_level(logging.WARNING):
        assert config.secret("FILE_ONLY_KEY") == "from-file"
        assert config.secret("QUOTED_KEY") == "in quotes"
    messages = warnings_of(caplog)
    assert len(messages) == 1 and str(path) in messages[0]


def test_tight_permissions_on_secrets_file_do_not_warn(home, caplog):
    secrets_file(home, 0o600)
    with caplog.at_level(logging.WARNING):
        config.secret("FILE_ONLY_KEY")
    assert not caplog.records


def test_a_line_that_is_not_a_secret_warns_once_naming_file_and_line_never_the_content(
    home, caplog
):
    path = secrets_file(home, text="GOOD_KEY=1\nhunter2 is the password\n\n# fine\nBAD LINE\n")
    with caplog.at_level(logging.WARNING):
        assert config.secret("GOOD_KEY") == "1"
        assert config.secret("GOOD_KEY") == "1"
    messages = warnings_of(caplog)
    assert len(messages) == 2
    assert f"{path}, line 2" in messages[0] and f"{path}, line 5" in messages[1]
    assert not any("hunter2" in m or "BAD LINE" in m for m in messages)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_an_unreadable_secrets_file_warns_once_naming_it(home, caplog):
    path = secrets_file(home, 0o000)
    with caplog.at_level(logging.WARNING):
        assert config.secret("FILE_ONLY_KEY") == ""
        assert config.secret("FILE_ONLY_KEY") == ""
    messages = warnings_of(caplog)
    assert len(messages) == 1 and str(path) in messages[0]


def test_a_secrets_file_that_is_not_utf8_is_an_error_naming_it(home):
    path = home / "secrets.env"
    path.write_bytes(b"KEY=\xff\n")
    path.chmod(0o600)
    with pytest.raises(ValueError, match=re.escape(f"{path}:")):
        config.secret("KEY")


STORES = {
    "plugin_data_dir": "plugin_data",
    "tasks_file": "tasks.json",
}


def test_the_stores_default_to_empty_on_config_and_resolve_under_the_home_in_load(tmp_path):
    defaults = config.Config()
    assert {name: getattr(defaults, name) for name in STORES} == dict.fromkeys(STORES, "")
    loaded = config.load(env={"NOVA_HOME": str(tmp_path)})
    assert {n: getattr(loaded, n) for n in STORES} == {
        n: str(tmp_path / r) for n, r in STORES.items()
    }


def test_the_stores_follow_a_home_set_only_in_the_json_file(tmp_path):
    base = write(tmp_path / "base.json", json.dumps({"home": str(tmp_path / "j")}))
    loaded = config.load(env={"SPEAKRAIL_CONFIG": str(base)})
    assert loaded.plugin_data_dir == str(tmp_path / "j" / "plugin_data")


def test_an_explicit_store_is_kept_as_given_and_an_empty_one_means_under_the_home(tmp_path):
    base = write(tmp_path / "base.json", json.dumps({"plugin_data_dir": "~/mine"}))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    assert config.load(env=env).plugin_data_dir == "~/mine"
    explicit = config.load(env={**env, "SPEAKRAIL_PLUGIN_DATA_DIR": "/elsewhere/r"})
    assert explicit.plugin_data_dir == "/elsewhere/r"
    emptied = config.load(env={**env, "SPEAKRAIL_PLUGIN_DATA_DIR": ""})
    assert emptied.plugin_data_dir == str(tmp_path / "plugin_data")


def test_default_home_is_dot_nova_and_NOVA_HOME_beats_SPEAKRAIL_HOME(tmp_path):
    assert config.Config().home == str(Path.home() / ".nova")
    assert config.load(env={}).home == str(Path.home() / ".nova")
    legacy, new = tmp_path / "legacy", tmp_path / "new"
    assert config.load(env={"SPEAKRAIL_HOME": str(legacy)}).home == str(legacy)
    both = {"SPEAKRAIL_HOME": str(legacy), "NOVA_HOME": str(new)}
    assert config.load(env=both).home == str(new)
    new.mkdir()
    write(new / "nova.toml", '[assistant]\npersona = "from new"\n')
    assert config.load(env=both).persona == "from new"


def plugin_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"NOVA_HOME": str(tmp_path), **extra}


def test_plugin_settings_returns_the_file_entries_and_the_raw_variables(tmp_path):
    write(tmp_path / "nova.toml", "[plugins.demo]\nenabled = false\n[plugins.other]\nlevel = 1\n")
    env = plugin_env(
        tmp_path,
        NOVA_PLUGIN_DEMO_ENABLED="true",
        NOVA_PLUGIN_DEMO_NAMES='["a", "b"]',
        NOVA_PLUGIN_=" ",
        PATH="/bin",
        NOVA_HOME_PLUGIN="x",
    )
    path, entries, variables = config.plugin_settings(env)
    assert path == tmp_path / "nova.toml"
    assert entries == {"demo": {"enabled": False}, "other": {"level": 1}}
    assert list(entries) == ["demo", "other"]
    assert variables == {
        "NOVA_PLUGIN_DEMO_ENABLED": "true",
        "NOVA_PLUGIN_DEMO_NAMES": '["a", "b"]',
        "NOVA_PLUGIN_": " ",
    }


def test_plugin_settings_without_a_file_gives_no_entries(tmp_path):
    env = plugin_env(tmp_path, NOVA_PLUGIN_DEMO_USER="me@example.org")
    assert config.plugin_settings(env) == (None, {}, {"NOVA_PLUGIN_DEMO_USER": "me@example.org"})


def test_plugin_settings_follows_nova_config_and_names_a_missing_file(tmp_path):
    chosen = write(tmp_path / "chosen.toml", "[plugins.demo]\nenabled = true\n")
    path, entries, _ = config.plugin_settings(plugin_env(tmp_path, NOVA_CONFIG=str(chosen)))
    assert (path, entries) == (chosen, {"demo": {"enabled": True}})
    with pytest.raises(ValueError, match="does not exist"):
        config.plugin_settings(plugin_env(tmp_path, NOVA_CONFIG=str(tmp_path / "no.toml")))


def test_plugin_settings_finds_the_file_in_the_home_of_the_json_config(tmp_path):
    home = tmp_path / "elsewhere"
    home.mkdir()
    write(home / "nova.toml", "[plugins.demo]\nenabled = true\n")
    json_config = write(tmp_path / "speakrail.json", json.dumps({"home": str(home)}))
    path, entries, _ = config.plugin_settings({"SPEAKRAIL_CONFIG": str(json_config)})
    assert (path, entries) == (home / "nova.toml", {"demo": {"enabled": True}})


def test_a_plugins_entry_that_is_not_a_table_does_not_stop_config_load(tmp_path):
    write(tmp_path / "nova.toml", "[plugins]\ndemo = 3\n[plugins.fine]\nenabled = true\n")
    env = plugin_env(tmp_path)
    assert config.load(env=env).home == str(tmp_path)
    _, entries, _ = config.plugin_settings(env)
    assert entries == {"demo": 3, "fine": {"enabled": True}}


def test_plugin_data_dir_is_under_the_home(tmp_path):
    loaded = config.load(env=plugin_env(tmp_path))
    assert loaded.plugin_data_dir == str(tmp_path / "plugin_data")
    elsewhere = config.load(env=plugin_env(tmp_path, SPEAKRAIL_PLUGIN_DATA_DIR="/data/p"))
    assert elsewhere.plugin_data_dir == "/data/p"


def test_plugin_dirs_are_the_setting_or_the_clone_then_the_home(tmp_path, monkeypatch):
    from dataclasses import replace

    two = f"{tmp_path / 'a'}{os.pathsep}{tmp_path / 'b'}"
    monkeypatch.setattr(config, "CFG", replace(config.CFG, plugin_dirs=two))
    assert config.plugin_dirs() == [tmp_path / "a", tmp_path / "b"]
    monkeypatch.setattr(config, "CFG", replace(config.CFG, plugin_dirs="", home=str(tmp_path)))
    clone = Path(config.__file__).resolve().parents[3] / "plugins"
    expected = ([clone] if clone.is_dir() else []) + [tmp_path / "plugins"]
    assert config.plugin_dirs() == expected


# ---- settings that moved into a plugin ------------------------------------------------------


def test_moved_variables_notice_names_each_old_variable_still_set_and_never_a_value(tmp_path):
    env = {"HA_URL": "http://ha.invalid:8123", "HA_NOTIFY": "notify.secret-phone", "HOME": "x"}
    line = config.moved_variables_notice(env, str(tmp_path))
    assert line.count("\n") == 0
    assert "HA_URL (now [plugins.home_assistant] url)" in line
    assert "HA_NOTIFY (now [plugins.home_assistant] notify)" in line
    assert "HA_ALLOW" not in line and "ha.invalid" not in line and "secret-phone" not in line


def test_the_old_calendar_settings_are_named_and_a_json_config_with_them_still_loads(tmp_path):
    env = {"ICLOUD_USER": "someone@example.invalid", "ICLOUD_CALENDARS": "Private Cal"}
    line = config.moved_variables_notice(env, str(tmp_path))
    assert "ICLOUD_USER (now [plugins.calendar] user)" in line
    assert "ICLOUD_CALENDARS (now [plugins.calendar] calendars)" in line
    assert "example.invalid" not in line and "Private Cal" not in line
    base = write(tmp_path / "base.json", json.dumps({"icloud_user": "someone@example.invalid"}))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    config.load(env=env)
    assert "icloud_user in the config file" in config.moved_variables_notice(env, str(tmp_path))


def test_moved_variables_notice_is_empty_when_nothing_old_is_left(tmp_path):
    assert config.moved_variables_notice({"HA_URL": "", "HA_TOKEN": "t"}, str(tmp_path)) == ""


def test_moved_variables_notice_mentions_an_old_reminders_file_only_when_it_holds_one(tmp_path):
    (tmp_path / "reminders.json").write_text("[]")
    assert config.moved_variables_notice({}, str(tmp_path)) == ""  # nothing to lose: no nagging
    (tmp_path / "reminders.json").write_text('[{"id": "a", "text": "private words", "due": "x"}]')
    line = config.moved_variables_notice({}, str(tmp_path))
    assert "reminders.json" in line and "plugin's data folder" in line and "private" not in line
    (tmp_path / "reminders.json").write_text("not json")
    assert config.moved_variables_notice({}, str(tmp_path)) == ""


MOVED_KEYS = {
    "ha_url": "http://ha.invalid:8123",
    "ha_allow": "lock",
    "ha_area_floors": "A=b",
    "ha_notify": "notify.x",
    "reminders_file": "~/r.json",
}


def test_a_json_config_with_the_old_keys_still_loads_and_the_notice_names_them(tmp_path):
    base = write(tmp_path / "base.json", json.dumps({**MOVED_KEYS, "wake": "nova"}))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    loaded = config.load(env=env)
    assert loaded.wake == "nova"  # the rest of the file is read as before
    line = config.moved_variables_notice(env, str(tmp_path))
    for key, where in (
        ("ha_url", "[plugins.home_assistant] url"),
        ("ha_allow", "[plugins.home_assistant] allow"),
        ("ha_area_floors", "[plugins.home_assistant] area_floors"),
        ("ha_notify", "[plugins.home_assistant] notify"),
        ("reminders_file", "plugin's data folder"),
    ):
        assert f"{key} (now {where}" in line or f"{key} in the config file" in line, key
    assert line.count("\n") == 0
    assert not any(v in line for v in MOVED_KEYS.values())


def test_a_json_config_with_an_unknown_key_that_never_existed_is_still_refused(tmp_path):
    base = write(tmp_path / "base.json", json.dumps({"ha_urls": "x"}))
    with pytest.raises(ValueError, match="unknown setting"):
        config.load(env={"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)})


def test_the_notice_survives_a_config_file_it_cannot_read(tmp_path):
    base = write(tmp_path / "base.json", "{ not json")
    assert config.moved_variables_notice({"SPEAKRAIL_CONFIG": str(base)}, str(tmp_path)) == ""


def test_an_old_ha_url_does_not_turn_anything_on_and_the_start_up_says_so(monkeypatch, tmp_path):
    monkeypatch.setenv("HA_URL", "http://ha.invalid:8123")
    cfg = config.load(env={"NOVA_HOME": str(tmp_path), "HA_URL": "http://ha.invalid:8123"})
    assert not hasattr(cfg, "ha_url")
    assert "[plugins.home_assistant] url" in config.moved_variables_notice(home=str(tmp_path))


def test_the_notice_says_the_plugin_must_be_switched_on(tmp_path):
    line = config.moved_variables_notice({"HA_URL": "http://ha.invalid:8123"}, str(tmp_path))
    assert "[plugins.home_assistant]" in line and "enabled = true" in line
    assert "ha.invalid" not in line
    assert config.moved_variables_notice({}, str(tmp_path)) == ""


MEMORY_MOVES = {
    "SPEAKRAIL_MEMORY_AUTO": "[plugins.memory] auto",
    "SPEAKRAIL_MEMORY_MAX_CHARS": "[plugins.memory] max_chars",
    "SPEAKRAIL_DIGEST_DAYS": "[plugins.memory] digest_days",
    "SPEAKRAIL_DIGEST_CHARS": "[plugins.memory] digest_chars",
    "SPEAKRAIL_DIGEST_MIN_TURNS": "[plugins.memory] digest_min_turns",
    "SPEAKRAIL_CONTINUITY_MIN": "[plugins.memory] continuity_min",
    "SPEAKRAIL_MEMORY_MODEL": "[plugins.hermes] helper_model",
    "SPEAKRAIL_MEMORY_DB": "the memory plugin's data folder",
    "SPEAKRAIL_MEMORY_FILE": "the memory plugin's data folder",
    "SPEAKRAIL_MEMORY_LOG": "the memory plugin's data folder",
    "SPEAKRAIL_CONTINUITY_FILE": "the memory plugin's data folder",
}


def test_every_old_memory_variable_is_named_with_the_setting_that_replaces_it(tmp_path):
    env = {name: "private-value" for name in MEMORY_MOVES}
    line = config.moved_variables_notice(env, str(tmp_path))
    for name, where in MEMORY_MOVES.items():
        assert f"{name} (now {where})" in line, name
    assert "private-value" not in line and line.count("\n") == 0


def test_the_old_memory_settings_are_fields_no_more_and_no_variable_sets_them(tmp_path):
    names = {n for n in config.Config.__dataclass_fields__}
    gone = {
        "memory_file",
        "memory_log",
        "memory_db",
        "continuity_file",
        "memory_auto",
        "memory_model",
        "memory_max_chars",
        "continuity_min",
        "digest_days",
        "digest_chars",
        "digest_min_turns",
    }
    assert not gone & names and not gone & set(config.ENV)
    loaded = config.load(env={"NOVA_HOME": str(tmp_path), **dict.fromkeys(MEMORY_MOVES, "junk")})
    assert loaded.home == str(tmp_path)  # a variable that moved is ignored, whatever it holds


def test_a_json_config_with_the_old_memory_keys_still_loads_and_the_notice_names_them(tmp_path):
    keys = {
        k: "x"
        for k in ("memory_file", "memory_log", "memory_db", "continuity_file", "memory_model")
    }
    keys |= {
        "memory_auto": True,
        "memory_max_chars": 5,
        "digest_days": 1.0,
        "digest_chars": 5,
        "digest_min_turns": 1,
        "continuity_min": 5.0,
    }
    base = write(tmp_path / "base.json", json.dumps(keys))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    assert config.load(env=env).home == str(tmp_path)
    line = config.moved_variables_notice(env, str(tmp_path))
    for key in keys:
        assert f"{key} in the config file (now " in line, key


def test_a_nova_toml_with_the_old_continuity_key_still_loads_and_the_notice_names_it(tmp_path):
    write(tmp_path / "nova.toml", "[context]\nmax_ctx = 9000\ncontinuity_min = 5.0\n")
    env = {"NOVA_HOME": str(tmp_path)}
    assert config.load(env=env).max_ctx == 9000  # the rest of the file is read as before
    line = config.moved_variables_notice(env, str(tmp_path))
    assert "context.continuity_min in nova.toml (now [plugins.memory] continuity_min)" in line
    assert "5.0" not in line


def test_a_nova_toml_key_that_never_existed_is_still_refused(tmp_path):
    write(tmp_path / "nova.toml", "[context]\ncontinuity_mins = 5.0\n")
    with pytest.raises(ValueError, match="unknown setting context.continuity_mins"):
        config.load(env={"NOVA_HOME": str(tmp_path)})


def test_the_notice_names_each_old_memory_file_still_in_the_home_and_never_reads_it(tmp_path):
    for old in ("memory/nova.db", "nova-memory.md", "logs/memory.jsonl", "last_session.json"):
        (tmp_path / old).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / old).write_text("a private sentence")
    line = config.moved_variables_notice({}, str(tmp_path))
    assert "memory/nova.db in the home folder (stop the assistant, then move it to" in line
    assert "as nova.db, together with nova.db-wal and nova.db-shm)" in line
    for old, new in (
        ("nova-memory.md", "nova-memory.md"),
        ("logs/memory.jsonl", "memory.jsonl"),
        ("last_session.json", "last_session.json"),
    ):
        assert f"{old} in the home folder" in line and f"as {new})" in line
    assert "private" not in line


def test_the_notice_is_empty_with_no_old_memory_file_in_the_home(tmp_path):
    assert config.moved_variables_notice({}, str(tmp_path)) == ""


OLD_IMPROVE_NAMED = (
    "improve/ in the home folder (never read: self-improvement keeps its jobs in the "
    "self_improve plugin's data folder, plugin_data/self_improve/ in the home by default, with "
    "[plugins.self_improve] enabled = true)"
)


def test_old_improve_store_named_not_read(tmp_path):
    """core's old self-improvement folder is named with its new folder; it cannot be listed or
    read here, so naming it reads nothing in it"""
    job = tmp_path / "improve" / "jobs" / "j1"
    job.mkdir(parents=True)
    (job / "issue.json").write_text('{"issue": "a private sentence"}')
    (tmp_path / "improve").chmod(0o000)
    try:
        line = config.moved_variables_notice({}, str(tmp_path))
    finally:
        (tmp_path / "improve").chmod(0o700)
    assert line == (
        f"[config] these old settings are no longer read: {OLD_IMPROVE_NAMED}; "
        "the plugins that took them over need enabled = true"
    )
    (tmp_path / "improve").rename(tmp_path / "elsewhere")
    assert config.moved_variables_notice({}, str(tmp_path)) == ""


PLACES_MOVES = {
    "HOME_ADDRESS": "[plugins.places] home_address",
    "HOME_LAT": "[plugins.places] home_lat",
    "HOME_LON": "[plugins.places] home_lon",
    "TRANSITOUS_URL": "[plugins.places] transitous_url",
    "TRANSIT_WALK_MAX_KM": "[plugins.places] transit_walk_max_km",
}


def test_every_old_places_variable_is_named_with_its_setting_and_never_its_value(tmp_path):
    env = {name: "private-value" for name in PLACES_MOVES}
    line = config.moved_variables_notice(env, str(tmp_path))
    for name, where in PLACES_MOVES.items():
        assert f"{name} (now {where})" in line, name
    assert "private-value" not in line


def test_the_old_places_settings_are_fields_no_more_and_a_json_config_with_them_loads(tmp_path):
    keys = {k.lower(): "x" for k in PLACES_MOVES}
    assert not set(keys) & set(config.Config.__dataclass_fields__)
    assert not set(keys) & set(config.ENV)
    base = write(tmp_path / "base.json", json.dumps(keys))
    env = {"NOVA_HOME": str(tmp_path), "SPEAKRAIL_CONFIG": str(base)}
    assert config.load(env=env).home == str(tmp_path)
    line = config.moved_variables_notice(env, str(tmp_path))
    for key in keys:
        assert f"{key} in the config file (now " in line, key


def test_the_notice_names_each_old_places_file_in_the_home_and_never_reads_it(tmp_path):
    (tmp_path / "google-quota.json").write_text('{"month": "2026-11", "counts": {"x": 417}}')
    (tmp_path / "geo-cache.json").write_text('{"home:abc": [40.01234, -100.05678]}')
    line = config.moved_variables_notice({}, str(tmp_path))
    for old in ("google-quota.json", "geo-cache.json"):
        assert f"{old} in the home folder (move it into the places plugin's data folder" in line
    assert "this month's count of Google requests: a counter not moved restarts at zero" in line
    assert "417" not in line and "40.01234" not in line and "2026-11" not in line
