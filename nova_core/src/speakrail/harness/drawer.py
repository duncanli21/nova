"""amd-port: settings drawer. The gear on the live page opens a side drawer: what Nova is doing (state, speed, GPU, tool calls,
background jobs) and a few controls (audio levels, wake word, persona, new conversation, restart).

  POST /api/access/check {key}          {"ok": true|false} (the only one that takes no key): the page checks a key before it saves it
  GET  /api/state                       one snapshot for the drawer (it also listens to the page's websocket for live events)
  POST /api/settings                    {key: value, ...}: LIVE_SETTINGS of config.py; saved in settings.json, applied at once
  GET  /api/voices                      the TTS server's saved voices (id, description, seconds), the picked, the current and the start-up one
  POST /api/voices/design {description, seed?}  one Breeze design render of the configured line, as a WAV
  POST /api/voices/keep {id, name}      save the sample just rendered as a voice on the speech server
  GET  /api/persona?name=NAME           the personality text of a persona;  PUT /api/persona {name, text}: save it (persona/ only)
  POST /api/tasks/cancel {task_id}      cancel one of the live session's hand-offs or questions; 404 for no such task
  POST /api/plugins/{plugin}/{action} {id}   a button of a plugin's drawer panel (/api/state has `panels`); 404 for an unknown action
  POST /api/session/new                 a new conversation in the live session (the picked persona applies)
  POST /api/session/restart {confirm}   detached restart of Nova (SPEAKRAIL_RESTART_CMD, else srctl down + up, else the shipped novactl.sh restart; 501 when none is known)

Every endpoint needs the page's access key (?ck=..., or the X-Access-Key or X-Nova-Key header), the same SPEAKRAIL_ACCESS_KEY that gives the websocket's
session the hand-off; without a key set on the server they refuse everything. Nothing here returns an environment value, a secret, the home
address or coordinates. State is read from the one live session the server has (attach() / detach(), called by server.py), and from
the events its `send` carries (tap()).
"""
from __future__ import annotations

import asyncio
import glob
import json
import os
import re
import shlex
import subprocess
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

from aiohttp import web

from .. import config, gpu_stats, plugins
from ..config import CFG
from . import handoffs, persona as persona_mod, phrase_render, voice_choice, voice_design
from .access import check_endpoint, check_key

TOOL_KEEP = 30
TURN_KEEP = 10
SHORT = 140
_HIDDEN = re.compile(r"lat(itude)?$|lon(gitude)?$|^lng$|address|token|secret|passw|api[_-]?key|^key$|credential|cookie|authorization", re.I)
# A plugin setting's value shorter than this (a whole-degree "47", "-1") is hidden only where it stands as a number of its
# own (its integer part may go on with "."): as a bare substring it would blank "1470", "B47" and "0.47" in every event.
# So "47N" or "lat47" is shown: a whole degree locates no house
PRIVATE_MIN_CHARS = 3

_tools: deque = deque(maxlen=TOOL_KEEP)       # newest last; the snapshot reverses it
_turns: deque = deque(maxlen=TURN_KEEP)
_sess = None                                  # the live session (one at a time)
_last_private: list = []                      # what _private_texts last read: kept while nova.toml does not read
SYSFS_DRM = "/sys/class/drm"


# ---------------------------------------------------------------- events
def _private_texts() -> list[re.Pattern]:
    """where the values of the plugin settings whose key _HIDDEN matches (a coordinate, an address, a token) show"""
    global _last_private
    try:
        values = config.private_setting_values(_HIDDEN)
    except (OSError, ValueError):   # nova.toml no longer reads (an edit half done): what it named last is still private
        return _last_private
    _last_private = [re.compile(re.escape(t) if len(t) >= PRIVATE_MIN_CHARS else rf"(?<![\w.]){re.escape(t.strip())}(?!\w)")
                     for t in values]
    return _last_private


def _scrub(v, depth=0, hide=None):
    """a tool's args / result made safe to show: no secret-looking keys, no coordinates, no private plugin setting
    (the home's address and position among them)"""
    if hide is None: hide = _private_texts()
    if depth > 4: return "…"
    if isinstance(v, dict): return {k: ("[hidden]" if _HIDDEN.search(str(k)) else _scrub(x, depth + 1, hide)) for k, x in v.items()}
    if isinstance(v, (list, tuple)): return [_scrub(x, depth + 1, hide) for x in list(v)[:12]]
    if isinstance(v, str):
        for p in hide: v = p.sub("[hidden]", v)
        return v
    return v


