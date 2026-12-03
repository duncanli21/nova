"""leaks: the scanner that keeps secrets and private addresses out of text (no network)."""

import dataclasses

import pytest
from speakrail import config, leaks


@pytest.fixture
def leak_env(tmp_path):
    """the self-improvement `env` fixture without its paths, which the scanner never reads"""
    return tmp_path


def test_gate_refuses_env_value_in_diff(leak_env, monkeypatch):
    monkeypatch.setenv("SOME_API_TOKEN", "supersecretvalue123")
    assert leaks.find("+key = 'supersecretvalue123'\n", diff=True)
    assert not leaks.find(
        "+x = 'ok'\n-old = 'supersecretvalue123'\n", diff=True
    )  # removed lines don't count


def _plugin_toml(tmp_path, monkeypatch, body, secrets=""):
    (tmp_path / "nova.toml").write_text(body)
    (tmp_path / "secrets.env").write_text(secrets)
    (tmp_path / "secrets.env").chmod(0o600)
    monkeypatch.setenv("NOVA_HOME", str(tmp_path))
    monkeypatch.setattr(config, "CFG", dataclasses.replace(config.CFG, home=str(tmp_path)))


def test_gate_refuses_the_host_of_a_url_in_any_plugin_table(leak_env, monkeypatch):
    _plugin_toml(
        leak_env,
        monkeypatch,
        '[plugins.anything]\nenabled = true\nurl = "http://myhouse.example:8123"\n',
    )
    assert leaks.find("+host = 'myhouse.example'\n", diff=True)
    assert leaks.find("+see http://myhouse.example:8123/api\n", diff=True)
    assert not leaks.find("+host = 'elsewhere.example'\n", diff=True)
    assert not any(
        "myhouse" in h for h in leaks.find("+host = 'myhouse.example'\n", diff=True)
    )  # the reason never repeats it


def test_gate_looks_at_urls_in_lists_and_ignores_other_values(leak_env, monkeypatch):
    _plugin_toml(
        leak_env,
        monkeypatch,
        '[plugins.a]\nhosts = ["https://one.example/x", "plain words here"]\n'
        'n = 8\nname = "gardenhost"\n',
    )
    assert leaks.find("+u = 'one.example'\n", diff=True)
    assert not leaks.find("+u = 'gardenhost plain words here'\n", diff=True)


def test_gate_refuses_the_value_of_any_secret_in_the_home_secrets_file(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, "", "CUSTOM_THING=valueofsomething123\n")
    assert leaks.find("+x = 'valueofsomething123'\n", diff=True)
    assert not leaks.find("+x = 'short'\n", diff=True)


def test_gate_ignores_a_loopback_host_in_a_plugin_table(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, '[plugins.a]\nurl = "http://localhost:8123"\n')
    assert not leaks.find("+x = 'localhost'\n", diff=True)


# (what a plugin setting holds, text added by a diff, whether the guard must refuse it)
GUARD_CASES = [
    ("http://ha.lan:8123", "+ping ha.lan\n", True),
    ("http://ha.lan:8123", "+see HA.LAN/x\n", True),
    ("http://ha.lan:8123", "+ha.lan.\n", True),
    ("http://ha.lan:8123", "+xha.lan and my-ha.lan\n", False),
    ("http://ha.lan:8123", "+ha.lanx\n", False),
    ("fd00::1", "+host fd00::1\n", True),
    ("fd00::1", "+host fd00::12\n", False),
    ("http://[fd00::2]:8123/", "+at fd00::2 now\n", True),
    ("https://MyHouse.Example/", "+myhouse.example\n", True),
    ("noscheme.example:8123", "+noscheme.example\n", True),
    ("noscheme.example:8123", "+noscheme.examples\n", False),
    ("http://user:hunter2pw@h.example/", "+password is hunter2pw\n", True),
    ("http://user:hunter2pw@h.example/", "+h.example\n", True),
    ("http://user:hunter2pw@h.example/", "+user:hunter2p\n", False),
    ("http://ha:8123", "+ha\n", False),  # a host under 4 characters is not guarded
    ("http://homeassistant:8123", "+homeassistant\n", True),
    ("http://homeassistant:8123", "+http://homeassistant:8123\n", True),
    ("http://homeassistant:8123", "+homeassistants and my-homeassistant-notes\n", False),
    ("1.5", "+1.5\n", False),  # a number is not a host
    ("Europe/London", "+Europe/London\n", False),
    ("plain words", "+plain words\n", False),
]


