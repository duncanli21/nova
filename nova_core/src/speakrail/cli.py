# Modified by the Nova project; see nova_core/CHANGES.md.
"""speakrail run | start | stop | status | logs | load | offload | config | doctor | bench | engine | plugin | install | update | rollback | verify | uninstall"""
from __future__ import annotations

import argparse
import asyncio
import signal
import subprocess
import sys
import threading

from .contracts.conformance import check
from .contracts.fidelity import compare
from .manifest import ManifestError, discover
from .supervisor import EngineError, Supervisor, install
from .ui import say


def _engine(engines, name):
    if name not in engines:
        raise SystemExit(f"no engine {name!r}; known: {', '.join(sorted(engines)) or '(none)'}")
    return engines[name]


def _params(items) -> dict:
    out = {}
    for it in items or []:
        if "=" not in it:
            raise SystemExit(f"--param wants key=value, got {it!r}")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def _start_as(a, engine):
    # Nova: engine run|test|fidelity --config
    """(params, GPU placement) to start the engine with: without --config its manifest's with --param, and the detected card's placement
    (None: the supervisor makes it); with it, what a real start of that config gives the engine (run.setup's params, [gpu] placement)"""
    if not a.config:
        return _params(a.param), None
    from .gpus import Placement
    from .resolver import ResolveError
    from .run import setup
    try:
        # one engine, not the config's whole peak: the memory check is left to a real start
        resolved, _, _ = setup(argparse.Namespace(config=a.config, force=True))
    except (ResolveError, ValueError) as e:
        raise SystemExit(str(e))
    used = [e.id for e in resolved.engines.values()]
    if engine.id not in used:
        raise SystemExit(f"{a.config} does not use {engine.id}; its engines are {', '.join(used)}")
    return {**resolved.params.get(engine.id, {}), **_params(a.param)}, Placement.for_resolved(resolved)


def cmd_list(engines, _):
    for e in sorted(engines.values(), key=lambda x: x.id):
        where = "here" if e.runs_on() else f"only on {', '.join(e.platforms)}"
        print(f"{e.id:18} {where:18} {e.description}")


def cmd_show(engines, a):
    e = _engine(engines, a.engine)
    print(f"{e.id}: {e.description}\n  dir          {e.dir}\n  capabilities {', '.join(sorted(e.capabilities)) or '-'}\n  platforms    {', '.join(e.platforms)}\n  ports        {e.ports}\n  params       {e.params}")


def cmd_install(engines, a):
    e = _engine(engines, a.engine)
    try:
        env = install(e)
    except (subprocess.CalledProcessError, FileNotFoundError) as err:
        print(f"{e.id}: install failed: {err}")
        return 1
    print(f"{e.id}: {'environment at ' + str(env) if env else 'nothing to install'}")


def _say(engine, state, detail):
    say(f"[{engine}] {state}{': ' + detail if detail else ''}")


def cmd_run(engines, a):
    """start one engine in the foreground. Exits non-zero if it fails."""
    e = _engine(engines, a.engine)
    done = threading.Event()
    failed = []

    def on_event(engine, state, detail):
        _say(engine, state, detail)
        if state == "failed":
            failed.append(detail)
            done.set()

    params, placement = _start_as(a, e)
    sup = Supervisor(on_event=on_event, placement=placement)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    try:
        sup.start(e, params)
        print(f"[{e.id}] {sup.url(e.id)}", flush=True)
        done.wait()
    except EngineError as err:
        print(f"[{e.id}] {err}", flush=True)
        return 1
    finally:
        sup.close()
    return 1 if failed else 0


def _start_for_test(engine, a):
    if a.url and a.config:     # Nova: nothing would start to take the config's params and placement
        raise SystemExit("--config starts the engine; --url tests one already running")
    if a.url:
        return None, a.url
    params, placement = _start_as(a, engine)
    sup = Supervisor(on_event=_say, placement=placement)
    sup.start(engine, params)
    return sup, sup.url(engine.id)


