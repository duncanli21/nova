"""amd-port: summarise instead of reset (memory v2).

When the context passes SPEAKRAIL_SUMMARISE_AT (80 %) of SPEAKRAIL_MAX_CTX, the session starts ONE background call to the helper slot that
summarises the older part of the conversation; the last SPEAKRAIL_SUMMARISE_KEEP history lines stay verbatim. When it has finished and
the session is between turns, the session rebuilds its context: system prompt + an "earlier in this conversation" block + those
lines replayed. If the helper fails, times out or is absent nothing changes and the old context guard wipes the chat at 85 % / 95 % as before.
Nothing here is awaited on the reply path.
"""
from __future__ import annotations

import re

from .. import plugins
from ..config import CFG

# Added to summarise_timeout_s for the outer wait: the helper bounds its own work by summarise_timeout_s, and an outer
# limit equal to it would cut off an answer that arrives at the limit.
HELPER_MARGIN_S = 5.0

PROMPT = """Below is the older part of a live voice conversation between {name} (a voice assistant) and the user{prior_note}. Write the notes {name} needs to carry on the conversation after this part is cut from her memory.

{prior}CONVERSATION (speech recognition: names and words may be wrong):
{lines}

Write plain prose, at most {n} characters, in the third person (\"the user ...\", \"{name} ...\"): what was talked about, what was decided or promised, names, numbers and facts that are still needed, and anything left open. No preamble, no lists, no markdown. No passwords, codes or account numbers."""


def pick_split(hist: list[str], keep: int) -> int | None:
    """index i: hist[:i] is summarised, hist[i:] stays verbatim and starts at a user line; None when there is nothing worth summarising"""
    i = len(hist) - max(1, keep)
    while i > 0 and not str(hist[i]).startswith("User:"): i -= 1
    return i if i >= 2 else None


def pairs(lines: list[str]) -> list[tuple[str, str]]:
    """(user text, assistant text) of each answered user turn in the history lines; tool lines and unanswered turns are dropped"""
    out, user = [], None
    for l in lines:
        l = str(l)
        if l.startswith("User:"): user = l[5:].strip()
        elif l.startswith("Assistant:") and not l.startswith("Assistant called") and user:
            a = l[len("Assistant:"):].strip()
            if a: out.append((user, a)); user = None
    return out


def clip(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", text or "").strip().strip("`\"")
    if len(t) <= n: return t
    return t[:n - 1].rsplit(" ", 1)[0].rstrip(".,; ") + "…"


async def summarise(prior: str, lines: list[str]) -> str | None:
    """the helper's summary of `lines` (after the earlier summary `prior`), at most summarise_chars; None on any failure"""
    body = "\n".join(str(l)[:500] for l in lines[-200:])
    text = await plugins.call_slot("helper", "ask",
                                   PROMPT.format(name=CFG.assistant_name, prior_note=", continuing an earlier summary" if prior else "", n=CFG.summarise_chars,
                                                 prior=f"EARLIER SUMMARY (still true):\n{prior}\n\n" if prior else "", lines=body),
                                   CFG.summarise_timeout_s, default=None, timeout_s=CFG.summarise_timeout_s + HELPER_MARGIN_S)
    out = clip(text if isinstance(text, str) else "", CFG.summarise_chars)
    return out if len(out) >= 20 else None


def no_helper_notice() -> str:
    """the one start-up line for summarise switched on while no plugin provides the helper slot, else \"\""""
    if not CFG.summarise or plugins.current().provider("helper") is not None: return ""
    return ("[summarise] summarise (SPEAKRAIL_SUMMARISE) is on but no plugin provides the helper slot: "
            "a full conversation is wiped, not summarised, until one is enabled")