@pytest.mark.parametrize(("value", "added", "refused"), GUARD_CASES)
def test_gate_matches_plugin_hosts_as_whole_tokens(leak_env, monkeypatch, value, added, refused):
    _plugin_toml(leak_env, monkeypatch, f'[plugins.anything]\nsetting = "{value}"\n')
    hits = leaks.find(added, diff=True)
    assert bool(hits) is refused
    assert not any(
        value.split("@")[-1].strip("/") in h for h in hits
    )  # the reason never repeats it


# (key of the setting, its value, text added by a diff, whether the guard must refuse it): a value
# without a scheme is a host only as an IP address, with a port, or under a key that says host
KEY_CASES = [
    ("model", "notes.md", "+notes.md\n", False),
    ("file", "README.md", "+README.md and readme.md\n", False),
    ("model", "v1.2.3", "+v1.2.3\n", False),
    ("model", "gpt-4.1", "+gpt-4.1\n", False),
    ("host", "ha.lan", "+ha.lan\n", True),
    ("server_name", "MyHouse.Example", "+MYHOUSE.EXAMPLE\n", True),
    ("endpoint", "homeassistant", "+homeassistant\n", True),
    ("model", "ha.lan", "+ha.lan\n", False),
    ("file", "noscheme.example:8123", "+noscheme.example\n", True),
    ("anything", "203.0.113.58", "+at 203.0.113.58\n", True),
    ("anything", "fd00::1", "+fd00::1\n", True),
    (
        "url",
        "http://ha.lan./x",
        "+ha.lan\n",
        True,
    ),  # one trailing dot of the host is not part of it
    ("host", "ha.lan.", "+ha.lan\n", True),
    ("url", "http://b\u00fccher.example/", "+b\u00fccher.example\n", True),
    (
        "url",
        "http://b\u00fccher.example/",
        "+xn--bcher-kva.example\n",
        True,
    ),  # its punycode form too
    ("url", "http://b\u00fccher.example/", "+bucher.example\n", False),
    # name:digits is a host only when the name has a dot or is an IP address
    ("model", "gpt-4:32", "+gpt-4 and gpt-4:32\n", False),
    ("model", "homeassistant:8123", "+homeassistant\n", False),
    ("host", "homeassistant:8123", "+homeassistant\n", True),
    ("model", "ha.lan:8123", "+ha.lan\n", True),
    ("model", "[fd00::1]:80", "+fd00::1\n", True),
    ("model", "[fd00::1]", "+fd00::1\n", True),
    ("model", "[not-an-ip]:80", "+not-an-ip\n", False),
    ("model", "12:30", "+12:30\n", False),
    # A key is matched by substring because real keys are `hostname`, `baseurl`, `webserver`; so
    # `ghost`, `curly` and `observer` count too: a false positive costs one refused diff,
    # a miss a leak.
    ("hostname", "ha.lan", "+ha.lan\n", True),
    ("baseurl", "ha.lan", "+ha.lan\n", True),
    ("webserver", "ha.lan", "+ha.lan\n", True),
    ("ghost", "ha.lan", "+ha.lan\n", True),
    ("curly", "ha.lan", "+ha.lan\n", True),
    ("observer", "ha.lan", "+ha.lan\n", True),
]


@pytest.mark.parametrize(("key", "value", "added", "refused"), KEY_CASES)
def test_gate_takes_a_schemeless_value_for_a_host_only_by_its_form_or_key(
    leak_env, monkeypatch, key, value, added, refused
):
    _plugin_toml(leak_env, monkeypatch, f'[plugins.anything]\n{key} = "{value}"\n')
    assert bool(leaks.find(added, diff=True)) is refused


def test_gate_takes_the_key_of_the_nearest_table_and_of_an_environment_variable(
    leak_env, monkeypatch
):
    _plugin_toml(leak_env, monkeypatch, '[plugins.a.deep]\nhost = "nested.lan"\nnote = "keep.md"\n')
    monkeypatch.setenv("NOVA_PLUGIN_A_SERVERS", '["envhost.lan"]')
    monkeypatch.setenv("NOVA_PLUGIN_A_NOTE", "other.md")
    assert leaks.find("+nested.lan\n", diff=True) and leaks.find("+envhost.lan\n", diff=True)
    assert not leaks.find("+keep.md other.md\n", diff=True)


def test_gate_skips_quietly_a_host_that_cannot_be_encoded(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, '[plugins.a]\nhost = "' + "\u00fc" * 70 + '.example"\n')
    assert not leaks.find("+nothing here\n", diff=True)


def test_gate_covers_nested_tables_and_environment_overrides(leak_env, monkeypatch):
    _plugin_toml(
        leak_env, monkeypatch, '[plugins.a]\n[plugins.a.deep]\nurl = "http://nested.example"\n'
    )
    monkeypatch.setenv("NOVA_PLUGIN_A_URL", "http://envhost.example:8123")
    monkeypatch.setenv(
        "NOVA_PLUGIN_A_URLS", '["http://listenv.example", {"host": "inner.example"}]'
    )
    for text in ("nested.example", "envhost.example", "listenv.example", "inner.example"):
        assert leaks.find(f"+{text}\n", diff=True), text
    assert not leaks.find("+unrelated.example\n", diff=True)