def cmd_test(engines, a):
    e = _engine(engines, a.engine)
    sup = None
    try:
        sup, url = _start_for_test(e, a)
        results = asyncio.run(check(e, url))
    except EngineError as err:
        print(f"{e.id}: can't start: {err}")
        return 1
    finally:
        if sup:
            sup.close()
    for r in results:
        print(f"{'PASS' if r.ok else 'FAIL'}  {r.name}{'  (' + r.detail + ')' if r.detail and not r.ok else ''}")
    failed = sum(not r.ok for r in results)
    print(f"{e.id}: {len(results) - failed} of {len(results)} passed")
    return 1 if failed or not results else 0


def cmd_fidelity(engines, a):
    e = _engine(engines, a.engine)
    if e.role != "llm":
        raise SystemExit("fidelity applies to LLM engines")
    sup = None
    try:
        sup, url = _start_for_test(e, a)
        r = asyncio.run(compare(url, a.reference, a.agree))
    except EngineError as err:
        print(f"{e.id}: can't start: {err}")
        return 1
    finally:
        if sup:
            sup.close()
    print(f"{e.id}: same decision on {r.same} of {r.total}; largest logprob difference {r.max_delta:.3f}, {r.max_delta_likely:.3f} where likely")
    for d in r.differing:
        print(f"  prompt {d['index']}: expected {d['expected']}, got {d['got']}")
    return 0 if r.ok else 1


def cmd_plugin_list(a):
    # Nova: lists the plugins found, whether on, off or skipped, and what each contacts
    from . import plugins
    from .harness.core_tools import CORE_TOOL_NAMES   # session.py would load the tokenizer
    with plugins.quiet_skips():   # the table gives each skip reason; the loader's warning would print it again
        registry = plugins.load_configured(CORE_TOOL_NAMES)
    rows = plugins.describe(registry)
    if not rows:
        print("no plugins found")
        return 0
    def contacts(r): return "-" if r["contacts"] is None else ", ".join(r["contacts"]) or "local"
    table = [["NAME", "STATE", "CONTACTS", "HOSTED MODEL", "SECRETS", "REASON"]]
    table += [[r["name"], r["state"], contacts(r), "hosted model" if r["hosted_model"] else "-", ", ".join(r["secrets"]) or "-", r["reason"]] for r in rows]
    widths = [max(len(row[i]) for row in table) for i in range(5)]
    for row in table:
        print("  ".join([*(f"{cell:{w}}" for cell, w in zip(row, widths)), row[5]]).rstrip())
    tools = sum(len(r["tools"]) for r in rows)
    print(f"{tools} tool{'s' if tools != 1 else ''} declared, {sum(r['declaration_chars'] for r in rows)} characters of prompt")
    for line in plugins.code_job_lines(registry):
        print(line)
    from .plugins import commands
    for r in rows:
        # A plugin its check skipped still runs its commands; `setup` is one of them.
        names = r["commands"] or (commands.runnable(r["name"], CORE_TOOL_NAMES) if r["state"] == "skipped" else [])
        if names:
            print(f"{r['name']} commands: {', '.join(names)}")


# Nova: the largest exit status a POSIX parent can read.
EXIT_CODE_MAX = 255


