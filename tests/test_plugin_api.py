import ast
import asyncio
import datetime
import zoneinfo
from pathlib import Path

import pytest
from speakrail import plugin_api
from speakrail.harness.tools import CAT
from speakrail.plugin_api import (
    EVENTS,
    NOTICE_MAX_CHARS,
    AppContext,
    Plugin,
    PluginError,
    ToolContext,
    filter_args,
)
from speakrail.plugin_api.testing import FakeContext, call_action, call_tool

API_DIR = Path(plugin_api.__file__).parent
SPEC = {"description": "d"}


def test_tool_registers_with_spec_and_flags():
    plugin = Plugin()

    async def t(ctx):
        return {}

    returned = plugin.tool("t", {"description": "d"}, stateful=True, timeout_s=2.0)(t)
    tool = plugin.tools["t"]
    assert returned is t
    assert (tool.name, tool.spec, tool.fn) == ("t", {"description": "d"}, t)
    assert tool.stateful is True
    assert tool.timeout_s == 2.0


def test_duplicate_tool_name_is_an_error():
    plugin = Plugin()

    async def t(ctx):
        return {}

    plugin.tool("t", SPEC)(t)
    with pytest.raises(PluginError, match="tool 't' is registered twice"):
        plugin.tool("t", SPEC)(t)


def test_unknown_event_is_an_error():
    with pytest.raises(PluginError) as err:
        Plugin().on("server_strat")
    assert "server_strat" in str(err.value)
    assert all(event in str(err.value) for event in EVENTS)


def test_duplicate_slot_is_an_error():
    plugin = Plugin()
    plugin.provides("search")(lambda ctx: object())
    with pytest.raises(PluginError, match="slot 'search' is provided twice"):
        plugin.provides("search")(lambda ctx: object())


def test_tool_must_be_async():
    with pytest.raises(PluginError, match="async"):
        Plugin().tool("t", SPEC)(lambda ctx: {})


def test_events_keep_registration_order():
    plugin = Plugin()

    @plugin.on("session_end")
    def first(ctx, transcript): ...

    @plugin.on("session_end")
    def second(ctx, transcript): ...

    assert plugin.events["session_end"] == [first, second]


def test_prompt_fact_and_check_are_recorded():
    plugin = Plugin()

    @plugin.prompt_fact
    def fact(ctx):
        return "x"

    @plugin.check
    def ready(ctx):
        return None

    assert plugin.prompt_facts == [fact]
    assert plugin.checks == [ready]


def test_on_returns_the_function_unchanged():
    plugin = Plugin()

    async def handler(ctx): ...

    assert plugin.on("server_start")(handler) is handler
    assert plugin.events["server_start"] == [handler]


def test_on_accepts_sync_and_async_handlers():
    plugin = Plugin()

    @plugin.on("session_start")
    def sync(ctx): ...

    @plugin.on("session_start")
    async def asynchronous(ctx): ...

    assert plugin.events["session_start"] == [sync, asynchronous]


def test_same_function_twice_on_one_event_is_an_error():
    plugin = Plugin()

    def handler(ctx, transcript=None): ...

    plugin.on("session_end")(handler)
    with pytest.raises(PluginError, match="handler.*session_end"):
        plugin.on("session_end")(handler)
    plugin.on("session_start")(handler)


def test_failed_registration_leaves_nothing_registered():
    plugin = Plugin()
    for register in (
        lambda: plugin.tool("t", SPEC)(lambda ctx: {}),
        lambda: plugin.tool("t", {})(_noop),
        lambda: plugin.on("nope"),
        lambda: plugin.prompt_fact(_noop),
        lambda: plugin.check(_noop),
    ):
        with pytest.raises(PluginError):
            register()
    plugin.provides("s")(lambda ctx: 1)
    with pytest.raises(PluginError):
        plugin.provides("s")(lambda ctx: 2)
    assert plugin.tools == {}
    assert plugin.events == {}
    assert plugin.prompt_facts == []
    assert plugin.checks == []
    assert [f(None) for f in plugin.providers.values()] == [1]


async def _noop(ctx=None): ...


