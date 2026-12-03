"""The voice page's styles (web/live/styles.js): the page loads them, and the choice, colour and
drawing logic run under node on a stub page."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from speakrail import harness

LIVE = Path(harness.__file__).parent / "web" / "live"
STYLES = ["constellation", "ink", "glow", "burst", "matrix", "ribbon"]
MODES = ["dark", "light"]
STATES = ["idle", "listening", "thinking", "speaking", "asleep"]
IDLE_RATES = {
    "burst": (10, 8),
    "ribbon": (10, 8),
    "matrix": (0, 10),
}  # redraws a second: awake, asleep
USUAL_IDLE_RATES = (20, 10)
AMBIENT_RATE = 30  # sound while asleep
LETTER_MARKS = {
    "constellation",
    "matrix",
    "ribbon",
}  # these logos draw an N for a name starting with N
TEXT_CONTRAST = 4.5  # WCAG AA for small text
CONTROL_CONTRAST = 3.0  # WCAG AA for the outline of a control

# Runs styles.js against the few page objects it touches, then prints what it set.
# argv: the script path, then one JSON object of options:
#   saved    the browser's saved choices            storage  "blocked" makes every access throw
#   picks    menu picks to make after load          system   { light, still }: what the system asks
#   tour     true: every style and mode in turn; each state gets two seconds to settle, then
#            a measured second
#   name     a name to give the page (rename)       flip     true: the system then switches to light
STUB_PAGE = r"""
const fs = require("fs");
const opt = JSON.parse(process.argv[2]);
const saved = opt.saved || {}, system = opt.system || {};
const vars = {}, root = { style: { setProperty: (name, value) => { vars[name] = value; } } };
const listeners = {}, selects = {}, brand = { appendChild(child) { this.word = child; } };
const select = () => ({ options: [], value: null, add(o) { this.options.push(o.value); } });
const blocked = () => { throw new Error("storage is blocked"); };
global.Option = function (label, value) { this.value = value; };
global.localStorage = opt.storage === "blocked" ? { getItem: blocked, setItem: blocked } : {
  getItem: (key) => (key in saved ? saved[key] : null),
  setItem: (key, value) => { saved[key] = value; },
};
global.document = {
  documentElement: root, head: { appendChild() {} },
  getElementById: (id) => (id === "brand" ? brand
    : id === "sStyle" || id === "sMode" ? (selects[id] = selects[id] || select()) : null),
  querySelector: () => ({}), createElement: () => ({ style: {} }),
  addEventListener: (name, fn) => { listeners[name] = fn; },
};
const asks = { "(prefers-color-scheme: light)": !!system.light,
  "(prefers-reduced-motion: reduce)": !!system.still };
const onSystemChange = [];
global.window = { addEventListener() {}, matchMedia: (query) => ({
  get matches() { return asks[query]; },
  addEventListener(name, fn) { onSystemChange.push(fn); } }) };

// a canvas that records what is drawn: `marks` counts filled and stroked shapes, `shape` is
// every coordinate and colour, so two frames can be compared
let marks = 0, shape = [];
const PAINTS = ["fill", "stroke", "fillRect"];
const POINTS = ["moveTo", "lineTo", "arc", "rect", "fillRect"];
const recorder = () => new Proxy({}, {
  get: (target, name) => (name in target ? target[name] : (...args) => {
    if (PAINTS.includes(name)) marks++;
    if (POINTS.includes(name)) shape.push(args.map((n) => (+n).toFixed(1)).join(","));
    return { addColorStop() {} };
  }),
  set: (target, name, value) => {
    if (name === "fillStyle" || name === "strokeStyle") shape.push(String(value));
    target[name] = value;
    return true;
  },
});
global.Path2D = function () { return recorder(); };
const ctx = recorder();

