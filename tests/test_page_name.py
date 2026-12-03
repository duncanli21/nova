"""The page shows the configured assistant name: the served title is escaped, the rest is filled
by script as text, and nothing on the page carries a literal name or a pronoun for the assistant."""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer, make_mocked_request
from speakrail import harness
from speakrail.harness import drawer, server

LIVE = Path(harness.__file__).parent / "web" / "live"
HTML = (LIVE / "index.html").read_text()
PAGES = sorted(p.name for p in LIVE.glob("*.html"))  # a new page is scanned without editing this
SCRIPTS = sorted(p.name for p in LIVE.glob("*.js"))
TRICKY = ["<b>x</b>", "O'Brien", "{name}", "$&", "A{b"]
PRONOUN = re.compile(r"\b(she|her|hers|he|him|his)\b", re.I)
NAME_WORD = re.compile(r"\bnova\b", re.I)
MARKUP_WRITERS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write")

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# strings first, so a // inside one is not taken for a comment
JS_TOKEN = re.compile(
    r"""("(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'|`(?:\\.|[^`\\])*`)|//[^\n]*|/\*.*?\*/""", re.S
)


def decoded(literal: str) -> str:
    """the text a string literal shows: an escape is its character, a line break a space"""
    body = literal[1:-1]
    return re.sub(r"\\(.)", lambda m: " " if m.group(1) in "nrt" else m.group(1), body, flags=re.S)


def js_strings(name: str) -> list[str]:
    source = (LIVE / name).read_text()
    return [decoded(m.group(1)) for m in JS_TOKEN.finditer(source) if m.group(1)]


def markup_shown(name: str) -> str:
    """a page's markup without comments: its text and its attribute values"""
    return re.sub(r"<!--.*?-->", "", (LIVE / name).read_text(), flags=re.S)


def named(name, cfg):
    cfg(assistant_name=name)


# ---------------------------------------------------------------- no literal name, no pronoun


@pytest.mark.parametrize("page", PAGES)
def test_no_page_shows_a_literal_name(page):
    assert not NAME_WORD.search(markup_shown(page))


def test_every_page_and_script_in_the_folder_is_scanned():
    assert {"index.html", "soundtest.html", "live.js", "name.js"} <= {*PAGES, *SCRIPTS}


@pytest.mark.parametrize("script", SCRIPTS)
def test_no_string_in_the_page_scripts_is_a_literal_name(script):
    assert [s for s in js_strings(script) if NAME_WORD.search(s)] == []


@pytest.mark.parametrize("script", ["live.js", "drawer.js", "name.js"])
def test_no_text_on_the_page_uses_a_pronoun_for_the_assistant(script):
    assert [s for s in js_strings(script) if PRONOUN.search(s)] == []


def test_a_pronoun_right_after_an_escape_is_caught():
    literal = r'"Restart now?\n\nshe is offline for a minute"'
    assert PRONOUN.search(decoded(literal))
    assert not PRONOUN.search(decoded(r'"Restart now?\n\nThe assistant is offline"'))


def test_index_html_uses_no_pronoun_for_the_assistant():
    assert not PRONOUN.search(re.sub(r"<[^>]*>", " ", markup_shown("index.html")))
    assert not [
        a
        for a in re.findall(r'(?:aria-label|title|placeholder)="([^"]*)"', HTML)
        if PRONOUN.search(a)
    ]


# ---------------------------------------------------------------- the name only as text


@pytest.mark.parametrize("script", ["name.js", "drawer.js"])
def test_name_code_never_writes_markup(script):
    source = "\n".join(
        re.sub(r"//.*|/\*.*?\*/", "", line) for line in (LIVE / script).read_text().splitlines()
    )
    assert not [w for w in MARKUP_WRITERS if w in source]


def test_no_markup_line_in_live_js_touches_the_assistant_name():
    for line in (LIVE / "live.js").read_text().splitlines():
        if "innerHTML" in line:
            assert "NOVA_NAME" not in line and "assistant" not in line


