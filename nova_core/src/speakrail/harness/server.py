#!/usr/bin/env python3
# Modified by the Nova project; see nova_core/CHANGES.md.
"""Speakrail web server (aiohttp).

    /                the voice UI (web/live)
    /debug/          the measurement UI (web): head meters, decisions, per-turn latencies
    /agent/          the coding agent (qwen brain, coding = true): what it does, live, and a chat box to type to it
    /v1/live/sessions  the public API (gateway/live.py)
    /v1/control/*    status, load and offload of the engines, forwarded to the host (gateway/control.py)
    /ws, /debug/ws   a voice session per websocket; one session at a time, counting the API's
                     binary in  = int16 mono 16 kHz mic audio
                     binary out = 2-byte utterance id, 2 pad bytes, int16 24 kHz PCM
                     JSON in:  {cmd: play_start, utt, delay_ms} | {cmd: interrupt} | {cmd: reconnect_asr} | {cmd: stop}
                     JSON out: the session's events (word, endpoint, reply_delta, turn, ...)

`--stub` serves the same UI and protocol with no models at all (stub.py), to try the interface.
"""
import argparse
import asyncio
import html
import json
import os
import time

from aiohttp import web, WSMsgType

from .. import gpu_stats, plugins   # Nova: the plugin registry, the GPU readings
from ..config import CFG, frontier_key_notice, moved_variables_notice, secret
from ..config_moves import MOVED_FLAGS, MOVED_SWITCH_SLOTS, MOVED_SWITCHES, OLD_SEARCH_BACKENDS, OLD_SEARXNG, SEARCH_BACKEND_FLAG
from . import drawer, ingress, persona, phrase_render, voice_choice   # amd-port: settings drawer
from .access import check_binding, check_key_strength   # Nova
from .default_voices import effective_voice
from .handoffs import FRONTIER_SLOT   # Nova: the slot ask_frontier needs
from ..gateway.control import Gate, add_routes as add_control_routes
from ..gateway.live import ACTIVE, BUSY_MESSAGE, Rejected, claim, handler as live_handler, listener_of, origin_allowed

HERE = os.path.dirname(os.path.abspath(__file__))
TITLE_SLOT = "{{assistant_name}}"                         # in web/live/index.html
HUB = None
ARGS = None
GATE = None                                               # the host's engines; None under --stub, which has no host
INGRESS: list = []                                        # Nova: the plugin listeners' servers (harness/ingress.py)


def page(path):
    async def handler(_):
        return web.FileResponse(os.path.join(HERE, "web", path))
    return handler


async def live_page(_):
    """the voice page with the assistant's name in its <title>, escaped; the rest of the page learns the name from script"""
    with open(os.path.join(HERE, "web", "live", "index.html"), encoding="utf-8") as f:
        text = f.read().replace(TITLE_SLOT, html.escape(CFG.assistant_name), 1)
    return web.Response(text=text, content_type="text/html")


def add_page_routes(app):
    app.router.add_get("/", live_page)
    app.router.add_static("/static", os.path.join(HERE, "web", "live"))
    app.router.add_static("/fonts", os.path.join(HERE, "web", "fonts"))
    app.router.add_static("/live/fonts", os.path.join(HERE, "web", "fonts"))
    # the same UI under /live/, for reverse proxies that mount it there
    app.router.add_get("/live/", live_page)
    app.router.add_static("/live/static", os.path.join(HERE, "web", "live"))


def session_cfg(q):
    from .cascade import Cfg
    barge = {"0": "off", "1": "word"}.get(q.get("barge", ARGS.barge), q.get("barge", ARGS.barge))
    return Cfg(asr_url=CFG.asr_url, barge_in=barge,
               voice=ARGS.voice, silence_ms=int(q.get("silence_ms", ARGS.silence_ms)),
               spec_tau=CFG.spec_tau, commit_extra_frames=CFG.commit_extra_frames,
               search=search_for(q), spec=CFG.spec, peek=CFG.peek, peek_frames=CFG.peek_frames)   # SPEC=0: no speculation (one peek at the endpoint)


def search_for(q):
    """--search off turns search off for every session; the page can only turn it off for its own
    (Nova: on or off; the backend is a setting of the plugin that searches)"""
    if ARGS.search == "off" or q.get("search") == "off":
        return "off"
    return "on"


