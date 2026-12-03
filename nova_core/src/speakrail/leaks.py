"""Finding secrets and private addresses in text before it leaves the machine: reasons only, never
the value. The values come from config's helpers, the only reader of the environment."""

import re

from .config import private_hosts, private_values, secret_values

SECRET_RES = [
    re.compile(p)
    for p in (
        r"eyJ[A-Za-z0-9_\-]{10,}",
        r"\bsk-[A-Za-z0-9_\-]{20,}",
        r"\bgh[pousr]_[A-Za-z0-9]{20,}",
        r"github_pat_[A-Za-z0-9_]{20,}",
        r"(?i)bearer\s+[A-Za-z0-9._\-]{24,}",
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        r"\bAKIA[0-9A-Z]{16}\b",
        r"(?i)(token|secret|passw(or)?d|api[_-]?key|access[_-]?key)\w*\s*[=:]\s*[\"'][^\"'\s]{12,}[\"']",
        r"\b(?!127\.0\.0\.1\b|0\.0\.0\.0\b|255\.|1\.1\.1\.1\b|8\.8\.8\.8\b)\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
    )
]
# A host shorter than this is too common a string to guard. Longer ones are matched as whole
# words, case-insensitively, so `myhouse` does not block `myhouses`; a single-label host that is
# an ordinary word still blocks that word when it stands alone: acceptable for a privacy guard.
HOST_MIN_CHARS = 4


def _host_token(host: str) -> re.Pattern:
    return re.compile(rf"(?<![\w.-]){re.escape(host)}(?![\w-])", re.I)


_SECRET_ENV = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|API_?KEY|ACCESS_?KEY|ICLOUD)", re.I)


def find(text: str, *, diff: bool = False) -> list[str]:
    """-> reasons (never the secret itself) if the text looks like it contains secrets or
    addresses; with `diff`, only the added lines of a unified diff count"""
    if diff:
        added = "\n".join(
            ln[1:] for ln in text.splitlines() if ln.startswith("+") and not ln.startswith("+++")
        )
    else:
        added = text
    hits = []
    for rx in SECRET_RES:
        if rx.search(added):
            hits.append(f"matches secret/address pattern {rx.pattern[:30]!r}")
    for k, v in secret_values(_SECRET_ENV).items():
        if len(v) >= 8 and v in added:
            hits.append(f"contains the value of ${k}")
    for k, v in private_values().items():  # the plugins' own addresses and secrets
        if len(v) >= 8 and v in added:
            hits.append(f"contains the value of {k}")
    for k, host in private_hosts().items():
        if len(host) >= HOST_MIN_CHARS and _host_token(host).search(added):
            hits.append(f"contains the host of {k}")
    return hits