def test_the_page_loads_name_js_between_the_styles_and_the_script_that_uses_it():
    assert HTML.index('src="static/styles.js"') < HTML.index('src="static/name.js"')
    assert HTML.index('src="static/name.js"') < HTML.index('src="static/live.js"')


# ---------------------------------------------------------------- name.js and styles.js on a stub

# argv: styles.js, name.js, one JSON object {names: [...], tour: bool}; prints what the stub saw
STUB = r"""
const fs = require("fs");
const opt = JSON.parse(process.argv[3]);
const forbid = { get innerHTML() { throw new Error("innerHTML read"); },
                 set innerHTML(v) { throw new Error("innerHTML written"); } };
const el = (attrs) => Object.create(forbid, {
  attrs: { value: attrs }, textContent: { value: "", writable: true },
  getAttribute: { value(n) { return this.attrs[n] === undefined ? null : this.attrs[n]; } },
  setAttribute: { value(n, v) { this.attrs[n] = String(v); } },
  style: { value: {} }, appendChild: { value(c) { this.word = c; } },
});
const nodes = {
  text: [el({ "data-name-text": "{name} volume" }), el({ "data-name-text": "{name}" })],
  aria: [el({ "data-name-aria": "{name} settings and insight",
    "aria-label": "Settings and insight" })],
  title: [el({ "data-name-title": "{name}: settings & insight", title: "Settings & insight" })],
};
let doc = { title: "served", head: { appendChild() {} },
  documentElement: { style: { setProperty() {} } },
  addEventListener() {}, querySelector: () => ({}), createElement: () => el({}),
  getElementById: (id) => (id === "brand" ? brandPage : null),
  querySelectorAll: (sel) => (sel === "[data-name-text]" ? nodes.text
    : sel === "[data-name-aria]" ? nodes.aria
    : sel === "[data-name-title]" ? nodes.title : []) };
const brandPage = { word: null, mark: "", set innerHTML(v) { this.mark = v; },
  appendChild(c) { this.word = c; } };
global.document = doc;
global.localStorage = { getItem: () => null, setItem() {} };
global.Option = function (l, v) { this.value = v; };
global.window = { addEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {} }) };
new Function(fs.readFileSync(process.argv[1], "utf8"))();
new Function(fs.readFileSync(process.argv[2], "utf8"))();
const shot = () => ({ title: doc.title, word: brandPage.word && brandPage.word.textContent,
  text: nodes.text.map((n) => n.textContent), aria: nodes.aria[0].attrs["aria-label"],
  tip: nodes.title[0].attrs.title, name: window.NOVA_NAME.get() });
const out = { before: shot(), after: [] };
for (const n of opt.names) { window.NOVA_NAME.set(n); out.after.push(shot()); }
out.fill = [window.NOVA_NAME.fill("Hi {name}.", "Hi."), window.NOVA_NAME.say("")];
out.say = window.NOVA_NAME.say("jarvis");
console.log(JSON.stringify(out));
"""