new Function(fs.readFileSync(process.argv[1], "utf8"))();
listeners.DOMContentLoaded();
const seen = () => ({ bg: vars["--color-bg"], scheme: root.style.colorScheme });
const pick = (id, value) => { selects[id].value = value; selects[id].onchange(); };
const logo = () => ({ mark: brand.innerHTML, word: brand.word.textContent });
if (opt.name) window.NOVA_STYLES.rename(opt.name);
const loaded = { ...seen(), style: selects.sStyle.value, mode: selects.sMode.value,
  styles: selects.sStyle.options, modes: selects.sMode.options, logo: logo() };
for (const [id, value] of Object.entries(opt.picks || {})) pick(id, value);
if (opt.flip) {
  asks["(prefers-color-scheme: light)"] = true; onSystemChange.forEach((fn) => fn());
}
const out = { loaded, picked: seen(), saved, looks: {} };

const LEVELS = { idle: {}, listening: { user: 0.6 }, thinking: { thinking: true },
  speaking: { bot: 0.6 }, asleep: { asleep: true },
  hum: { user: 0.06 },                        // a steady low level: a fan, a fridge
  radio: { user: 0.5, asleep: true } };       // sound while nobody is talking to the assistant
let clock = 0;
function second(state) {                      // one second of frames on a 60 Hz display
  const frames = [];
  for (let i = 0; i < 60; i++) {
    marks = 0; shape = []; clock += 1000 / 60;
    const levels = { t: clock, user: 0, bot: 0, thinking: false, asleep: false, ...LEVELS[state] };
    const drew = window.NOVA_STYLES.draw(ctx, 800, 600, levels);
    if (drew) frames.push({ marks, shape: shape.join(" ") });
  }
  return frames;
}
if (opt.tour) {
  for (const style of loaded.styles) {
    for (const mode of loaded.modes) {
      pick("sStyle", style); pick("sMode", mode);
      const states = {};
      for (const state of Object.keys(LEVELS)) {
        const settle = second(state).concat(second(state)), steady = second(state);
        const all = settle.concat(steady);
        states[state] = { settle: settle.length, drawn: steady.length,
          marks: all.length ? Math.min(...all.map((f) => f.marks)) : null,
          pictures: new Set(steady.map((f) => f.shape)).size };
      }
      out.looks[style + " " + mode] = { vars: { ...vars }, states, mark: logo().mark };
    }
  }
}
console.log(JSON.stringify(out));
"""

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def page(**options):
    run = subprocess.run(
        ["node", "-e", STUB_PAGE, str(LIVE / "styles.js"), json.dumps(options)],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


@pytest.fixture(scope="module")
def looks():
    return page(tour=True)["looks"]


@pytest.fixture(scope="module")
def still_looks():
    return page(tour=True, system={"still": True})["looks"]


def contrast(a, b):
    def luminance(colour):
        parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b = (p / 12.92 if p <= 0.03928 else ((p + 0.055) / 1.055) ** 2.4 for p in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def over(ground, tint):
    """The solid colour seen when an #rrggbbaa tint lies on a solid ground."""
    alpha = int(tint[7:9], 16) / 255
    mixed = [
        int(ground[i : i + 2], 16) * (1 - alpha) + int(tint[i : i + 2], 16) * alpha
        for i in (1, 3, 5)
    ]
    return "#" + "".join(f"{round(part):02x}" for part in mixed)


# ---------------------------------------------------------------- the page files


def test_the_page_loads_the_styles_before_the_script_that_draws_with_them():
    html = (LIVE / "index.html").read_text()
    assert html.index('src="static/styles.js"') < html.index('src="static/live.js"')
    for ident in ("brand", "sStyle", "sMode"):
        assert f'id="{ident}"' in html


def test_the_page_credits_speakrail_with_a_link():
    html = (LIVE / "index.html").read_text()
    assert '<p class="d-credit">Built on Speakrail</p>' in html  # text: a link would strand a kiosk


def test_a_failure_in_the_styles_cannot_stop_the_page_drawing():
    script = (LIVE / "live.js").read_text()
    loop = script[script.index("function drawBlob(") :]
    assert loop.index("requestAnimationFrame(drawBlob)") < loop.index("NOVA_STYLES.draw(")
    assert "if (window.NOVA_STYLES) NOVA_STYLES.draw(" in loop
    assert loop.index("lvl.botTarget = 0") < loop.index(
        "NOVA_STYLES.draw("
    )  # the level meter first


