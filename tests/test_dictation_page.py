"""The page's dictation hook (live.js): window.novaDesktop.dictate("down" | "up") sends the
dictation message on the running session's socket, and says so when none is running. Run in node
against the page's real script, with the stand-in page of tests/js/page_run.js."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from speakrail import harness

LIVE = Path(harness.__file__).parent / "web" / "live"
JS = Path(__file__).parent / "js"
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# Records what the page sends on its socket, calls the hook, and shows the answer and the sends in
# the bot's subtitle (where page_run.js reads it back).
PROBE = """
const sent = [];
if (typeof ws !== "undefined" && ws) {
  ws.send = (d) => { if (typeof d === "string") sent.push(JSON.parse(d)); };
}
const answers = CALLS.map((edge) => window.novaDesktop.dictate(edge));
showBot(JSON.stringify({ answers, sent, state: NOVA.state }));
"""


def probe(calls, *, running=True, events=()):
    code = f"const CALLS = {json.dumps(calls)};\n" + PROBE
    steps = [{"msg": e} for e in events] + [{"js": code}]
    opts = {"messages": [], "state": {}, "start": running, "live": True, "steps": steps}
    run = subprocess.run(
        ["node", "-e", (JS / "page_run.js").read_text(), str(LIVE), json.dumps(opts)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(json.loads(run.stdout)["bot"])


def test_down_and_up_are_sent_as_dictate_messages_on_the_session_socket():
    out = probe(["down", "up"])
    assert out["answers"] == ["sent", "sent"]
    assert out["sent"] == [
        {"cmd": "dictate", "edge": "down"},
        {"cmd": "dictate", "edge": "up"},
    ]


def test_with_no_session_running_nothing_is_sent_and_the_hook_says_so():
    out = probe(["down"], running=False)
    assert out["answers"] == ["not-running"] and out["sent"] == []


def test_an_edge_that_is_neither_down_nor_up_is_refused():
    out = probe(["sideways", ""])
    assert out["answers"] == ["bad-edge", "bad-edge"] and out["sent"] == []


def test_the_pill_says_dictating_while_the_key_is_held_and_listening_after():
    held = probe([], events=[{"type": "dictation", "state": "listening", "message": ""}])
    assert held["state"] == "dictating"
    done = probe(
        [],
        events=[
            {"type": "dictation", "state": "listening", "message": ""},
            {"type": "dictation", "state": "typed", "message": "Typed."},
        ],
    )
    assert done["state"] == "listening"


def test_the_hook_does_not_replace_a_push_to_talk_hook_that_is_already_there():
    source = (LIVE / "live.js").read_text()
    assert "Object.assign(window.novaDesktop || {}" in source
