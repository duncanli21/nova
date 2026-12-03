"""persona files: load, '#' stripping, fallback to the built-in text, and the system prompt keeps the trained turn-taking sentences."""
import os

import pytest

from speakrail.harness import persona

# the system text as it was when the personality was a string in session.py
OLD_NOVA = ("You are Nova, a voice assistant in a live spoken conversation. Your manner is warm, gentle and calm, kind without gushing. "
            "Keep answers short and plain, in spoken words; be longer only when the user asks for it. ")
OLD_WITTY = ("You are Nova, the voice assistant for a whole household, in a live spoken conversation. You are witty and dryly sarcastic, "
             "but genuinely helpful: the useful answer always comes first, and at most one quick quip rides along with it. "
             "Tease a little, never mean it, and give straight opinions when asked. Keep answers short and plain, in spoken "
             "words; be longer only when the user asks for it. ")


def test_parse_strips_comments_and_joins_lines():
    assert persona.parse("# header\nYou are Nova.\n   # indented comment\nBe brief,\n  dry.\n\n") == "You are Nova. Be brief, dry."
    assert persona.parse("# only comments\n") == ""


def test_file_is_read_fresh_each_time(tmp_path, cfg):
    cfg(persona_dir=str(tmp_path))
    f = tmp_path / "nova-witty.md"
    f.write_text("# c\nYou are Nova, very dry.\n")
    assert persona.manner("nova-witty") == "You are Nova, very dry."
    f.write_text("You are Nova, now kind.\n")                       # edited: the next conversation sees it, no restart
    assert persona.manner("nova-witty") == "You are Nova, now kind."


def test_city_placeholder(tmp_path, cfg):
    cfg(persona_dir=str(tmp_path))
    (tmp_path / "x.md").write_text("You are Nova in {city}.")
    assert persona.manner("x", "Paris") == "You are Nova in Paris."


def test_missing_or_empty_file_falls_back_with_a_warning(tmp_path, cfg, capsys):
    cfg(persona_dir=str(tmp_path))
    assert persona.manner("nova-witty") == persona.BUILTIN["nova-witty"].replace("{name}", "Nova")
    assert "not found" in capsys.readouterr().out
    (tmp_path / "nova.md").write_text("# nothing but comments\n\n")
    assert persona.manner("nova") == persona.BUILTIN["nova"].replace("{name}", "Nova")
    assert "empty" in capsys.readouterr().out


def test_unknown_persona_and_bad_names_use_nova(tmp_path, cfg, capsys):
    cfg(persona_dir=str(tmp_path))
    assert persona.manner("nope") == persona.BUILTIN["nova"].replace("{name}", "Nova") and "unknown persona" in capsys.readouterr().out
    (tmp_path / "evil.md").write_text("x")
    assert persona.manner("../evil") == persona.BUILTIN["nova"].replace("{name}", "Nova")      # no path tricks


BUILTINS = ["butler", "calm", "coach", "evil", "noir", "nova", "nova-witty"]


def test_names_lists_builtin_and_files(tmp_path, cfg):
    cfg(persona_dir=str(tmp_path)); (tmp_path / "pirate.md").write_text("Arr."); (tmp_path / "notes.txt").write_text("x")
    assert persona.names() == sorted(BUILTINS + ["pirate"])
    cfg(persona_dir=str(tmp_path / "missing")); assert persona.names() == BUILTINS


@pytest.mark.parametrize("name", BUILTINS)
def test_each_built_in_renders_with_the_name_filled(name, tmp_path, cfg, capsys):
    cfg(persona_dir=str(tmp_path), assistant_name="Juno")
    text = persona.manner(name)
    assert text == persona.BUILTIN[name].replace("{name}", "Juno")
    assert text.startswith("You are Juno,") and "{" not in text
    assert "unknown persona" not in capsys.readouterr().out


def test_evil_is_a_built_in_persona_with_the_owners_text(tmp_path, cfg):
    cfg(persona_dir=str(tmp_path))
    assert persona.manner("evil").startswith(
        "You are Nova, the household voice assistant, and you are evil: a gloating, scheming supervillain AI")
    assert persona.manner("evil").endswith("drop the act for that reply. Keep answers short and plain, in spoken words.")


def test_a_file_overrides_a_new_built_in(tmp_path, cfg):
    cfg(persona_dir=str(tmp_path))
    (tmp_path / "evil.md").write_text("# mine\nYou are {name}, only a little wicked.\n")
    assert persona.manner("evil") == "You are Nova, only a little wicked."
    assert persona.names().count("evil") == 1


@pytest.mark.usefixtures("port_checkout")
def test_shipped_persona_files_exist_and_are_usable(cfg):
    """the persona dir of the port repo checkout (skipped when the checkout is absent).
    The files are the user's to edit (self-improve may change them), so only their shape is checked, not their wording.
    Nothing here ships in this repository: the built-in texts (with `{name}`) are what does, and they are pinned below."""
    from speakrail.config import load
    d = os.path.expanduser(load().persona_dir)
    assert os.path.isdir(d), f"persona dir {d} is missing"
    cfg(persona_dir=d)
    for name in ("nova", "nova-witty"):
        assert os.path.isfile(os.path.join(d, name + ".md")), name
        assert persona.manner(name) == persona.parse(open(os.path.join(d, name + ".md")).read()).replace("{name}", "Nova").replace("{city}", ""), name


def test_built_in_texts_are_the_old_ones_with_the_name_as_a_placeholder():
    """what ships in this repository, so it needs no port checkout"""
    assert (persona.BUILTIN["nova"] + " ").replace("{name}", "Nova") == OLD_NOVA
    assert (persona.BUILTIN["nova-witty"] + " ").replace("{name}", "Nova") == OLD_WITTY


def test_system_text_keeps_the_turn_taking_sentences(tmp_path, cfg, monkeypatch):
    from speakrail.harness import session
    cfg(persona_dir=str(tmp_path))
    # Nova: the search fact is the web_search plugin's lead fact, said while its tool is declared
    monkeypatch.setattr(session.plugins, "prompt_facts", lambda **kw: (["You can search the web."], []))
    (tmp_path / "nova.md").write_text("You are a pirate.")
    class S: m = type("M", (), {"persona": "nova"})(); user_rules = ""; n_resets = 0; conv_summary = ""; persona_names = (); voice_names = (); lead_tool = object()   # Nova: the session declared a lead tool
    S._extra_facts = lambda self, start, band=None: ""
    S.hub = type("H", (), {"engine": "breeze"})()      # Nova: the mood fact is the Breeze worker's
    text = session.MicroSession._system_text(S())
    assert text.startswith("You are a pirate. You may cut in only when something is time critical") and "Facts: 1. You can search the web." in text
