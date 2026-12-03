"""Which Hermes session a hand-off's follow-up resumes: the hand-off agent's bookkeeping of the
sessions it made, per conversation and model, kept apart from running a hand-off (agent.py)."""

from __future__ import annotations

import logging

from . import sessions

log = logging.getLogger(__name__)

# Nova: the conversations whose Hermes sessions are kept for --resume (per model), as Claude
# Code's RESUME_KEEP; the oldest goes first
RESUME_KEEP = 64


class Resumes:
    """Nova: what HermesTasks keeps to resume a conversation's session; its `_args` gives the
    flags a session is made with"""

    def __init__(self):
        # Nova: (conversation_key, model) -> (Hermes session id, the flags it was made with): a
        # follow-up resumes within one conversation and model; reset_chat starts a new
        # conversation, so a new session
        self.sessions: dict[tuple[str, str], tuple[str, tuple]] = {}
        self.held: dict[str, int] = {}  # Nova: session id -> this server's running jobs in it

    def _policy(self, model) -> tuple:
        """Nova: the flags a session is made with (fact 5), read off the argv of a new hidden
        session's run, so a flag added there changes it; the program aside"""
        return tuple(self._args(model, sessions.HIDDEN, None)[1:])

    def _resume(self, key, model) -> str | None:
        """Nova: the session a follow-up resumes: the conversation's, made with the same flags and
        in no running job of this server; else None, a new session"""
        sid, policy = self.sessions.get((key, model), (None, None))
        if sid is not None and policy != self._policy(model):
            log.info("settings changed: the follow-up starts a new Hermes session")
        elif sid is not None and sid in self.held:
            log.info(
                "the session to resume is in use by a running job: "
                "the follow-up starts a new Hermes session"
            )
        else:
            return sid
        return None

    def keep(self, key, sid, policy):
        """Nova: the conversation's session, now the newest; past RESUME_KEEP the oldest goes"""
        self.sessions.pop(key, None)
        self.sessions[key] = (sid, policy)
        while len(self.sessions) > RESUME_KEEP:
            del self.sessions[next(iter(self.sessions))]

    def forget(self, key):
        """Nova: as Claude Code's: reset_chat forgets the conversation `key` (session_key#n), so
        the next task starts a new Hermes session (running tasks finish and still report); the
        session's end (its session_key) drops those of each of its conversations"""
        for k in [k for k in self.sessions if k[0] == key or k[0].startswith(key + "#")]:
            del self.sessions[k]
