"""The echo filter (harness/cascade.py: _asr_reader, _echo_heard; harness/session.py:
MicroSession._echo_heard): while the assistant speaks, and shortly after, a transcript word that
her own audio may have put back into the microphone is dropped. Only words her audio has played
count, and none once the user's overlap turn is pinned or she yielded to it, for the rest of that
turn: matching everything she generated dropped the user's own words. A real MicroSession on
handoff_fakes.Live; the reply's playback position is set by the test, not waited for."""

import asyncio
import json
import sys
import time
from pathlib import Path

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import protocol as P

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "nova_core" / "tests"))
import handoff_fakes  # noqa: E402
from handoff_fakes import FakeResponse, Live, speakrail_llm  # noqa: E402

REPLY = "Everything looks fine on my side, so check the volume knob and the app settings."
# word 10 is "volume", word 11 "knob": a word's audio lasts about 6 s at this rate, so a
# playback position set mid-word is seconds away from either neighbour
SPEECH_S_PER_CHAR = 1.0
POSITION_STEP_S = 0.05


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(home=str(tmp_path / "home"))
    monkeypatch.setattr(async_results, "_subs", [])
    monkeypatch.setattr(handoff_fakes, "SPEECH_S_PER_CHAR", SPEECH_S_PER_CHAR)
    return tmp_path


def _model(req):
    """speakrail_llm's decisions; every reply says REPLY"""
    if not req["json"].get("stream"):
        return speakrail_llm(req)
    chunks = [{"choices": [{"text": w + " ", "finish_reason": None}]} for w in REPLY.split()]
    end = {"choices": [{"text": "", "finish_reason": "stop", "stop_reason": P.SPEAK}]}
    return FakeResponse(lines=[f"data: {json.dumps(c)}" for c in [*chunks, end]] + ["data: [DONE]"])


class Mic:
    """the ASR socket: one transcript message per call"""

    def __init__(self, msgs):
        self.msgs = list(msgs)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.msgs:
            raise StopAsyncIteration
        return self.msgs.pop(0)


async def hear(lv, *words):
    """the final transcript brings these words, as the ASR socket delivers them"""
    ws = [{"text": w, "start": lv.audio_ms, "end": lv.audio_ms + 200} for w in words]
    ev = {"type": "transcript", "text": " ".join(words), "words": ws}
    await lv.s._asr_reader(Mic([json.dumps(ev)]), lv.s.asr_gen, 0.0)
    await asyncio.sleep(0.2)  # the decide loop takes them


def played_upto(R, n):
    """move the reply's playback start so that exactly n of its words have played, mid-word"""
    now = time.monotonic()
    hits = []
    for k in range(int(R.audio_s() / POSITION_STEP_S)):
        R.t_play = now - k * POSITION_STEP_S
        if R.played_words(now) == n:
            hits.append(k * POSITION_STEP_S)
    R.t_play = now - (hits[0] + hits[-1]) / 2


def when_played(R, n):
    """the wall time, mid-word, at which exactly n of the reply's words have played"""
    steps = range(int(R.audio_s() / POSITION_STEP_S) + 1)
    hits = [R.t_play + k * POSITION_STEP_S for k in steps]
    hits = [t for t in hits if R.played_words(t) == n]
    return (hits[0] + hits[-1]) / 2


def listening_model(req):
    """_model, but over our speech the model keeps listening"""
    b = req["json"]
    allowed = b.get("allowed_token_ids")
    if b.get("stream") or not allowed or P.SPEAK in allowed or P.LISTEN not in allowed:
        return _model(req)
    top = {f"token_id:{i}": (-0.01 if i == P.LISTEN else -5.0) for i in allowed}
    logprobs = {"tokens": [f"token_id:{P.LISTEN}"], "top_logprobs": [top]}
    return FakeResponse(body={"choices": [{"text": "", "logprobs": logprobs}]})


async def speaking(lv, played):
    """the user asked; the whole reply is generated, its audio made; `played` words have played"""
    lv.http.routes["/v1/completions"] = _model
    lv.start()
    await lv.turn("Is", "it", "on?")
    s = lv.s

    def ready():
        R = s.R
        return R is not None and R.gen_done and R.t_play is not None and all(x.done for x in R.segs)

    assert await lv.until(ready)
    assert s.R.n_words() == len(REPLY.split())
    played_upto(s.R, played)
    return s.R


def run(env, scene):
    async def go():
        lv = Live(env / "session")
        try:
            await scene(lv)
        finally:
            await lv.s.close()
        return lv

    return asyncio.run(go())


def heard(lv):
    return [e["text"] for e in lv.types("word")]


def dropped(lv):
    return [line.split("(echo dropped: ")[1][:-1] for line in lv.s.tl if "(echo dropped: " in line]


def test_words_her_audio_played_are_dropped_as_echo(env):
    async def scene(lv):
        await speaking(lv, 10)
        await hear(lv, "check", "the", "volume")

    lv = run(env, scene)
    assert dropped(lv) == ["check the volume"]
    assert heard(lv) == ["Is", "it", "on?"]


def test_words_her_audio_has_not_played_yet_are_the_users(env):
    async def scene(lv):
        await speaking(lv, 5)  # to "my"
        await hear(lv, "my", "app", "settings")

    lv = run(env, scene)
    assert dropped(lv) == ["my"]
    assert heard(lv)[3:] == ["app", "settings"]


