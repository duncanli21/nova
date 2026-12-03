import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "scrub_check.sh"

GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class Repo:
    def __init__(self, root: Path, patterns: Path):
        self.root = root
        self.patterns = patterns

    def git(self, *args: str) -> str:
        env = {**os.environ, **GIT_IDENTITY}
        done = subprocess.run(
            ["git", *args], cwd=self.root, env=env, check=True, capture_output=True, text=True
        )
        return done.stdout

    def write(self, name: str, content: str | bytes) -> None:
        path = self.root / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)

    def scrub(self, *args: str, patterns: Path | None = None, locale: str | None = None):
        env = {**os.environ, "NOVA_SCRUB_PATTERNS": str(patterns or self.patterns)}
        if locale:
            env["LC_ALL"] = locale
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=self.root,
            env=env,
            check=False,
            capture_output=True,
            text=True,
        )


@pytest.fixture
def repo(tmp_path: Path) -> Repo:
    root = tmp_path / "repo"
    root.mkdir()
    patterns = tmp_path / "patterns.txt"
    patterns.write_text("ZEBRA-[0-9]+\n")
    made = Repo(root, patterns)
    made.git("init", "-q")
    return made


def test_staged_hit_fails_without_echoing_the_match(repo: Repo):
    repo.write("notes.txt", "one\ntwo\nsee ZEBRA-42 here\n")
    repo.git("add", "notes.txt")
    result = repo.scrub("--staged")
    assert result.returncode == 1
    assert "notes.txt:3:" in result.stdout
    assert "pattern #1" in result.stdout
    assert "ZEBRA-42" not in result.stdout + result.stderr


def test_clean_stage_passes(repo: Repo):
    repo.write("notes.txt", "nothing to see\n")
    repo.git("add", "notes.txt")
    assert repo.scrub("--staged").returncode == 0


def test_removed_lines_do_not_count(repo: Repo):
    repo.write("old.txt", "ZEBRA-7\n")
    repo.git("add", "old.txt")
    repo.git("commit", "-q", "--no-verify", "-m", "add")
    repo.git("rm", "-q", "old.txt")
    assert repo.scrub("--staged").returncode == 0


def test_missing_pattern_file_fails_closed(repo: Repo, tmp_path: Path):
    repo.write("notes.txt", "clean\n")
    repo.git("add", "notes.txt")
    assert repo.scrub("--staged", patterns=tmp_path / "absent.txt").returncode == 2


def test_generic_only_catches_a_key_shape(repo: Repo, tmp_path: Path):
    repo.write("conf.txt", "key = " + "AIza" + "A" * 35 + "\n")
    repo.git("add", "conf.txt")
    result = repo.scrub("--staged", "--generic-only", patterns=tmp_path / "absent.txt")
    assert result.returncode == 1
    assert "conf.txt:1:" in result.stdout
    assert "generic:" in result.stdout


def test_path_with_space_and_binary_file(repo: Repo):
    repo.write("a b.txt", "ZEBRA-1\n")
    repo.write("blob.bin", os.urandom(4096))
    repo.git("add", "a b.txt", "blob.bin")
    result = repo.scrub("--staged")
    assert result.returncode == 1
    assert "a b.txt:1:" in result.stdout


def test_tree_and_range_modes(repo: Repo):
    repo.write("first.txt", "clean\n")
    repo.git("add", "first.txt")
    repo.git("commit", "-q", "--no-verify", "-m", "first")
    first = repo.git("rev-parse", "HEAD").strip()
    repo.write("leak.txt", "x\nZEBRA-9\n")
    repo.git("add", "leak.txt")
    repo.git("commit", "-q", "--no-verify", "-m", "leak")
    tree = repo.scrub("--tree")
    assert tree.returncode == 1
    assert "leak.txt:2:" in tree.stdout
    ranged = repo.scrub("--range", f"{first}..HEAD")
    assert ranged.returncode == 1
    assert "leak.txt:2:" in ranged.stdout
    assert repo.scrub("--range", "HEAD..HEAD").returncode == 0