def _short(v) -> str:
    s = v if isinstance(v, str) else json.dumps(_scrub(v), ensure_ascii=False, default=str)
    return s if len(s) <= SHORT else s[:SHORT - 1] + "…"


def observe(m: dict):
    """note one session event (the page gets it as well)"""
    t = m.get("type")
    if t == "tool":
        r = m.get("result") if isinstance(m.get("result"), dict) else {"result": m.get("result")}
        _tools.append({"ts": time.time(), "name": str(m.get("name")), "args": _short(m.get("args") or {}),
                       "result": _short({"error": r["error"]} if r.get("error") else r), "ok": not r.get("error"), "ms": m.get("ms")})
    elif t == "turn":
        _turns.append({"turn": m.get("turn"), "ms": m.get("word_end_to_ear")})


def tap(send):
    """a `send` that also lets the drawer see every event"""
    def sending(obj):
        if isinstance(obj, dict):
            try: observe(obj)
            except Exception as e:                                    # noqa: BLE001 -- the drawer must never break the call
                print(f"[drawer] observe failed: {e!r}", flush=True)
        return send(obj)
    return sending


def attach(sess):
    global _sess
    _sess = sess


def detach(sess):
    global _sess
    if _sess is sess: _sess = None


# ---------------------------------------------------------------- the snapshot
def gpu(root: str = SYSFS_DRM) -> dict | None:
    """VRAM used / total (MiB) and GPU busy % of the first card that reports them"""
    def num(path):
        try:
            with open(path) as f: return int(f.read().strip())
        except (OSError, ValueError): return None
    for card in sorted(glob.glob(os.path.join(root, "card[0-9]*"))):
        d = os.path.join(card, "device")
        used, total = num(os.path.join(d, "mem_info_vram_used")), num(os.path.join(d, "mem_info_vram_total"))
        if used is None or total is None: continue
        return {"vram_used_mib": round(used / 2 ** 20), "vram_total_mib": round(total / 2 ** 20), "busy_pct": num(os.path.join(d, "gpu_busy_percent"))}
    return None


def _session_state() -> dict:
    s = _sess
    if s is None: return {"active": False, "state": "no session"}
    try: ls = s.live_status()
    except Exception: ls = {}                                         # noqa: BLE001 -- a stub or a half-started session
    w = getattr(s, "wake", None)
    awake = ls.get("awake") if ls else (w.awake if w else None)
    if w is not None and not awake: state = "asleep"
    elif ls.get("speaking"): state = "speaking"
    elif ls.get("replying"): state = "thinking"
    else: state = "listening"
    return {"active": True, "state": state, "ctx_pct": ls.get("ctx_pct"), "ctx_tokens": ls.get("ctx_tokens"), "ctx_limit": ls.get("ctx_limit"),
            "awake": awake, "wake_name": ls.get("wake_name"), "busy": bool(ls.get("in_user_turn") or ls.get("replying") or ls.get("speaking")),
            "resets": ls.get("resets"), "summaries": ls.get("summaries"),
            "persona": getattr(getattr(s, "m", None), "persona", None),   # Nova: a spoken switch changes it, not the saved pick
            "persona_switch_restarts": False}   # Nova: a switch rebuilds the prompt in place; the page asks nothing (kept for older pages)


def _handoffs() -> list[dict]:
    s = _sess
    return handoffs.drawer_rows(s) if s is not None else []     # Nova: the hand-offs and questions, from the task registry


def settings_view() -> dict:
    return {"duck_gain": CFG.duck_gain, "echo_window_s": CFG.echo_window_s, "ui_volume": CFG.ui_volume, "ui_chime_volume": CFG.ui_chime_volume,
            "persona": CFG.persona, "voice": CFG.voice, "voice_moods": plugins.moods_on(), "voice_moods_loaded": plugins.moods_loaded(),
            "thinking_sounds": plugins.fillin_on(), "thinking_sounds_loaded": plugins.fillin_loaded(), "thinking_delay_s": plugins.fillin_delay(),
            "wake_on": CFG.wake_on == "on" or bool(CFG.wake and CFG.wake_on != "off")}


