"""The phrase cache of a voice other than the one Nova started with: a voice without clips speaks
at once from live TTS, its clips are rendered in the background only while nothing is spoken, and
the drawer's state shows how far that has got."""

import asyncio

import pytest
from speakrail.harness import async_results, cascade, drawer, phrase_render, voice_choice
from speakrail.harness import phrase_cache as pc_mod
from speakrail.harness import session as ms
from speakrail.harness.phrase_cache import read_index

RealCache = pc_mod.PhraseCache
PHRASES = ["Okay,", "Sure.", "One sec,"]
started = []  # the jobs a test started; none runs by itself
CLIP = b"\x01\x00" * 100


class FakeCache:
    """a phrase cache that renders by writing a clip file, with no TTS server"""

    made = []

    def __init__(self, ref, seed=42, cfg_scale=1.0, instruction=None, tmp=None):
        self.ref = ref
        self.index = {}
        self.pcm = {}
        self.rendered = []
        self.dir = FakeCache.folder
        FakeCache.made.append(self)

    def load(self):
        return self

    def get(self, segment):
        return self.pcm.get(" ".join(segment.split()))

    def _render_one(self, text, url=None, tries=500, abort=None):
        self.rendered.append((text, tries))
        return CLIP

    @staticmethod
    def trim_lead(pcm):
        return pcm


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(
        home=str(tmp_path / "home"),
        settings_file=str(tmp_path / "settings.json"),
        tts_engine="breeze",
        voice="alpha",
        persona="nova",
        wake_on="off",
        wake="",
    )
    FakeCache.folder = tmp_path
    FakeCache.made = []
    monkeypatch.setattr(voice_choice, "_engine", "breeze")
    monkeypatch.setattr(pc_mod, "PhraseCache", FakeCache)
    monkeypatch.setattr(pc_mod, "phrases_list", lambda: PHRASES)
    monkeypatch.setattr(phrase_render, "_jobs", {})
    monkeypatch.setattr(phrase_render, "IDLE_POLL_S", 0.01)
    monkeypatch.setattr(phrase_render, "idle", phrase_render._never_idle)
    started.clear()
    monkeypatch.setattr(phrase_render.RenderJob, "start", lambda self: started.append(self))
    monkeypatch.setattr(drawer, "_sess", None)
    monkeypatch.setattr(async_results, "_subs", [])  # a session here must not outlive the test
    return tmp_path


def job(cache, busy=lambda: False, voice="beta"):
    return phrase_render.RenderJob(voice, cache, PHRASES, busy)


def test_a_job_renders_the_missing_phrases_one_by_one_and_serves_each_at_once(env):
    cache = FakeCache("beta")
    cache.index["Okay,"] = "clip.pcm"
    renderer = job(cache)
    renderer.run()
    assert cache.rendered == [("Sure.", 1), ("One sec,", 1)]  # one attempt each, no retry on busy
    assert cache.pcm == {"Sure.": CLIP, "One sec,": CLIP}
    assert set(read_index(cache.dir)) == {"Okay,", "Sure.", "One sec,"}
    assert renderer.progress() == {"rendered": 3, "total": 3, "state": "done"}


def test_a_job_renders_nothing_while_tts_or_the_session_is_busy(env, monkeypatch):
    cache = FakeCache("beta")
    asks = []
    waited = []

    def busy():
        asks.append(len(cache.rendered))
        return len(asks) <= 3  # busy for the first three looks, then idle

    renderer = job(cache, busy)
    original = renderer._halt.wait

    def wait(seconds):
        waited.append(renderer.progress()["state"])
        return original(seconds)

    monkeypatch.setattr(renderer._halt, "wait", wait, raising=False)
    renderer.run()
    assert asks[:3] == [0, 0, 0]  # nothing rendered during the busy looks
    assert waited == ["waiting"] * 3
    assert [text for text, _ in cache.rendered] == PHRASES


def test_it_looks_again_before_every_phrase_not_only_once(env):
    cache = FakeCache("beta")
    looks = []

    def busy():
        looks.append([text for text, _ in cache.rendered])
        return False

    job(cache, busy).run()
    # before each request, and again between its chunks (abort) while one is made
    assert looks[0] == [] and looks[-1] == ["Okay,", "Sure."]
    assert [text for text, _ in cache.rendered] == PHRASES


