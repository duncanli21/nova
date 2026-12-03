"""Persona edits by voice go through the same gate and approval as code: the worker edits a copy
of the persona files in its worktree, the gate diffs and scans it, the install copies the
approved texts into the persona folder."""

from __future__ import annotations

import difflib
import hashlib
import os
import re
import shutil

from speakrail.plugin_api import leaks

from . import service
from .jobs import _read, _write, jdir

# --------------------------------- persona (voice-driven edits go through the same gate + approval)
PERSONA_WT = ".persona"  # the job's copy of the persona files, inside its worktree
_PERSONA_FILE = re.compile(r"^[A-Za-z0-9_-]+\.md$")
PERSONA_MAX_BYTES = 20000


def persona_dir() -> str:
    return service.current().persona_dir


def _persona_files(d: str) -> dict[str, str]:
    """name.md -> text for the regular, valid-named files directly in d (symlinks and odd names are
    skipped)"""
    out = {}
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    for n in names:
        p = os.path.join(d, n)
        if _PERSONA_FILE.match(n) and os.path.isfile(p) and not os.path.islink(p):
            try:
                with open(p, encoding="utf-8") as f:
                    out[n] = f.read()
            except (OSError, ValueError):
                pass
    return out


def seed_persona(wt: str):
    """copy the live persona files into the worktree for the worker to edit (the live ones are never
    given to it)"""
    d = os.path.join(wt, PERSONA_WT)
    os.makedirs(d, exist_ok=True)
    _write(
        os.path.join(d, ".gitignore"), "*\n"
    )  # the copy is git-ignored (including this file): `git add -A` cannot commit it
    for n, text in _persona_files(persona_dir()).items():
        _write(os.path.join(d, n), text)


def persona_snapshot() -> str:
    """fingerprint of the live persona files: they must not change while a job runs (only an
    approved install writes them)"""
    h = hashlib.sha1()
    for n, text in _persona_files(persona_dir()).items():
        h.update(n.encode() + b"\0" + text.encode() + b"\0")
    return h.hexdigest()


def persona_changes(wt: str) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """-> (diffs, new texts, problems) for the worker's edited copies in <wt>/.persona versus the
    live files"""
    d, live = os.path.join(wt, PERSONA_WT), _persona_files(persona_dir())
    diffs, texts, probs = {}, {}, []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return diffs, texts, probs
    for n in names:
        if n == ".gitignore":
            continue
        p = os.path.join(d, n)
        if not _PERSONA_FILE.match(n) or os.path.islink(p) or not os.path.isfile(p):
            probs.append(f"persona copy {n!r} is not a plain <name>.md file")
            continue
        try:
            if os.path.getsize(p) > PERSONA_MAX_BYTES:
                probs.append(f"persona file {n} is too large")
                continue
            with open(p, encoding="utf-8") as f:
                new = f.read()
        except (OSError, ValueError):
            probs.append(f"persona file {n} is unreadable")
            continue
        old = live.get(n, "")
        if new == old:
            continue
        if not service.current().parse_persona(new):
            probs.append(f"persona file {n} would have no text")
            continue
        diffs[n] = "".join(
            difflib.unified_diff(
                old.splitlines(True), new.splitlines(True), f"live/{n}", f"new/{n}", n=1
            )
        )
        texts[n] = new
    for n, dif in diffs.items():
        probs += [f"persona {n} secret scan: {h}" for h in leaks.find(dif, diff=True)]
    return diffs, texts, probs


def persona_say(diffs: dict[str, str], limit: int = 500) -> str:
    """the changed lines of the persona diffs, as plain words for Nova to say when she asks to
    install"""
    parts = []
    for n, dif in diffs.items():
        lines = [
            ln
            for ln in dif.splitlines()
            if ln[:1] in "+-"
            and ln[:3] not in ("+++", "---")
            and ln[1:].strip()
            and not ln[1:].lstrip().startswith("#")
        ]
        rem = " ".join(ln[1:].strip() for ln in lines if ln[0] == "-")
        add = " ".join(ln[1:].strip() for ln in lines if ln[0] == "+")
        parts.append(
            f"{n[:-3]}: "
            + (f"was: {rem} " if rem else "")
            + (f"now: {add}" if add else "(lines removed)")
        )
    return ("; ".join(parts))[:limit]


def install_persona(jid: str) -> list[str]:
    """copy the approved (gate-scanned) persona files of a job into the persona folder; -> the names
    written. Called by the install script"""
    src, dst, done = os.path.join(jdir(jid), "persona"), persona_dir(), []
    for n, text in _persona_files(src).items():
        _write(os.path.join(dst, n), text)
        done.append(n)
    return done


def needs_restart(jid: str) -> bool:
    """False only for a persona-only job (the persona files are read at each conversation start)"""
    r = _read(os.path.join(jdir(jid), "result.json"), {}) or {}
    return bool(r.get("needs_restart", True))


def _persist_persona(jid: str, texts: dict[str, str]):
    """keep exactly the scanned persona texts in the job dir: improve_install copies these, never
    the worktree (which is gone by then)"""
    d = os.path.join(jdir(jid), "persona")
    shutil.rmtree(d, ignore_errors=True)
    for n, t in texts.items():
        _write(os.path.join(d, n), t)
