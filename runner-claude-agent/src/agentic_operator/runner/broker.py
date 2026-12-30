"""The runner's side of the broker (docs/DESIGN.md#the-broker).

The pod's one credential is a ServiceAccount token for the broker's audience, which the kubelet
mounts and replaces before it expires. It is read for every request and never kept. From it
the broker works out which pod is calling, and so which conversation, turn and role: the runner
tells the broker nothing the broker takes on trust.

Through the broker the runner fetches and pushes the repository (``repository``), fetches the
workspace's skills (``skill``), learns which turn the broker takes it for (``whoami``) and
writes its report (``report``). It calls nothing else: no API server, no tracker, no code host.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from agentic_operator.common import jobs
from agentic_operator.common.logging import get_logger
from agentic_operator.common.text import fitted
from agentic_operator.common.version import __version__
from agentic_operator.models.broker import RUNNER_VERSION_HEADER, BrokerTurn
from agentic_operator.models.crd import TurnReport
from agentic_operator.runner import services
from agentic_operator.runner.gitops import Remote

log = get_logger(__name__)

# How long the runner waits for the broker to take its pod for its conversation's current turn.
# The operator records a turn just after it creates the turn's Job, so a fast pod can ask first;
# a broker restarting is waited for too.
WAIT_SECONDS = 60.0
# The pause between asks: the wait is for one status write, or one pod starting.
PAUSE_SECONDS = 2.0
# Attempts at sending the report while the broker cannot be reached or fails.
REPORT_ATTEMPTS = 5
# The broker answers this while the operator has not yet recorded the pod's turn.
NOT_STARTED = 409

# Never through a proxy: the broker is in the pod's own namespace, and a proxy the agent's tools
# are pointed at must not see the pod's token.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BrokerRefused(RuntimeError):
    """The broker refused a request, or could not be reached in time. ``status`` is its HTTP
    status, 0 when it never answered; ``reason`` is its one-word reason, or what failed."""

    def __init__(self, status: int, reason: str, what: str) -> None:
        self.status = status
        self.reason = reason
        super().__init__(f"the broker refused {what}: {status} {reason}")


def base_url() -> str:
    return services.base_url("the broker", jobs.ENV_BROKER_HOST, jobs.ENV_BROKER_PORT)


def token() -> str:
    return Path(jobs.BROKER_TOKEN_PATH).read_text().strip()


def header() -> str:
    """The header every request to the broker carries, read now: the kubelet replaces the
    token before it expires."""
    return f"Authorization: Bearer {token()}"


def repository(conversation: str) -> Remote:
    return Remote(f"{base_url()}/git/{conversation}", header)


def skill(name: str) -> Remote:
    return Remote(f"{base_url()}/skills/{name}", header)


def _call(method: str, path: str, body: bytes | None = None) -> tuple[int, bytes]:
    """One request. Returns the status and the body; 0 when nothing answered."""
    request = urllib.request.Request(
        f"{base_url()}{path}", data=body, method=method,
        headers={"Authorization": f"Bearer {token()}", "Content-Type": "application/json",
                 RUNNER_VERSION_HEADER: __version__},
    )
    try:
        with _OPENER.open(request, timeout=30) as response:
            return int(response.status), bytes(response.read())
    except urllib.error.HTTPError as exc:
        return int(exc.code), bytes(exc.read())
    except (urllib.error.URLError, OSError) as exc:
        return 0, str(exc).encode()


def _reason(status: int, body: bytes) -> str:
    if status:
        try:
            return str(json.loads(body).get("reason") or status)
        except (ValueError, AttributeError):
            pass
    return body.decode(errors="replace")[:200]


def whoami(wait: float = WAIT_SECONDS) -> BrokerTurn:
    """The turn the broker takes this pod for. Asked before anything is spent: a turn whose
    report the broker would refuse must not run.

    Asked again while the operator has not recorded the turn yet, or the broker cannot be
    reached, for up to ``wait`` seconds; anything else it refuses is final."""
    deadline = time.monotonic() + wait
    while True:
        status, body = _call("GET", "/whoami")
        if status == 200:
            return BrokerTurn.model_validate_json(body)
        retry = status in (0, NOT_STARTED) or status >= 500
        if not retry or time.monotonic() >= deadline:
            raise BrokerRefused(status, _reason(status, body), "this pod's turn")
        log.info("the broker does not take this pod for its turn yet; asking again",
                 extra={"context": {"status": status, "reason": _reason(status, body)}})
        time.sleep(PAUSE_SECONDS)


def report(report: TurnReport) -> None:
    """Write this turn's report, through the broker, which checks it against this pod's turn:
    cut to what its conversation can hold, or the broker would not read it.

    Sent again while the broker cannot be reached or fails: the report is all the conversation
    hears of a turn that spent money. A refusal is final."""
    body = fitted(report).model_dump_json(by_alias=True, exclude_none=True).encode()
    for attempt in range(1, REPORT_ATTEMPTS + 1):
        status, answer = _call("POST", "/report", body)
        if status == 204:
            return
        if 0 < status < 500 or attempt == REPORT_ATTEMPTS:
            raise BrokerRefused(status, _reason(status, answer), "this turn's report")
        log.warning("the broker did not take the report; sending it again",
                    extra={"context": {"status": status, "attempt": attempt}})
        time.sleep(PAUSE_SECONDS)