def snapshot() -> dict:
    from .wake import default_word
    return {"time": time.time(), "session": _session_state(), "turns": list(_turns)[::-1], "tools": list(_tools)[::-1], "handoffs": _handoffs(),
            "gpu": gpu(), "gpus": gpu_stats.cards(), "settings": settings_view(), "personas": persona_mod.names(), "phrase_cache": phrase_render.progress(),
            "wake_name": (CFG.wake.split(",")[0].strip() if CFG.wake.strip() else default_word()),
            "assistant_name": CFG.assistant_name}


# ---------------------------------------------------------------- settings
def change_settings(body: dict) -> dict:
    """validate everything first, then apply live + save"""
    if not isinstance(body, dict) or not body: raise ValueError("send a JSON object of settings")
    values, reset_voice, moods_were = {}, False, plugins.moods_on()
    for k, v in body.items():
        if k == "voice" and v in (None, ""): reset_voice = True; continue          # Nova: back to the voice the settings give
        if k in ("wake_on", "voice_moods", "thinking_sounds") and isinstance(v, bool): v = "on" if v else "off"      # the page's switch
        if k == "voice_moods" and not plugins.moods_loaded(): raise ValueError("the voice moods plugin is not enabled")
        if k == "thinking_sounds" and not plugins.fillin_loaded(): raise ValueError("the thinking sounds plugin is not enabled")
        if k == "thinking_delay_s" and not plugins.fillin_loaded(): raise ValueError("the thinking sounds plugin is not enabled")
        if k == "persona" and v not in persona_mod.names(): raise ValueError(f"no persona called {v!r}")
        values[k] = config.check_setting(k, v)
    if values:
        with _SAVE_LOCK: config.write_settings(config.settings_path(CFG), values)   # Nova: a spoken pick may be saving
    if values: config.apply_settings(CFG, values)
    if reset_voice:
        with _SAVE_LOCK: config.forget_settings(config.settings_path(CFG), ("voice",))
        object.__setattr__(CFG, "voice", voice_choice.default_voice())
    s = _sess
    if s is not None:
        m = getattr(s, "m", None)
        if "duck_gain" in values and m is not None and hasattr(m, "duck_gain"): s.m = replace(m, duck_gain=values["duck_gain"])    # echo window and the rest are read from CFG at use
        if "wake_on" in values: _apply_wake(s)
        # Nova: a live persona pick changes the conversation's persona; the prompt is rebuilt in place, keeping it
        if "persona" in values and m is not None and getattr(m, "persona", None) != values["persona"] and hasattr(s, "_request_refresh"):
            s.m = replace(m, persona=values["persona"])
            s._request_refresh(f"persona -> {values['persona']}", "persona setting")
        # Nova: the mood tags are in the prompt only from a new conversation (switching them off needs none: a tag is stripped and ignored);
        # turning them on rebuilds the prompt in place like a persona switch
        if "voice_moods" in values and not moods_were and plugins.moods_on() and hasattr(s, "_request_refresh"):
            s._request_refresh("voice moods on", "voice moods switch")
    # Nova: no setting restarts the conversation; the page's flag stays for older ones
    return {**settings_view(), "restarts": False}


_SAVER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="voice-save")   # Nova: one thread, so saves land in the order of the picks
_SAVE_LOCK = threading.Lock()                                                  # and never inside the drawer's own write


def pick_voice(voice) -> bool:
    """Nova: a plugin's (spoken) pick of the voice, the setting the drawer saves; None is the default and removes the saved pick, also when it is the default's own id. Checked against the list cached at session start, never against the server, and the file is written on another thread (it is called while the user is heard): the next reply has the voice at once. True when the voice in use changes; False, nothing picked, for an unlisted voice or the one already in use"""
    if voice is not None and voice not in voice_choice.known_ids(): return False
    try: target = voice_choice.default_voice() if voice is None else config.check_setting("voice", voice)
    except ValueError: return False   # an id the setting does not take
    if voice is not None and target == CFG.voice: return False
    changed = target != CFG.voice
    object.__setattr__(CFG, "voice", target)
    _SAVER.submit(_save_voice, config.settings_path(CFG), voice).add_done_callback(_save_done)
    return changed


def _save_voice(path, voice):
    with _SAVE_LOCK:
        if voice is None: config.forget_settings(path, ("voice",))
        else: config.write_settings(path, {"voice": voice})