def test_gate_ignores_an_environment_override_that_is_not_text_or_json(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, "")
    monkeypatch.setenv("NOVA_PLUGIN_A_COUNT", "[not json")
    monkeypatch.setenv("NOVA_PLUGIN_A_ON", "true")
    assert not leaks.find("+true and [not json\n", diff=True)


def test_gate_guards_the_address_in_a_moved_variable_before_the_plugin_is_switched_on(
    leak_env, monkeypatch
):
    _plugin_toml(leak_env, monkeypatch, "")
    monkeypatch.setenv("HA_URL", "http://user:hunter2pw@oldhouse.example:8123/")
    assert leaks.find("+curl oldhouse.example:8123\n", diff=True)
    assert leaks.find("+password hunter2pw\n", diff=True)
    assert leaks.find("+http://user:hunter2pw@oldhouse.example:8123/\n", diff=True)
    assert not leaks.find("+nothing to see\n", diff=True)
    assert not any(
        "oldhouse" in h or "hunter2pw" in h for h in leaks.find("+oldhouse.example\n", diff=True)
    )


def test_gate_guards_a_moved_key_still_in_the_json_config(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, "")
    (leak_env / "base.json").write_text(
        '{"ha_url": "https://keyhouse.example/", "memory_auto": true}'
    )
    monkeypatch.setenv("SPEAKRAIL_CONFIG", str(leak_env / "base.json"))
    assert leaks.find("+keyhouse.example\n", diff=True)
    assert not leaks.find("+memory_auto true\n", diff=True)


def test_gate_ignores_moved_settings_that_are_not_addresses(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, "")
    monkeypatch.setenv("HA_ALLOW", "lock,cover")
    monkeypatch.setenv("HA_NOTIFY", "notify.mobile_app_phone")
    monkeypatch.setenv("SPEAKRAIL_REMINDERS", "~/r.json")
    assert not leaks.find("+lock cover notify.mobile_app_phone r.json\n", diff=True)


def test_core_names_no_plugin_in_the_guard():
    import inspect

    assert "home_assistant" not in inspect.getsource(leaks) and "HA_" not in inspect.getsource(
        leaks
    )


# Built from parts so that this file's own text holds no secret shape for the commit hook.
DIFF = (
    "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1,3 +1,3 @@\n"
    " ctx = 'sk-" + "a" * 24 + "'\n"
    "-old = 'ghp_" + "b" * 24 + "'\n"
    "+new = 'AKIA" + "C" * 16 + "'\n"
    "+at 192.0.2.7\n"
)
AKIA_REASON = r"matches secret/address pattern '\\bAKIA[0-9A-Z]{16}\\b'"
IPV4_REASON = r"matches secret/address pattern '\\b(?!127\\.0\\.0\\.1\\b|0\\.0\\.0\\.0'"


def test_find_scans_every_line_without_diff(leak_env, monkeypatch):
    monkeypatch.setenv("SOME_API_TOKEN", "supersecretvalue123")
    assert leaks.find("first line\nkey = 'supersecretvalue123'\n") == [
        "contains the value of $SOME_API_TOKEN"
    ]
    assert leaks.find("-old = 'supersecretvalue123'\n") == ["contains the value of $SOME_API_TOKEN"]
    assert leaks.find("key = 'supersecretvalue123'\n", diff=True) == []
    assert leaks.find(DIFF) == [
        r"matches secret/address pattern '\\bsk-[A-Za-z0-9_\\-]{20,}'",
        r"matches secret/address pattern '\\bgh[pousr]_[A-Za-z0-9]{20,}'",
        AKIA_REASON,
        IPV4_REASON,
    ]


def test_find_in_diff_mode_equals_the_old_scanner(leak_env, monkeypatch):
    """the context and removed lines of a diff, and its file headers, do not count"""
    monkeypatch.setenv("SOME_API_TOKEN", "supersecretvalue123")
    assert leaks.find(DIFF, diff=True) == [AKIA_REASON, IPV4_REASON]
    assert leaks.find(DIFF + "-gone = 'supersecretvalue123'\n", diff=True) == [
        AKIA_REASON,
        IPV4_REASON,
    ]
    assert leaks.find("+++ b/supersecretvalue123\n", diff=True) == []
    assert leaks.find("+ok\n++key = 'supersecretvalue123'\n", diff=True) == [
        "contains the value of $SOME_API_TOKEN"
    ]


