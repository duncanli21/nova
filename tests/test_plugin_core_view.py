"""`ctx.core`: a read-only view of core's paths for plugins."""

import dataclasses
import sys
from pathlib import Path

import pytest
from speakrail import config
from speakrail.harness import persona
from speakrail.plugin_api import AppContext, CoreView, Plugin
from speakrail.plugin_api.commands import CommandContext
from speakrail.plugin_api.testing import FakeCommandContext, FakeContext, fake_core
from speakrail.plugins import runtime
from speakrail.plugins.commands import command_context
from speakrail.plugins.registry import Loaded, Manifest


def protocol_members(protocol) -> set[str]:
    declared = {n for n in vars(protocol) if not n.startswith("_")}
    return declared | set(protocol.__annotations__)


def loaded():
    manifest = Manifest(
        name="viewer",
        description="d",
        version="1",
        contacts=(),
        hosted_model=False,
        secrets=(),
        python_requires=(),
        defaults={},
        folder=Path("viewer"),
    )
    return Loaded(manifest=manifest, plugin=Plugin(), config={})


def settings(cfg, tmp_path, **changes):
    return cfg(
        home=str(tmp_path / "home"),
        persona_dir=str(tmp_path / "personas"),
        tokenizer_dir=str(tmp_path / "tok"),
        sessions_dir=str(tmp_path / "sessions"),
        **changes,
    )


def test_core_view_fields_follow_config(cfg, tmp_path):
    settings(cfg, tmp_path)
    core = runtime.app_context(loaded()).core
    # parse_persona has its own test.
    assert dataclasses.replace(core, parse_persona=None) == CoreView(
        persona_dir=tmp_path / "personas",
        sessions_dir=tmp_path / "sessions",
        tokenizer_dir=tmp_path / "tok",
        server_log=tmp_path / "home" / "logs" / "harness.log",
        python=sys.executable,
        repo_root=Path(config.__file__).resolve().parents[3],
        parse_persona=None,
        service_unit="",
    )
    assert (core.repo_root / "plugins").is_dir()
    cfg(sessions_dir="")
    assert runtime.app_context(loaded()).core.sessions_dir is None


def test_core_view_names_the_service_unit_live_runs_as(cfg, tmp_path):
    """novactl's nova.service sets NOVA_SERVICE_UNIT; a plugin's child that must outlive a stop
    of the service learns from it that it needs a cgroup of its own"""
    loaded_cfg = config.load({"NOVA_HOME": str(tmp_path), "NOVA_SERVICE_UNIT": "nova.service"})
    assert loaded_cfg.service_unit == "nova.service"
    assert config.load({"NOVA_HOME": str(tmp_path)}).service_unit == ""
    settings(cfg, tmp_path, service_unit="nova.service")
    assert runtime.app_context(loaded()).core.service_unit == "nova.service"


def test_core_view_expands_a_leading_tilde(cfg, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    cfg(
        home="~/nova",
        persona_dir="~/personas",
        tokenizer_dir="~/tok",
        sessions_dir="~/sessions",
    )
    core = runtime.app_context(loaded()).core
    assert core.persona_dir == tmp_path / "personas"
    assert core.tokenizer_dir == tmp_path / "tok"
    assert core.sessions_dir == tmp_path / "sessions"
    assert core.server_log == tmp_path / "nova" / "logs" / "harness.log"


def test_core_view_is_frozen_and_built_fresh(cfg, tmp_path):
    settings(cfg, tmp_path)
    ctx = runtime.app_context(loaded())
    core = ctx.core
    with pytest.raises(dataclasses.FrozenInstanceError):
        core.python = "x"
    cfg(persona_dir=str(tmp_path / "other"))
    assert ctx.core.persona_dir == tmp_path / "other"
    assert core.persona_dir == tmp_path / "personas"
    assert {f.name for f in dataclasses.fields(CoreView)} == {
        "persona_dir",
        "sessions_dir",
        "tokenizer_dir",
        "server_log",
        "python",
        "repo_root",
        "parse_persona",
        "service_unit",
    }


def test_command_context_has_core(cfg, tmp_path):
    settings(cfg, tmp_path)
    ctx = command_context(loaded())
    assert ctx.core.server_log == tmp_path / "home" / "logs" / "harness.log"
    assert "core" in protocol_members(CommandContext)
    assert "core" in protocol_members(AppContext)


def test_parse_persona_is_cores(cfg, tmp_path):
    settings(cfg, tmp_path)
    text = "# Name\nbody\n"
    assert runtime.app_context(loaded()).core.parse_persona(text) == persona.parse(text)


def test_fake_contexts_have_a_core(tmp_path):
    core = fake_core(tmp_path)
    assert core.sessions_dir == tmp_path / "sessions"
    assert core.parse_persona("as is") == "as is"
    assert core.python == sys.executable
    for path in (core.persona_dir, core.tokenizer_dir, core.server_log, core.repo_root):
        assert tmp_path in (path, *path.parents)
    assert FakeContext().core.parse_persona("x") == "x"
    assert FakeCommandContext().core.parse_persona("x") == "x"
    assert FakeContext(core=core).core is core
    assert FakeCommandContext(core=core).core is core
    other = FakeContext().core
    assert other.persona_dir != core.persona_dir