def _save_done(future):
    if (error := future.exception()) is not None: print(f"[voice] the pick could not be saved: {type(error).__name__}", flush=True)   # not the error's text: it holds the path


def _apply_wake(s):
    """the wake gate of the running session follows wake_on at once (off: always listening; on: starts asleep)"""
    from .wake import make_gate
    if not hasattr(s, "wake"): return
    gate = make_gate(s)
    want = gate is not None
    if want and s.wake is None:
        s.wake = gate; gate.start()
    elif not want and s.wake is not None:
        s.wake.close(); s.wake = None
        s.send({"type": "wake", "state": "awake", "why": "wake word off", "name": ""})


# ---------------------------------------------------------------- persona files (only inside persona_dir)
def _persona_path(name: str) -> str:
    """the .md of a known persona inside persona_dir; ValueError for anything else (traversal, a symlink, another extension, an unknown name)"""
    if not isinstance(name, str) or not persona_mod._NAME.match(name) or name not in persona_mod.names():
        raise ValueError("no such persona")
    base = os.path.realpath(config.persona_folder())
    path = os.path.join(base, name + ".md")
    if os.path.islink(path) or os.path.realpath(path) != path or os.path.dirname(path) != base:
        raise ValueError("that persona file is not a plain file inside the persona folder")
    return path


def read_persona(name: str) -> dict:
    path = _persona_path(name)
    try:
        with open(path) as f: raw = f.read()
        exists = True
    except FileNotFoundError: raw, exists = "", False
    comments = [l for l in raw.splitlines() if l.lstrip().startswith("#")]
    text = "\n".join(l for l in raw.splitlines() if not l.lstrip().startswith("#")).strip() if exists else persona_mod.BUILTIN.get(name, "")
    return {"name": name, "text": text, "comments": comments, "from_file": exists}


def write_persona(name: str, text) -> dict:
    """save the personality text; the file's `#` comment lines stay (on top), the old text is replaced. Applies at the next conversation."""
    path = _persona_path(name)
    if not isinstance(text, str) or not persona_mod.parse(text): raise ValueError("the personality text is empty")
    if len(text) > 4000: raise ValueError("the personality text is too long (4000 characters at most)")
    if any(l.lstrip().startswith("#") for l in text.splitlines()): raise ValueError("a line of the text cannot start with # (that is a comment)")
    comments = read_persona(name)["comments"]
    out = "\n".join(comments + ([""] if comments else []) + [text.strip()]) + "\n"
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "w") as f: f.write(out)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try: os.unlink(tmp)
            except OSError: pass
    return read_persona(name)


# ---------------------------------------------------------------- actions
def new_conversation() -> dict:
    s = _sess
    if s is None or not hasattr(s, "_do_reset"): return {"error": "no live session"}
    if getattr(s, "R", None) is not None: s._cancel_reply("new conversation")
    m = getattr(s, "m", None)
    if m is not None and hasattr(m, "persona"): s.m = replace(m, persona=CFG.persona)       # the picked persona starts with it
    s.reset_due = ""
    s._do_reset()
    return {"ok": True, "persona": CFG.persona}


NO_RESTART = ("no restart command is known on this install: set restart_cmd (SPEAKRAIL_RESTART_CMD) to the command that "
              "restarts the assistant, for example `systemctl --user restart nova.service`, or restart it from a terminal")


def novactl() -> str:
    """Nova: the shipped scripts/amd/novactl.sh beside this copy of the code, \"\" when this install has none"""
    path = config.REPO_ROOT.parent / "scripts" / "amd" / "novactl.sh"
    return str(path) if path.is_file() else ""


def restart_line() -> str:
    """Nova: the shell line of the drawer's restart, \"\" when none is known: the configured command (restart_cmd), else a
    configured srctl script (down, then up), else the novactl.sh this copy ships (restart); a pause first lets the reply go out"""
    if CFG.restart_cmd.strip(): return CFG.restart_cmd
    srctl = os.path.expanduser(CFG.srctl.strip())
    if srctl and os.path.isfile(srctl):
        return f"sleep 2; cd {shlex.quote(os.path.dirname(os.path.dirname(srctl)))} && {shlex.quote(srctl)} down; {shlex.quote(srctl)} up"
    if script := novactl(): return f"sleep 2; {shlex.quote(script)} restart"
    return ""


