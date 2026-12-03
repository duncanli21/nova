# Upstream

`nova_core/` is a modified copy of Speakrail.

- Upstream: https://github.com/speakrail/speakrail
- Base commit: `e9500d2950011613cdedb531d1bcb1009de03e5a` (2026-11-09)
- Nova's changes: see [CHANGES.md](CHANGES.md)

Imported as a git subtree. To take newer upstream work:

```
git subtree pull --prefix nova_core https://github.com/speakrail/speakrail.git main
```

Rule: keep edits to upstream files minimal. Every edit is a future merge conflict, and it has to be
listed in `CHANGES.md`. Put new behaviour in new files where possible.