def test_a_job_that_is_stopped_while_waiting_renders_nothing_more(env):
    cache = FakeCache("beta")
    renderer = job(cache, lambda: True)
    renderer.stop()
    renderer.run()
    assert cache.rendered == [] and renderer.progress()["state"] == "waiting"


def test_a_failing_render_ends_the_job_with_a_fixed_state_and_no_exception_text(env, capsys):
    cache = FakeCache("beta")

    def boom(text, url=None, tries=500, abort=None):
        raise RuntimeError("secret detail")

    cache._render_one = boom
    renderer = job(cache)
    renderer.run()
    assert renderer.progress() == {"rendered": 0, "total": 3, "state": "failed"}
    assert "secret detail" not in str(drawer.snapshot())


def test_a_reply_that_begins_mid_render_drops_the_request_and_no_clip_is_kept(env):
    cache = FakeCache("beta")
    speaking = []

    def render(text, url=None, tries=500, abort=None):
        cache.rendered.append((text, tries))
        speaking.append(True)  # the reply starts while the server is still sending the clip
        if abort():
            raise pc_mod.Aborted()
        return CLIP

    cache._render_one = render
    renderer = job(cache, lambda: bool(speaking))
    renderer._halt.wait = lambda seconds: True  # it would wait for the next quiet moment
    renderer.run()
    assert cache.rendered == [("Okay,", 1)]
    assert cache.index == {} and cache.pcm == {}
    assert not (cache.dir / "index.json").exists()
    assert renderer.progress()["state"] == "waiting"


def test_a_busy_server_is_not_a_failure_and_is_not_retried_in_a_loop(env, monkeypatch):
    import requests

    cache = FakeCache("beta")
    answers = [409, 200, 200, 200]

    def render(text, url=None, tries=500, abort=None):
        cache.rendered.append((text, tries))
        if answers.pop(0) == 409:
            response = requests.Response()
            response.status_code = 409
            raise requests.HTTPError(response=response)
        return CLIP

    cache._render_one = render
    renderer = job(cache)
    original = renderer._halt.wait
    monkeypatch.setattr(renderer._halt, "wait", lambda s: original(0), raising=False)
    renderer.run()
    assert cache.rendered[:2] == [
        ("Okay,", 1),
        ("Okay,", 1),
    ]  # asked again later, not at once in a loop
    assert renderer.progress()["state"] == "done"


def test_the_request_is_one_attempt_on_a_busy_server_and_drops_when_asked(monkeypatch, tmp_path):
    import requests

    posted = []

    class Busy:
        status_code = 409

        def close(self):
            pass

        def raise_for_status(self):
            raise requests.HTTPError(response=self)

    monkeypatch.setattr(requests, "post", lambda *a, **k: posted.append(1) or Busy())
    cache = RealCache.__new__(RealCache)
    cache.ref, cache.seed, cache.cfg_scale, cache.instruction = "beta", 42, 1.0, None
    with pytest.raises(requests.HTTPError):
        cache._render_one("Okay,", tries=1)
    assert posted == [1]

    closed = []

    class Streaming:
        status_code = 200

        def close(self):
            closed.append(True)

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=None):
            yield b"\x00\x00"
            yield b"\x00\x00"

    monkeypatch.setattr(requests, "post", lambda *a, **k: Streaming())
    with pytest.raises(pc_mod.Aborted):
        cache._render_one("Okay,", tries=1, abort=lambda: True)
    assert closed == [True]


def test_the_pocket_request_is_one_attempt_and_drops_when_asked(monkeypatch):
    import requests

    closed = []

    class Streaming:
        status_code = 200

        def close(self):
            closed.append(True)

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size=None):
            yield b"\x00\x00"

    monkeypatch.setattr(requests, "post", lambda *a, **k: Streaming())
    cache = pc_mod.PocketPhraseCache.__new__(pc_mod.PocketPhraseCache)
    cache.model, cache.voice_args = "pocket-tts", {}
    with pytest.raises(pc_mod.Aborted):
        cache._render_one("Hmm.", tries=1, abort=lambda: True)
    assert closed == [True]


def test_the_index_is_written_whole_and_a_corrupt_one_is_empty_not_a_reason_to_turn_off(
    env, monkeypatch
):
    folder = env / "clips"
    folder.mkdir()
    pc_mod.write_index(folder, {"Okay,": "a.pcm"})
    assert pc_mod.read_index(folder) == {"Okay,": "a.pcm"}
    assert not (folder / "index.json.tmp").exists()
    (folder / "index.json").write_text('{"Okay,": "a.p')  # a stop in the middle of a write
    assert pc_mod.read_index(folder) == {}
    (folder / "index.json").write_text("[1]")
    assert pc_mod.read_index(folder) == {}
    assert pc_mod.read_index(env / "missing") == {}


