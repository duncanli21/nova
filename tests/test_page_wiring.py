"""The page's real files wired together: the markup's name slots through name.js, live.js and
drawer.js handling the server's messages, and the routes that serve the page."""

import asyncio
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from speakrail import harness
from speakrail.harness import server

LIVE = Path(harness.__file__).parent / "web" / "live"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# what must carry the assistant's name: id -> the data-name-* attributes it has
NAMED = {
    "drawerBtn": {"data-name-aria", "data-name-title"},
    "drawer": {"data-name-aria"},
    "dName": {"data-name-text"},
    "dVolLabel": {"data-name-text"},
    "dRestart": {"data-name-text"},
}


class Slots(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found = []
        self.open = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.open = None
        if any(k.startswith("data-name-") for k in attrs):
            self.found.append(attrs)
            self.open = attrs

    def handle_data(self, data):
        if self.open is not None:  # the nameless wording the markup shows before a name arrives
            self.open["text"] = data
            self.open = None


def slots(html: str) -> list[dict]:
    parser = Slots()
    parser.feed(html)
    return parser.found


# argv: live folder, then {names: [...], elements: [...], wake: bool}. Loads the page's own
# styles.js and name.js against marked elements taken from the real markup, and counts redraws.
NAME_RUN = (Path(__file__).parent / "js" / "name_run.js").read_text()


def name_run(elements, *names, live=LIVE, styles=True):
    run = subprocess.run(
        [
            "node",
            "-e",
            NAME_RUN,
            str(live),
            json.dumps({"elements": elements, "names": list(names), "styles": styles}),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def real_slots(html=None):
    return slots(html if html is not None else (LIVE / "index.html").read_text())


def check_markup_carries_the_name(html: str) -> None:
    """raises AssertionError unless every element in NAMED has its slots, filled by name.js"""
    found = real_slots(html)
    by_id = {el.get("id"): el for el in found}
    for ident, attrs in NAMED.items():
        assert ident in by_id, f"{ident} has no data-name-* attribute"
        assert attrs <= set(by_id[ident]), f"{ident} lacks {attrs - set(by_id[ident])}"
    out = name_run(found, "Juno")
    after = {v["id"]: v for v in out["steps"][0]["view"]}
    assert after["drawerBtn"]["aria"] == "Juno settings and insight"
    assert after["drawerBtn"]["title"] == "Juno: settings & insight"
    assert after["drawer"]["aria"] == "Juno settings and insight"
    assert after["dName"]["text"] == "Juno"
    assert after["dVolLabel"]["text"] == "Juno volume"
    assert after["dRestart"]["text"] == "Restart Juno"


# ---------------------------------------------------------------- the real markup, the real name.js


@needs_node
def test_the_marked_elements_carry_the_name_after_set_and_the_neutral_form_before():
    found = real_slots()
    before = {v["id"]: v for v in name_run(found)["before"]}
    assert before["drawerBtn"]["aria"] == "Settings and insight"
    assert before["drawerBtn"]["title"] == "Settings & insight"
    assert before["drawer"]["aria"] == "Settings and insight"
    assert before["dName"]["text"] == ""
    assert before["dVolLabel"]["text"] == "Volume"
    assert before["dRestart"]["text"] == "Restart"
    check_markup_carries_the_name((LIVE / "index.html").read_text())


@needs_node
@pytest.mark.parametrize("ident", sorted(NAMED))
def test_dropping_a_name_slot_from_the_markup_fails_the_check(ident):
    html = (LIVE / "index.html").read_text()
    stripped = "\n".join(
        line.replace("data-name-", "data-x-") if f'id="{ident}"' in line else line
        for line in html.splitlines()
    )
    assert stripped != html
    with pytest.raises(AssertionError):
        check_markup_carries_the_name(stripped)


@needs_node
def test_without_styles_js_the_name_still_fills_the_slots_and_the_title():
    out = name_run(real_slots(), "Juno", styles=False)
    step = out["steps"][0]
    after = {v["id"]: v for v in step["view"]}
    assert step["doc"] == "Juno"
    assert after["dName"]["text"] == "Juno"
    assert after["drawerBtn"]["aria"] == "Juno settings and insight"
    blank = name_run(real_slots(), "Juno", None, "  ", styles=False)["steps"]
    assert blank[2]["doc"] == "Juno"


@needs_node
def test_a_template_with_the_placeholder_twice_gets_the_name_twice():
    out = name_run(real_slots(), "Juno")
    assert out["fill"] == "Juno and Juno"
    assert name_run(real_slots(), "$&", "{name}")["fill"] == "{name} and {name}"


@needs_node
def test_a_second_identical_set_redraws_nothing_and_a_new_name_does():
    steps = name_run(real_slots(), "Juno", "Juno", "Aria")["steps"]
    assert steps[1]["redraws"] == steps[0]["redraws"]
    assert steps[2]["redraws"] > steps[1]["redraws"]


# ---------------------------------------------------------------- live.js and drawer.js on stubs

# argv: live folder, then {messages: [...], state: {...}}. Runs the page's own styles.js, name.js,
# live.js and drawer.js; every element is a stand-in that records what is written to it.
PAGE_RUN = (Path(__file__).parent / "js" / "page_run.js").read_text()


def page_run(messages=(), state=None, live=LIVE):
    run = subprocess.run(
        [
            "node",
            "-e",
            PAGE_RUN,
            str(live),
            json.dumps({"messages": list(messages), "state": state or {}}),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(run.stdout)


HELLO = {"type": "hello", "assistant_name": "Juno"}
WAKE = {"type": "wake", "state": "asleep", "why": "start", "name": "jarvis"}
STATE = {
    "assistant_name": "Juno",
    "wake_name": "jarvis",
    "settings": {"wake_on": True},
    "personas": [],
}


def check_names_and_wake_words(live) -> None:
    """raises AssertionError when the name or the wake word is read from the wrong field"""
    out = page_run([HELLO, WAKE], live=live)
    assert out["name"] == "Juno"
    assert out["pill"] == 'asleep · say "Jarvis"'
    state = page_run([], STATE, live=live)
    assert state["name"] == "Juno"
    assert state["hint"] == '(say "jarvis")'


@needs_node
def test_live_js_and_the_drawer_take_the_name_and_the_wake_word_from_their_own_fields():
    check_names_and_wake_words(LIVE)


@needs_node
def test_the_wake_word_never_names_the_assistant_and_the_name_is_never_the_wake_hint():
    only_wake = page_run([{"type": "wake", "state": "awake", "name": "jarvis"}])
    assert only_wake["name"] == ""
    always_on = page_run(
        [HELLO, {"type": "wake", "state": "awake", "why": "wake word off", "name": ""}]
    )
    assert always_on["name"] == "Juno" and always_on["pill"] == "awake"
    asleep_without_word = page_run([HELLO, {"type": "wake", "state": "asleep", "name": ""}])
    assert asleep_without_word["pill"] == "asleep"
    drawer = page_run([], {**STATE, "wake_name": ""})
    assert drawer["hint"] == "" and drawer["name"] == "Juno"


MARKUP_NOTICE = '⏰ <img src=x onerror="alert(1)"> tea timer'


def check_notice_is_text(live) -> None:
    """raises AssertionError unless a notice's text is shown as written, never as markup"""
    out = page_run([HELLO, {"type": "notice", "text": MARKUP_NOTICE}], live=live)
    assert out["bot"] == MARKUP_NOTICE
    assert out["botMarkup"] == ""


@needs_node
def test_a_notice_is_shown_as_text_never_as_markup():
    check_notice_is_text(LIVE)


@pytest.fixture
def mutated(tmp_path):
    def make(file: str, old: str, new: str) -> Path:
        live = tmp_path / f"{file}-{abs(hash(old))}"
        shutil.copytree(LIVE, live)
        text = (live / file).read_text()
        assert old in text, old
        (live / file).write_text(text.replace(old, new))
        return live

    return make


@needs_node
@pytest.mark.parametrize(
    ("file", "old", "new"),
    [
        ("live.js", "NOVA_NAME.set(m.assistant_name)", "NOVA_NAME.set(m.name)"),
        ("live.js", "NOVA_NAME.say(word)", "NOVA_NAME.say(NOVA_NAME.get())"),
        ("drawer.js", "NOVA_NAME.set(s.assistant_name)", "NOVA_NAME.set(s.wake_name)"),
        ("drawer.js", "NOVA_NAME.say(s.wake_name)", "NOVA_NAME.say(s.assistant_name)"),
    ],
)
def test_reading_the_wrong_field_fails_the_check(mutated, file, old, new):
    with pytest.raises(AssertionError) as caught:
        check_names_and_wake_words(mutated(file, old, new))
    assert "node failed" not in str(caught.value)  # it was read wrongly, not a broken stub


def check_notice_rings(live) -> None:
    """raises AssertionError unless a notice rings once, and a message that is not one does not"""
    assert page_run([HELLO, {"type": "notice", "text": "⏰ tea timer"}], live=live)["rings"] == 1
    assert page_run([HELLO], live=live)["rings"] == 0


@needs_node
def test_a_notice_rings():
    check_notice_rings(LIVE)


@needs_node
def test_a_notice_that_does_not_ring_fails_the_check(mutated):
    live = mutated("live.js", 'case "notice": ring(); ', 'case "notice": ')
    with pytest.raises(AssertionError) as caught:
        check_notice_rings(live)
    assert "node failed" not in str(caught.value)


@needs_node
def test_writing_a_notice_as_markup_fails_the_check(mutated):
    live = mutated("live.js", "showBot(m.text, false)", "subBot.innerHTML = m.text")
    with pytest.raises(AssertionError) as caught:
        check_notice_is_text(live)
    assert "node failed" not in str(caught.value)


# ---------------------------------------------------------------- the routes that serve the page


@pytest.mark.parametrize("path", ["/", "/live/"])
@pytest.mark.parametrize(
    ("name", "title"),
    [("Juno", "Juno"), ("<b>x</b>", "&lt;b&gt;x&lt;/b&gt;"), ("O'Brien", "O&#x27;Brien")],
)
def test_the_page_routes_serve_the_escaped_title(cfg, path, name, title):
    cfg(assistant_name=name)

    async def fetch():
        app = web.Application()
        server.add_page_routes(app)
        async with TestClient(TestServer(app)) as client:
            reply = await client.get(path)
            return reply.status, await reply.text()

    status, text = asyncio.run(fetch())
    assert status == 200
    assert f"<title>{title}</title>" in text
    assert "{{assistant_name}}" not in text
    if "<" in name:
        assert name not in text


# ---------------------------------------------------------------- plugin panels in the drawer

# argv: live folder, then {state, confirm, click, toggle}. Runs the real name.js and drawer.js on a
# recording DOM built from the ids of the real index.html.
PANEL_RUN = (Path(__file__).parent / "js" / "panel_run.js").read_text()
HOSTILE = "<img src=x onerror=alert(1)> & co"


def panel_run(panels, live=LIVE, **options):
    """`panels` None: a state with no panels field at all, as a server from before panels sends"""
    state = {} if panels is None else {"panels": panels}
    run = subprocess.run(
        ["node", "-e", PANEL_RUN, str(live), json.dumps({"state": state, **options})],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(run.stdout)


def panel(title="Things", rows=(), actions=None, plugin="demo"):
    return {"plugin": plugin, "title": title, "rows": list(rows), "actions": actions or {}}


def row(text, id_="a", detail="", actions=()):
    return {"id": id_, "text": text, "detail": detail, "actions": list(actions)}


REMOVE = {"remove": {"label": "Remove", "confirm": "Remove this?"}}


def texts(node):
    """every text in a serialised node, in order"""
    if "text" in node and node.get("text") is not None:
        yield node["text"]
    for kid in node.get("kids", []):
        yield from texts(kid)


def check_panel_text_is_inert(live) -> None:
    """raises AssertionError when a plugin's text is written as markup instead of text"""
    out = panel_run(
        [panel(rows=[row(HOSTILE, detail=HOSTILE, actions=["remove"])], actions=REMOVE)], live=live
    )
    assert out["writes"] == []
    assert HOSTILE in list(texts(out["panels"]))


def test_the_page_has_no_reminders_section_of_its_own_any_more():
    assert "dReminders" not in (LIVE / "index.html").read_text()
    assert "reminders" not in (LIVE / "drawer.js").read_text()


@needs_node
def test_the_markup_has_one_container_for_panels_after_every_core_section():
    html = (LIVE / "index.html").read_text()
    assert html.count('id="dPanels"') == 1
    assert html.index('id="dSecSession"') < html.index('id="dPanels"') < html.index("d-credit")


@needs_node
def test_each_panel_is_a_section_with_its_title_and_rows_in_order():
    out = panel_run(
        [
            panel("One", [row("first", "1", "in 5 min"), row("second", "2")]),
            panel("Two", [row("third", "3")], plugin="other"),
        ]
    )
    sections = out["panels"]["kids"]
    assert [s["tag"] for s in sections] == ["details", "details"]
    assert [s["kids"][0]["tag"] for s in sections] == ["summary", "summary"]
    assert [s["kids"][0]["text"] for s in sections] == ["One", "Two"]
    assert list(texts(sections[0])) == ["One", "first", "in 5 min", "second"]
    assert list(texts(sections[1])) == ["Two", "third"]
    assert out["fetches"] == [{"url": "api/state", "method": "GET", "body": None}]


@needs_node
def test_a_panel_with_no_rows_shows_nothing_and_no_panel_leaves_the_container_empty():
    empty = panel_run([panel("Empty")])["panels"]["kids"][0]
    assert list(texts(empty)) == ["Empty", "nothing"]
    assert panel_run([])["panels"]["kids"] == []


@needs_node
def test_a_state_without_panels_leaves_the_container_empty():
    out = panel_run(None)
    assert out["panels"]["kids"] == [] and out["note"] == ""


@needs_node
def test_a_row_shows_only_the_buttons_it_lists_and_a_row_without_actions_has_none():
    out = panel_run(
        [panel(rows=[row("kept", "1", actions=["remove"]), row("plain", "2")], actions=REMOVE)]
    )
    shown = [t for t in texts(out["panels"]) if t in ("Remove", "kept", "plain")]
    assert shown == ["kept", "Remove", "plain"]


@needs_node
def test_a_confirm_is_asked_with_the_row_text_and_a_no_sends_nothing():
    rows = [row("call mum", "r1", actions=["remove"])]
    out = panel_run(
        [panel(rows=rows, actions=REMOVE)],
        click={"row": "call mum", "label": "Remove"},
        confirm=False,
    )
    assert out["confirms"] == ["Remove this?\n\ncall mum"]
    assert [f["method"] for f in out["fetches"]] == ["GET"]


@needs_node
def test_a_yes_posts_the_row_id_to_the_plugin_action_then_refreshes():
    rows = [row("call mum", "r1", actions=["remove"])]
    out = panel_run(
        [panel(rows=rows, actions=REMOVE, plugin="my plugin")],
        click={"row": "call mum", "label": "Remove"},
    )
    assert [(f["method"], f["url"], f["body"]) for f in out["fetches"]] == [
        ("GET", "api/state", None),
        ("POST", "api/plugins/my%20plugin/remove", {"id": "r1"}),
        ("GET", "api/state", None),
    ]


@needs_node
def test_an_action_without_a_confirm_asks_nothing():
    actions = {"remove": {"label": "Remove", "confirm": ""}}
    rows = [row("call mum", "r1", actions=["remove"])]
    out = panel_run(
        [panel(rows=rows, actions=actions)], click={"row": "call mum", "label": "Remove"}
    )
    assert out["confirms"] == []
    assert [f["method"] for f in out["fetches"]] == ["GET", "POST", "GET"]


@needs_node
def test_a_panel_the_user_folded_stays_folded_when_the_poll_redraws_it():
    out = panel_run([panel("One"), panel("Two")], toggle="One")
    one, two = out["panels"]["kids"]
    assert (one["open"], two["open"]) == (False, True)


@needs_node
def test_plugin_text_is_written_as_text_never_as_markup():
    check_panel_text_is_inert(LIVE)


# ---------------------------------------------------------------- hand-off rows in the drawer


def handoff(task_id, status="running", kind="claude_code", model="haiku"):
    return {"task_id": task_id, "kind": kind, "model": model, "age_s": 3, "status": status}


def handoff_run(handoffs, live=LIVE, **options):
    """the drawer's hand-off list (dHandoffs) after the page drew `handoffs`"""
    run = subprocess.run(
        ["node", "-e", PANEL_RUN, str(live)]
        + [json.dumps({"state": {"handoffs": handoffs}, "box": "dHandoffs", **options})],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, "node failed: " + run.stderr
    return json.loads(run.stdout)


def check_handoff_text_is_inert(live) -> None:
    """raises AssertionError when a hand-off row's text is written as markup"""
    out = handoff_run([handoff(HOSTILE, kind=HOSTILE, model=HOSTILE)], live=live)
    assert out["writes"] == []
    shown = list(texts(out["panels"]))
    assert f"{HOSTILE} {HOSTILE}" in shown and f"model {HOSTILE}" in shown and "Cancel" in shown


@needs_node
def test_a_running_handoff_row_has_a_cancel_that_posts_its_id_and_an_expired_one_has_none():
    rows = [handoff("c1"), handoff("c2", status="expired", model="")]
    out = handoff_run(rows, click={"row": "claude_code c1", "label": "Cancel"})
    assert [(f["method"], f["url"], f["body"]) for f in out["fetches"]] == [
        ("GET", "api/state", None),
        ("POST", "api/tasks/cancel", {"task_id": "c1"}),
        ("GET", "api/state", None),
    ]
    one, two = out["panels"]["kids"]
    assert "Cancel" in list(texts(one))
    assert list(texts(two)) == ["claude_code c2", "expired: its answer is gone", "3 s"]
    assert out["confirms"] == []


@needs_node
def test_an_interrupted_row_says_a_restart_stopped_it_and_has_no_cancel():
    out = handoff_run([handoff("c3", status="interrupted", model="")])
    (row,) = out["panels"]["kids"]
    assert list(texts(row)) == ["claude_code c3", "stopped by a restart", "3 s"]


RUNNING_THERE = "running: anything you type there waits until it finishes"
OPENED = "hermes chat --resume 20261125_140500_ab12cd"


@needs_node
def test_a_tracked_rows_open_command_shows_and_while_it_runs_that_typing_there_waits():
    rows = [
        handoff("c1") | {"open": OPENED},
        handoff("c2", status="expired", model="") | {"open": OPENED},
        handoff("c3") | {"open": ""},
        handoff("c4"),  # a keyless page's row: no `open` at all
    ]
    one, two, three, four = handoff_run(rows)["panels"]["kids"]
    shown = ["claude_code c1", "model haiku", OPENED, RUNNING_THERE, "3 s", "Cancel"]
    assert list(texts(one)) == shown
    assert list(texts(two)) == ["claude_code c2", "expired: its answer is gone", OPENED, "3 s"]
    assert list(texts(three)) == ["claude_code c3", "model haiku", "3 s", "Cancel"]
    assert list(texts(four)) == ["claude_code c4", "model haiku", "3 s", "Cancel"]


def check_open_text_is_inert(live) -> None:
    """raises AssertionError when a row's open command is written as markup"""
    out = handoff_run([handoff("c1") | {"open": HOSTILE}], live=live)
    assert out["writes"] == []
    assert HOSTILE in list(texts(out["panels"]))


@needs_node
def test_handoff_text_is_written_as_text_never_as_markup():
    check_handoff_text_is_inert(LIVE)
    check_open_text_is_inert(LIVE)


@needs_node
def test_writing_the_cancel_label_with_innerhtml_fails_the_check(mutated):
    live = mutated(
        "drawer.js",
        'button("Cancel", async () => { await act("tasks/cancel", { task_id: h.task_id }); })',
        '(() => { const b = el("button", "chip"); b.innerHTML = "Cancel"; return b; })()',
    )
    with pytest.raises(AssertionError) as caught:
        check_handoff_text_is_inert(live)
    assert "node failed" not in str(caught.value)


@needs_node
def test_writing_the_open_command_with_innerhtml_fails_the_check(mutated):
    live = mutated(
        "drawer.js",
        'el("span", "meta", h.open)',
        '(() => { const s = el("span", "meta"); s.innerHTML = h.open; return s; })()',
    )
    with pytest.raises(AssertionError) as caught:
        check_open_text_is_inert(live)
    assert "node failed" not in str(caught.value)


@needs_node
def test_writing_a_row_with_innerhtml_fails_the_check(mutated):
    live = mutated(
        "drawer.js", "m.appendChild(document.createTextNode(main));", "m.innerHTML = main;"
    )
    with pytest.raises(AssertionError) as caught:
        check_panel_text_is_inert(live)
    assert "node failed" not in str(caught.value)
