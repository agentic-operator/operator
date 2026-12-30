"""A webhook that waits holds no other, and never the probes.

The failure this file exists to prevent: one slow answer of the API server stopping the whole
receiver. A tracker gives a webhook ten seconds and sends none again, so each one that waited
behind it is an event lost; and a probe that waited gets the pod restarted, with whatever else it
was taking in.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from agentic_operator.receiver import main as r
from test_receiver import SIGNING_TOKEN, WORKSPACE, sign

LABELLED = json.dumps({
    "object_kind": "issue", "user": {"id": 5}, "project": {"id": 1},
    "labels": [{"title": "ai-agent"}],
    "object_attributes": {"iid": 7, "action": "open", "title": "X"},
}).encode()
SOON = 5.0  # seconds: far longer than any of these answers takes, and it is only waited on failure


@pytest.fixture(params=["slow", "slow-issue-7"], ids=["workspace", "conversation"])
def http(monkeypatch: Any, request: Any) -> Iterator[tuple[TestClient, threading.Event]]:
    """The receiver, with a webhook for the workspace ``slow`` whose cluster does not answer,
    about the workspace or about its conversation, until the event is set or the test ends."""
    waiting, answered = threading.Event(), threading.Event()

    def get(plural: str, namespace: str, name: str) -> dict[str, Any]:
        if name == request.param:
            waiting.set()
            answered.wait(4 * SOON)
        return WORKSPACE

    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "get_cr", get)
    monkeypatch.setattr(r.kube, "patch_cr", lambda plural, ns, name, patch: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, name, key: SIGNING_TOKEN)
    with TestClient(r.app) as client, ThreadPoolExecutor() as pool:
        held = pool.submit(client.post, "/webhook/ns/slow", content=LABELLED,
                           headers=sign(LABELLED))
        assert waiting.wait(SOON)
        try:
            yield client, answered
        finally:
            answered.set()
        assert held.result(SOON).status_code == 202, "the one that waited is taken in the end"


def _soon(ask: Callable[[], Any], answered: threading.Event) -> Any:
    """What ``ask`` gives while the cluster still does not answer."""
    with ThreadPoolExecutor() as pool:
        asked = pool.submit(ask)
        try:
            return asked.result(SOON)
        finally:
            answered.set()  # or the pool would wait for it as well


def test_a_webhook_that_waits_for_the_cluster_holds_no_other(http):
    client, answered = http
    answer = _soon(
        lambda: client.post("/webhook/ns/ws", content=LABELLED, headers=sign(LABELLED)), answered)
    assert answer.status_code == 202


def test_the_probes_answer_when_every_thread_waits(http):
    """Webhooks are worked on in a pool of threads: a probe that needed one of them would fail
    whenever webhooks held them all."""
    client, answered = http

    async def no_thread_left() -> None:
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    def ask() -> list[int]:
        client.portal.call(no_thread_left)
        return [client.get(path).status_code for path in ("/healthz", "/readyz")]

    assert _soon(ask, answered) == [200, 200]
