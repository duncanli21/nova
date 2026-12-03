"""What the places README promises an owner who used places before it was a plugin."""

import re
from pathlib import Path

README = (Path(__file__).resolve().parent.parent / "README.md").read_text(encoding="utf-8")


def test_the_cut_over_is_the_first_numbered_step_and_names_the_data_folder():
    first = re.search(r"^1\. .*?(?=\n\n|\n2\. )", README, re.M | re.S)
    assert first, "no numbered step"
    step = " ".join(first.group(0).split())
    assert step.startswith("1. Move ") and "google-quota.json" in step
    assert "the plugin's data folder (`plugin_data/places/` by default)" in step
    assert README.index(first.group(0)) < README.index("## What it contacts")
