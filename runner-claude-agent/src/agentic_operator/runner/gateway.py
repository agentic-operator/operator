"""The model gateway, from a turn's pod (docs/DESIGN.md#the-model-gateway).

Before the agent starts, the runner asks the gateway whether it knows the issue's key yet: the
operator writes a new issue's key into the gateway's file before it creates the Job, and the
kubelet takes a minute or two to hand the file to the gateway. The question costs nothing: the
probe model matches the gateway's route and no key may use it, so the gateway answers it itself,
and nothing reaches Anthropic.

Plain urllib, through no proxy, as the runner's calls to the broker: the CLI's environment names
the broker's fetch proxy, and the runner's own calls are not fetches.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable

from agentic_operator.common import gateway as names
from agentic_operator.common import jobs
from agentic_operator.runner import services

# How long a turn waits for its key, and between two questions.
WAIT_SECONDS = 120.0
INTERVAL_SECONDS = 2.0

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class KeyUnknown(Exception):
    """The gateway still does not know the issue's key."""

    def __init__(self, waited: float) -> None:
        super().__init__(f"the model gateway did not know the issue's key after {waited:.0f} s")
        self.waited = waited


class BudgetSpent(Exception):
    """The gateway knows the key, and the issue's budget is spent."""

    def __init__(self) -> None:
        super().__init__("the issue's budget is spent at the model gateway")


def base_url() -> str:
    return services.base_url(
        "the model gateway", jobs.ENV_GATEWAY_HOST, jobs.ENV_GATEWAY_PORT)


def _send(url: str, body: bytes, headers: dict[str, str]) -> int:
    """One question. The answer's status; 0 when nothing answered."""
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with _OPENER.open(request, timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)
    except (urllib.error.URLError, OSError):
        return 0


def _probe(base_url: str, key: str,
           send: Callable[[str, bytes, dict[str, str]], int]) -> int:
    """One question about ``key``, for the probe model; the gateway's answer's status."""
    body = json.dumps({"model": names.PROBE_MODEL, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "probe"}]}).encode()
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
               "anthropic-version": "2023-06-01"}
    return send(f"{base_url}/v1/messages", body, headers)


def wait_for_key(
    base_url: str,
    key: str,
    *,
    timeout: float = WAIT_SECONDS,
    interval: float = INTERVAL_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    send: Callable[[str, bytes, dict[str, str]], int] = _send,
) -> None:
    """Return once the gateway knows ``key`` and takes its calls: it refuses the probe model
    (403) rather than the key (401) or the budget (429). Each of those is asked again until
    ``timeout``: the gateway's file may not have the key yet, or may still hold the cap the
    issue had before a person raised it -- the operator starts a turn only with money left.
    A gateway that does not answer is asked again too. At the deadline, ``BudgetSpent`` if it
    was still the budget, else ``KeyUnknown``."""
    deadline = clock() + timeout
    while True:
        status = _probe(base_url, key, send)
        if status not in (0, 401, 429):
            return
        if clock() + interval > deadline:
            raise BudgetSpent() if status == 429 else KeyUnknown(timeout)
        sleep(interval)


def budget_spent(
    base_url: str, key: str, *,
    send: Callable[[str, bytes, dict[str, str]], int] = _send,
) -> bool:
    """Whether the gateway refuses ``key`` for the issue's budget, asked once, as a turn ends.
    It checks the budget before the model, so a spent budget answers the probe 429 -- and the
    probe reaches no model, so a 429 Anthropic gives a busy model is never taken for it. No
    answer, or any other, is not the budget: the turn is reported as it ended."""
    return _probe(base_url, key, send) == 429