def micro_cfg(q, cfg, request=None):
    from .access import check_key
    from .session import MicroCfg
    key_ok = check_key(q.get("ck"), request)    # Nova: the request, for [access] require_key = false
    # end-of-turn rule: P(fire) >= TURN_TAU on TURN_K frames in a row (0.9 x 3; the all_ant80 head was benchmarked with K=1)
    return MicroCfg(url=ARGS.mt_url, lora=CFG.llm_lora,
                    tau=CFG.turn_tau, k=CFG.turn_k, bias=CFG.decision_biases,
                    early_tau=CFG.early_tau, early_retest=CFG.early_retest,
                    hold_first_audio=CFG.hold_first_audio, hold_first_audio_max_ms=CFG.hold_first_audio_max_ms,
                    hold_first_audio_tau=CFG.hold_first_audio_tau,
                    reply_temp=CFG.reply_temp, reply_top_p=CFG.reply_top_p, reply_top_k=CFG.reply_top_k,
                    think_model=CFG.llm_base_model, undo_words=ARGS.undo_words, tool_hold_ms=CFG.tool_hold_ms,
                    persona=CFG.persona if CFG.persona != ARGS.persona_default else ARGS.persona,   # amd-port: settings drawer: the saved pick
                    duck_gain=CFG.duck_gain, duck_frames=CFG.duck_frames, duck_tau=CFG.duck_tau,
                    duck_word_s=CFG.duck_word_s,
                    allow_interject=not ARGS.no_interject, silence_fallback_ms=cfg.silence_ms,
                    notes=ARGS.notes, phrase_cache=not ARGS.no_phrase_cache, safety_yield_s=ARGS.safety_yield_s,
                    frontier=frontier_offered(),          # no shell access, so no access key (Nova: or a plugin's)
                    trusted=key_ok,                       # Nova: the agent slot's hand-off needs the access key
                    adopt_tasks=key_ok)                   # Nova: and so does taking over a closed session's hand-offs


def frontier_offered() -> bool:
    """Nova: whether a session may be offered ask_frontier: a plugin in the frontier slot"""
    return plugins.current().built_slots.get(FRONTIER_SLOT) is not None


def brain_class():
    """the session class of the config's brain: the trained turn-taking LLM, or Qwen4 by prompting (harness setting `brain`)"""
    if CFG.brain == "qwen":
        from .qwen_session import QwenSession
        return QwenSession
    from .session import MicroSession
    return MicroSession


def make_live_session(send, tools=(), default_tools=False, instructions="", run_client_tool=None):
    """a harness session for the public API: the client's tools, and ours only if it asks for them"""
    from dataclasses import replace
    MicroSession = brain_class()
    cfg = session_cfg({})
    if not default_tools:
        cfg = replace(cfg, search="off")
    mcfg = replace(micro_cfg({}, cfg), tools=default_tools, reset_tool=default_tools, search=default_tools, trusted=False, adopt_tasks=False, frontier=default_tools and frontier_offered(),
                   client_tools=list(tools), client_tool_runner=run_client_tool, instructions=instructions)
    log_dir = os.path.join(ARGS.sessions_dir, f"session-{time.strftime('%Y%m%d-%H%M%S')}") if ARGS.sessions_dir else None
    return MicroSession(cfg, HUB, send, log_dir=log_dir, mcfg=mcfg)


async def warm_tts():
    """engines that just came back have lost the prepared voice; the first reply shouldn't be what pays for it"""
    from .tts import Segment
    seg = Segment(-1, 0, "Hello there, warming up.")
    HUB.worker.say(seg)
    t0 = time.monotonic()
    while not seg.done and time.monotonic() - t0 < 30:
        await asyncio.sleep(0.02)


async def wake(ws, send) -> bool:
    """get the engines up for this session -> whether it can go on. The browser sends the microphone as soon as the socket opens, and
    what it says while the engines load is dropped here: fed in afterwards, it would reach the recognizer many seconds late."""
    def say_loading(text):
        send({"type": "info", "code": "loading", "message": text})

    enter = asyncio.create_task(GATE.enter(ws, say_loading))
    while not enter.done():
        try:
            msg = await ws.receive(timeout=0.2)
        except asyncio.TimeoutError:
            continue
        ended = msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR)
        if ended or (msg.type == WSMsgType.TEXT and '"stop"' in msg.data):
            enter.cancel()
            await GATE.leave(ws)
            return False
    try:
        enter.result()
        return True
    except Rejected as e:
        send({"type": "error", "where": "engines", "code": e.code, "detail": e.message})
        return False


