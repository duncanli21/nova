"""The guard on every process core starts, and every one a shipped plugin starts: each child gets an
environment of its own or is allowed to inherit Nova's whole environment, core's secrets included.

The walk reads every .py file under nova_core/src and under each shipped plugin folder
(plugins/*/ with a plugin.toml; never a plugin's tests/ or _template) and resolves names through the
file's imports
(`import subprocess as sp`, `from subprocess import Popen as P`). It sees:
- every mention of a spawner, not only a call: called directly; handed on as a value
  (`asyncio.to_thread(subprocess.run, ...)`, `loop.run_in_executor(None, subprocess.run, ...)`,
  `functools.partial(subprocess.run, ...)`), which counts as given an environment only when that
  call passes `env=`; inside an `or` or `if-else` that is then called
  (`(spawn or subprocess.Popen)(...)`); bound to a name or stored (`r = subprocess.run`), which
  always counts as inheriting, at the line where it is bound;
- a local wrapper, a function that hands one of its own parameters (`env` or `env or None`,
  keyword-only too) to a spawner as `env`, called or passed on
  (`asyncio.to_thread(subprocess.run, a, env=env)`): each of its callers is checked like a
  spawner, by position or keyword;
- `env` left out, `None`, `x or None`, `a if c else None` or a `**mapping`: not given;
- the event loop's `subprocess_exec` / `subprocess_shell` (matched by name on any object) and
  what has no environment argument at all: `os.system`, `os.popen`, `os.exec*` / `os.spawn*`
  without the `e`, `os.fork`, `os.forkpty`, `pty.spawn`, `pty.fork`, `multiprocessing.Process`
  and `Pool`, `concurrent.futures.ProcessPoolExecutor`.

It does not see: a spawner reached through `getattr`, `importlib` or another module's re-export;
a module bound to a name or attribute at run time (`sp = subprocess; sp.run(...)`,
`self.sp = subprocess; self.sp.run(...)`) or star-imported (`from subprocess import *`);
`multiprocessing.get_context(...).Process` or any other spawner reached as a method of an object
(the event loop's two excepted); a name bound to None and then passed (`e = None; run(env=e)`);
third-party spawners (pexpect, the docker SDK) and ctypes; files outside those folders (scripts, a
plugin's tests). It accepts as given: `env=os.environ` or `dict(os.environ)` (a visible
choice), the `e` forms of exec/spawn and `os.posix_spawn*` (the environment is a required
argument). Type annotations are skipped; any other mention of a spawner, such as
`isinstance(p, subprocess.Popen)`, counts as inheriting."""

import ast
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def walked(repo):
    """the folders the guard walks in a repo laid out as Nova's: the core's source, then each
    shipped plugin"""
    # The plugins that ship with Nova, each walked like the core: their children are the model's
    # hands as core's are, and a plugin's child that inherits Nova's environment leaks the owner's
    # secrets to it. No `tests` (a test's children are its own) and no `_template` (a plugin
    # author's copy).
    return [
        repo / "nova_core" / "src",
        *(
            folder
            for folder in sorted((repo / "plugins").iterdir())
            if (folder / "plugin.toml").is_file() and folder.name not in {"tests", "_template"}
        ),
    ]


WALKED = walked(REPO)

# Every way core starts a process. These take `env` as a keyword; without it, or with None, the
# child inherits the whole environment, core's secrets included.
ENV_KEYWORD_SPAWNERS = {
    "subprocess.run",
    "subprocess.Popen",
    "subprocess.call",
    "subprocess.check_call",
    "subprocess.check_output",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
    "asyncio.subprocess.create_subprocess_exec",
    "asyncio.subprocess.create_subprocess_shell",
}
# The event loop's methods, matched by attribute name whatever the loop object is.
LOOP_SPAWNERS = {"subprocess_exec", "subprocess_shell"}
# These have no environment argument at all: the child always inherits.
ALWAYS_INHERITING = {
    "os.system",
    "os.popen",
    "os.fork",
    "os.forkpty",
    "subprocess.getoutput",
    "subprocess.getstatusoutput",
    "pty.spawn",
    "pty.fork",
    "multiprocessing.Process",
    "multiprocessing.Pool",
    "concurrent.futures.ProcessPoolExecutor",
}