def test_tool_spec_is_a_read_only_copy():
    plugin = Plugin()
    spec = {"description": "d", "args": {"a": "string"}}

    @plugin.tool("t", spec)
    async def t(ctx, a): ...

    spec["description"] = "changed"
    spec["args"]["b"] = "string"
    stored = plugin.tools["t"].spec
    assert stored["description"] == "d"
    assert "b" not in stored["args"]
    with pytest.raises(TypeError):
        stored["description"] = "x"


@pytest.mark.parametrize("spec", [{}, {"description": ""}, {"description": 3}, {"args": {}}])
def test_tool_spec_needs_a_description(spec):
    with pytest.raises(PluginError, match="description"):
        Plugin().tool("t", spec)(_noop)


def test_tool_spec_args_need_string_names():
    with pytest.raises(PluginError, match="args"):
        Plugin().tool("t", {"description": "d", "args": {1: "string"}})(_noop)


def test_tool_must_accept_every_declared_argument():
    plugin = Plugin()

    async def narrow(ctx, a): ...

    with pytest.raises(PluginError, match="argument 'b'"):
        plugin.tool("t", {"description": "d", "args": {"a": "string", "b?": "string"}})(narrow)
    schema = {"type": "object", "properties": {"q": {"type": "string"}}}
    with pytest.raises(PluginError, match="argument 'q'"):
        plugin.tool("t", {"description": "d", "parameters": schema})(_noop)
    assert plugin.tools == {}


def test_tool_with_var_keyword_accepts_any_declared_argument():
    plugin = Plugin()

    @plugin.tool("t", {"description": "d", "args": {"a": "string"}})
    async def t(ctx, **kwargs): ...

    assert "t" in plugin.tools


def test_tool_needs_the_context_parameter():
    async def none(): ...

    with pytest.raises(PluginError, match="context"):
        Plugin().tool("t", SPEC)(none)


@pytest.mark.parametrize("register", ["prompt_fact", "check"])
def test_sync_only_registrations_reject_coroutines(register):
    async def fn(ctx=None): ...

    with pytest.raises(PluginError, match="sync"):
        getattr(Plugin(), register)(fn)


def test_fake_context_only_returns_listed_secrets():
    ctx = FakeContext(secrets={"KEY": "v"})
    assert ctx.secret("KEY") == "v"
    assert ctx.secret("OTHER") == ""


def test_fake_context_records_say_later():
    ctx = FakeContext()
    assert asyncio.run(ctx.say_later("timer", {"a": 1})) == 0
    ctx.say_later_result = 2
    assert asyncio.run(ctx.say_later("timer", {"a": 2})) == 2
    assert ctx.said == [("timer", {"a": 1}), ("timer", {"a": 2})]


def test_fake_context_records_each_notice_apart_from_the_result():
    ctx = FakeContext()
    asyncio.run(ctx.say_later("timer", {"a": 1}, notice="⏰ tea timer"))
    asyncio.run(ctx.say_later("timer", {"a": 2}))
    asyncio.run(ctx.say_later("timer", {"a": 3}, notice="x" * 500))
    assert ctx.said == [("timer", {"a": 1}), ("timer", {"a": 2}), ("timer", {"a": 3})]
    assert ctx.notices == ["⏰ tea timer", "x" * NOTICE_MAX_CHARS]


def test_fake_context_data_dir_must_be_given(tmp_path):
    with pytest.raises(RuntimeError, match="data_dir=tmp_path"):
        FakeContext().data_dir  # noqa: B018
    assert FakeContext(data_dir=tmp_path).data_dir == tmp_path


def test_fake_context_config_is_read_only():
    ctx = FakeContext(config={"a": 1})
    assert ctx.config["a"] == 1
    with pytest.raises(TypeError):
        ctx.config["a"] = 2


def test_fake_context_has_every_tool_context_member(tmp_path):
    members = set()
    for proto in (ToolContext, AppContext):
        members |= set(vars(proto).get("__annotations__", {}))
        members |= {n for n, v in vars(proto).items() if callable(v) and not n.startswith("_")}
    assert {"name", "config", "data_dir", "home", "log", "http", "utterance", "state"} <= members
    assert {"secret", "slot", "say_later"} <= members
    assert members <= set(dir(FakeContext(data_dir=tmp_path)))


def test_fake_context_slots():
    assert FakeContext(slots={"s": 1}).slot("s") == 1
    assert FakeContext().slot("s") is None


