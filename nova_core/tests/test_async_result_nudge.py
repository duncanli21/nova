"""The result nudge (harness/session.py, _process): an async result nobody has reported yet, and the user quiet, makes the
harness take the turn so the model reports it, unless a reply already mentioned it. A real MicroSession on
handoff_fakes.Live (fake TTS, ASR and vLLM); no hand-off program runs here."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from handoff_fakes import IDLE, SPEAK_P, Live   # noqa: E402
from speakrail.harness import async_results   # noqa: E402

QUIET_FRAMES = 7          # about half a second of quiet head frames: what the old scenarios waited
NUDGE_S = 0.5             # result_nudge_s, down from 5 s so the quiet timer fires within the test


@pytest.fixture
def env(tmp_path, monkeypatch, cfg):
    cfg(home=str(tmp_path / "home"))
    monkeypatch.setattr(async_results, "_subs", [])
    return tmp_path


async def listening(lv):
    """a word, a call, listen: the context ends on that call"""
    lv.start()
    await lv.frames(4, SPEAK_P); lv.words("Hmm")
    assert await lv.until(lambda: ("word", "listen") in lv.decisions())


def test_scenario_nudge_after_listen(env):
    """the nudge fires right after a call that said listen: the result goes back in after that listen, a new speak call
    follows it (no "conflicts with an existing target"), and the forced reply reports it"""
    async def go():
        lv = Live(env / "session")
        await listening(lv)
        lv.s.unreported_results = [{"name": "claude_code", "result": {"task_id": "c1", "answer": "the disk is fine"},
                                    "h": len(lv.s.hist)}]
        lv.s.result_unreported = True; lv.s._push([("nudge",)])
        said = lambda: "".join(e.get("text", "") for e in lv.types("reply_delta"))   # noqa: E731
        assert await lv.until(lambda: "disk is fine" in said(), timeout=3)
        ctx = lv.s.ctx.render()
        await lv.frames(QUIET_FRAMES, IDLE)
        await lv.s.close()
        return lv, said(), ctx

    lv, said, ctx = asyncio.run(go())
    assert lv.types("error") == []
    assert len(lv.types("reply_start")) == 1
    assert lv.s.counters.get("result_nudges") == 1
    assert ("word", "listen") in lv.decisions()
    assert "disk is fine" in said
    # the result went back in once, after the listen call (which stays), and a new speak call follows it
    assert ctx.count('response:claude_code{answer:<|"|>the disk is fine<|"|>,task_id:<|"|>c1<|"|>}') == 1
    assert ('Hmm [->listen]<|tool_response>response:claude_code{answer:<|"|>the disk is fine<|"|>,task_id:<|"|>c1<|"|>}'
            '<tool_response|> [->speak]') in ctx
    assert lv.s.unreported_results == []


def test_scenario_nudge_already_mentioned(env):
    """a reply already told the user the result: the nudge does not take the turn"""
    async def go():
        lv = Live(env / "session")
        await listening(lv)
        lv.s.unreported_results = [{"name": "claude_code", "h": len(lv.s.hist),
                                    "result": {"task_id": "c1", "answer": "the backup finished and the disk is healthy"}}]
        lv.s.hist.append("Assistant: Claude says the backup finished and your disk is healthy.")
        lv.s.result_unreported = True; lv.s._push([("nudge",)])
        await lv.frames(QUIET_FRAMES, IDLE)
        await lv.s.close()
        return lv

    lv = asyncio.run(go())
    assert lv.types("reply_start") == []
    assert lv.types("error") == []
    assert not lv.s.counters.get("result_nudges")
    assert any(x.endswith("(result nudge: the result was already mentioned, no turn taken)") for x in lv.s.tl)
    assert lv.s.unreported_results == []


def test_an_unreported_result_is_nudged_after_quiet_and_rearmed_while_a_reply_plays(env):
    """an async result whose report shares fewer than three content words with it ("disk") stays unreported; a nudge
    that comes while a reply plays cannot take the turn and is re-armed; after result_nudge_s of quiet the nudge
    fires by itself and the harness takes the turn"""

    async def go():
        lv = Live(env / "session", result_nudge_s=NUDGE_S)
        await listening(lv)
        lv.hub.worker.gate = asyncio.Event()                   # the report plays until the nudge has been re-armed
        lv.s._push([("async", "claude_code", {"task_id": "c1", "answer": "The disk is 41% full."})])
        # the result's own report ("Claude says the disk is fine.") is playing
        assert await lv.until(lambda: lv.s.R is not None and not lv.s.R.cut and lv.played)
        lv.s.result_unreported = False                         # as when the quiet timer has just fired
        lv.s._push([("nudge",)])
        assert await lv.until(lambda: lv.s.result_unreported)  # could not take the turn: re-armed
        early = (lv.s.counters.get("result_nudges"), len(lv.types("reply_start")))
        lv.hub.worker.gate.set()
        assert await lv.until(lambda: lv.s.counters.get("result_nudges"), timeout=5)
        await lv.s.close()
        return lv, early

    lv, early = asyncio.run(go())
    assert early == (None, 1)
    assert lv.s.counters.get("result_nudges") == 1
    assert any(x.endswith(f"(result unreported after {NUDGE_S:.0f} s of quiet: the result goes back in, the harness takes "
                          "the turn)") for x in lv.s.tl)
    assert len(lv.types("reply_start")) == 2 and lv.types("error") == []