def restart_status() -> dict:
    """Nova: what the page needs to show Restart: whether a command is known, and why not when none is"""
    return {"available": bool(restart_line()), "why": "" if restart_line() else NO_RESTART}


def restart_argv() -> list[str]:
    """the detached restart (restart_line); ValueError when none is known"""
    if not (line := restart_line()): raise ValueError(NO_RESTART)
    argv = ["setsid", "nohup", "bash", "-c", line]
    # Nova: under a systemd unit the restart's stop of it ends its whole cgroup, so the restart gets a transient scope of its own
    if CFG.service_unit: argv = ["systemd-run", "--user", "--collect", f"--unit={RESTART_UNIT}-{int(time.time())}", "--scope", *argv]
    return argv


# Nova: the transient unit of a restart started under the service, then the time: an earlier restart whose `up` still waits
# would make systemd-run refuse a name it reused, with nothing run
RESTART_UNIT = "nova-restart"


# Nova: all the restart is given of Nova's environment. novactl.sh reads the home's nova.env itself (srctl.sh reads
# speakrail.env), so it needs only PATH (setsid, bash and the script's own tools), HOME (its SR= and BUILD= folders),
# SRCTL_SET (its per-run overrides) and VRAM_MAX_USED_GB (its free-GPU bound); the server it starts needs the names that say
# where its home and settings are (config.nova_home, _nova_toml, _home_and_toml). Under the service, systemd-run and novactl's
# systemctl reach the user manager through XDG_RUNTIME_DIR or DBUS_SESSION_BUS_ADDRESS. A custom restart command that needs
# another variable sets it in its own command line.
RESTART_ENV = ("PATH", "HOME", "SRCTL_SET", "VRAM_MAX_USED_GB", "NOVA_HOME", "SPEAKRAIL_HOME", "NOVA_CONFIG", "SPEAKRAIL_CONFIG",
               "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")


def restart_env() -> dict[str, str]:
    """Nova: the RESTART_ENV names of the scrubbed child environment, so no core or plugin secret reaches the restart"""
    scrubbed = config.child_env()
    return {k: scrubbed[k] for k in RESTART_ENV if k in scrubbed}


def restart(spawn=None) -> dict:
    log_dir = os.path.join(os.path.expanduser(CFG.home), "logs")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "drawer-restart.log"), "ab") as log:
        (spawn or subprocess.Popen)(restart_argv(), stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, close_fds=True,
                                    env=restart_env())
    return {"restarting": True}


# ---------------------------------------------------------------- HTTP
def _denied(request) -> web.Response | None:
    from ..gateway.live import origin_allowed
    if not origin_allowed(request): return web.json_response({"error": "this origin may not use this server"}, status=403)
    if not check_key(request.query.get("ck") or request.headers.get("X-Access-Key") or request.headers.get("X-Nova-Key"), request):
        return web.json_response({"error": "access key needed"}, status=401)
    return None


def _guarded(fn):
    async def handler(request):
        bad = _denied(request)
        if bad is not None: return bad
        try:
            body = await request.json() if request.can_read_body else {}
        except ValueError:
            return web.json_response({"error": "bad JSON"}, status=400)
        try:
            out = fn(request, body)
            if asyncio.iscoroutine(out): out = await out
        except ValueError as e:
            return web.json_response({"error": str(e)}, status=400)
        except web.HTTPException:
            raise
        except Exception as e:                                          # noqa: BLE001 -- the answer is the error's type, never its text
            print(f"[drawer] {request.path} failed: {e!r}", flush=True)
            return web.json_response({"error": f"{type(e).__name__}"}, status=500)
        return out if isinstance(out, web.Response) else web.json_response(out, dumps=lambda o: json.dumps(o, default=str))
    return handler


async def _settings(request, body):
    """Nova: a voice is checked against the TTS server off the event loop (it answers one request at a time, and a slow answer must not stall the audio); everything else is settled here"""
    voice = body.get("voice") if isinstance(body, dict) else None
    if voice not in (None, ""):
        config.check_setting("voice", voice)
        await asyncio.get_running_loop().run_in_executor(None, voice_choice.check_pick, voice)
    return change_settings(body)
def _persona_get(request, body): return read_persona(request.query.get("name", ""))
def _persona_put(request, body): return write_persona(body.get("name"), body.get("text"))


