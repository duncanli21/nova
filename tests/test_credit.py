"""Speakrail is credited and every upstream file Nova changed says so."""

import functools
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UPSTREAM_URL = "https://github.com/speakrail/speakrail"
BASE_COMMIT = "e9500d2950011613cdedb531d1bcb1009de03e5a"
HEADER = "Modified by the Nova project; see nova_core/CHANGES.md."
COMMENTABLE = {".py", ".js", ".css", ".html", ".toml", ".sh"}
HEADER_SCAN_LINES = 5
README_CREDIT_LINES = 30


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=False)


def _have_base_commit() -> bool:
    try:
        return _git("cat-file", "-e", f"{BASE_COMMIT}^{{commit}}").returncode == 0
    except FileNotFoundError:
        return False


needs_base = pytest.mark.skipif(
    not _have_base_commit(), reason="git or the upstream base commit missing"
)


@functools.cache
def _modified_upstream_files() -> tuple[str, ...]:
    """Paths (relative to nova_core/) that exist upstream and differ in Nova's copy."""
    diff = _git("diff", "--name-status", "--no-renames", "-z", BASE_COMMIT, "HEAD:nova_core")
    fields = diff.stdout.decode().split("\0")[:-1]
    return tuple(
        path for status, path in zip(fields[0::2], fields[1::2], strict=True) if status == "M"
    )


def _paths_missing_from(changes: str, paths) -> list[str]:
    """Paths not named, in backticks and in full, in a CHANGES.md text."""
    return [p for p in paths if f"`{p}`" not in changes]


def _starts_with_upstream_notice(notice: str, upstream_notice: str) -> bool:
    return notice.startswith(upstream_notice.rstrip("\n"))


def _keeps_notice_in_full(root_notice: str, core_notice: str) -> bool:
    """The root NOTICE opens with Nova's own, then carries nova_core/NOTICE whole."""
    opens_with_core = root_notice.startswith(core_notice[:40])
    return not opens_with_core and core_notice.rstrip("\n") in root_notice


@needs_base
def test_modified_upstream_files_carry_the_header():
    modified = [p for p in _modified_upstream_files() if Path(p).suffix in COMMENTABLE]
    assert modified, "expected Nova to have modified some upstream source files"
    missing = []
    for path in modified:
        head = (ROOT / "nova_core" / path).read_text().splitlines()[:HEADER_SCAN_LINES]
        if not any(HEADER in line for line in head):
            missing.append(path)
    assert not missing, missing


@needs_base
def test_changes_file_lists_every_modified_upstream_file():
    changes = (ROOT / "nova_core" / "CHANGES.md").read_text()
    assert not _paths_missing_from(changes, _modified_upstream_files())


def test_changes_check_needs_the_full_path_in_backticks(tmp_path):
    changes = tmp_path / "CHANGES.md"
    changes.write_text("- `verify/tapes/everyday.json`: x\n- tapes: backchannels.json\n")
    paths = ["verify/tapes/everyday.json", "verify/tapes/backchannels.json", "everyday.json"]
    assert _paths_missing_from(changes.read_text(), paths) == paths[1:]


@needs_base
def test_core_notice_starts_with_upstream_notice_verbatim():
    upstream = _git("show", f"{BASE_COMMIT}:NOTICE").stdout.decode()
    assert upstream.startswith("Speakrail\n"), "the base commit's NOTICE could not be read"
    core = (ROOT / "nova_core" / "NOTICE").read_text()
    assert _starts_with_upstream_notice(core, upstream)
    assert "Modifications by the Nova project" in core[len(upstream) :]


def test_root_notice_opens_with_nova_and_keeps_the_core_notice_in_full():
    root = (ROOT / "NOTICE").read_text()
    core = (ROOT / "nova_core" / "NOTICE").read_text()
    assert root.startswith("Nova\nCopyright 2026 The Nova Authors\n")
    assert "This product includes Speakrail" in root
    assert _keeps_notice_in_full(root, core)


def test_notice_check_rejects_a_missing_or_changed_core_notice():
    core = "Speakrail\nCopyright 2026 The Speakrail Authors\n\nOnly Speakrail's code.\n"
    assert _keeps_notice_in_full("Nova\n\nIncludes Speakrail.\n\n" + core, core)
    assert not _keeps_notice_in_full(core + "\nNova\n", core), "root must open with Nova"
    assert not _keeps_notice_in_full("Nova\n\n" + core.replace("Only", "All"), core)


def test_notice_check_rejects_a_prefix_before_or_a_change_inside():
    upstream = "Speakrail\nCopyright\n"
    assert _starts_with_upstream_notice(upstream + "\nNova\n", upstream)
    assert not _starts_with_upstream_notice("Nova\n\n" + upstream, upstream)
    assert not _starts_with_upstream_notice("Speakrail\nCopyrite\n\nNova\n", upstream)


def test_readme_credits_speakrail_near_the_top():
    top = (ROOT / "README.md").read_text().splitlines()[:README_CREDIT_LINES]
    assert any(UPSTREAM_URL in line for line in top)


def test_upstream_file_names_base_commit_and_pull_command():
    text = (ROOT / "nova_core" / "UPSTREAM.md").read_text()
    assert UPSTREAM_URL in text
    assert BASE_COMMIT in text
    assert f"git subtree pull --prefix nova_core {UPSTREAM_URL}.git main" in text