def cmd_plugin_run(a):
    # Nova: one plugin's command, in this process; its checks are not run (see plugins/commands.py).
    # Its own lines go to stderr: the command's output owns stdout.
    from .harness.core_tools import CORE_TOOL_NAMES
    from .plugins import commands
    loaded = commands.load_one(a.plugin, CORE_TOOL_NAMES)
    if isinstance(loaded, str):
        print(loaded, file=sys.stderr)
        return 2
    command = loaded.plugin.commands.get(a.command)
    if command is None:
        print(f"plugin {a.plugin} has no command {a.command}", file=sys.stderr)
        return 2
    try:
        code = command.fn(commands.command_context(loaded), list(a.args))
    except Exception as e:   # its text may hold a setting or a secret: the type only
        print(f"command {a.command} failed ({type(e).__name__})", file=sys.stderr)
        return 1
    # SystemExit would print any other value, a bool is no code, and the OS keeps only the low
    # 8 bits (256 would read as success).
    if type(code) is not int or not 0 <= code <= EXIT_CODE_MAX:
        print(f"{a.plugin} {a.command}: did not return an exit code", file=sys.stderr)
        return 1
    return code


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="speakrail")
    top = p.add_subparsers(dest="group", required=True)
    eng = top.add_parser("engine", help="the engines: list, install, run and test them").add_subparsers(dest="cmd", required=True)
    eng.add_parser("list").set_defaults(fn=cmd_list)
    for name, fn, helptext in (("show", cmd_show, "what a manifest declares"), ("install", cmd_install, "create the engine's environment"),
                               ("run", cmd_run, "start one engine in the foreground"), ("test", cmd_test, "conformance checks"),
                               ("fidelity", cmd_fidelity, "compare decisions with a reference")):
        s = eng.add_parser(name, help=helptext)
        s.add_argument("engine")
        s.set_defaults(fn=fn)
        if name in ("run", "test", "fidelity"):
            s.add_argument("--param", action="append", help="key=value, overrides a manifest param")
            s.add_argument("--config", help="start it as this config would: its params for the engine and its GPU placement ([gpu]), with no memory check")     # Nova
        if name in ("test", "fidelity"):
            s.add_argument("--url", help="test an engine that is already running")
        if name == "fidelity":
            s.add_argument("--reference", required=True, help="a file in verify/fidelity")
            s.add_argument("--agree", type=float, default=0.95, help="the share of decisions that must be the same (0.95)")
    plug = top.add_parser("plugin", help="the plugins: list them, run their commands").add_subparsers(dest="cmd", required=True)
    lp = "which plugins are on, off or skipped and why, what each contacts and how much prompt its tools take; it imports the enabled plugins, so any check they run at load runs now (some contact a network host, and one may create its data folder under the home)"
    plug.add_parser("list", help=lp, description=lp).set_defaults(fn=cmd_plugin_list)
    rp = "run a command of an enabled plugin, even one whose check fails; a command that asks for a slot imports every other enabled plugin, whose load checks then run"
    run_cmd = plug.add_parser("run", help=rp, description=rp)
    run_cmd.add_argument("plugin")
    run_cmd.add_argument("command")
    run_cmd.add_argument("args", nargs=argparse.REMAINDER, help="given to the command as they are")
    run_cmd.set_defaults(fn=cmd_plugin_run)
    def choices(sp):
        sp.add_argument("--config", help="use this config instead of choosing one")
        sp.add_argument("--set", action="append", metavar="KEY=VALUE", help="override a setting, for example notes=true")
        sp.add_argument("--param", action="append", metavar="ENGINE:KEY=VALUE", help="override an engine param, for example asr/audiocpp:threads=2")
        sp.add_argument("--force", action="store_true", help="try a config that doesn't fit this machine's memory")

    run_p = top.add_parser("run", help="start everything for this machine, in this terminal")
    start_p = top.add_parser("start", help="start everything in the background")
    for sp in (run_p, start_p):
        choices(sp)
        sp.add_argument("--no-bench", action="store_true", help="skip the first-launch benchmark")
    top.add_parser("stop", help="stop what's running, from any terminal")
    top.add_parser("status", help="what's running and how much memory it holds")
    logs_p = top.add_parser("logs", help="show a log")
    logs_p.add_argument("name", nargs="?", help="harness, or an engine like asr-audiocpp; without it, the background service's")
    logs_p.add_argument("-n", dest="lines", type=int, default=40, help="how many lines")
    logs_p.add_argument("-f", dest="follow", action="store_true", help="keep following it")
    top.add_parser("load", help="load the engines again").add_argument("--force", action="store_true", help="even if they may not fit in memory")
    top.add_parser("offload", help="unload the engines until `speakrail load`; the web page stays up").add_argument("--force", action="store_true", help="even if it ends an open session")
    cfg_p = top.add_parser("config", help="what would run here, and why")
    cfg_p.add_argument("action", nargs="?", choices=["explain", "list", "gpus", "show", "layout", "migrate"], default="explain")
    cfg_p.add_argument("target", nargs="?", help="migrate: the private layout file")     # Nova
    cfg_p.add_argument("--preset", help="migrate: over this preset instead of the nearest")     # Nova
    choices(cfg_p)
    cfg_p.add_argument("--json", action="store_true", help="show: on one line, for scripts")     # Nova
    choices(top.add_parser("doctor", help="check that this machine is ready"))
    choices(top.add_parser("bench", help="measure this machine again"))
    inst = top.add_parser("install", help="what install.sh runs once Python is ready")
    inst.add_argument("--yes", action="store_true", help="no questions: the choices it would suggest")
    inst.add_argument("--config", help="install this config instead of picking one from the list")
    inst.add_argument("--force", action="store_true", help="with --config: even if it needs more memory than this machine has")
    inst.add_argument("--models", help="where the models go, instead of <home>/models")
    inst.add_argument("--no-modify-path", action="store_true", help="don't add speakrail to your shell's PATH")
    inst.add_argument("--fresh", action="store_true", help=argparse.SUPPRESS)      # install.sh made the folder just now, so Cancel can take it away
    inst.add_argument("--chosen", action="store_true", help=argparse.SUPPRESS)     # --config is what auto mode chose last time (a rollback), not the user's pick
    upd = top.add_parser("update", help="install the newest version; the one before stays for speakrail rollback")
    upd.add_argument("--yes", action="store_true", help="no questions")
    upd.add_argument("--check", action="store_true", help="only say whether there is a newer version")
    top.add_parser("rollback", help="go back to the version before the last update").add_argument("--yes", action="store_true", help="no questions")
    ver = top.add_parser("verify", help="start a config, play the test tapes through it and write a report")
    ver.add_argument("--config", help="verify this config instead of the one this machine runs")
    ver.add_argument("--force", action="store_true", help="even if it needs more memory than this machine has")
    ver.add_argument("--quick", action="store_true", help="one tape instead of all of them")
    ver.add_argument("--tapes", help="a folder of tapes (.wav + .json) instead of verify/tapes")
    ver.add_argument("--out", help="where the report goes, instead of <home>/verify/<config>-<time>")
    ver.add_argument("--param", action="append", metavar="ENGINE:KEY=VALUE", help="override an engine param for this run, for example to give vLLM what a smaller card would; the report lists it")
    un = top.add_parser("uninstall", help="remove Speakrail from this machine")
    un.add_argument("--yes", action="store_true", help="no questions")
    un.add_argument("--keep-models", action="store_true", help="leave the downloaded models where they are")
    un.add_argument("--keep-images", action="store_true", help="leave the Docker images")
    a = p.parse_args(argv)
    try:
        if a.group == "plugin":   # Nova
            return a.fn(a) or 0
        if a.group == "engine":
            return a.fn(discover(), a) or 0
        if a.group == "install":
            from . import installer
            return installer.main(a)
        if a.group == "verify":
            from . import verify
            return verify.main(a)
        if a.group in ("update", "rollback", "uninstall"):
            from . import lifecycle
            return {"update": lifecycle.update_main, "rollback": lifecycle.rollback_main, "uninstall": lifecycle.uninstall_main}[a.group](a)
        from . import doctor, run, service
        commands = {"start": service.start_main, "stop": service.stop_main, "status": service.status_main, "logs": service.logs_main, "load": service.load_main, "offload": service.offload_main}
        if a.group in commands:
            return commands[a.group](a)
        if a.group == "run":
            return run.main(a)
        if a.group == "doctor":
            return doctor.main(a)
        if a.group == "bench":
            return run.bench_main(a)
        if a.json and a.action != "show":    # Nova
            print("--json is for `speakrail config show` only")
            return 2
        if a.action == "show":    # Nova
            from . import show
            return show.main(a)
        if a.target and a.action != "migrate":    # Nova
            print("only `config migrate` takes a file")
            return 2
        if a.action == "migrate":    # Nova
            from . import layout_migrate
            return layout_migrate.main(a)
        if a.action == "layout":    # Nova
            from . import layout
            return layout.main(a)
        if a.action == "gpus":    # Nova
            from . import gpus
            return gpus.main(a)
        return doctor.list_main(a) if a.action == "list" else doctor.explain_main(a)
    except ManifestError as e:
        print(f"manifest error: {e}")
        return 2