async def _voices(request, body):
    return await asyncio.get_running_loop().run_in_executor(None, voice_choice.listing)   # Nova: it asks the TTS server


async def _voice_design(request, body):
    """Nova: a design render holds a generation slot, so it waits off the event loop"""
    body = body if isinstance(body, dict) else {}
    try:
        clip = await asyncio.get_running_loop().run_in_executor(None, voice_design.design, body.get("description"), body.get("seed"))
    except voice_design.Busy:
        return web.json_response({"error": "the speech server is busy"}, status=503)
    except voice_design.Unreachable:
        return web.json_response({"error": "the speech server did not answer"}, status=502)
    return web.Response(body=clip.wav, content_type="audio/wav",              # the sample itself, not JSON
                        headers={"Cache-Control": "no-store", "X-Design-Seed": str(clip.seed), "X-Design-Id": clip.id})


async def _voice_keep(request, body):
    body = body if isinstance(body, dict) else {}
    try:
        return await asyncio.get_running_loop().run_in_executor(None, voice_design.keep, body.get("id"), body.get("name"))
    except voice_design.Busy:
        return web.json_response({"error": "the speech server is busy"}, status=503)
    except voice_design.Unreachable:
        return web.json_response({"error": "the speech server did not answer"}, status=502)


async def _state(request, body):
    out = snapshot()
    out["panels"] = await plugins.panels()                         # the plugins are asked here: the snapshot is sync
    out["restart"] = restart_status()                              # Nova: the page disables Restart, with the reason, when no command is known
    return out


# What the runtime answers when an action fails, late or malformed, with the status each gets here;
# an action's own result (an {"error": ...} in any wording, the runtime's too) is a 200.
_ACTION_FAILURES = ((plugins.TIMED_OUT, 504), (plugins.STILL_BUSY, 503), (plugins.UNREACHABLE, 502),
                    (plugins.TOOL_FAILED, 500), (plugins.BAD_RESULT, 500))


async def _plugin_action(request, body):
    row_id = body.get("id") if isinstance(body, dict) else None
    if not isinstance(row_id, str) or not row_id: raise ValueError("id needed")
    if len(row_id) > plugins.PANEL_ID_MAX: raise ValueError("id too long")   # no panel sends one
    out = await plugins.run_action(request.match_info["plugin"], request.match_info["action"], row_id)
    if out is None: return web.json_response({"error": "no such action"}, status=404)
    failed = isinstance(out, plugins.ActionFailure)
    status = next((s for failure, s in _ACTION_FAILURES if failed and out == failure), 200)
    return web.json_response(out, status=status)


def _task_cancel(request, body):                                   # Nova: a hand-off row's Cancel
    tid = body.get("task_id") if isinstance(body, dict) else None
    if not isinstance(tid, str) or not tid: raise ValueError("task_id needed")
    out = handoffs.drawer_cancel(_sess, tid)
    return web.json_response({"error": "no such task"}, status=404) if out is None else out


def _restart(request, body):
    if body.get("confirm") is not True: raise ValueError("restart needs confirm: true")
    if not restart_line(): return web.json_response({"error": NO_RESTART}, status=501)
    if _session_state().get("busy") and body.get("force") is not True:
        return web.json_response({"error": f"{CFG.assistant_name} is in the middle of a conversation", "busy": True}, status=409)
    return restart()


def add_routes(app, prefix: str = ""):
    r = app.router
    r.add_post(prefix + "/api/access/check", check_endpoint)    # Nova: the one /api route that takes no key: it asks for one
    r.add_get(prefix + "/api/state", _guarded(_state))
    r.add_post(prefix + "/api/settings", _guarded(_settings))
    r.add_get(prefix + "/api/persona", _guarded(_persona_get))
    r.add_put(prefix + "/api/persona", _guarded(_persona_put))
    r.add_get(prefix + "/api/voices", _guarded(_voices))
    r.add_post(prefix + "/api/voices/design", _guarded(_voice_design))
    r.add_post(prefix + "/api/voices/keep", _guarded(_voice_keep))
    r.add_post(prefix + "/api/plugins/{plugin}/{action}", _guarded(_plugin_action))
    r.add_post(prefix + "/api/tasks/cancel", _guarded(_task_cancel))
    r.add_post(prefix + "/api/session/new", _guarded(lambda req, b: new_conversation()))
    r.add_post(prefix + "/api/session/restart", _guarded(_restart))