def test_a_cache_over_a_corrupt_index_loads_empty_and_stays_on(env, monkeypatch, tmp_path, cfg):
    monkeypatch.setattr(pc_mod, "ROOT", tmp_path / "root")
    cfg(breeze_voices_dir=str(tmp_path / "none"))
    first = RealCache("beta")
    first.dir.mkdir(parents=True)
    (first.dir / "index.json").write_text("{ half")
    again = RealCache("beta")
    assert again.index == {}


def test_the_state_json_shows_each_voice_being_rendered(env):
    cache = FakeCache("beta")
    renderer = job(cache)
    phrase_render._jobs["beta"] = renderer
    assert drawer.snapshot()["phrase_cache"] == {
        "beta": {"rendered": 0, "total": 3, "state": "waiting"}
    }
    renderer.run()
    assert drawer.snapshot()["phrase_cache"]["beta"]["state"] == "done"


def test_start_makes_one_job_per_voice(env):
    cache = FakeCache("beta")
    first = phrase_render.start("beta", cache, PHRASES)
    again = phrase_render.start("beta", cache, PHRASES)
    assert first is again and started == [first]


def test_nothing_is_rendered_until_the_server_says_when_it_is_idle(env, monkeypatch):
    cache = FakeCache("beta")
    renderer = phrase_render.start("beta", cache, PHRASES)
    assert renderer.busy() is True
    monkeypatch.setattr(phrase_render, "idle", lambda: True)
    assert renderer.busy() is False


def test_stop_all_ends_every_job(env):
    cache = FakeCache("beta")
    phrase_render.start("beta", cache, PHRASES)
    phrase_render.stop_all()
    assert phrase_render._jobs["beta"]._halt.is_set()


# ---------------------------------------------------------------- in a session
class Worker:
    ref = "alpha"
    seed = 42
    cfg_scale = 1.0
    instruction = None
    device = "cpu"

    def __init__(self):
        self.said = []

    def say(self, seg):
        self.said.append((seg.text, seg.voice))


class Hub:
    engine = "breeze"

    def __init__(self):
        self.worker = Worker()

    def idle(self):
        return True


def session():
    s = ms.MicroSession(
        cascade.Cfg(search="off"), Hub(), lambda *_: None, mcfg=ms.MicroCfg(bias={})
    )
    return s


async def speak(s, text):
    reply = ms.Reply("speak", 1, cascade.Turn(-1))
    s._speak_text(reply, text)
    s._flush(reply, final=False)
    await asyncio.sleep(0)  # the clip of a cache hit is played on the loop's next turn


def test_a_voice_with_no_clips_speaks_at_once_from_live_tts_and_starts_its_cache(env, cfg):
    cfg(voice="beta")

    async def scene():
        s = session()
        await speak(s, "Okay, that is done. ")
        return s

    s = asyncio.run(scene())
    assert s.hub.worker.said == [("Okay,", "beta")]  # a miss falls back to the live request
    assert s.counters["phrase_cache_misses"] == 1 and s.counters["phrase_cache_hits"] == 0
    assert list(phrase_render._jobs) == ["beta"]


def test_a_voice_with_a_clip_plays_it_and_the_clip_belongs_to_that_voice_only(env, cfg):
    cfg(voice="beta")

    async def scene():
        s = session()
        s.hub.phrase_cache = type("Stub", (), {"get": lambda self, seg: b"\x02\x00" * 10})()
        s.hub.voice_caches = {}
        cache = FakeCache("beta")
        cache.pcm["Okay,"] = CLIP
        s.hub.voice_caches["beta"] = cache
        await speak(s, "Okay, that is done. ")
        return s

    s = asyncio.run(scene())
    assert s.hub.worker.said == []  # the first clause came from beta's clip, not alpha's cache
    assert s.counters["phrase_cache_hits"] == 1


def test_the_voice_the_worker_started_with_uses_its_own_cache_and_starts_no_job(env):
    async def scene():
        s = session()
        await speak(s, "Okay, that is done. ")
        return s

    s = asyncio.run(scene())
    assert s.hub.worker.said == [("Okay,", "alpha")]
    assert phrase_render._jobs == {} and len(FakeCache.made) == 1
