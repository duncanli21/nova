# Upstream

`nova_core/` is a modified copy of Speakrail.

- Upstream: https://github.com/speakrail/speakrail
- Base commit: `aba4e7d130e7f34cccf375523186401307f797b0` (2026-12-05)
- Previous base: `e9500d2950011613cdedb531d1bcb1009de03e5a` (2026-11-09)
- Nova's changes: see [CHANGES.md](CHANGES.md)

To take newer upstream work, merge each changed file three ways. The public repository has no
subtree history, so `git subtree pull` does not work. From the root of the Nova checkout, on a
new branch, with `NEW` the upstream commit to take:

```
git clone https://github.com/speakrail/speakrail.git /tmp/speakrail
BASE=aba4e7d130e7f34cccf375523186401307f797b0 NEW=<commit>
git -C /tmp/speakrail diff --name-status --no-renames "$BASE" "$NEW"
# A (added):    git -C /tmp/speakrail show "$NEW:<path>" > nova_core/<path>
# D (deleted):  git rm nova_core/<path>, unless Nova still uses it
# M (modified):
git -C /tmp/speakrail show "$BASE:<path>" > /tmp/base
git -C /tmp/speakrail show "$NEW:<path>" > /tmp/new
git merge-file -L nova -L base -L upstream nova_core/<path> /tmp/base /tmp/new
```

`git merge-file` leaves conflict markers where both sides changed the same lines; resolve them
so Nova keeps its behaviour and gains upstream's. Then set the base commit here, in `CHANGES.md`,
in the root `README.md` and in `tests/test_credit.py`, and list in `CHANGES.md` every upstream file
Nova now changes.

Rule: keep edits to upstream files minimal. Every edit is a future merge conflict, and it has to be
listed in `CHANGES.md`. Put new behaviour in new files where possible.