async def ws_handler(request):
    from ..gateway.control import host_allowed
    if not host_allowed(request):                         # Nova: DNS rebinding gives a page this server's address under its own name, and an Origin that matches it
        raise web.HTTPForbidden(text="this host name may not use this server")
    if not origin_allowed(request):                       # any web page can open a WebSocket to localhost, and this one hears the microphone
        raise web.HTTPForbidden(text="this origin may not use this server")
    ws = web.WebSocketResponse(max_msg_size=0, heartbeat=20)
    await ws.prepare(request)
    q = request.query
    from .access import provider_gave
    guarded = provider_gave(q.get("ck"), request)   # Nova: asked once, at connect only
    out: asyncio.Queue = asyncio.Queue()

    def send(obj):
        out.put_nowait(obj)

    send({"type": "hello", "assistant_name": CFG.assistant_name})   # first, so even a refused session shows the name

    async def writer():
        try:
            while True:
                obj = await out.get()
                if obj is None:
                    return
                if isinstance(obj, bytes):
                    await ws.send_bytes(obj)
                else:
                    await ws.send_str(json.dumps(obj, ensure_ascii=False))
        except Exception:
            pass

    wtask = asyncio.create_task(writer())
    if not await claim(ws):
        send({"type": "error", "where": "session", "code": "session_busy", "detail": BUSY_MESSAGE})
        send(None)
        await wtask
        await ws.close()
        return ws
    try:
        return await serve_ws(ws, q, send, wtask, request, guarded=guarded)
    finally:
        ACTIVE.remove(ws)


def trust_gone(request, guarded: bool) -> bool:
    """Nova: whether a session the provider let in is no longer trusted.

    Only a session the provider opened is asked about again (`guarded`, decided once when the
    page connected); one the access key opened keeps the trust its key gave, however the
    provider would answer now. A provider that changed its mind ends the former rather than
    keeping what it had when the page connected."""
    if not guarded or request is None or not listener_of(request):
        return False
    from .access import provider_trust
    return not provider_trust(request)


async def serve_ws(ws, q, send, wtask, request=None, *, guarded: bool = False):
    if GATE and not await wake(ws, send):
        send(None)
        await wtask
        await ws.close()
        return ws
    stamp = time.strftime("%Y%m%d-%H%M%S")
    send = drawer.tap(send)                                   # amd-port: settings drawer: it watches the session's events
    if ARGS.stub:
        from types import SimpleNamespace
        from .stub import StubSession
        sess = StubSession(SimpleNamespace(delay_ms=480, barge_in=q.get("barge", ARGS.barge)), send)
    else:
        MicroSession = brain_class()
        cfg = session_cfg(q)
        log_dir = os.path.join(ARGS.sessions_dir, f"session-{stamp}") if ARGS.sessions_dir else None
        sess = MicroSession(cfg, HUB, send, log_dir=log_dir, mcfg=micro_cfg(q, cfg, request))
    try:
        await sess.start()
    except Exception as e:
        send({"type": "error", "where": "asr connect", "detail": repr(e)})
        await sess.close()                                    # Nova: the task registry and the async results forget it
        send(None)
        await wtask
        await ws.close()
        if GATE:
            await GATE.leave(ws)
        return ws
    drawer.attach(sess)                                       # amd-port: settings drawer
    print(f"[ws] session {stamp} started{' (stub)' if ARGS.stub else ''}", flush=True)
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                sess.feed_audio(msg.data)
            elif msg.type == WSMsgType.TEXT:
                if trust_gone(request, guarded):
                    send({"type": "error", "where": "session", "code": "trust_revoked",
                          "detail": "this session's tailnet login is no longer trusted"})
                    break
                m = json.loads(msg.data)
                c = m.get("cmd")
                if c == "play_start":
                    sess.note_play_start(int(m["utt"]), float(m.get("delay_ms", 0)))
                elif c == "interrupt":
                    sess.counters["barge_ins"] += 1
                    sess._cancel_reply("interrupt button")
                elif c == "reconnect_asr":
                    try:
                        await sess.reconnect_asr()
                    except Exception as e:
                        send({"type": "error", "where": "asr reconnect", "detail": repr(e)})
                elif c == "stop":
                    break
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                break
    finally:
        drawer.detach(sess)                                   # amd-port: settings drawer
        await sess.close()
        send(None)
        await wtask
        summ = sess.summary()
        print(f"[ws] session {stamp} closed: {summ['turns']} turns, word_end_to_ear p50 {summ['word_end_to_ear']['p50']} ms", flush=True)
        if not ws.closed:
            await ws.close()
        if GATE:
            await GATE.leave(ws)
    return ws