def test_reasons_never_carry_the_value(leak_env, monkeypatch):
    _plugin_toml(
        leak_env,
        monkeypatch,
        '[plugins.demo]\nurl = "https://user:pwsentinel1234@hostsentinel.example/x"\n',
        "DEMO_TOKEN=secretsentinel5678\n",
    )
    text = "see https://user:pwsentinel1234@hostsentinel.example/x and secretsentinel5678\n"
    hits = leaks.find(text)
    assert hits == [
        "contains the value of $DEMO_TOKEN",
        "contains the value of plugins.demo.0",
        "contains the value of plugins.demo.0.password",
        "contains the value of DEMO_TOKEN",
        "contains the host of plugins.demo.0",
    ]
    for sentinel in ("pwsentinel1234", "hostsentinel", "secretsentinel5678", "https://"):
        assert not any(sentinel in h for h in hits), sentinel


def test_host_is_matched_whole_word_case_insensitive_and_idna(leak_env, monkeypatch):
    _plugin_toml(
        leak_env,
        monkeypatch,
        '[plugins.demo]\nurl = "http://B\u00fccher.Example:8123/"\nhost = "ha.lan"\n',
    )
    assert leaks.find("at B\u00dcCHER.EXAMPLE\n") == ["contains the host of plugins.demo.0"]
    assert leaks.find("XN--BCHER-KVA.EXAMPLE\n") == ["contains the host of plugins.demo.0.idna"]
    assert leaks.find("see HA.LAN now\n") == ["contains the host of plugins.demo.1"]
    assert leaks.find("Ha.Lan.\n") == ["contains the host of plugins.demo.1"]
    for text in ("xb\u00fccher.example", "my-ha.lan", "ha.lanx", "bucher.example"):
        assert leaks.find(text + "\n") == [], text


# (a fake sample of one shape, built from parts like DIFF above; a piece of that shape's reason)
SHAPE_SAMPLES = [
    ("eyJ" + "a" * 12, "eyJ"),
    ("sk-" + "b" * 22, "bsk-"),
    ("ghp_" + "c" * 22, "gh[pousr]_"),
    ("github_pat_" + "d" * 22, "github_pat_"),
    ("Bearer " + "e" * 26, "bearer"),
    ("-----BEGIN " + "RSA PRIVATE KEY-----", "PRIVATE KEY"),
    ("AKIA" + "F" * 16, "AKIA"),
    ("api_key = '" + "g" * 14 + "'", "(token|secret"),
    ("192.0.2.7", "127"),
]


def test_every_secret_shape_has_a_sample():
    assert len(SHAPE_SAMPLES) == len(leaks.SECRET_RES)


@pytest.mark.parametrize(("sample", "piece"), SHAPE_SAMPLES, ids=[p for _, p in SHAPE_SAMPLES])
def test_every_secret_shape_is_found(leak_env, sample, piece):
    [reason] = leaks.find(f"x = {sample}\n")
    assert reason.startswith("matches secret/address pattern '") and piece in reason


def test_a_host_counts_from_four_characters(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, '[plugins.demo]\nhost = "wxyz"\n')
    assert leaks.find("ping wxyz\n") == ["contains the host of plugins.demo.0"]
    _plugin_toml(leak_env, monkeypatch, '[plugins.demo]\nhost = "wxy"\n')
    assert leaks.find("ping wxy\n") == []


def test_a_named_secret_counts_from_eight_characters(leak_env, monkeypatch):
    monkeypatch.setenv("DEMO_API_TOKEN", "qwertyui")
    assert leaks.find("k = qwertyui\n") == ["contains the value of $DEMO_API_TOKEN"]
    monkeypatch.setenv("DEMO_API_TOKEN", "qwertyu")
    assert leaks.find("k = qwertyu\n") == []


def test_a_secrets_file_value_counts_from_eight_characters(leak_env, monkeypatch):
    _plugin_toml(leak_env, monkeypatch, "", "DEMO_THING=zxcvbnma\n")
    assert leaks.find("k = zxcvbnma\n") == ["contains the value of DEMO_THING"]
    _plugin_toml(leak_env, monkeypatch, "", "DEMO_THING=zxcvbnm\n")
    assert leaks.find("k = zxcvbnm\n") == []


def test_plugin_api_find_reads_only_added_lines_of_a_diff(leak_env, monkeypatch):
    from speakrail.plugin_api import leaks as api_leaks

    monkeypatch.setenv("SOME_API_TOKEN", "supersecretvalue123")
    removed_only = (
        "--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old = 'supersecretvalue123'\n+new = 'ok'\n"
    )
    assert api_leaks.find(removed_only, diff=True) == []
    assert api_leaks.find(removed_only) == ["contains the value of $SOME_API_TOKEN"]