# ---------------------------------------------------------------- the choice


@needs_node
def test_a_new_browser_gets_constellation_in_dark_mode_and_both_menus_filled():
    loaded = page()["loaded"]
    assert (loaded["style"], loaded["mode"], loaded["scheme"]) == ("constellation", "dark", "dark")
    assert loaded["styles"] == STYLES
    assert loaded["modes"] == MODES


@needs_node
def test_a_new_browser_on_a_light_system_starts_in_light_mode():
    assert page(system={"light": True})["loaded"]["mode"] == "light"


@needs_node
def test_a_saved_mode_wins_over_the_system():
    loaded = page(system={"light": True}, saved={"speakrail.mode": "dark"})["loaded"]
    assert loaded["mode"] == "dark"


@needs_node
def test_a_saved_choice_is_restored_on_load():
    loaded = page(saved={"speakrail.style": "ink", "speakrail.mode": "light"})["loaded"]
    assert (loaded["style"], loaded["mode"], loaded["scheme"]) == ("ink", "light", "light")


@needs_node
@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ({"speakrail.style": "constructor", "speakrail.mode": "sepia"}, ("constellation", "dark")),
        ({"speakrail.style": "toString", "speakrail.mode": "light"}, ("constellation", "light")),
        ({"speakrail.style": "ink", "speakrail.mode": "__proto__"}, ("ink", "dark")),
    ],
)
def test_an_unknown_saved_value_falls_back_to_the_default_for_that_setting_only(saved, expected):
    loaded = page(saved=saved)["loaded"]
    assert (loaded["style"], loaded["mode"]) == expected


@needs_node
def test_picking_from_the_menus_repaints_at_once_and_is_saved():
    result = page(picks={"sStyle": "ink", "sMode": "light"})
    assert result["picked"]["scheme"] == "light"
    assert result["picked"]["bg"] != result["loaded"]["bg"]
    assert result["saved"] == {"speakrail.style": "ink", "speakrail.mode": "light"}


@needs_node
def test_with_storage_blocked_the_page_loads_with_defaults_and_a_pick_still_repaints():
    result = page(storage="blocked", picks={"sStyle": "ink", "sMode": "light"})
    assert (result["loaded"]["style"], result["loaded"]["mode"]) == ("constellation", "dark")
    assert result["picked"]["scheme"] == "light"
    assert result["picked"]["bg"] != result["loaded"]["bg"]


@needs_node
def test_with_storage_blocked_a_picked_mode_holds_when_the_system_switches():
    assert page(storage="blocked", picks={"sMode": "dark"}, flip=True)["picked"]["scheme"] == "dark"
    assert page(storage="blocked", flip=True)["picked"]["scheme"] == "light"


# ---------------------------------------------------------------- the logo and the name


@needs_node
def test_the_logo_is_hidden_from_screen_readers_and_the_name_is_text():
    logo = page()["loaded"]["logo"]
    assert logo["mark"].startswith("<svg")
    assert 'aria-hidden="true"' in logo["mark"]
    assert logo["word"] == ""  # the name comes from the server


@needs_node
def test_a_name_with_markup_in_it_is_shown_as_text():
    name = '<img src=x onerror="alert(1)">'
    logo = page(name=name)["loaded"]["logo"]
    assert logo["word"] == name
    assert "<img" not in logo["mark"]


@needs_node
def test_another_name_gets_logos_without_the_letter_n():
    looks = page(tour=True, name="Nova")["looks"]
    renamed = page(tour=True, name="Aria")["looks"]
    changed = {name.split()[0] for name in looks if looks[name]["mark"] != renamed[name]["mark"]}
    assert changed == LETTER_MARKS


# ---------------------------------------------------------------- colours


