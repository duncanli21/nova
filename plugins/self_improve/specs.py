"""The four tools' specs, as core declared them, and their time limits."""

# {name} is the assistant's name: core puts it in when it builds the tool block
TOOLS = ("improve_yourself", "improve_status", "improve_cancel", "improve_install")
SPECS = {
    "improve_yourself": {
        "domain": "system",
        "mode": "sync",
        "args": {"issue": "string", "diagnosis?": "string"},
        "arg_descriptions": {
            "issue": "what the user wants fixed or changed about "
            + "{name}"
            + ", in their own words with every detail",
            "diagnosis": "one line: what you think is wrong, from this conversation",
        },
        "returns": "{job_id, status: queued}",
        "description": (
            "File a request to fix, improve or change {name} herself. Use it when the user asks "
            "you to fix, improve or change yourself, or says a feature of yours is broken. A "
            "coding agent works on it in the background (many minutes) and you are told when a fix "
            "is ready; nothing is installed until the user says yes. Pass the user's words in "
            "issue plus a one-line diagnosis. Say it is queued; don't promise a time."
        ),
    },
    "improve_status": {
        "domain": "system",
        "mode": "sync",
        "args": {"job_id?": "string"},
        "arg_descriptions": {"job_id": "the job; omit for the latest few"},
        "returns": "{job_id, status, issue, summary} or {jobs: [...]}",
        "description": (
            "How a self-improvement job is going: queued, running, gating, ready, failed or "
            "installing. Use it for 'how's that fix going', 'did you fix yourself yet'."
        ),
    },
    "improve_cancel": {
        "domain": "system",
        "mode": "sync",
        "args": {"job_id?": "string"},
        "arg_descriptions": {"job_id": "the job; omit for the one running or queued"},
        "returns": "{ok, job_id, status}",
        "description": (
            "Cancel a queued or running self-improvement job. Use it for 'never mind the fix', "
            "'cancel that'."
        ),
    },
    "improve_install": {
        "domain": "system",
        "mode": "sync",
        "args": {"job_id?": "string", "approve": "boolean"},
        "arg_descriptions": {
            "job_id": "the ready job; omit for the latest ready one",
            "approve": (
                "true only after the user said yes to installing the fix; false if they said no"
            ),
        },
        "returns": "{job_id, status: installing|declined}",
        "description": (
            "Install (approve=true) or decline (approve=false) a ready self-improvement fix. "
            "ALWAYS ask the user first and call with approve=true only after they said yes. "
            "Installing restarts you once you are idle; you will report the outcome at your next "
            "conversation."
        ),
    },
}

# Declared only with confirm_sorting: the user changes how a ready fix is filed.
SORT_SPEC = {
    "domain": "system",
    "mode": "sync",
    "args": {"job_id": "string", "scope": "string"},
    "arg_descriptions": {
        "job_id": "the ready job",
        "scope": "repo (a fix or feature anyone would want) or personal (a tweak for this house "
        "only)",
    },
    "returns": "{job_id, status: sorted, scope}",
    "description": (
        "Change how a ready self-improvement fix is filed: repo or personal. Use it when the user "
        "says you filed a fix the wrong way."
    ),
}
# It writes two small job files on the event loop, as improve_status reads them.
SORT_TIMEOUT_S = 5.0

# The tools with side effects: a speculative reply runs them only once it is adopted.
STATEFUL = frozenset({"improve_yourself", "improve_cancel", "improve_install"})

# Each tool's time limit, in seconds: the file and git work each does on the event loop, with room
# for a slow disk (install starts a process).
TOOL_TIMEOUT_S = {
    "improve_yourself": 15.0,
    "improve_status": 5.0,
    "improve_cancel": 10.0,
    "improve_install": 30.0,
}
