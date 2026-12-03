"""The live page's polish rules: what the markup and stylesheet must carry (Hallmark floor fixes
and the drawer's audit tweaks). Behaviour of the scripts lives in test_settings_menu.py."""

from pathlib import Path

from speakrail import harness

LIVE = Path(harness.__file__).parent / "web" / "live"
HTML = (LIVE / "index.html").read_text()
CSS = (LIVE / "live.css").read_text()


def declarations(selector):
    """the declarations of the first rule whose selector list is exactly `selector`"""
    for block in CSS.split("}"):
        head, _, body = block.rpartition("{")
        if head.split("*/")[-1].strip().split("{")[-1].strip() == selector:
            return dict(pair.split(":", 1) for pair in body.split(";") if ":" in pair)
    raise AssertionError(f"no rule {selector}")


# ---------------------------------------------------------------- floor fixes


def test_every_page_carries_a_focus_ring():
    """The page's own file, not only the linked stylesheet: a reader of one file sees the ring."""
    for page in ("index.html", "soundtest.html"):
        text = (LIVE / page).read_text()
        assert ":focus-visible" in text, page
        assert "outline:2px solid" in text, page
    assert ":focus-visible" in CSS  # and the stylesheet has it for a stylesheet on its own


def test_the_stage_and_its_decorations_are_hidden_from_screen_readers():
    canvas = HTML[HTML.index("<canvas") : HTML.index(">", HTML.index("<canvas"))]
    assert 'aria-hidden="true"' in canvas
    start = HTML.index('id="drawerBtn"')
    gear = HTML[start : HTML.index("</button>", start)]
    assert 'aria-hidden="true"' in gear


def test_the_key_field_edge_shows_against_its_ground():
    rule = declarations(".key-dialog input[type=password]")
    assert rule["border"] == "1px solid var(--color-control-border)"


DISABLED = (".chip:disabled", ".start:disabled", ".d-row select:disabled,.d-row input:disabled")


def test_a_disabled_control_says_so_with_more_than_opacity():
    for selector in DISABLED:
        rule = declarations(selector)
        assert rule["cursor"] == "not-allowed", selector
        assert "color" in rule or "border-color" in rule, selector


def test_the_start_button_never_wraps_its_label():
    assert declarations(".start")["white-space"] == "nowrap"


def test_the_drawer_fills_a_phone_without_a_100vw_overflow():
    assert "100vw" not in CSS
    assert declarations(".drawer")["width"] == "min(380px,100%)"
    phone = CSS[CSS.index("@media (max-width:700px){\n  .drawer{") :].split("}")[0]
    assert "width:100%" in phone
    assert declarations("html,body")["overflow-x"] == "clip"


# ---------------------------------------------------------------- drawer tweaks


def test_drawer_section_heads_are_sentence_case_and_read_as_heads():
    rule = declarations(".drawer summary")
    assert rule["font-size"] == "13.5px" and rule["text-transform"] == "none"
    assert rule["letter-spacing"] == "0" and rule["color"] == "var(--color-fg)"
    assert rule["font-weight"] == "var(--weight-semibold)"


def test_the_search_cards_do_not_use_tracked_capitals_either():
    for selector in (".card .head", ".card.mem .sec"):
        rule = declarations(selector)
        assert rule["text-transform"] == "none" and rule["letter-spacing"] == "0", selector


def test_status_leads_with_the_two_live_figures_then_the_hardware():
    start = HTML.index('id="dSecStatus"')
    status = HTML[start : HTML.index("</details>", start)]
    order = [status.index(f'id="{ident}"') for ident in ("dCtx", "dLat", "dChart", "dGpus")]
    assert order == sorted(order)
    assert "<span>Context</span>" in status and "<span>Response time</span>" in status
    assert "Graphics cards, and the engines on each" not in status
    assert "last 10 turns, ms" not in status
    assert 'title="from your last word to the first audio of the reply, last 10 turns"' in status
    assert declarations(".d-chart")["height"] == "40px"


def test_drawer_spacing_sits_on_the_four_pixel_scale_and_numbers_do_not_jitter():
    assert declarations(".drawer details")["padding"] == "4px 0 16px"
    assert declarations(".drawer summary")["padding"] == "8px 0 4px"
    sub = declarations(".d-sub")
    assert sub["font-size"] == "12px" and sub["margin"] == "16px 0 4px"
    assert declarations(".d-kv")["align-items"] == "baseline"
    tabular = declarations(".drawer b,.drawer output,.d-item .right")
    assert tabular["font-variant-numeric"] == "tabular-nums"


def test_an_activity_rows_two_figures_stack_at_its_right_edge():
    rule = declarations(".d-item .right")
    assert rule["flex-direction"] == "column" and rule["align-items"] == "flex-end"


def test_the_bars_grow_by_transform_not_width():
    rule = declarations(".d-bar i")
    assert rule["transform-origin"] == "left" and rule["transition"] == "transform .3s"
    assert rule["width"] == "100%"


def test_a_chip_and_the_start_button_move_under_the_finger():
    rule = declarations(".chip:active,.start:active")
    assert rule["transform"] == "translateY(1px)"