@needs_node
def test_each_style_and_mode_has_its_own_page_colour(looks):
    assert len(looks) == len(STYLES) * len(MODES)
    assert len({look["vars"]["--color-bg"] for look in looks.values()}) == len(looks)


@needs_node
def test_small_text_is_readable_on_every_surface_in_every_style_and_mode(looks):
    weak = []
    for name, look in looks.items():
        v = look["vars"]
        chips = [v["--color-surface-1"], v["--color-surface-2"], v["--color-surface-3"]]
        for base in (v["--color-bg"], v["--color-panel"]):
            grounds = {"faint": [base, over(base, chips[0])]}
            grounds["subtle"] = [base] + [over(base, chip) for chip in chips]
            for text, behind in grounds.items():
                ratio = min(contrast(v[f"--color-fg-{text}"], ground) for ground in behind)
                if ratio < TEXT_CONTRAST:
                    weak.append(f"{name}: {text} on {base} is {ratio:.2f}")
    assert not weak


@needs_node
def test_the_outline_of_a_control_shows_against_page_and_panel(looks):
    for name, look in looks.items():
        v = look["vars"]
        for ground in (v["--color-bg"], v["--color-panel"]):
            assert contrast(v["--color-control-border"], ground) >= CONTROL_CONTRAST, name


# ---------------------------------------------------------------- drawing


@needs_node
def test_every_style_draws_something_in_every_mode_and_state(looks):
    for name, look in looks.items():
        for state in STATES:
            drawn = look["states"][state]
            assert drawn["settle"] + drawn["drawn"] > 0, f"{name} {state}"
            assert drawn["marks"] > 0, f"{name} {state}"


def near(count, rate):
    """A second of frames drew about `rate` times: a 60 Hz display cannot hit every rate exactly."""
    return rate * 0.75 - 1 <= count <= rate + 2


@needs_node
def test_a_conversation_is_drawn_at_the_display_rate(looks):
    for name, look in looks.items():
        for state in ("listening", "thinking", "speaking"):
            assert look["states"][state]["drawn"] == 60, f"{name} {state}"


@needs_node
def test_with_nothing_happening_the_picture_is_redrawn_at_a_low_rate(looks):
    for name, look in looks.items():
        awake, asleep = IDLE_RATES.get(name.split()[0], USUAL_IDLE_RATES)
        assert near(look["states"]["idle"]["drawn"], awake), name
        assert near(look["states"]["asleep"]["drawn"], asleep), name


@needs_node
def test_a_steady_low_sound_does_not_leave_idle(looks):
    for name, look in looks.items():
        assert look["states"]["hum"]["drawn"] == look["states"]["idle"]["drawn"], name


@needs_node
def test_sound_while_asleep_is_drawn_at_a_capped_rate(looks):
    for name, look in looks.items():
        assert near(look["states"]["radio"]["drawn"], AMBIENT_RATE), name


@needs_node
def test_a_resting_picture_that_does_not_move_is_drawn_once_and_again_on_a_change(looks):
    for mode in MODES:
        states = looks[f"matrix {mode}"]["states"]
        assert states["idle"]["settle"] >= 1
        assert states["idle"]["drawn"] == 0
        assert states["thinking"]["settle"] == 120  # every frame, from the first of the change


@needs_node
def test_reduced_motion_draws_a_picture_once_and_again_only_when_the_state_changes(still_looks):
    for name, look in still_looks.items():
        states = look["states"]
        assert states["idle"]["settle"] == 1, name  # the look was just picked
        assert states["speaking"]["settle"] == 1, name  # the colour changes to the assistant's
        assert states["asleep"]["settle"] == 1, name
        for state, drawn in states.items():
            assert drawn["drawn"] == 0, f"{name} {state}"
            assert drawn["marks"] is None or drawn["marks"] > 0, f"{name} {state}"


@needs_node
def test_without_reduced_motion_a_voice_moves_the_picture(looks):
    for name, look in looks.items():
        assert look["states"]["speaking"]["pictures"] > 30, name