def test_usage_error_exits_2(repo: Repo):
    assert repo.scrub().returncode == 2
    assert repo.scrub("--bogus").returncode == 2


def test_crlf_pattern_file_still_matches(repo: Repo, tmp_path: Path):
    crlf = tmp_path / "crlf.txt"
    crlf.write_bytes(b"ZEBRA-[0-9]+\r\n")
    repo.write("notes.txt", "ZEBRA-1\n")
    repo.git("add", "notes.txt")
    assert repo.scrub("--staged", patterns=crlf).returncode == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_unreadable_pattern_file_fails_closed(repo: Repo):
    repo.patterns.chmod(0)
    repo.write("notes.txt", "ZEBRA-1\n")
    repo.git("add", "notes.txt")
    assert repo.scrub("--staged").returncode == 2


@pytest.mark.parametrize("mode", ["--staged", "--tree"])
def test_text_git_treats_as_binary_is_still_scanned(repo: Repo, mode: str):
    repo.write("nul.dat", b"ZEBRA-3\n\0bin\n")
    repo.write(".gitattributes", "marked.txt -diff\n")
    repo.write("marked.txt", "ZEBRA-4\n")
    repo.git("add", "nul.dat", "marked.txt", ".gitattributes")
    result = repo.scrub(mode)
    assert result.returncode == 1
    assert "nul.dat:1:" in result.stdout
    assert "marked.txt:1:" in result.stdout


def test_pattern_file_without_patterns_fails_closed(repo: Repo, tmp_path: Path):
    empty = tmp_path / "empty.txt"
    empty.write_text("# only a comment\n\n")
    repo.write("notes.txt", "ZEBRA-1\n")
    repo.git("add", "notes.txt")
    assert repo.scrub("--staged", patterns=empty).returncode == 2
    assert repo.scrub("--staged", "--generic-only", patterns=empty).returncode == 0


def test_typechange_to_symlink_is_scanned(repo: Repo):
    repo.write("link", "plain\n")
    repo.git("add", "link")
    repo.git("commit", "-q", "--no-verify", "-m", "file")
    (repo.root / "link").unlink()
    (repo.root / "link").symlink_to("ZEBRA-5")
    repo.git("add", "link")
    result = repo.scrub("--staged")
    assert result.returncode == 1
    assert "link:1:" in result.stdout


def test_invalid_utf8_line_cannot_hide_a_wildcard_pattern(repo: Repo, tmp_path: Path):
    wild = tmp_path / "wild.txt"
    wild.write_text("ZEBRA.*tail\nQUAIL-9 [^a-z]+ tail\n")
    repo.write("mixed.txt", b"ZEBRA-9 \xff tail\nQUAIL-9 \xff tail\n")
    repo.git("add", "mixed.txt")
    result = repo.scrub("--staged", patterns=wild, locale="C.UTF-8")
    assert result.returncode == 1
    assert "mixed.txt:1: pattern #1" in result.stdout
    assert "mixed.txt:2: pattern #2" in result.stdout


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read any file")
def test_tree_fails_closed_on_an_unreadable_tracked_file(repo: Repo):
    repo.write("secret.txt", "clean\n")
    repo.git("add", "secret.txt")
    repo.git("commit", "-q", "--no-verify", "-m", "add")
    (repo.root / "secret.txt").chmod(0)
    assert repo.scrub("--tree").returncode == 2


FAKE_KEY = "key = " + "AIza" + "A" * 35 + "\n"
ABSENT_VARIABLES = ("NOVA_SCRUB_PATTERNS", "XDG_CONFIG_HOME")
HOOK_FILES = (".githooks/pre-commit", "scripts/scrub_check.sh", "scripts/install_hooks.sh")


