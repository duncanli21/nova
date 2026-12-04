"""The reply's first audio waits while the turn head hears the user speaking again.

Nothing is sent while the head hears speech; the audio plays when the user stops or the cap runs
out, and is dropped when the turn is undone."""

import asyncio
import time
from types import SimpleNamespace

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

QUIET = [0.02, 0.02, 0.02, 0.02, 0.0]
LOUD = [0.95, 0.02, 0.02, 0.02, 0.0]
PCM = b"\x01\x00" * 480


@pytest.fixture(autouse=True)
def _no_leaked_subscriptions(monkeypatch):
    monkeypatch.setattr(async_results, "_subs", [])


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu",
        stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []},
        kill=lambda utt: None,
    )


def make(**settings):
    sent = []
    s = ms.MicroSession(
        cascade.Cfg(barge_in="head", search="off"),
        Hub(),
        sent.append,
        mcfg=ms.MicroCfg(bias={}, **settings),
    )
    R = ms.Reply("speak", 1, cascade.Turn(1))
    R.ctx_snapshot = s._snapshot()
    s.R = R
    s.speaking = True
    s.turn = R.turn
    return s, R, sent


def head(s, p):
    now = time.monotonic()
    s._on_head({"type": "turn", "t": now * 1000, "p": p}, now, 0.0)


def audio(s, R):
    s.on_tts_audio(SimpleNamespace(utt=R.utt), PCM)


def pcm_sent(sent):
    return [x for x in sent if isinstance(x, (bytes, bytearray))]


def holds(sent):
    return [
        (e["state"], e["how"])
        for e in sent
        if isinstance(e, dict) and e.get("type") == "hold_audio"
    ]


def test_a_quiet_head_sends_the_first_audio_at_once_and_holds_nothing():
    async def go():
        s, R, sent = make()
        head(s, QUIET)
        audio(s, R)
        assert len(pcm_sent(sent)) == 1 and R.fa_handle is None and holds(sent) == []
        head(s, LOUD)  # the user speaks later: audio that has played is not held
        audio(s, R)
        assert len(pcm_sent(sent)) == 2

    asyncio.run(go())


def test_no_head_frame_yet_sends_at_once():
    async def go():
        s, R, sent = make()
        audio(s, R)
        assert len(pcm_sent(sent)) == 1

    asyncio.run(go())


def test_a_loud_head_holds_the_first_audio_and_an_undo_means_nothing_is_ever_sent():
    async def go():
        s, R, sent = make()
        head(s, LOUD)
        audio(s, R)
        audio(s, R)
        assert pcm_sent(sent) == [] and holds(sent) == [("start", None)]
        # the user's word arrives: the early start is undone, as for a reply that has played nothing
        await s._overlap(R, [("word", "hundred", {"start": 1000, "end": 1400})])
        assert R.cut and R.turn.cut == "undo" and holds(sent)[-1] == ("end", "undone")
        audio(s, R)  # TTS chunks that were still in flight are dropped
        head(s, QUIET)
        head(s, QUIET)
        head(s, QUIET)
        await asyncio.sleep(0.05)
        assert pcm_sent(sent) == []

    asyncio.run(go())


def test_the_held_audio_plays_in_order_once_the_head_has_been_quiet_two_frames():
    async def go():
        s, R, sent = make()
        head(s, LOUD)
        audio(s, R)
        audio(s, R)
        head(s, QUIET)
        assert pcm_sent(sent) == []  # one quiet frame is not a stop
        head(s, LOUD)
        head(s, QUIET)
        assert pcm_sent(sent) == []  # a loud frame restarts the count
        head(s, QUIET)
        assert len(pcm_sent(sent)) == 2 and holds(sent)[-1] == ("end", "user stopped")
        audio(s, R)
        assert len(pcm_sent(sent)) == 3  # and later audio goes straight out
        assert s.counters["first_audio_holds"] == 1 and s.counters["first_audio_released"] == 1

    asyncio.run(go())


def test_the_cap_plays_the_held_audio_while_the_user_still_speaks():
    async def go():
        s, R, sent = make(hold_first_audio_max_ms=60)
        head(s, LOUD)
        audio(s, R)
        assert pcm_sent(sent) == []
        await asyncio.sleep(0.15)
        assert len(pcm_sent(sent)) == 1 and holds(sent)[-1][1] == "cap"
        head(s, LOUD)  # the hold is over; the head no longer holds anything
        audio(s, R)
        assert len(pcm_sent(sent)) == 2

    asyncio.run(go())


def test_the_setting_off_never_holds():
    async def go():
        s, R, sent = make(hold_first_audio=False)
        head(s, LOUD)
        audio(s, R)
        assert len(pcm_sent(sent)) == 1

    asyncio.run(go())


def test_the_threshold_decides_what_the_head_hears():
    async def go():
        s, R, sent = make(hold_first_audio_tau=0.97)
        head(s, LOUD)  # 0.95: below the bar
        audio(s, R)
        assert len(pcm_sent(sent)) == 1

    asyncio.run(go())


def test_a_stale_head_frame_does_not_hold():
    async def go():
        s, R, sent = make()
        head(s, LOUD)
        s.head_t -= 5.0
        audio(s, R)
        assert len(pcm_sent(sent)) == 1

    asyncio.run(go())


def test_a_reply_that_is_stopped_while_held_drops_its_audio():
    async def go():
        s, R, sent = make()
        head(s, LOUD)
        audio(s, R)
        s._stop_reply(R, "yield")
        assert (
            holds(sent)[-1] == ("end", "stopped") and pcm_sent(sent) == [] and R.fa_handle is None
        )

    asyncio.run(go())


def test_a_speculative_reply_released_while_the_head_hears_the_user_is_held_too():
    async def go():
        s, R, sent = make()
        s.R = None
        R.held = True
        head(s, LOUD)
        R.held_pcm.append(PCM)  # buffered by the speculation
        s._adopt_reply(R)
        assert pcm_sent(sent) == [] and holds(sent) == [("start", None)]

    asyncio.run(go())