def startup_notices() -> list[str]:
    """Nova: the start-up lines about settings and flags that moved into plugins (never a value)"""
    given = [flag for flag in {**MOVED_SWITCHES, **MOVED_FLAGS} if getattr(ARGS, flag[2:].replace("-", "_")) is not None]
    filled = plugins.current().built_slots                     # a switch's replacement may be on already
    given = [flag for flag in given if flag not in MOVED_SWITCHES or filled.get(MOVED_SWITCH_SLOTS[flag]) is None]
    given += [SEARCH_BACKEND_FLAG] if getattr(ARGS, "search", None) in OLD_SEARCH_BACKENDS else []   # it means on now; the backend is a plugin setting
    old_searxng = getattr(ARGS, "search", None) == OLD_SEARXNG   # SearXNG alone chosen: the notice says where searches go now
    return [line for line in (moved_variables_notice(flags=given, old_searxng_flag=old_searxng), frontier_key_notice(frontier_offered())) if line]


async def agent_ws_handler(request):
    """the agent page (/agent/): everything the coding agent does, live, and what the user types or clicks for it. The agent is the
    harness's (qwen_code_tool.shared()), so the page works with or without a voice session.
        out: {type: hello, view, feed: [...]} once, then {type: feed, entry} and {type: view, ...} as it goes; {type: error, detail}
        in:  {cmd: send, text} (a new task, or a follow-up while it works) | {cmd: stop} | {cmd: permission, allow: bool} | {cmd: clear}"""
    from ..gateway.control import host_allowed
    from .access import check_key
    if not host_allowed(request):                         # Nova: the agent is a shell on this machine: a rebound host name
        raise web.HTTPForbidden(text="this host name may not use this server")
    if not origin_allowed(request):                       # another site's page
        raise web.HTTPForbidden(text="this origin may not use this server")
    if not check_key(request.query.get("ck"), request):  # Nova: and the access key, as for the drawer and hand-offs
        raise web.HTTPUnauthorized(text="access key needed")
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    if not CFG.coding:
        await ws.send_json({"type": "error", "detail": "The coding module is off in this setup (a config with coding = true turns it on)."})
        await ws.close()
        return ws
    from .qwen_code_tool import shared
    agent = shared()
    out: asyncio.Queue = asyncio.Queue()

    def listener(kind, info):
        if kind == "feed":
            out.put_nowait({"type": "feed", "entry": info})
        elif kind == "cleared":                           # every open page starts over
            out.put_nowait({"type": "hello", "view": agent.view(), "feed": []})
            return
        out.put_nowait({"type": "view", **agent.view()})

    async def writer():
        while True:
            m = await out.get()
            if m is None:
                return
            try:
                await ws.send_json(m, dumps=lambda o: json.dumps(o, ensure_ascii=False, default=str))
            except Exception:
                return
    agent.add_listener(listener)
    wt = asyncio.create_task(writer())
    out.put_nowait({"type": "hello", "view": agent.view(), "feed": list(agent.feed)})
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
                c = m.get("cmd")
                if c == "send" and str(m.get("text", "")).strip():
                    text = str(m["text"]).strip()
                    working = agent.state == "working"

                    async def send(text=text, working=working):   # the first one starts the container: not in the socket's loop
                        try:
                            await agent.send(text if not working else f"Follow-up from the user (typed): {text}", new_task=not working,
                                             label=text, source="typed")
                        except Exception as e:                    # noqa: BLE001
                            out.put_nowait({"type": "error", "detail": f"the agent did not start: {type(e).__name__}: {e}"})
                    asyncio.create_task(send())
                elif c == "stop":
                    await agent.interrupt(by="button")
                elif c == "clear":
                    asyncio.create_task(agent.clear(by="button"))
                elif c == "permission":
                    await agent.answer_permission(bool(m.get("allow")), by="button")
            except Exception as e:                        # noqa: BLE001 -- say what went wrong on the page, keep the socket
                out.put_nowait({"type": "error", "detail": f"{type(e).__name__}: {e}"})
    finally:
        agent.remove_listener(listener)
        out.put_nowait(None)
        await wt
    return ws


