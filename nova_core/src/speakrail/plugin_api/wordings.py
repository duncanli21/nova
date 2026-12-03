"""Nova: the fixed wordings of a failed claude_code hand-off or ask_frontier question.

The talker model reads the wording and the household may hear it, so it says only what kind of
failure it was, the same for every runner, and only kinds that give the model something different
to do or say; the raw text behind it goes to the runner's log record, which keeps finer kinds apart
(an exit status, a token-limit finish).

They live in the plugin API so a plugin's agent can say them too; core's own error answers (the
plugin runtime's and the task registry's) hold these same objects.
"""

from __future__ import annotations

COULD_NOT_START = "could not start"
UNREADABLE = "returned no usable answer"
TIMEOUT = "timed out"
REFUSED = "refused by the service"
UNAVAILABLE = "could not reach the service"
FAILED = "failed"

# nice's exit status when it cannot run the program it was given (not found, not executable)
NICE_NOT_STARTED = (126, 127)
# long enough for a CLI's own error message
DETAIL_MAX_CHARS = 400


def failed(rec: dict, tid: str, wording: str, detail: str) -> dict:
    """a failure's result: its fixed wording; what went wrong goes into the log record only"""
    rec.update(error_detail=detail)
    return {"task_id": tid, "error": wording}


def exception_text(e: BaseException, cap: int | None = None) -> str:
    """what an exception says, for the log record"""
    return f"{type(e).__name__}: {str(e)[:cap]}"


def run_failure(rc, said_failed: bool, text: str, err: str, out: str, *, tail: int, nice=False):
    """(wording, detail) of a child run that gave no answer; said_failed: it said so (exit status,
    an error flag); detail is what it said itself, else stderr's tail, else stdout's"""
    if nice and rc in NICE_NOT_STARTED:
        return COULD_NOT_START, err[-tail:] or f"exit code {rc}"
    if said_failed:
        return FAILED, (text or err[-tail:] or f"exit code {rc}")[:DETAIL_MAX_CHARS]
    return UNREADABLE, err[-tail:] or out[-tail:]
