# Copyright 2026 Particular LLC. MOHIO(TM) is a trademark of Particular LLC.
# Licensed under the Mohio Business Source License 1.1 (BSL). See LICENSE and LICENSE-SCOPE.md.
"""The runtime's invocation surface for a host that packages and runs a Mohio app (CP-007 and CP-012,
BUILD-SPEC mio package foundation 2026-11-18). Pinned: Docs/guides/RUNTIME-ABI.md documents exactly this
table and tests/test_battery_runtime_abi.py fails the build when the two disagree.

A host branches on the EXIT CODE, and reads the reason from ONE line on stderr, never from prose:

    MOHIO_FAILURE {"code": "port_in_use", "exit": 12, "message": "..."}

`mio serve --packaged` writes that line for every failure before it exits. The prose that follows it is for
a person and may change; the line's keys and the codes below do not.
"""
import json
import re

# name -> exit code. Stable: a code is never renumbered or reused once a host can depend on it.
EXIT_CODES = {
    "ok": 0,
    "check_failed": 1,          # the app has errors, so it is not started (mio check says which)
    "failed": 1,                # any other failure the line's code does not name more precisely
    "input": 2,                 # a command line or input file mio could not use, or an internal fault
    "internal": 2,
    "usage": 3,                 # a command given without what it needs (no file, a file not found)
    "denied": 10,               # refused: the launch token is missing or not a token
    "timeout": 11,              # what the runtime waited for did not arrive in time (the launch token)
    "port_in_use": 12,          # the address to listen on is taken
    "missing_dependency": 13,   # a package the app needs is not installed (uvicorn, a database driver)
    "db_failure": 14,           # a database the app declares could not be reached at start
    "interrupted": 130,         # stopped by Ctrl-C or the host's interrupt
}

FAILURE_LINE = "MOHIO_FAILURE"
LISTENING_LINE = "MOHIO_PACKAGED_LISTENING"

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def failure_line(code, message):
    """The one stderr line a host reads. An unknown code is a compiler bug and fails loud."""
    if code not in EXIT_CODES:
        raise KeyError(f"failure code {code!r} is not in mohio_abi.EXIT_CODES; every failure names one there")
    text = _ANSI.sub("", str(message)).strip()
    return FAILURE_LINE + " " + json.dumps({"code": code, "exit": EXIT_CODES[code], "message": text})


def failure_kind(exc):
    """What kind of failure an exception at start is, or None when it is none the ABI names.

    Asked of the failure itself: an exception that says what it is (`failure_kind`) is believed, and one
    raised while a package would not import is a missing dependency, whatever wrapped it on the way."""
    chain, e = [], exc
    while e is not None and all(e is not c for c in chain):
        chain.append(e)
        e = e.__cause__ or e.__context__
    if any(isinstance(c, ImportError) for c in chain):
        return "missing_dependency"
    for c in chain:
        kind = getattr(c, "failure_kind", None)
        if kind:
            return kind
    return None