async def agent_info(request):
    """whether this setup has the coding module: the voice page opens its split view on it before any session starts"""
    return web.json_response({"coding": bool(CFG.coding)})


async def on_cleanup_agent(app):
    if CFG.coding:
        from .qwen_code_tool import close_shared
        await close_shared()


async def on_startup(app):
    global HUB
    if not ARGS.stub:
        from .cascade import TTSHub
        HUB = TTSHub(asyncio.get_running_loop(), ARGS.voice, ARGS.tts_engine)
        await HUB.wait_ready()
        voice_choice.start(ARGS.tts_engine, ARGS.voice)   # Nova: what /api/voices calls the default
        asyncio.get_running_loop().run_in_executor(None, voice_choice.refresh)   # Nova: a persona's voice the server lacks is noticed at once
        phrase_render.idle = lambda: HUB.idle() and not drawer._session_state().get("busy")   # Nova: clips of other voices are rendered then
    from .core_tools import CORE_TOOL_NAMES   # Nova: the plugin registry is built before the abilities start
    if (line := plugins.summary(plugins.start(CORE_TOOL_NAMES))): print(line, flush=True)
    INGRESS.extend(await ingress.start(plugins.ingress_listeners(), add_plugin_routes))   # Nova: a proxy's own socket
    gpu_stats.cards()                                   # Nova: starts the first GPU reading, so the drawer's first poll has the cards
    drawer._private_texts()                             # Nova: read once now, so a nova.toml that breaks later still has a list to hide
    for line in startup_notices(): print(line, flush=True)   # Nova: settings and flags that moved into plugins
    from .summarise import no_helper_notice   # Nova: summarise is on and no plugin gives it a helper
    if (line := no_helper_notice()): print(line, flush=True)
    from .handoffs import open_task_registry; open_task_registry()   # Nova: tasks.json, so what a restart stopped is reported
    await plugins.emit("server_start")                  # Nova
    print(f"speakrail{' (stub mode, no models)' if ARGS.stub else ''}: open http://{ARGS.host}:{ARGS.port}/", flush=True)


async def on_cleanup(app):
    await ingress.stop(INGRESS)                         # Nova: a proxy's socket stops first
    INGRESS.clear()
    from .handoffs import stop_task_registry            # Nova: hand-offs still running end with the server
    phrase_render.stop_all()                              # Nova
    try: await plugins.emit("server_stop")              # Nova
    finally: await stop_task_registry()                 # Nova: whatever the plugins' stop did


def add_routes(app, *, direct: bool = True):
    """Nova: every route of the server. `direct` is the main listener; a plugin's socket serves
    the page and its API, but not the measurement UI nor the engine controls, which belong to the
    owner of this machine (harness/ingress.py)."""
    app.router.add_get("/v1/live/sessions", live_handler(make_live_session, GATE))
    if direct:
        add_control_routes(app, GATE, "")
        add_control_routes(app, GATE, "/live")                # for reverse proxies that mount the UI there
    drawer.add_routes(app); drawer.add_routes(app, "/live")   # amd-port: settings drawer: /api/*, all behind the access key
    add_page_routes(app)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/live/ws", ws_handler)
    if direct:
        app.router.add_get("/debug", lambda r: web.HTTPFound("/debug/"))
        app.router.add_get("/debug/", page("index.html"))
        app.router.add_get("/debug/ws", ws_handler)
        app.router.add_static("/debug/static", os.path.join(HERE, "web"))
        # the coding agent's page: on the main listener only, as it is a shell on this machine
        app.router.add_get("/agent", lambda r: web.HTTPFound("/agent/"))
        app.router.add_get("/agent/", page("agent/index.html"))
        app.router.add_get("/agent/info", agent_info)
        app.router.add_get("/live/agent/info", agent_info)
        app.router.add_get("/agent/ws", agent_ws_handler)
        app.router.add_static("/agent/static", os.path.join(HERE, "web", "agent"))
        app.router.add_get("/live/agent/", page("agent/index.html"))          # the same page under /live/, as the voice UI
        app.router.add_get("/live/agent/ws", agent_ws_handler)
        app.router.add_static("/live/agent/static", os.path.join(HERE, "web", "agent"))


