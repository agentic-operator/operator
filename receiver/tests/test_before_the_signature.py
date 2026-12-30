"""What the receiver does before it has checked a request's signature, which is for anyone.

It is the one part of the operator the internet reaches, and a workspace's webhook URL follows
from its name. Until the signature checks out, a request could have a pod of 256 MiB read a body
of any size; learn from the answers which workspaces exist and how they are set up; and read a
description of the API nobody needs.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

from agentic_operator.receiver import main as r
from test_receiver import SIGNING_TOKEN, WORKSPACE, sign

# The largest body GitLab sends (its limit on a webhook's payload), and no less than GitHub's.
LARGEST = 26_214_400
MIB = 1024 * 1024


@pytest.fixture(autouse=True)
def cluster(monkeypatch: Any) -> dict[str, Any]:
    """The workspace and its webhook's Secret as the API server gives them, or the error it
    answers with."""
    there: dict[str, Any] = {"workspace": WORKSPACE, "secret": SIGNING_TOKEN}

    def read(what: str) -> Any:
        if isinstance(there[what], Exception):
            raise there[what]
        return there[what]

    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: read("workspace"))
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, name, key: read("secret"))
    return there


def _payload(size: int = 0) -> bytes:
    """An event of the workspace's project that asks for nothing, padded to ``size`` bytes."""
    event = {"object_kind": "push", "project": {"id": 1}, "padding": ""}
    event["padding"] = "x" * (size - len(json.dumps(event)))
    return json.dumps(event).encode()


# --- how much it reads ----------------------------------------------------------------------


def _send(chunks: list[bytes], headers: dict[str, str]) -> tuple[int, int]:
    """A request as uvicorn hands it to the app, chunk by chunk: the answer's status, and how
    many chunks the app took."""
    taken, sent = 0, []

    async def receive() -> dict[str, Any]:
        nonlocal taken
        taken += 1
        return {"type": "http.request", "body": chunks[taken - 1], "more_body": taken < len(chunks)}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "POST",
             "scheme": "http", "path": "/webhook/ns/ws", "query_string": b"",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()]}
    asyncio.run(r.app(scope, receive, send))
    return sent[0]["status"], taken


def test_the_largest_body_a_tracker_sends_is_taken():
    """A signed webhook refused for its size is lost: no tracker sends one again."""
    body = _payload(LARGEST)
    assert len(body) == LARGEST
    with TestClient(r.app) as client:
        assert client.post("/webhook/ns/ws", content=body, headers=sign(body)).status_code == 204


def test_a_body_that_says_it_is_larger_is_refused_unread():
    chunks = [b"x" * MIB] * 26
    assert _send(chunks, {"Content-Length": str(LARGEST + 1)}) == (413, 0)


def test_a_body_that_does_not_say_is_refused_as_soon_as_it_is_larger():
    """Sent chunked, a body names no length and has no end: the pod would read until it is
    killed for its memory."""
    chunks = [b"x" * MIB] * 100
    assert _send(chunks, {"Transfer-Encoding": "chunked"}) == (413, 26)


# --- what it says ---------------------------------------------------------------------------


def _on_github() -> dict[str, Any]:
    workspace = copy.deepcopy(WORKSPACE)
    workspace["spec"]["tracker"] = {"github": {"repo": "acme/main"}}
    return workspace


def _without(ref: str) -> dict[str, Any]:
    workspace = copy.deepcopy(WORKSPACE)
    del workspace["spec"]["tracker"]["gitlab"][ref]
    return workspace


def _invalid() -> dict[str, Any]:
    workspace = copy.deepcopy(WORKSPACE)
    workspace["spec"]["tracker"]["gitlab"]["tokenSecretRef"] = "not-a-reference"
    return workspace


@pytest.mark.parametrize(("there", "why"), [
    ({"workspace": ApiException(status=404)}, "the workspace cannot be read: 404"),
    ({"workspace": ApiException(status=403)}, "the workspace cannot be read: 403"),
    ({"workspace": _invalid()}, "its spec is not valid: tracker.gitlab.tokenSecretRef"),
    ({"workspace": _on_github()}, "its tracker has no driver"),
    ({"workspace": _without("tokenSecretRef")}, "tokenSecretRef and webhookSecretRef"),
    ({"workspace": _without("webhookSecretRef")}, "tokenSecretRef and webhookSecretRef"),
    ({"secret": ApiException(status=404)}, "Secret 'w' cannot be read: 404"),
    ({"secret": ApiException(status=403)}, "Secret 'w' cannot be read: 403"),
    ({"secret": KeyError("key 'secret' not in secret ns/w")}, "Secret 'w' has no key 'secret'"),
    ({"secret": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")},
     "Secret 'w' holds no text under 'secret'"),
], ids=["no-workspace", "another-namespace", "invalid", "no-driver", "no-token-ref",
        "no-webhook-ref", "no-secret", "secret-forbidden", "no-key", "no-text"])
def test_every_workspace_that_takes_no_webhook_gets_one_answer(cluster, caplog, there, why):
    """Whether a workspace exists, and what is wrong with it, is the admin's to know: the log
    says it, and the answer is the same whoever asks and whatever it is."""
    cluster.update(there)
    body = _payload()
    with TestClient(r.app) as client, caplog.at_level(logging.WARNING):
        answer = client.post("/webhook/ns/ws", content=body, headers=sign(body))
    assert (answer.status_code, answer.json()) == (404, {"detail": "no such webhook"})
    [said] = [rec for rec in caplog.records if rec.name == r.log.name]
    context = said.__dict__["context"]
    assert (context["namespace"], context["workspace"]) == ("ns", "ws")
    assert why in context["reason"], context


@pytest.mark.parametrize(("token", "why"), [
    ("", "the signing token is empty"),
    ("whsec_", "the signing token is empty"),
    (f"{SIGNING_TOKEN}\n", "the signing token is not base64"),
    ("a-secret-token", "the signing token is not base64"),
], ids=["empty", "prefix-alone", "line-end", "another-kind"])
def test_a_token_that_can_verify_nothing_lets_nobody_in(cluster, caplog, token, why):
    """Anyone can sign with an empty key, and name any account as the one who labelled an issue:
    a Secret made from a variable that was not set would let the internet start turns. Said in
    the log, as every token that can verify nothing: its webhooks are refused one by one."""
    cluster["secret"] = token
    body = _payload()
    with TestClient(r.app) as client, caplog.at_level(logging.WARNING):
        answer = client.post("/webhook/ns/ws", content=body, headers=sign(body, "whsec_"))
    assert (answer.status_code, answer.json()) == (404, {"detail": "no such webhook"})
    [said] = [rec for rec in caplog.records if rec.name == r.log.name]
    assert said.__dict__["context"]["reason"] == why


@pytest.mark.parametrize("what", ["workspace", "secret"])
def test_a_cluster_that_cannot_answer_is_not_a_missing_workspace(cluster, what):
    cluster[what] = ApiException(status=500)
    body = _payload()
    with TestClient(r.app) as client:
        assert client.post("/webhook/ns/ws", content=body, headers=sign(body)).status_code == 502


def test_nothing_else_answers():
    """FastAPI serves a description of the API, and two pages drawn from it, unless told not to:
    every path here is one we chose."""
    assert {route.path for route in r.app.routes} == {
        "/healthz", "/readyz", "/webhook/{namespace}/{name}"}
    with TestClient(r.app) as client:
        assert [client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")] == [
            404, 404, 404]