# Children that may inherit, (file, function): how many. Each is core's own tool or engine build
# run for the owner, or the update script the owner approves; never an agent or a hand-off (the
# drawer's restart of Nova gets the names it needs: drawer.RESTART_ENV).
INHERITS = {
    ("speakrail/containers.py", "_docker"): 1,  # the docker CLI, for core's own engines
    ("speakrail/containers.py", "pull"): 1,  # the docker CLI, for core's own engines
    ("speakrail/hardware.py", "_rss_by_pid"): 1,  # ps, reading this machine
    ("speakrail/hardware.py", "engine_memory"): 1,  # ps, reading this machine
    # vulkaninfo, reading this machine: it must see the Vulkan variables the engines will see
    ("speakrail/gpus.py", "vulkan_devices"): 1,
    ("speakrail/installer.py", "build_audiocpp"): 1,  # the installer's engine build
    ("speakrail/lifecycle.py", "git"): 1,  # the installer's git, on the app checkout
    ("speakrail/lifecycle.py", "remove_images"): 1,  # the docker CLI, for core's own engines
    ("speakrail/lifecycle.py", "_containers"): 1,  # the docker CLI, for core's own engines
    ("speakrail/supervisor.py", "who_uses"): 2,  # lsof and ss, finding a port's owner
    ("speakrail/supervisor.py", "install"): 2,  # uv venv and uv pip, building an engine's venv
    ("speakrail/verify.py", "_out"): 1,  # system tools reading this machine
}


def _dotted(node, aliases):
    """`a.b.c` of a name or attribute chain, its first part resolved through the file's imports;
    '' otherwise"""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([aliases.get(node.id, node.id), *reversed(parts)])


