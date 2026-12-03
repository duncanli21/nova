"""What an endpoint costs after it fired: the gap to the user's next word, and whether that word
means the endpoint was premature. `Turn.premature` / `Turn.next_gap_ms` were declared and never
written, so every session said `premature: 0` whatever happened."""

import time
from types import SimpleNamespace

import pytest
from speakrail.harness import async_results, cascade
from speakrail.harness import session as ms

SILENT = [0.02, 0.02, 0.02, 0.02, 0.0]


@pytest.fixture(autouse=True)
def _no_leaked_subscriptions(monkeypatch):
    monkeypatch.setattr(async_results, "_subs", [])


class Hub:
    engine = "stub"
    worker = SimpleNamespace(
        device="cpu", stats={"segments": 0, "ttfa_ms": [], "rtf": [], "silent_lead": []}
    )


def make_session(sent, **cfg):
    c = cascade.Cfg(barge_in="off", search="off", **cfg)
    m = ms.MicroCfg(bias={})
    return ms.MicroSession(c, Hub(), sent.append, mcfg=m)


def at_ms(s, ms_):
    """the mic has fed `ms_` milliseconds of audio"""
    s.clock.push(int(ms_ * 16), time.monotonic())


def ended_turn(s, at=3000):
    """a turn that has just ended at mic position `at`"""
    tr = cascade.Turn(0)
    tr.words = [
        {
            "text": "hello",
            "raw": " hello",
            "start": 2000,
            "end": 2900,
            "lag_ms": None,
            "fed_ms": at,
            "t": 1.0,
            "turn": 0,
        }
    ]
    s.turn = tr
    s.rule_open = True
    s.rule_text = ["hello"]
    at_ms(s, at)
    s._close_user_turn(True)
    return tr


def next_word(s, start_ms, text="again"):
    word = {"text": text, "start": start_ms, "end": start_ms + 300}
    s._on_words({"transcript": "", "words": [word]}, time.monotonic())


def gaps(sent):
    return [e for e in sent if e.get("type") == "gap"]


def turns(sent):
    return [e for e in sent if e.get("type") == "turn"]


def test_the_next_word_is_timed_from_the_end_of_the_turn():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 9400)
    assert tr.next_gap_ms == 6400
    assert tr.premature is False


def test_a_word_within_the_premature_window_marks_the_endpoint():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 3250)
    assert tr.next_gap_ms == 250
    assert tr.premature is True


def test_the_window_itself_counts_as_premature():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 3000 + ms.PREMATURE_GAP_MS)
    assert tr.premature is True


def test_one_millisecond_past_the_window_is_not_premature():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 3000 + ms.PREMATURE_GAP_MS + 1)
    assert tr.premature is False


def test_a_word_that_started_before_the_endpoint_is_a_cut_in():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 2870)
    assert tr.next_gap_ms == -130
    assert tr.premature is True


def test_a_word_over_a_reply_that_is_still_playing_is_premature():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    s.R = ms.Reply("speak", 1, tr)
    s.R.segs = [SimpleNamespace(samples=24000 * 5, done=True, text="a long answer")]
    s.R.t_play = time.monotonic()
    next_word(s, 3000 + 4000)  # 4 s: past the window, but 4 s into a 5 s reply
    assert tr.premature is True


def test_the_gap_is_sent_as_its_own_event():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    next_word(s, 3250)
    assert gaps(sent) == [{"type": "gap", "turn": tr.id, "gap_ms": 250, "premature": True}]


def test_the_turn_event_is_sent_again_with_the_gap_in_it():
    sent = []
    s = make_session(sent)
    tr = ended_turn(s, at=3000)
    s._log_turn(tr)  # what the reply's end does
    next_word(s, 9400)
    assert [t["next_gap_ms"] for t in turns(sent)] == [None, 6400]


def test_the_session_counts_its_premature_endpoints():
    sent = []
    s = make_session(sent)
    ended_turn(s, at=3000)
    next_word(s, 3150)
    assert s.counters["premature"] == 1


def test_a_word_that_arrives_without_an_earlier_turn_measures_nothing():
    sent = []
    s = make_session(sent)
    next_word(s, 1000)
    assert gaps(sent) == [] and s.counters["premature"] == 0


def test_a_turn_is_logged_once_when_its_reply_ends():
    import asyncio

    sent = []
    s = make_session(sent)

    async def go():
        tr = ended_turn(s, at=3000)
        tr.reply = "hi"
        s.R = ms.Reply("speak", 1, tr)
        s.R.segs = [SimpleNamespace(samples=24000, done=True, text="hi")]
        s.R.gen_done = True
        s.note_play_start(1, 0)
        s._maybe_finished(s.R)

    asyncio.run(go())
    assert len(turns(sent)) == 1
    assert turns(sent)[0]["reply"] == "hi"