def test_filter_args_shorthand_strips_optional_marker():
    spec = {"args": {"date?": "string", "days": "integer"}}
    assert filter_args(spec, {"date": "d", "days": 2, "old": 1}) == {"date": "d", "days": 2}


def test_filter_args_json_schema():
    spec = {"parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}
    assert filter_args(spec, {"q": "x", "old": 1}) == {"q": "x"}


def test_filter_args_parameters_win_over_args():
    spec = {
        "args": {"old": "string"},
        "parameters": {"type": "object", "properties": {"new": {"type": "string"}}},
    }
    assert filter_args(spec, {"old": 1, "new": 2}) == {"new": 2}


@pytest.mark.parametrize(
    "spec",
    [{"args": "x"}, {"args": ["a"]}, {"parameters": "x"}, {"parameters": {"properties": 3}}],
)
def test_filter_args_ignores_malformed_declarations(spec):
    assert filter_args(spec, {"a": 1}) == {}


def test_filter_args_on_a_real_catalog_spec():
    assert filter_args(CAT["todo_add"], {"list": "l", "stale": 1}) == {"list": "l"}


def test_filter_args_without_declared_args_drops_everything():
    assert filter_args({"description": "d"}, {"old": 1}) == {}


def test_call_tool_drops_unknown_arguments():
    plugin = Plugin()

    @plugin.tool("t", {"description": "d", "args": {"a?": "string"}})
    async def t(ctx, a=""):
        return {"a": a}

    result = asyncio.run(call_tool(plugin, "t", FakeContext(), a="x", stale=1))
    assert result == {"a": "x"}


# The helpers that need core import it inside the function: file -> [(functions, their import)].
LATE_IMPORTS = {
    "__init__.py": [({"child_env"}, ("speakrail", 0, ["config"]))],
    "testing.py": [
        ({"load_plugin", "for_plugin", "_owner"}, ("speakrail", 0, ["plugins"])),
        ({"home_timezone"}, ("speakrail.harness", 0, ["when"])),
        ({"agent_jobs"}, ("speakrail.harness.handoff_jobs", 0, ["agent_job"])),
        ({"core_secret_names"}, ("speakrail", 0, ["config"])),
        ({"given_to_model"}, ("speakrail.plugins.result", 0, ["usable_answer"])),
    ],
    "leaks.py": [({"find"}, ("speakrail", 0, ["leaks"]))],
    "when.py": [
        (
            {"parse_due", "names_a_day", "say_due", "say_due_str", "home_tz", "now"},
            ("speakrail.harness", 0, ["when"]),
        )
    ],
}


def test_plugin_api_imports_no_core_internals():
    for path in API_DIR.glob("*.py"):
        tree = ast.parse(path.read_text())
        # No module-level import of core may exist, and nothing outside the named functions may
        # import it at all.
        late = {}
        for names, allowed in LATE_IMPORTS.get(path.name, []):
            for fn in ast.walk(tree):
                if isinstance(fn, ast.FunctionDef) and fn.name in names:
                    late |= {id(n): allowed for n in ast.walk(fn)}
        for node in ast.walk(tree):
            if id(node) in late and isinstance(node, ast.ImportFrom):
                assert (node.module, node.level, [a.name for a in node.names]) == late[id(node)], (
                    path.name,
                    node.module,
                )
                continue
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level < 2, (path.name, "relative import leaves plugin_api")
                names = [node.module or ""] if node.level == 0 else []
            for name in names:
                if name.split(".")[0] == "speakrail":
                    assert name.startswith("speakrail.plugin_api"), (path.name, name)


def test_call_tool_unknown_name_is_a_lookup_error():
    with pytest.raises(LookupError, match="nope"):
        asyncio.run(call_tool(Plugin(), "nope", FakeContext()))


def test_plugin_collections_are_not_constructor_arguments():
    with pytest.raises(TypeError):
        Plugin(tools={})
    assert Plugin() != Plugin()


@pytest.mark.parametrize(
    ("register", "fn"),
    [
        (lambda p: p.on("server_start"), lambda: None),
        (lambda p: p.on("session_start"), lambda ctx, extra: None),
        (lambda p: p.on("session_end"), lambda ctx: None),
        (lambda p: p.prompt_fact, lambda: None),
        (lambda p: p.check, lambda: None),
        (lambda p: p.provides("lists"), lambda: None),
    ],
)
def test_a_function_that_cannot_take_the_documented_arguments_is_refused(register, fn):
    plugin = Plugin()

    with pytest.raises(PluginError, match="positional argument"):
        register(plugin)(fn)

    assert plugin.events == {}
    assert plugin.prompt_facts == []
    assert plugin.checks == []
    assert plugin.providers == {}


def test_session_end_handler_takes_the_transcript():
    plugin = Plugin()

    @plugin.on("session_end")
    def ended(ctx, transcript): ...

    assert plugin.events["session_end"] == [ended]


def test_call_tool_allows_arguments_named_like_its_own_parameters():
    plugin = Plugin()
    spec = {"description": "d", "args": {"name": "string", "ctx": "string", "plugin": "string"}}

    @plugin.tool("t", spec)
    async def t(context, name="", plugin="", ctx=""):
        return {"name": name, "plugin": plugin, "ctx": ctx}

    result = asyncio.run(call_tool(plugin, "t", FakeContext(), name="n", ctx="c", plugin="p"))
    assert result == {"name": "n", "plugin": "p", "ctx": "c"}


LOAD_MANIFEST = """name = "{name}"
description = "d"
version = "0.1.0"
contacts = []
hosted_model = false
secrets = []
python_requires = []
[config]
greeting = "Hello"
"""
LOAD_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()

@plugin.tool("hi", {"description": "d"})
async def hi(ctx):
    return {"greeting": ctx.config["greeting"]}

@plugin.check
def ready(ctx):
    return "greeting is empty" if not ctx.config["greeting"] else None
"""


def write_plugin(root, name="demo"):
    folder = root / name
    folder.mkdir()
    (folder / "plugin.toml").write_text(LOAD_MANIFEST.format(name=name), encoding="utf-8")
    (folder / "plugin.py").write_text(LOAD_CODE, encoding="utf-8")
    return folder


def test_load_plugin_applies_the_given_config_over_the_defaults(tmp_path):
    from speakrail import plugins
    from speakrail.plugin_api.testing import load_plugin

    before = plugins.current()
    plugin = load_plugin(write_plugin(tmp_path), config={"greeting": "Ahoy"})
    ctx = FakeContext(config={"greeting": "Ahoy"})
    assert asyncio.run(call_tool(plugin, "hi", ctx)) == {"greeting": "Ahoy"}
    assert plugins.current() is before
    assert load_plugin(write_plugin(tmp_path, "other")).tools["hi"]


def test_load_plugin_raises_the_skip_reason(tmp_path):
    from speakrail.plugin_api.testing import load_plugin

    folder = write_plugin(tmp_path)
    with pytest.raises(PluginError, match="greeting is empty"):
        load_plugin(folder, config={"greeting": ""})
    with pytest.raises(PluginError, match="unknown setting"):
        load_plugin(folder, config={"nope": 1})


CHECK_DATA_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()

@plugin.check
def ready(ctx):
    ctx.data_dir
"""


def test_load_plugin_gives_the_checks_a_data_dir_when_asked(tmp_path):
    from speakrail.plugin_api.testing import load_plugin

    folder = write_plugin(tmp_path)
    (folder / "plugin.py").write_text(CHECK_DATA_CODE, encoding="utf-8")
    assert load_plugin(folder, data_dir=tmp_path / "data") is not None
    # the loader names the check's exception by its type only (FakeContext.data_dir's text says
    # to pass data_dir)
    with pytest.raises(PluginError, match="failed: RuntimeError$"):
        load_plugin(folder)


def test_the_data_dir_error_names_both_ways_to_pass_one():
    with pytest.raises(RuntimeError, match="FakeContext or load_plugin"):
        _ = FakeContext().data_dir


def test_load_plugin_reasons_do_not_name_a_nova_toml_and_stay_off_stderr(tmp_path, capfd):
    import logging
    import sys

    from speakrail.plugin_api.testing import load_plugin

    handler = logging.StreamHandler(sys.stderr)
    logging.getLogger("speakrail.plugins").addHandler(handler)
    try:
        with pytest.raises(PluginError) as raised:
            load_plugin(write_plugin(tmp_path), config={"nope": 1})
    finally:
        logging.getLogger("speakrail.plugins").removeHandler(handler)
    assert "nova.toml" not in str(raised.value)
    assert capfd.readouterr().err == ""


def test_for_plugin_takes_defaults_name_and_allowed_secrets_from_the_manifest(tmp_path):
    folder = write_plugin(tmp_path)
    manifest = folder / "plugin.toml"
    manifest.write_text(
        manifest.read_text().replace("secrets = []", 'secrets = ["KEY"]'), encoding="utf-8"
    )
    ctx = FakeContext.for_plugin(
        folder,
        config={"greeting": "Hi"},
        secrets={"KEY": "k", "OTHER": "o"},
        utterance="hi",
    )
    assert ctx.name == "demo"
    assert dict(ctx.config) == {"greeting": "Hi"}
    assert (ctx.secret("KEY"), ctx.secret("OTHER"), ctx.utterance) == ("k", "", "hi")
    assert FakeContext.for_plugin(folder, config={"greeting": "Yo"}).config["greeting"] == "Yo"


@pytest.mark.parametrize("config", [{"greetin": "x"}, {"greeting": 3}])
def test_for_plugin_refuses_the_config_the_loader_would_skip_the_plugin_for(tmp_path, config):
    key = next(iter(config))
    with pytest.raises(PluginError, match=key):
        FakeContext.for_plugin(write_plugin(tmp_path), config=config)


def test_for_plugin_on_a_folder_without_a_usable_manifest_is_a_plugin_error(tmp_path):
    with pytest.raises(PluginError, match="plugin.toml"):
        FakeContext.for_plugin(tmp_path)


SECRET_CHECK_CODE = """
from speakrail.plugin_api import Plugin

plugin = Plugin()

@plugin.check
def ready(ctx):
    return None if ctx.secret("KEY") else "KEY is not set"
"""


def test_load_plugin_gives_the_checks_the_secrets_the_manifest_lists(tmp_path):
    from speakrail.plugin_api.testing import load_plugin

    folder = write_plugin(tmp_path)
    manifest = folder / "plugin.toml"
    manifest.write_text(
        manifest.read_text().replace("secrets = []", 'secrets = ["KEY"]'), encoding="utf-8"
    )
    (folder / "plugin.py").write_text(SECRET_CHECK_CODE, encoding="utf-8")
    with pytest.raises(PluginError, match="KEY is not set"):
        load_plugin(folder)
    assert load_plugin(folder, secrets={"KEY": "k"}) is not None
    with pytest.raises(PluginError, match="KEY is not set"):
        load_plugin(folder, secrets={"OTHER": "o"})  # a name the manifest does not list


NOW = datetime.datetime(2026, 11, 23, 10, 0, tzinfo=zoneinfo.ZoneInfo("UTC"))
DUE_TEXTS = ["tomorrow at 5", "next tuesday", "in 20 minutes", "at 3", "gibberish words"]


@pytest.mark.parametrize("text", DUE_TEXTS)
def test_when_parse_due_matches_core(text):
    from speakrail.harness import when as core
    from speakrail.plugin_api import when

    assert when.parse_due(text, now=NOW) == core.parse_due(text, now=NOW)
    assert when.parse_due("tomorrow at 5", NOW)[1] is True
    assert when.parse_due("gibberish words")[2] == "unparsed"


def test_when_say_due_and_say_due_str_match_core():
    from speakrail.harness import when as core
    from speakrail.plugin_api import when

    due = datetime.datetime(2026, 11, 24, 17, 0)
    assert when.say_due(due, True) == core.say_due(due, True) == "Tuesday November 24 at 5 PM"
    assert when.say_due(due, False) == core.say_due(due, False)
    for text in ("2026-11-24T17:00:00", "2026-11-24", "not a date"):
        assert when.say_due_str(text) == core.say_due_str(text)


def test_when_now_is_the_clock_the_golden_test_freezes():
    from speakrail.harness import when as core
    from speakrail.plugin_api import when

    frozen = datetime.datetime(2026, 11, 20, 12, 0, tzinfo=zoneinfo.ZoneInfo("UTC"))
    real = core.now
    core.now = lambda: frozen  # as tests/test_prompt_golden.py does in its child process
    try:
        assert when.now() is frozen
    finally:
        core.now = real
    assert when.now().tzinfo == core.home_tz()


def test_fake_context_carries_the_conversation_state_and_session():
    ctx = FakeContext(resets=2, summarised=True, session_id="abc", transcript_lines=["a", "b", "c"])

    assert (ctx.resets, ctx.summarised, ctx.session_id) == (2, True, "abc")
    assert ctx.transcript(2) == ["b", "c"]
    assert ctx.transcript(10) == ["a", "b", "c"]
    assert ctx.transcript(0) == ctx.transcript(-1) == []
    ctx.transcript(3).append("x")
    assert ctx.transcript(3) == ["a", "b", "c"]


def test_fake_context_defaults_are_a_fresh_conversation_in_a_session_without_a_folder():
    ctx = FakeContext()

    assert (ctx.resets, ctx.summarised, ctx.session_id) == (0, False, plugin_api.NO_SESSION_ID)
    assert ctx.transcript(5) == []


def test_prompt_context_adds_its_fields_to_the_app_context():
    assert set(vars(plugin_api.PromptContext)["__annotations__"]) == {
        "resets",
        "summarised",
        "personas",
        "voices",
        "voice_moods",
    }
    assert AppContext in plugin_api.PromptContext.__mro__
    assert {"session_id"} <= set(vars(ToolContext)["__annotations__"])
    assert callable(vars(ToolContext)["transcript"])


def test_a_prompt_fact_written_for_one_argument_still_registers():
    plugin = Plugin()

    @plugin.prompt_fact
    def fact(ctx):
        return "x"

    assert plugin.prompt_facts == [fact]


def test_when_home_tz_is_the_zone_core_reads_dates_in():
    from speakrail.harness import when as core
    from speakrail.plugin_api import when

    assert when.home_tz() == core.home_tz()


def test_slots_are_the_six_of_the_spec_with_their_methods():
    from speakrail.plugin_api import slots

    assert dict.fromkeys(slots.SLOTS) == dict.fromkeys(
        ["lists", "notify", "home_position", "helper", "agent", "frontier"]
    )
    assert slots.SLOTS["lists"] is slots.Lists
    assert slots.SLOTS["agent"] is slots.Agent
    assert slots.SLOTS["frontier"] is slots.Frontier
    assert {name: slots.methods(name) for name in slots.SLOTS} == {
        "lists": ("list_add", "todo_add"),
        "notify": ("notify",),
        "home_position": ("home_position",),
        "helper": ("ask",),
        "agent": ("run", "forget"),
        "frontier": ("ask",),
    }
    with pytest.raises(TypeError):
        slots.SLOTS["x"] = object


def test_every_slot_method_has_a_docstring_a_plugin_author_can_read():
    from speakrail.plugin_api import slots

    for name, protocol in slots.SLOTS.items():
        assert protocol.__doc__, name
        for method in slots.methods(name):
            assert getattr(protocol, method).__doc__, (name, method)


def test_fake_context_agent_jobs_are_the_jobs_core_builds_for_its_conversation():
    from speakrail.harness import handoff_jobs

    ctx = FakeContext(session_id="s1", resets=2, transcript_lines=[f"line {n}" for n in range(40)])
    first, second = ctx.agent_jobs("check the disk", "and the fan", context="the big one")
    conversation = "\n".join(f"line {n}" for n in range(10, 40))
    assert first == handoff_jobs.agent_job(
        "check the disk",
        "the big one",
        conversation,
        session_id="s1",
        session_key="fake",
        conversation_key="fake#2",
        task_id="c1",
        show=ctx.shown.append,
        found_session=ctx.sessions.append,
        asker_private=False,
    )
    assert (second.task, second.task_id, second.context) == ("and the fan", "c2", "the big one")
    first.show("reading the disk")
    first.found_session("20261125_140500_ab12cd")
    assert (ctx.shown, ctx.sessions) == (["reading the disk"], ["20261125_140500_ab12cd"])


def test_fake_context_agent_jobs_of_a_private_asker_find_no_session():
    """a keyed page's job by default; asked as a session that takes over no tasks, the job says
    so and core gives it no found_session"""
    ctx = FakeContext(session_id="s1")
    (keyed,) = ctx.agent_jobs("check the disk")
    (private,) = ctx.agent_jobs("check the disk", asker_private=True)
    assert (keyed.asker_private, private.asker_private) == (False, True)
    private.found_session("20261125_140500_ab12cd")
    assert ctx.sessions == []


def test_slot_unavailable_is_an_exception_plugins_can_import():
    assert issubclass(plugin_api.SlotUnavailable, Exception)


def test_fake_context_has_an_assistant_name_that_can_be_set():
    assert isinstance(FakeContext().assistant_name, str)
    assert FakeContext(assistant_name="Juno").assistant_name == "Juno"
    ctx = FakeContext()
    ctx.assistant_name = "Rex"
    assert ctx.assistant_name == "Rex"


def test_fake_context_spawn_records_the_task_and_cancel_spawned_cancels_it():
    async def scenario():
        ctx = FakeContext()
        gate = asyncio.Event()

        async def work():
            await gate.wait()

        task = ctx.spawn(work())
        assert isinstance(task, asyncio.Task)
        assert ctx.spawned == [task]
        await asyncio.sleep(0)
        await ctx.cancel_spawned()
        return task.cancelled()

    assert asyncio.run(scenario()) is True


def test_fake_context_spawn_refuses_what_is_not_a_coroutine():
    async def scenario():
        FakeContext().spawn(lambda: None)

    with pytest.raises(TypeError, match="coroutine"):
        asyncio.run(scenario())


# ---- round 1: the fake context keeps the real context's promises

SPAWN_SCENARIOS = ("runs", "raises", "after_stop", "no_loop", "not_coroutine")


async def _end_real(ctx):
    await asyncio.gather(*ctx._work.stop(), return_exceptions=True)


async def _end_fake(ctx):
    await ctx.cancel_spawned()


def _real_context():
    from speakrail import plugins

    folder = Path(plugin_api.__file__).parent  # any folder: only the name and manifest are used
    manifest = plugins.Manifest("demo", "d", "1", (), False, (), (), {}, folder)
    loaded = plugins.Loaded(manifest, Plugin(), {})
    return plugins.app_context(loaded), _end_real


def _fake_context():
    ctx = FakeContext(name="demo")
    return ctx, _end_fake


def _scenario(make_context, which):
    """What a plugin author can observe, as plain values."""
    ctx, end = make_context()
    ran = []

    async def work():
        ran.append(1)

    async def boom():
        raise RuntimeError("x")

    async def inside():
        if which == "runs":
            task = ctx.spawn(work())
            await task
            return (type(task).__name__, ran, task.result())
        if which == "raises":
            task = ctx.spawn(boom())
            return (type(task).__name__, await task)
        if which == "after_stop":
            late = work()
            await end(ctx)
            return (ctx.spawn(late), late.cr_frame, ran)
        raise AssertionError(which)

    if which == "no_loop":
        late = work()
        return (ctx.spawn(late), late.cr_frame, ran)
    if which == "not_coroutine":
        try:
            asyncio.run(_not_coroutine(ctx))
        except TypeError:
            return "TypeError"
        return "no error"
    return asyncio.run(inside())


async def _not_coroutine(ctx):
    ctx.spawn(lambda: None)


@pytest.mark.parametrize("which", SPAWN_SCENARIOS)
def test_the_fake_context_spawn_behaves_like_the_real_one(which, recwarn):
    real = _scenario(_real_context, which)
    fake = _scenario(_fake_context, which)
    assert fake == real
    assert not [w for w in recwarn if "never awaited" in str(w.message)]


def test_the_fake_context_spawn_outcomes_are_the_documented_ones():
    assert _scenario(_fake_context, "raises") == ("Task", None)
    assert _scenario(_fake_context, "after_stop") == (None, None, [])
    assert _scenario(_fake_context, "no_loop") == (None, None, [])


def test_the_template_readme_example_loads_as_a_plugin_and_runs(tmp_path):
    import re

    from speakrail.plugin_api.testing import load_plugin

    readme = (Path(plugin_api.__file__).parents[4] / "plugins/_template/README.md").read_text()
    section = readme.split("## Providing a slot", 1)[1]
    example = re.search(r"```python\n(.*?)```", section, re.S).group(1)
    folder = tmp_path / "plugins" / "hello"
    folder.mkdir(parents=True)
    (folder / "plugin.py").write_text(example)
    (folder / "plugin.toml").write_text(
        'name = "hello"\ndescription = "d"\nversion = "1"\ncontacts = []\n'
        "hosted_model = false\nsecrets = []\npython_requires = []\n[config]\n"
    )

    plugin = load_plugin(folder)

    provided = plugin.providers["notify"](FakeContext(name="hello"))
    assert asyncio.run(provided.notify(object(), "hi")) is True
    with pytest.raises(plugin_api.SlotUnavailable):
        asyncio.run(provided.notify(None, "hi"))


# ---- drawer panels and actions


def test_panel_registers_the_function_under_its_title():
    plugin = Plugin()

    def rows(ctx):
        return []

    assert plugin.panel("Timers")(rows) is rows
    assert plugin.panels == {"Timers": rows}


def test_a_panel_may_be_async():
    async def rows(ctx):
        return []

    plugin = Plugin()
    plugin.panel("Timers")(rows)
    assert plugin.panels["Timers"] is rows


def test_duplicate_panel_title_is_an_error():
    plugin = Plugin()
    plugin.panel("Timers")(lambda ctx: [])
    with pytest.raises(PluginError, match="panel 'Timers' is registered twice"):
        plugin.panel("Timers")(lambda ctx: [])


@pytest.mark.parametrize("title", ["", "   ", None, 5])
def test_a_panel_needs_a_title_that_is_text_and_not_empty(title):
    with pytest.raises(PluginError, match="title"):
        Plugin().panel(title)


def test_a_panel_function_must_take_the_context():
    with pytest.raises(PluginError, match="1 positional"):
        Plugin().panel("Timers")(lambda: [])


def test_action_registers_with_label_and_confirm():
    plugin = Plugin()

    async def cancel(ctx, row_id):
        return {}

    assert plugin.action("cancel", label="Cancel", confirm="Sure?")(cancel) is cancel
    action = plugin.actions["cancel"]
    assert (action.name, action.label, action.confirm, action.fn) == (
        "cancel",
        "Cancel",
        "Sure?",
        cancel,
    )
    plugin.action("other", label="Other")(cancel)
    assert plugin.actions["other"].confirm == ""


def test_duplicate_action_name_is_an_error():
    async def cancel(ctx, row_id):
        return {}

    plugin = Plugin()
    plugin.action("cancel", label="Cancel")(cancel)
    with pytest.raises(PluginError, match="action 'cancel' is registered twice"):
        plugin.action("cancel", label="Cancel again")(cancel)


@pytest.mark.parametrize("label", ["", "  ", None, 3])
def test_an_action_needs_a_label_that_is_text_and_not_empty(label):
    with pytest.raises(PluginError, match="label"):
        Plugin().action("cancel", label=label)


@pytest.mark.parametrize("name", ["", "has space", "a/b", "a?b", None, 4])
def test_an_action_name_must_fit_in_a_url_path(name):
    with pytest.raises(PluginError, match="name"):
        Plugin().action(name, label="Cancel")


def test_a_confirm_must_be_text():
    with pytest.raises(PluginError, match="confirm"):
        Plugin().action("cancel", label="Cancel", confirm=5)


def test_a_sync_action_is_an_error():
    with pytest.raises(PluginError, match="async"):
        Plugin().action("cancel", label="Cancel")(lambda ctx, row_id: {})


def test_an_action_function_must_take_the_context_and_the_row_id():
    async def wrong(ctx):
        return {}

    with pytest.raises(PluginError, match="2 positional"):
        Plugin().action("cancel", label="Cancel")(wrong)


def test_call_action_runs_a_registered_action_with_the_row_id():
    plugin = Plugin()
    seen = []

    @plugin.action("cancel", label="Cancel")
    async def cancel(ctx, row_id):
        seen.append((ctx.name, row_id))
        return {"cancelled": row_id}

    ctx = FakeContext(name="demo")
    assert asyncio.run(call_action(plugin, "cancel", ctx, "r1")) == {"cancelled": "r1"}
    assert seen == [("demo", "r1")]


def test_call_action_names_the_registered_actions_when_there_is_none_called_so():
    async def cancel(ctx, row_id):
        return {}

    plugin = Plugin()
    plugin.action("cancel", label="Cancel")(cancel)
    with pytest.raises(LookupError, match="cancel"):
        asyncio.run(call_action(plugin, "stop", FakeContext(), "r1"))
