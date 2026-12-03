"""summarise-instead-of-reset: the background summary at 80 % of max_ctx, the swap of the context, the fall-back to the
wipe, and that a default config never calls Hermes. The helper is a fake provider of the helper slot; no network, no GPU.
(The memory tests that shared this file moved to plugins/memory/tests.)"""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from speakrail.harness import session as MS, summarise as SM   # noqa: E402
from speakrail.harness.cascade import Cfg   # noqa: E402
import test_session as T   # noqa: E402  -- imported here, not inside a test: a module first imported under a patched CFG would keep it
import helper_fake as HF   # noqa: E402


@pytest.fixture
def mem(tmp_path):
    return tmp_path


@pytest.fixture
def fake_helper(tmp_path):
    """fake_helper(answer, calls=None): the summarise job's helper is a fake provider of the helper slot (helper_fake.py)"""
    with HF.provider(tmp_path) as answer: yield answer


def run(coro): return asyncio.run(coro)


# ------------------------------------------------------------------ summarise instead of reset
def test_pick_split_and_pairs():
    h = ["User: a", "Assistant: b", "User: c", "Assistant: d", "Assistant called x({}) -> {}", "Assistant: e", "User: f", "Assistant: g", "User: h"]
    assert SM.pick_split(h, 2) == 6 and SM.pick_split(h, 4) == 2 and SM.pick_split(h[:3], 6) is None and SM.pick_split(h, 100) is None
    assert SM.pairs(h[6:]) == [("f", "g")] and SM.pairs(h[:6]) == [("a", "b"), ("c", "d")]
    assert SM.clip("x " * 500, 50).endswith("…") and len(SM.clip("x " * 500, 50)) <= 50


def make_session(tmp_path, **kw):
    d = tmp_path / "sess"; d.mkdir()
    events = []
    s = MS.MicroSession(Cfg(delay_ms=480, barge_in="off", search="off"), T.FakeHub(), events.append, log_dir=str(d), mcfg=MS.MicroCfg(**kw))
    s.http = None
    return s, events


def fill(s, n_turns):
    P = MS.P
    for i in range(n_turns):
        u = f"question number {i} about " + "something interesting " * 6
        a = f"answer number {i} with " + "plenty of detail " * 10
        s.hist += ["User: " + u.strip(), "Assistant: " + a.strip()]
        for w in u.split(): s.ctx.word(w)
        s.ctx.input_token("<complete>"); s.ctx.call(P.SPEAK, "idle")
        s.ctx.reply_text(a.strip(), loss=False); s.ctx.end_reply(loss=False)


def test_session_summarises_in_background_then_swaps_context(mem, tmp_path, fake_helper, cfg):
    s, events = make_session(tmp_path)
    fill(s, 12); n0 = len(s.ctx.ids)
    cfg(max_ctx=int(n0 / 0.82), summarise=True, summarise_keep=4)
    calls = []
    fake_helper("The user asked a dozen questions; nothing is left open and they like short answers.", calls)
    async def go():
        s.http = None
        await s._process([])                                    # at 82 %: starts the summary, does NOT wait for it and does not reset
        assert s._summ_task is not None and s.n_resets == 0 and s.conv_summary == "" and len(s.ctx.ids) == n0
        await asyncio.sleep(0.05); assert s._summ_ready is not None
        await s._process([])                                    # between turns with a ready summary: swapped
    run(go())
    assert s.n_summaries == 1 and s.n_resets == 0 and len(s.ctx.ids) < n0
    assert len(s.hist) == 4 and all(l.startswith(p) for l, p in zip(s.hist, ("User: question number 10", "Assistant: answer number 10",
                                                                           "User: question number 11", "Assistant: answer number 11")))
    r = s.ctx.render(); assert "Earlier in this conversation" in r and "dozen questions" in r and "question number 11" in r and "question number 3 " not in r
    assert "question number 3" in calls[0][0] and "question number 11" not in calls[0][0], "only the older part goes to the helper"
    assert calls[0][1] == cfg().summarise_timeout_s, "the helper is given summarise_timeout_s as its limit"
    assert any(e.get("type") == "summarised" for e in events) and Path(s.log_dir, "context_before_summary_1.txt").exists()
    full = s.system; assert "dozen questions" in full


def test_session_falls_back_to_reset_when_haiku_fails(mem, tmp_path, fake_helper, cfg):
    s, events = make_session(tmp_path)
    fill(s, 12); n0 = len(s.ctx.ids)
    cfg(max_ctx=int(n0 / 0.82), summarise=True, summarise_keep=4)
    fake_helper(None)
    async def go():
        await s._process([]); await asyncio.sleep(0.05)
        assert s._summ_ready is None and s.n_resets == 0 and len(s.ctx.ids) == n0, "below 85 %: nothing is wiped yet"
        cfg(max_ctx=int(n0 / 0.9))                              # 90 %: the old guard
        await s._process([])
    run(go())
    assert s.n_resets == 1 and s.n_summaries == 0 and s.hist == [] and len(s.ctx.ids) < n0