def _imports(tree):
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                aliases[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for a in node.names:
                aliases[a.asname or a.name] = f"{node.module}.{a.name}"
    return aliases


def _kind(node, aliases, wrapped):
    """how a name or attribute starts a child: "env" (takes `env` as a keyword), "never" (cannot
    be given one), the position of its env parameter (a local wrapper), or None (not a spawner)"""
    if isinstance(node, ast.Attribute) and node.attr in LOOP_SPAWNERS:
        return "env"
    name = _dotted(node, aliases)
    if name in ENV_KEYWORD_SPAWNERS:
        return "env"
    if name in ALWAYS_INHERITING:
        return "never"
    if name.startswith(("os.exec", "os.spawn")):
        # the `e` forms take the environment as a required argument, as posix_spawn does
        return None if name.endswith("e") else "never"
    return wrapped.get(node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", ""))


def _children(node):
    """the child nodes, without type annotations: `p: subprocess.Popen` starts nothing"""
    skip = {getattr(node, "annotation", None), getattr(node, "returns", None)}
    return [child for child in ast.iter_child_nodes(node) if child not in skip]


def _label(root, file):
    """the file's name in a finding: from the walked folder, so the core's reads as it always did,
    and a plugin's as `plugins/<name>/<file>`"""
    name = file.relative_to(root).as_posix()
    return f"plugins/{root.name}/{name}" if root.parent.name == "plugins" else name


def _references(roots, wrapped):
    """(file, enclosing function, node, kind, its parents) of every name or attribute under the
    roots that is a spawner or a wrapper"""
    for root in roots if isinstance(roots, list) else [roots]:
        for file in sorted(root.rglob("*.py")):
            if "tests" in file.relative_to(root).parts:
                # a plugin's tests start their own children (a fake, a probe): not ours to guard
                continue
            where = _label(root, file)
            tree = ast.parse(file.read_text(encoding="utf-8"))
            aliases = _imports(tree)

            def visit(node, function, parents, where=where, aliases=aliases):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    function = node
                if isinstance(node, (ast.Name, ast.Attribute)):
                    kind = _kind(node, aliases, wrapped)
                    if kind is not None:
                        yield where, function, node, kind, parents
                for child in _children(node):
                    yield from visit(child, function, (*parents, node))

            yield from visit(tree, None, ())


def _is_none(node):
    return isinstance(node, ast.Constant) and node.value is None


def _parameter(arg, params):
    """the parameter of the enclosing function that `arg` hands on, as `p` or `p or None`"""
    if isinstance(arg, ast.BoolOp) and isinstance(arg.op, ast.Or) and len(arg.values) == 2:
        arg = arg.values[0] if _is_none(arg.values[1]) else arg
    return arg.id if isinstance(arg, ast.Name) and arg.id in params else None


def _may_be_none(arg):
    if isinstance(arg, ast.BoolOp) and isinstance(arg.op, ast.Or):
        return _is_none(arg.values[-1])
    if isinstance(arg, ast.IfExp):
        return _is_none(arg.body) or _is_none(arg.orelse)
    return _is_none(arg)


def _env_given(call, position, params):
    """whether the call passes an environment: not when it passes none, one that may be None
    (`None`, `x or None`, `a if c else None`) or a `**mapping`; a wrapper's own parameter (also
    as `p or None`) is given by the wrapper's callers"""
    if any(k.arg is None for k in call.keywords):
        return False
    arg = next((k.value for k in call.keywords if k.arg == "env"), None)
    if arg is None and position is not None and len(call.args) > position:
        arg = call.args[position]
    if arg is None:
        return False
    return _parameter(arg, params) is not None or not _may_be_none(arg)


def _params(function):
    return [a.arg for a in function.args.args + function.args.kwonlyargs] if function else []


def wrappers(roots):
    """name -> position of the env parameter, or "env" when it is keyword-only (callers must pass
    `env=`), for each function that hands one of its own parameters to a spawner as `env`, called
    or passed on to a call (such as self_improve._sh): its callers are checked too"""
    found = {}
    for _, function, node, kind, parents in _references(roots, {}):
        call = parents[-1] if parents else None
        if function is None or kind != "env" or not isinstance(call, ast.Call):
            continue
        params = _params(function)
        env = next((k.value for k in call.keywords if k.arg == "env"), None)
        # `asyncio.to_thread(subprocess.run, a, env=env)` hands env on as a direct call does
        handed = call.func is node or any(a is node for a in call.args)
        name = _parameter(env, params) if handed else None
        if name in (a.arg for a in function.args.kwonlyargs):
            found[function.name] = "env"
        elif name:
            found[function.name] = params.index(name) - (params[:1] == ["self"])
    return found


def _inherits(node, kind, parents, params):
    """whether the spawner at `node` starts its child with the whole environment"""
    if kind == "never":
        return True
    # `spawn or subprocess.Popen` and `a if c else b` hand the spawner on to what takes them
    reached, i = node, len(parents) - 1
    while i >= 0 and (
        isinstance(parents[i], ast.BoolOp)
        or (isinstance(parents[i], ast.IfExp) and parents[i].test is not reached)
    ):
        reached, i = parents[i], i - 1
    call = parents[i] if i >= 0 else None
    if not isinstance(call, ast.Call):
        return True  # bound to a name, returned, stored: the walk does not follow it
    if call.func is reached:
        return not _env_given(call, None if kind == "env" else kind, params)
    if any(a is reached for a in call.args):
        # handed to to_thread, run_in_executor or partial: only an `env=` keyword reaches it
        return not _env_given(call, None, params)
    return True


def inheriting_children(roots):
    """(file, function, line) of every process started with the whole environment"""
    found = []
    for where, function, node, kind, parents in _references(roots, wrappers(roots)):
        if _inherits(node, kind, parents, _params(function)):
            found.append((where, function.name if function else "", node.lineno))
    return found


def unexpected_children(found, allowed):
    """`file:line in function` of each child in a function whose count of inheriting children is
    not the allowed one (none allowed unless listed), so a second child in a listed one shows"""
    counts = Counter((w, f) for w, f, _ in found)
    return [
        f"{w}:{line} in {f or 'the module'}"
        for w, f, line in found
        if counts[(w, f)] != allowed.get((w, f), 0)
    ]


def stale_allowances(found, allowed):
    """each allow-list entry whose function now starts fewer inheriting children than it allows"""
    counts = Counter((w, f) for w, f, _ in found)
    return [
        f"{w} in {f}: {n} allowed, {counts[(w, f)]} found"
        for (w, f), n in sorted(allowed.items())
        if counts[(w, f)] < n
    ]


def test_every_child_process_core_starts_gets_an_environment_or_is_allowed_to_inherit():
    assert unexpected_children(inheriting_children(WALKED), INHERITS) == []


def test_every_child_allowed_to_inherit_still_inherits_as_often():
    assert stale_allowances(inheriting_children(WALKED), INHERITS) == []


def test_the_guard_walks_each_shipped_plugin_but_not_its_tests_or_the_template(tmp_path):
    inheriting = "import subprocess\ndef go():\n    subprocess.run(['a'])\n"
    for folder, toml in (("fake", True), ("_template", True), ("loose", False)):
        (tmp_path / "plugins" / folder / "tests").mkdir(parents=True)
        if toml:
            (tmp_path / "plugins" / folder / "plugin.toml").write_text("", encoding="utf-8")
        for file in ("run.py", "tests/t.py"):
            (tmp_path / "plugins" / folder / file).write_text(inheriting, encoding="utf-8")
    (tmp_path / "nova_core" / "src" / "speakrail").mkdir(parents=True)
    (tmp_path / "nova_core" / "src" / "speakrail" / "own.py").write_text(
        inheriting, encoding="utf-8"
    )
    assert inheriting_children(walked(tmp_path)) == [
        ("speakrail/own.py", "go", 3),
        ("plugins/fake/run.py", "go", 3),
    ]
    # the guard tests above walk exactly what this test shows is walked
    assert walked(REPO) == WALKED


def test_the_guard_sees_the_hermes_stop_helpers_child_and_its_environment():
    """the child that asks Hermes' gateway to stop a turn is started through runs.start_child,
    a wrapper the walk follows, with an environment of its own"""
    seen = [
        (where, function.name)
        for where, function, _, _, _ in _references(WALKED, wrappers(WALKED))
        if where == "plugins/hermes/stop.py"
    ]
    assert seen == [("plugins/hermes/stop.py", "stop_turn")]
    assert [f for f in inheriting_children(WALKED) if f[0] == "plugins/hermes/stop.py"] == []


def test_the_allow_list_counts_each_call(tmp_path):
    (tmp_path / "speakrail").mkdir()
    (tmp_path / "speakrail" / "new.py").write_text(
        "import subprocess\n"
        "def live_snapshot():\n"
        "    subprocess.run(['git', 'status'])\n"
        "    subprocess.run(['curl', 'x'])\n"
        "def once():\n"
        "    subprocess.run(['a'])\n",
        encoding="utf-8",
    )
    found = inheriting_children(tmp_path)
    allowed = {
        ("speakrail/new.py", "live_snapshot"): 1,
        ("speakrail/new.py", "once"): 2,
        ("speakrail/new.py", "gone"): 1,
    }
    assert unexpected_children(found, allowed) == [
        "speakrail/new.py:3 in live_snapshot",
        "speakrail/new.py:4 in live_snapshot",
        "speakrail/new.py:6 in once",
    ]
    assert stale_allowances(found, allowed) == [
        "speakrail/new.py in gone: 1 allowed, 0 found",
        "speakrail/new.py in once: 2 allowed, 1 found",
    ]


PLANTED = (
    "import asyncio, functools, multiprocessing, os, pty, subprocess as sp\n"  # 1
    "from subprocess import Popen\n"
    "from .config import child_env\n"
    "async def _sh(argv, cwd, env=None):\n"
    "    return await asyncio.create_subprocess_exec(*argv, cwd=cwd, env=env)\n"  # 5
    "async def _maybe(argv, env=None):\n"
    "    return await asyncio.create_subprocess_exec(*argv, env=env or None)\n"
    "def none():\n"
    "    sp.run(['a'])\n"
    "def explicit_none():\n"  # 10
    "    Popen(['a'], env=None)\n"
    "async def wrapped():\n"
    "    await _sh(['a'], '.', None)\n"
    "    await _sh(['a'], '.')\n"
    "    await _maybe(['a'])\n"  # 15
    "def no_argument():\n"
    "    os.system('a')\n"
    "    os.execv('a', ['a'])\n"
    "async def as_a_value(spawn=None):\n"
    "    await asyncio.to_thread(sp.run, ['a'])\n"  # 20
    "    await asyncio.get_running_loop().run_in_executor(None, sp.run, ['a'])\n"
    "    functools.partial(sp.run, ['a'])()\n"
    "    r = sp.run\n"
    "    r(['a'])\n"
    "    (spawn or sp.Popen)(['a'])\n"  # 25
    "async def rarer():\n"
    "    await asyncio.get_running_loop().subprocess_exec(asyncio.Protocol, 'a')\n"
    "    multiprocessing.Process(target=print).start()\n"
    "    multiprocessing.Pool(2)\n"
    "    os.fork()\n"  # 30
    "    pty.spawn(['a'])\n"
    "def maybe_none(box):\n"
    "    sp.run(['a'], env=box.env or None)\n"
    "    sp.run(['a'], env=box.env if box.env else None)\n"
    "def given(kw, spawn=None):\n"  # 35
    "    sp.run(['a'], env=child_env())\n"
    "    sp.run(['a'], **kw)\n"
    "    os.execve('a', ['a'], child_env())\n"
    "    (spawn or sp.Popen)(['a'], env=child_env())\n"
    "async def given_as_a_value(p: sp.Popen) -> sp.Popen:\n"  # 40
    "    await asyncio.to_thread(sp.run, ['a'], env=child_env())\n"
    "    functools.partial(sp.run, ['a'], env=child_env())()\n"
    "    await asyncio.get_running_loop().subprocess_exec(asyncio.Protocol, 'a', env=child_env())\n"
    "async def wrapped_given():\n"
    "    await _sh(['a'], '.', child_env())\n"  # 45
    "    await _sh(['a'], '.', env=child_env())\n"
    "    await _maybe(['a'], child_env())\n"
    "def _kw(argv, *, env=None):\n"
    "    return sp.run(argv, env=env)\n"
    "async def _thread(argv, env=None):\n"  # 50
    "    return await asyncio.to_thread(sp.run, argv, env=env)\n"
    "async def kw_and_thread():\n"
    "    _kw(['a'])\n"
    "    await _thread(['a'])\n"
    "    _kw(['a'], env=child_env())\n"  # 55
    "    await _thread(['a'], child_env())\n"
)


def test_the_child_walk_refuses_every_way_to_inherit(tmp_path):
    (tmp_path / "speakrail").mkdir()
    (tmp_path / "speakrail" / "new.py").write_text(PLANTED, encoding="utf-8")
    assert wrappers(tmp_path) == {"_sh": 2, "_maybe": 1, "_kw": "env", "_thread": 1}
    assert inheriting_children(tmp_path) == [
        ("speakrail/new.py", "none", 9),
        ("speakrail/new.py", "explicit_none", 11),
        ("speakrail/new.py", "wrapped", 13),
        ("speakrail/new.py", "wrapped", 14),
        ("speakrail/new.py", "wrapped", 15),
        ("speakrail/new.py", "no_argument", 17),
        ("speakrail/new.py", "no_argument", 18),
        ("speakrail/new.py", "as_a_value", 20),
        ("speakrail/new.py", "as_a_value", 21),
        ("speakrail/new.py", "as_a_value", 22),
        ("speakrail/new.py", "as_a_value", 23),
        ("speakrail/new.py", "as_a_value", 25),
        ("speakrail/new.py", "rarer", 27),
        ("speakrail/new.py", "rarer", 28),
        ("speakrail/new.py", "rarer", 29),
        ("speakrail/new.py", "rarer", 30),
        ("speakrail/new.py", "rarer", 31),
        ("speakrail/new.py", "maybe_none", 33),
        ("speakrail/new.py", "maybe_none", 34),
        ("speakrail/new.py", "given", 37),
        ("speakrail/new.py", "kw_and_thread", 53),
        ("speakrail/new.py", "kw_and_thread", 54),
    ]
