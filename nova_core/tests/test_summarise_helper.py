"""summarise asks the `helper` slot (never a plugin by name), and says at start-up when it has none.
The helper is a fake provider (helper_fake.py): no Hermes, no network."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import helper_fake as HF   # noqa: E402
from speakrail import plugins   # noqa: E402
from speakrail.harness import summarise as SM   # noqa: E402

LINES = ["User: what is the plan", "Assistant: tea at four", "User: and after", "Assistant: a walk"]
GOOD = "The user asked about the plan; tea at four and then a walk were agreed on."


def run(coro): return asyncio.run(coro)


@pytest.fixture
def fake_helper(tmp_path):
    with HF.provider(tmp_path) as answer: yield answer


def test_summarise_returns_what_the_helper_wrote(fake_helper, cfg):
    calls = []; fake_helper(GOOD, calls)
    assert run(SM.summarise("", LINES)) == GOOD
    assert "tea at four" in calls[0][0]


def test_the_helper_gets_the_summarise_limit_and_call_slot_the_longer_outer_one(fake_helper, cfg, monkeypatch):
    cfg(summarise_timeout_s=12.0)
    seen = []
    real = plugins.call_slot
    async def spy(*args, **kwargs): seen.append((args, kwargs)); return await real(*args, **kwargs)
    monkeypatch.setattr(SM.plugins, "call_slot", spy)
    fake_helper(GOOD)
    run(SM.summarise("", LINES))
    (args, kwargs), = seen
    assert args[:2] == ("helper", "ask") and args[3] == 12.0
    assert kwargs == {"default": None, "timeout_s": 12.0 + SM.HELPER_MARGIN_S}
    assert SM.HELPER_MARGIN_S > 0


def test_an_earlier_summary_goes_into_the_prompt(fake_helper, cfg):
    calls = []; fake_helper(GOOD, calls)
    run(SM.summarise("They had planned a picnic.", LINES))
    assert "They had planned a picnic." in calls[0][0] and "continuing an earlier summary" in calls[0][0]


# A list's text is long enough to pass for a summary: only its type can refuse it.
@pytest.mark.parametrize("answer", [None, "", "too short", 42, ["word"] * 30, RuntimeError("boom"), HF.HANG])
def test_no_usable_answer_is_none(answer, fake_helper, cfg, monkeypatch):
    cfg(summarise_timeout_s=0.1)
    monkeypatch.setattr(SM, "HELPER_MARGIN_S", 0.1)
    fake_helper(answer)
    assert run(SM.summarise("", LINES)) is None


def test_no_helper_at_all_is_none():
    plugins.activate(plugins.Registry())
    assert run(SM.summarise("", LINES)) is None


def test_the_answer_is_cut_to_summarise_chars(fake_helper, cfg):
    cfg(summarise_chars=50)
    fake_helper("word " * 100)
    assert len(run(SM.summarise("", LINES))) <= 50


def test_summarise_on_with_no_helper_is_one_start_up_line_naming_setting_and_slot(cfg):
    plugins.activate(plugins.Registry())
    cfg(summarise=True)
    line = SM.no_helper_notice()
    assert line and "\n" not in line and "summarise" in line and "helper" in line
    assert "hermes" not in line.lower()


def test_there_is_no_line_when_summarise_is_off_or_a_helper_exists(fake_helper, cfg):
    cfg(summarise=True)
    assert SM.no_helper_notice() == ""        # the fake provider is the helper
    plugins.activate(plugins.Registry())
    cfg(summarise=False)
    assert SM.no_helper_notice() == ""


def test_the_server_prints_the_line_beside_the_moved_variables_notice():
    server = (Path(SM.__file__).parent / "server.py").read_text()
    notice, line = server.index("in startup_notices()"), server.index("no_helper_notice()")
    assert 0 < line - notice < 400