def env_without_patterns(tmp_path: Path) -> dict[str, str]:
    """An environment with no pattern file anywhere: an empty HOME and no NOVA_SCRUB_PATTERNS."""
    home = tmp_path / "empty-home"
    home.mkdir(exist_ok=True)
    kept = {k: v for k, v in os.environ.items() if k not in ABSENT_VARIABLES}
    return {**kept, **GIT_IDENTITY, "HOME": str(home)}


def run_without_patterns(repo: Repo, tmp_path: Path, *args: str, path: str | None = None):
    env = env_without_patterns(tmp_path)
    if path:
        env["PATH"] = path
    return subprocess.run(
        ["bash", str(SCRIPT), *args], cwd=repo.root, env=env, capture_output=True, text=True
    )


def test_generic_only_needs_no_pattern_file_and_tells_clean_from_planted(
    repo: Repo, tmp_path: Path
):
    repo.write("notes.txt", "nothing here\n")
    repo.git("add", "notes.txt")
    assert run_without_patterns(repo, tmp_path, "--tree", "--generic-only").returncode == 0
    repo.write("conf.txt", FAKE_KEY)
    repo.git("add", "conf.txt")
    planted = run_without_patterns(repo, tmp_path, "--tree", "--generic-only")
    assert planted.returncode == 1
    assert "conf.txt:1:" in planted.stdout


def test_no_opt_in_and_no_pattern_file_still_exits_2(repo: Repo, tmp_path: Path):
    repo.write("notes.txt", "nothing here\n")
    repo.git("add", "notes.txt")
    for mode in ("--tree", "--staged"):
        assert run_without_patterns(repo, tmp_path, mode).returncode == 2


def test_tree_exits_2_when_the_line_numbering_step_fails(repo: Repo, tmp_path: Path):
    broken = tmp_path / "bin"
    broken.mkdir()
    awk = broken / "awk"
    awk.write_text("#!/bin/sh\nexit 1\n")
    awk.chmod(0o755)
    repo.write("notes.txt", "nothing here\n")
    repo.git("add", "notes.txt")
    result = run_without_patterns(
        repo, tmp_path, "--tree", "--generic-only", path=f"{broken}:{os.environ['PATH']}"
    )
    assert result.returncode == 2


@pytest.fixture
def hooked(repo: Repo) -> Repo:
    for name in HOOK_FILES:
        target = repo.root / name
        target.parent.mkdir(exist_ok=True)
        target.write_bytes((SCRIPT.parent.parent / name).read_bytes())
        target.chmod(0o755)
    return repo


def commit(repo: Repo, tmp_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "commit", "-q", "-m", "x"],
        cwd=repo.root,
        env=env_without_patterns(tmp_path),
        capture_output=True,
        text=True,
    )


def install(repo: Repo, *args: str) -> None:
    subprocess.run(["bash", "scripts/install_hooks.sh", *args], cwd=repo.root, check=True)


def test_hook_without_opt_in_blocks_a_commit_when_there_is_no_pattern_file(
    hooked: Repo, tmp_path: Path
):
    install(hooked)
    hooked.write("notes.txt", "nothing here\n")
    hooked.git("add", "notes.txt")
    assert commit(hooked, tmp_path).returncode != 0


def test_hook_with_the_generic_only_opt_in_commits_clean_files_and_blocks_a_key(
    hooked: Repo, tmp_path: Path
):
    install(hooked, "--generic-only")
    assert hooked.git("config", "nova.scrubGenericOnly").strip() == "true"
    hooked.write("notes.txt", "nothing here\n")
    hooked.git("add", "notes.txt")
    assert commit(hooked, tmp_path).returncode == 0
    hooked.write("conf.txt", FAKE_KEY)
    hooked.git("add", "conf.txt")
    assert commit(hooked, tmp_path).returncode != 0


def test_installing_without_the_flag_clears_an_earlier_opt_in(hooked: Repo):
    install(hooked, "--generic-only")
    install(hooked)
    done = subprocess.run(
        ["git", "config", "--get", "nova.scrubGenericOnly"], cwd=hooked.root, capture_output=True
    )
    assert done.returncode == 1