def test_after_she_yields_to_the_user_their_words_are_kept(env):
    async def scene(lv):
        await speaking(lv, 10)
        await hear(lv, "Actually,", "listen")  # over her: the overlap is pinned, the model yields
        assert lv.s.R is None
        await hear(lv, "my", "volume", "is", "up.")

    lv = run(env, scene)
    assert any("(yield: reply cut after word 10)" in line for line in lv.s.tl)
    assert dropped(lv) == []
    assert heard(lv)[3:] == ["Actually,", "listen", "my", "volume", "is", "up."]


def test_while_the_overlap_turn_is_open_the_users_words_are_kept(env):
    async def scene(lv):
        await speaking(lv, 10)
        lv.s.overlap = {"t": time.monotonic(), "k": 10, "text": ""}  # pinned, the model deciding
        await hear(lv, "the", "volume")

    lv = run(env, scene)
    assert dropped(lv) == []
    assert heard(lv)[3:] == ["the", "volume"]


def test_while_the_overlap_turn_is_open_what_she_plays_on_is_still_echo(env):
    """one echo word got through (misheard), so it pinned an overlap, and the model listens while
    her audio plays on: the words played since the overlap began are hers, the ones before it the
    user's to repeat"""

    async def scene(lv):
        R = await speaking(lv, 10)
        lv.http.routes["/v1/completions"] = listening_model
        await hear(lv, "volumes")
        assert lv.s.overlap is not None and lv.s.R is R
        ago = when_played(R, 12) - time.monotonic()  # she has played "knob and" since
        R.t_play -= ago
        lv.s.overlap["t"] -= ago
        await hear(lv, "knob", "and", "volume")
        assert lv.s.overlap is not None and lv.s.R is R

    lv = run(env, scene)
    assert dropped(lv) == ["knob and"]
    assert heard(lv)[3:] == ["volumes", "volume"]


def test_a_reply_cut_without_a_yield_is_echo_only_up_to_the_cut(env):
    """a newer reply replaced it after word 10: what it would have played after the cut never did"""
    got = {}

    async def scene(lv):
        R = await speaking(lv, 10)
        lv.s._stop_reply(R, "replaced")
        got["heard"] = lv.s._echo_heard(when_played(R, 11))

    run(env, scene)
    assert {"check", "volume"} <= got["heard"]
    assert "knob" not in got["heard"]


@pytest.mark.parametrize("cut", [False, True])
def test_her_words_stop_counting_once_the_echo_window_has_passed(env, cut):
    """the window runs from the end of her audio, or from the cut"""
    got = {}

    async def scene(lv):
        R = await speaking(lv, 10)
        if cut:
            lv.s._stop_reply(R, "replaced")
        end = R.t_stop if cut else R.t_play + R.audio_s()
        window = lv.s._echo_window_s()
        got["in"] = lv.s._echo_heard(end + window - 2)
        got["after"] = lv.s._echo_heard(end + window + 2)

    run(env, scene)
    assert "volume" in got["in"]
    assert got["after"] == set()


def test_after_an_early_start_is_undone_the_users_words_are_kept(env):
    """she had said one word when the user went on: the reply is undone and the turn is still
    theirs, so a word of hers they say is theirs too"""

    async def scene(lv):
        await speaking(lv, 1)  # "Everything"
        await hear(lv, "and", "then")
        await hear(lv, "everything", "else")

    lv = run(env, scene)
    assert any("(early start undone: 1 reply words had played" in line for line in lv.s.tl)
    assert dropped(lv) == []
    assert heard(lv)[3:] == ["and", "then", "everything", "else"]


def test_her_echo_is_dropped_while_her_audio_plays_on_after_its_synthesis_ended(env):
    """reply_end goes out once the reply is synthesized, long before its audio has played"""

    async def scene(lv):
        R = await speaking(lv, 10)
        await asyncio.sleep(cascade.ECHO_TAIL_S + 2)  # past reply_end's own tail
        played_upto(R, 10)
        await hear(lv, "check", "the", "volume")

    lv = run(env, scene)
    assert dropped(lv) == ["check the volume"]


def test_the_echo_filter_stops_a_moment_after_her_audio_has_ended(env):
    async def scene(lv):
        R = await speaking(lv, 10)
        await asyncio.sleep(cascade.ECHO_TAIL_S + 2)  # past reply_end's own tail
        R.t_play = time.monotonic() - R.audio_s() - (cascade.ECHO_TAIL_S + 2)
        await hear(lv, "check", "the", "volume")

    lv = run(env, scene)
    assert dropped(lv) == []
    assert heard(lv)[3:] == ["check", "the", "volume"]


def test_a_cut_reply_stops_the_echo_filter_a_moment_after_the_cut(env):
    async def scene(lv):
        R = await speaking(lv, 10)
        lv.s._stop_reply(R, "replaced")
        await asyncio.sleep(cascade.ECHO_TAIL_S + 2)
        await hear(lv, "check", "the", "volume")

    lv = run(env, scene)
    assert dropped(lv) == []
    assert heard(lv)[3:] == ["check", "the", "volume"]