def add_plugin_routes(app):
    """Nova: what a plugin's listener serves, which faces a proxy and everyone it lets in."""
    add_routes(app, direct=False)


def make_app():
    app = web.Application()
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    if GATE:
        app.on_cleanup.append(lambda _: GATE.close())
    app.on_cleanup.append(on_cleanup_agent)
    add_routes(app)
    return app


def main():
    global ARGS, GATE
    ap = argparse.ArgumentParser()
    ap.add_argument("--stub", action="store_true", help="no models: fake ASR / turn head / LLM / TTS, to try the UI")
    ap.add_argument("--port", type=int, default=CFG.ui_port)
    ap.add_argument("--host", default=CFG.ui_host)
    ap.add_argument("--tts-engine", default=CFG.tts_engine, choices=["breeze", "pocket"],
                    help="TTS backend at TTS_URL: breeze (Breeze TTS 2 API) or pocket (Pocket TTS on audiocpp_server, model TTS_MODEL)")
    ap.add_argument("--voice", default=CFG.voice,
                    help="breeze: reference wav, its transcript next to it as .txt; pocket: a voice name (alba, ...) or a wav to clone")
    ap.add_argument("--persona", default=CFG.persona, choices=persona.names())
    ap.add_argument("--sessions-dir", default=CFG.sessions_dir,
                    help="save each session's event log, context and audio recording here ('' = off, the default)")
    # turn taking
    ap.add_argument("--silence-ms", type=int, default=CFG.silence_ms,
                    help="silence fallback in ms after words with no head fire (0 = only the turn head ends a turn)")
    ap.add_argument("--barge", default="duck", choices=["off", "duck", "word", "head"],
                    help="user speaks over a reply: duck = lower our volume, the model decides")
    ap.add_argument("--safety-yield-s", type=float, default=1.5, help="yield if the model keeps listening through this much speech (0 = off)")
    ap.add_argument("--undo-words", type=int, default=2, help="undo a reply if the user goes on while <= this many of its words played")
    # the model
    ap.add_argument("--mt-url", default=CFG.llm_url)
    ap.add_argument("--notes", action="store_true", default=CFG.notes,
                    help="listening notes: the base model takes notes while the user speaks")
    ap.add_argument("--no-notes", dest="notes", action="store_false")
    ap.add_argument("--no-interject", action="store_true", default=not CFG.interject,
                    help="never offer <interject> (short remarks while the user keeps talking)")
    ap.add_argument("--no-phrase-cache", action="store_true", help="never play a first clause from pre-rendered clips")
    # tools
    ap.add_argument("--search", default="on", choices=["on", "off", *OLD_SEARCH_BACKENDS],   # Nova: a backend name means on
                    help="off: no web search in any session (the backend is the search plugin's setting)")
    for flag, now in MOVED_SWITCHES.items():              # Nova: accepted and ignored; the start-up notice names them
        ap.add_argument(flag, action="store_true", default=None, help=f"no longer read: set {now}")
    for flag, now in MOVED_FLAGS.items():                 # Nova: accepted and ignored; the start-up notice names them
        ap.add_argument(flag, default=None, help=f"no longer read: set {now}")
    ARGS = ap.parse_args()
    ARGS.voice = effective_voice(ARGS.voice)   # Nova: female_a is retired; a config that still names it gets heart
    if ARGS.voice != CFG.voice:
        object.__setattr__(CFG, "voice", ARGS.voice)
    ARGS.persona_default = CFG.persona
    try:    # Nova: --host can differ from the setting `speakrail run` checked
        check_binding(ARGS.host, CFG.require_key)
        check_key_strength(CFG.require_key)
    except ValueError as e:
        print(f"Error   {e}", flush=True)
        raise SystemExit(1)     # 1 is setup to fix, as for `speakrail run`; ap.error would exit 2, a busy GPU
    if not ARGS.stub and not ARGS.voice and ARGS.tts_engine == "breeze":
        ap.error("--voice (or VOICE) is required for Breeze unless --stub")
    if CFG.host_url and not ARGS.stub:
        GATE = Gate(CFG.host_url, secret("SPEAKRAIL_API_TOKEN"), warm=warm_tts)
    app = make_app()
    web.run_app(app, host=ARGS.host, port=ARGS.port, print=None, access_log=None)   # Nova: no request lines: a ?ck= would be in them


if __name__ == "__main__":
    main()
