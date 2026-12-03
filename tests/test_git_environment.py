"""Tests that make git repositories of their own stay in them when the check runs under a git
command that exports its repository (`git rebase -x`, a hook): the conftests drop every `GIT_*`
variable before any test runs."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}
# tests that build a repository of their own (and commit to it, or clone it bare), under each root
# conftest
REPO_TESTS = [
    "tests/test_scrub_check.py::test_tree_and_range_modes",
    "plugins/self_improve/tests/test_self_improve.py::test_gate_refuses_no_commit_and_dirty_tree",
    "tests/test_git_environment.py::test_a_bare_clone_of_a_repo_of_its_own",
]
# what git exports: a whole repository (`git rebase -x`), or only its folder, as a hook may
EXPORTS = {
    "work tree": ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"),
    "git dir only": ("GIT_DIR",),
}


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, **IDENTITY}
    done = subprocess.run(
        ["git", *args], cwd=repo, env=env, check=True, capture_output=True, text=True
    )
    return done.stdout


def snapshot(repo: Path) -> tuple[str, str, bytes, list[str]]:
    """its refs, its config, its index and every file in it"""
    files = sorted(str(p.relative_to(repo)) for p in repo.rglob("*") if p.is_file())
    config = (repo / ".git" / "config").read_text()
    return git(repo, "for-each-ref"), config, (repo / ".git" / "index").read_bytes(), files


def test_a_bare_clone_of_a_repo_of_its_own(tmp_path):
    """the shape that once set core.bare = true in the repository git exported"""
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    (source / "a.txt").write_text("a\n")
    git(source, "add", "a.txt")
    git(source, "commit", "-qm", "a")
    git(tmp_path, "clone", "-q", "--bare", str(source), str(tmp_path / "copy.git"))
    assert git(tmp_path / "copy.git", "config", "core.bare").strip() == "true"
    assert git(source, "config", "core.bare").strip() == "false"


@pytest.mark.parametrize("exports", EXPORTS.values(), ids=EXPORTS.keys())
@pytest.mark.parametrize("test", REPO_TESTS)
def test_a_test_with_its_own_repo_never_reaches_the_repo_git_exports(tmp_path, test, exports):
    outer = tmp_path / "outer"
    outer.mkdir()
    git(outer, "init", "-q")
    (outer / "kept.txt").write_text("kept\n")
    git(outer, "add", "kept.txt")
    git(outer, "commit", "-qm", "base")
    before = snapshot(outer)
    places = {
        "GIT_DIR": outer / ".git",
        "GIT_INDEX_FILE": outer / ".git" / "index",
        "GIT_WORK_TREE": outer,
    }
    exported = {name: str(places[name]) for name in exports}
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", test],
        cwd=ROOT,
        env={**os.environ, **exported, "PYTHONPATH": str(ROOT / "nova_core" / "src")},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert git(outer, "config", "core.bare").strip() == "false"
    assert snapshot(outer) == before
    assert done.returncode == 0, done.stdout.splitlines()[-1:]