def session_state(s):
    return {"ready": s._summ_ready, "retry_n": s._summ_retry_n, "resets": s.n_resets, "summaries": s.n_summaries,
            "hist": len(s.hist), "ids": len(s.ctx.ids), "conv_summary": s.conv_summary}


@pytest.mark.parametrize("mode", ["no helper", "helper gives None", "helper raises", "helper hangs"])
def test_a_summary_that_cannot_be_made_leaves_the_context_for_the_old_wipe(mode, mem, tmp_path, fake_helper, cfg, monkeypatch):
    """the state after each failure is the one a failed hermes_run.ask gave before the helper slot (this test's literals
    were taken from the old code with hermes_run.ask faked to None): one retry-less failure, no wipe below 85 %, the wipe at 90 %"""
    from speakrail import plugins
    s, _ = make_session(tmp_path)
    fill(s, 12); n0 = len(s.ctx.ids); hist0 = len(s.hist)
    cfg(max_ctx=int(n0 / 0.82), summarise=True, summarise_keep=4, summarise_timeout_s=0.1)
    monkeypatch.setattr(SM, "HELPER_MARGIN_S", 0.1)
    if mode == "no helper": plugins.activate(plugins.Registry())
    else: fake_helper({"helper gives None": None, "helper raises": RuntimeError("boom"), "helper hangs": HF.HANG}[mode])
    async def go():
        await s._process([]); await asyncio.sleep(0.5)
        first = session_state(s)
        cfg(max_ctx=int(n0 / 0.9))
        await s._process([])
        return first, session_state(s)
    first, wiped = run(go())
    assert first == {"ready": None, "retry_n": 10 ** 9, "resets": 0, "summaries": 0, "hist": hist0, "ids": n0, "conv_summary": ""}
    assert wiped["resets"] == 1 and wiped["summaries"] == 0 and wiped["hist"] == 0 and wiped["ids"] < n0 and wiped["ready"] is None


def test_session_waits_for_a_pending_summary_before_the_85_percent_reset(mem, tmp_path, fake_helper, cfg):
    s, _ = make_session(tmp_path)
    fill(s, 12); n0 = len(s.ctx.ids); cfg(max_ctx=int(n0 / 0.9), summarise=True, summarise_keep=4)
    async def slow(prompt): await asyncio.sleep(0.2); return "A fine summary of the earlier part of the conversation."
    fake_helper(slow)
    async def go():
        await s._process([]); assert s.n_resets == 0 and s._summ_task is not None        # 90 % but the summary is on its way
        await asyncio.sleep(0.3); await s._process([])
    run(go()); assert s.n_resets == 0 and s.n_summaries == 1


def test_summarise_off_or_unset_limit_changes_nothing(mem, tmp_path, fake_helper, cfg):
    s, _ = make_session(tmp_path); fill(s, 12); calls = []; fake_helper("x" * 50, calls)
    run(s._process([])); assert s._summ_task is None and not calls                         # no max_ctx: no trigger
    cfg(max_ctx=len(s.ctx.ids) + 10, summarise=False)
    async def go(): await s._process([]); await asyncio.sleep(0.05)
    run(go()); assert not calls and s.n_summaries == 0

def test_prompt_has_the_summary_block_last(mem, tmp_path):
    s, _ = make_session(tmp_path)
    s.conv_summary = "They were planning dinner."
    text = s._system_text()
    assert "talking with" not in text and "Earlier in this conversation" in text and "planning dinner" in text


# ------------------------------------------------------------------ the job that calls a hosted model is off by default
def test_a_default_config_switches_summarising_off():
    from speakrail import config
    assert config.Config().summarise is False and config.CFG.summarise is False
    assert config.load(env={"SPEAKRAIL_SUMMARISE": "1"}).summarise is True


def test_a_default_config_near_the_context_limit_resets_without_calling_hermes(mem, tmp_path, fake_helper, cfg):
    calls = []; fake_helper("x" * 50, calls)   # the helper slot is the one way a summary reaches Hermes
    s, _ = make_session(tmp_path)
    fill(s, 12); n0 = len(s.ctx.ids)
    cfg(max_ctx=int(n0 / 0.9), summarise_keep=4)
    async def go(): await s._process([]); await asyncio.sleep(0.05)
    run(go())
    assert calls == [] and s._summ_task is None and s.n_summaries == 0 and s.n_resets == 1

