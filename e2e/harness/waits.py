"""One way to wait: poll every two seconds up to a stated deadline, and on a timeout say what
was awaited and what the world looked like -- never a bare "timed out"."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")
POLL = 2.0


def wait_for(what: str, check: Callable[[], T | None], *, timeout: float,
             context: Callable[[], str] = lambda: "",
             clock: Callable[[], float] = time.monotonic,
             sleep: Callable[[float], None] = time.sleep) -> T:
    """``check()``'s first value that is not None or False, polled every 2 seconds.

    An error from ``check`` is taken as not yet -- an API server or a code host may blink --
    and the last one is in the timeout's message, with ``context()``: the conversation's
    status, its events, the last log lines.
    """
    deadline = clock() + timeout
    error: Exception | None = None
    while True:
        try:
            value = check()
            if value is not None and value is not False:
                return value
        except Exception as exc:  # reported on timeout, below
            error = exc
        if clock() >= deadline:
            said = [f"{what}: not after {timeout:.0f} s"]
            if error is not None:
                said.append(f"the last error: {type(error).__name__}: {error}")
            try:
                seen = context()
            except Exception as exc:  # the cluster may be why the wait timed out
                seen = f"the context could not be read: {type(exc).__name__}: {exc}"
            if seen:
                said.append(seen)
            raise TimeoutError("\n".join(said))
        sleep(POLL)