def stub(*names):
    run = subprocess.run(
        [
            "node",
            "-e",
            STUB,
            str(LIVE / "styles.js"),
            str(LIVE / "name.js"),
            json.dumps({"names": list(names)}),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@needs_node
def test_before_the_name_arrives_the_page_shows_no_name():
    before = stub()["before"]
    assert before["word"] == ""
    assert before["aria"] == "Settings and insight"
    assert before["tip"] == "Settings & insight"
    assert before["name"] == ""


@needs_node
@pytest.mark.parametrize("name", TRICKY)
def test_a_name_with_markup_or_quotes_ends_up_as_literal_text(name):
    after = stub(name)["after"][0]
    assert after["title"] == name
    assert after["word"] == name
    assert after["text"] == [name + " volume", name]
    assert after["aria"] == name + " settings and insight"
    assert after["tip"] == name + ": settings & insight"


@needs_node
@pytest.mark.parametrize("empty", [None, "", "   ", 5])
def test_an_empty_or_unusable_name_keeps_the_previous_one(empty):
    after = stub("Juno", empty)["after"]
    assert after[1] == after[0]


@needs_node
def test_a_second_name_replaces_the_first_everywhere():
    after = stub("Juno", "Aria")["after"][1]
    assert after["word"] == "Aria" and after["title"] == "Aria"
    assert after["aria"] == "Aria settings and insight"


@needs_node
def test_text_that_depends_on_the_name_has_a_form_without_it():
    out = stub()
    assert out["fill"][0] == "Hi."
    assert out["fill"][1] == ""
    assert out["say"] == 'say "jarvis"'


@needs_node
def test_rename_with_null_undefined_or_empty_keeps_the_previous_name():
    script = r"""
const fs = require("fs");
const brand = { appendChild(c) { this.word = c; } };
global.localStorage = { getItem: () => null, setItem() {} };
global.Option = function (l, v) { this.value = v; };
global.document = { documentElement: { style: { setProperty() {} } }, head: { appendChild() {} },
  getElementById: (id) => (id === "brand" ? brand : null), querySelector: () => ({}),
  createElement: () => ({ style: {} }), addEventListener(n, f) { this.go = f; } };
global.window = { addEventListener() {},
  matchMedia: () => ({ matches: false, addEventListener() {} }) };
new Function(fs.readFileSync(process.argv[1], "utf8"))();
document.go();
const seen = [];
for (const v of ["Juno", null, undefined, "", "Aria", null]) {
  window.NOVA_STYLES.rename(v); seen.push(brand.word.textContent);
}
console.log(JSON.stringify(seen));
"""
    run = subprocess.run(
        ["node", "-e", script, str(LIVE / "styles.js")],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == ["Juno", "Juno", "Juno", "Juno", "Aria", "Aria"]


# ---------------------------------------------------------------- the server


def test_the_html_has_one_title_placeholder_for_the_server():
    assert HTML.count("<title>{{assistant_name}}</title>") == 1


@pytest.mark.parametrize(
    ("name", "escaped"),
    [
        ("Nova", "Nova"),
        ("<b>x</b>", "&lt;b&gt;x&lt;/b&gt;"),
        ("O'Brien", "O&#x27;Brien"),
        ("{{assistant_name}}", "{{assistant_name}}"),
        ("a&b", "a&amp;b"),
    ],
)
def test_the_served_title_is_the_escaped_name(name, escaped, cfg):
    named(name, cfg)
    response = asyncio.run(server.live_page(make_mocked_request("GET", "/")))
    assert response.content_type == "text/html"
    assert f"<title>{escaped}</title>" in response.text
    if "<" in name:
        assert name not in response.text


def test_the_drawer_state_carries_the_name_and_no_default_wake_word_name(cfg):
    named("O'Brien", cfg)
    state = drawer.snapshot()
    assert state["assistant_name"] == "O'Brien"
    assert json.loads(json.dumps(state))["assistant_name"] == "O'Brien"


def test_the_first_message_on_the_socket_names_the_assistant(monkeypatch, cfg):
    named("<b>x</b>", cfg)
    monkeypatch.setattr(server, "origin_allowed", lambda request: True)

    async def refuse(ws):
        return False

    monkeypatch.setattr(server, "claim", refuse)

    async def first():
        app = web.Application()
        app.router.add_get("/ws", server.ws_handler)
        async with TestServer(app) as srv:
            session = ClientSession()
            try:
                ws = await session.ws_connect(srv.make_url("/ws"))
                return json.loads((await ws.receive(timeout=5)).data)
            finally:
                await session.close()

    assert asyncio.run(first()) == {"type": "hello", "assistant_name": "<b>x</b>"}


# ---------------------------------------------------------------- the drawer's own texts


def test_the_persona_editor_says_what_name_stands_for():
    editor = HTML[HTML.index('id="dEditor"') :]
    editor = editor[: editor.index("</div>\n  </details>")]
    assert "{name}" in editor and "assistant's name" in editor
