"""Asks Hermes' gateway to stop the turn one session is running, for a cancelled hand-off.

Run by the hermes plugin (stop.py) as `<Hermes' own python> -I stop_helper.py --root <Hermes'
install folder> <session_id>`, never imported. `-I` leaves Hermes' install folder off the path, so
the script puts `--root` first on it itself, then, as Hermes' own `hermes` command does, pins the
default home and imports `hermes_bootstrap`, which makes Hermes' dependencies importable; nothing
else of that command's start is copied. It uses Hermes' internal modules, which a Hermes
upgrade may change; whatever fails, it prints one JSON line, {"stopped": true|false, "reason":
...}, the reason one of REASONS or `error:<exception type>` (never an exception's text), and exits
0. It never starts a gateway: with none running there is no turn to stop.
"""

# Hermes' Python may be older than Nova's: annotations stay unevaluated.
from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import sys

RUNTIME = "hermes_cli.gateway_runtime"
CLIENT = "hermes_cli.gateway_client"
CONSTANTS = "hermes_constants"
# What Hermes' own command imports before its modules, so that their third-party packages load.
BOOTSTRAP = "hermes_bootstrap"
ROOT_FLAG = "--root"
# What Hermes' own caller that must never start a gateway gives the read of a running one.
DISCOVER_TIMEOUT_S = 1.5
# The refusal of a wrong generation: the turn ended (a new generation) before the interrupt.
STALE = "stale_generation"
# Where a refusal may carry its code; which one Hermes uses is not known, so each is read.
CODE_NAMES = ("code", "reason_code", "reason")
REASONS = ("interrupted", "no_turn", "not_running", "stale", "refused")
# Under the 15 s Nova gives the whole run, so the line is printed before Nova would kill it.
LIMIT_S = 12.0


def _stale(error: BaseException) -> bool:
    """whether a refusal is the wrong-generation one, by a code it carries or by its text"""
    return STALE in [getattr(error, name, None) for name in CODE_NAMES] or str(error) == STALE


async def _stop(session_id: str) -> tuple[bool, str]:
    runtime = importlib.import_module(RUNTIME)
    client = importlib.import_module(CLIENT)
    constants = importlib.import_module(CONSTANTS)
    refusal = client.GatewayRPCError
    home = runtime.gateway_profile_home(constants.get_hermes_home())
    found = await asyncio.to_thread(
        runtime.discover_gateway_endpoint, home, timeout=DISCOVER_TIMEOUT_S
    )
    if found.endpoint is None:
        return True, "not_running"
    async with client.connect_gateway(endpoint=found.endpoint) as gateway:
        try:
            snapshot = await gateway.rpc("session.resume", session_id=session_id)
            # the reply's `running` bool; only a plain False says no turn was running, and the
            # interrupt is sent either way
            idle = snapshot.get("running") is False
            await gateway.rpc(
                "session.interrupt",
                session_id=session_id,
                execution_generation=snapshot["execution_generation"],
            )
        except refusal as error:  # the owner's verdict; any other exception is a failure
            return (True, "stale") if _stale(error) else (False, "refused")
    return True, "no_turn" if idle else "interrupted"


def main(argv: list[str]) -> int:
    out = sys.stdout
    try:
        # what Hermes' modules print is not the one line
        with contextlib.redirect_stdout(sys.stderr):
            if len(argv) != 4 or argv[1] != ROOT_FLAG or not os.path.isabs(argv[2]):
                raise ValueError
            sys.path.insert(0, argv[2])
            sys._hermes_pin_default_home = True  # the bootstrap reads it; Hermes' command sets it
            importlib.import_module(BOOTSTRAP)
            stopped, reason = asyncio.run(asyncio.wait_for(_stop(argv[3]), LIMIT_S))
    except BaseException as error:  # the type only: the text may name paths or the session
        stopped, reason = False, f"error:{type(error).__name__}"
    out.write(json.dumps({"stopped": stopped, "reason": reason}) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
