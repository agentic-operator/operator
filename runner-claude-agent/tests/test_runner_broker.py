"""The runner's side of the broker: where it finds it, what it sends, what it waits for and what
it gives up on. Against a real HTTP server in-process, so the requests are the ones the runner
makes."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import pytest

from agentic_operator.common import jobs
from agentic_operator.common.version import __version__
from agentic_operator.models.broker import RUNNER_VERSION_HEADER
from agentic_operator.models.crd import Spend, TurnReport
from agentic_operator.runner import broker
from gitserver import serve

TURN = {"conversation": "conv", "turn": 3, "step": 0, "role": "engineer", "scm": "write",
        "branch": "agentic/issue-7"}


@dataclass
class Scripted:
    """An HTTP server answering each request with the next of ``answers``, (status, body), and
    with the last one from then on."""

    answers: list[tuple[int, Any]]
    seen: list[dict[str, Any]] = field(default_factory=list)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.seen.append({"method": scope["method"], "path": scope["path"], "body": body,
                          "headers": {k.decode(): v.decode() for k, v in scope["headers"]}})
        # The last answer repeats: a broker that keeps saying one thing.
        status, answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        payload = b"" if answer is None else json.dumps(answer).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": payload})


@pytest.fixture
def pod(monkeypatch, tmp_path):
    """A pod's environment: its token file, and the broker at ``pod.at(url)``."""
    token = tmp_path / "token"
    token.write_text("first-token\n")
    monkeypatch.setattr(jobs, "BROKER_TOKEN_PATH", str(token))
    monkeypatch.setattr(broker, "PAUSE_SECONDS", 0)

    def at(url: str) -> None:
        host, _, port = url.removeprefix("http://").partition(":")
        monkeypatch.setenv(jobs.ENV_BROKER_HOST, host)
        monkeypatch.setenv(jobs.ENV_BROKER_PORT, port)

    return type("Pod", (), {"token": token, "at": staticmethod(at)})


# --- where the broker is --------------------------------------------------------------------------


@pytest.mark.parametrize("host, port", [
    ("$(AGENTIC_OPERATOR_BROKER_SERVICE_HOST)", "8080"),
    ("10.43.0.9", "$(AGENTIC_OPERATOR_BROKER_SERVICE_PORT_HTTP)"),
    ("", "8080"), ("10.43.0.9", ""),
], ids=["host-not-filled-in", "port-not-filled-in", "no-host", "no-port"])
def test_a_broker_the_kubelet_could_not_name_is_refused_before_any_request(monkeypatch, host,
                                                                           port):
    """A reference to a Service that did not exist when the pod started is left as written."""
    monkeypatch.setenv(jobs.ENV_BROKER_HOST, host)
    monkeypatch.setenv(jobs.ENV_BROKER_PORT, port)
    with pytest.raises(RuntimeError, match="did not exist when this pod started"):
        broker.base_url()


def test_an_ipv6_service_address_is_bracketed(monkeypatch):
    monkeypatch.setenv(jobs.ENV_BROKER_HOST, "fd00:10:43::9")
    monkeypatch.setenv(jobs.ENV_BROKER_PORT, "8080")
    assert broker.base_url() == "http://[fd00:10:43::9]:8080"


def test_the_token_is_read_for_every_request(pod):
    """The kubelet replaces it before it expires: one read at the start would expire mid-turn."""
    assert broker.header() == "Authorization: Bearer first-token"
    pod.token.write_text("replaced-token")
    assert broker.header() == "Authorization: Bearer replaced-token"


# --- whoami ---------------------------------------------------------------------------------------


def test_the_turn_is_asked_again_while_the_operator_has_not_recorded_it(pod):
    server = Scripted([(409, {"reason": "turn-not-started"}), (503, {"reason": "x"}),
                       (200, TURN)])
    with serve(server) as url:
        pod.at(url)
        me = broker.whoami()
    assert (me.conversation, me.turn, me.scm) == ("conv", 3, "write")
    assert len(server.seen) == 3
    assert all(s["headers"]["authorization"] == "Bearer first-token" for s in server.seen)


@pytest.mark.parametrize("status, reason", [(403, "not-a-runner"), (403, "turn-over"),
                                            (400, "bad")])
def test_a_refusal_is_final_and_not_asked_again(pod, status, reason):
    server = Scripted([(status, {"reason": reason}), (200, TURN)])
    with serve(server) as url:
        pod.at(url)
        with pytest.raises(broker.BrokerRefused) as refused:
            broker.whoami()
    assert (refused.value.status, refused.value.reason) == (status, reason)
    assert len(server.seen) == 1


def test_a_broker_that_never_takes_the_turn_is_given_up_on(pod):
    server = Scripted([(409, {"reason": "turn-not-started"})] * 50)
    with serve(server) as url:
        pod.at(url)
        with pytest.raises(broker.BrokerRefused, match="turn-not-started"):
            broker.whoami(wait=0.3)


def test_a_broker_that_is_not_there_is_waited_for_then_given_up_on(pod, monkeypatch):
    monkeypatch.setenv(jobs.ENV_BROKER_HOST, "127.0.0.1")
    monkeypatch.setenv(jobs.ENV_BROKER_PORT, "9")  # nothing listens on discard
    with pytest.raises(broker.BrokerRefused) as refused:
        broker.whoami(wait=0.2)
    assert refused.value.status == 0


def test_the_broker_is_called_directly_never_through_a_proxy(pod, monkeypatch):
    """A proxy an agent's tools are pointed at must never see the pod's token. The pod's
    environment is set before the runner starts, so the module is loaded again under it: what
    it reads of the environment, it reads when it loads."""
    import importlib

    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    reloaded = importlib.reload(broker)
    server = Scripted([(200, TURN)])
    try:
        with serve(server) as url:
            pod.at(url)
            assert reloaded.whoami(wait=0.5).turn == 3
    finally:
        monkeypatch.undo()
        importlib.reload(broker)
    assert len(server.seen) == 1


# --- the report -----------------------------------------------------------------------------------


def _report() -> TurnReport:
    return TurnReport(turn=3, step=0, outcome="reported-done", comment="built it",
                      spend=Spend(currency="USD"), branch="agentic/issue-7")


def test_a_report_goes_as_the_broker_reads_it(pod):
    """camelCase, as the CRD has it; an unknown cost absent, never 0.0 -- which would record the
    turn as free."""
    server = Scripted([(204, None)])
    with serve(server) as url:
        pod.at(url)
        broker.report(_report())
    [sent] = server.seen
    assert (sent["method"], sent["path"]) == ("POST", "/report")
    body = json.loads(sent["body"])
    assert body["turn"] == 3 and body["outcome"] == "reported-done"
    assert "amount" not in body["spend"]
    assert "commentId" not in body


def test_a_report_is_sent_no_longer_than_its_conversation_can_hold(pod):
    """The broker does not read a report past its limit. A turn that merged a branch names every
    commit of it, and an exception says as much as it likes: the turn's outcome, its comment and
    its plan would be lost with them."""
    server = Scripted([(204, None)])
    with serve(server) as url:
        pod.at(url)
        broker.report(_report().model_copy(update={
            "comment": "c" * 90_000, "detail": "d" * 90_000,
            "commits": [f"{i}: {'t' * 900}" for i in range(5000)]}))
    [sent] = server.seen
    body = json.loads(sent["body"])
    assert body["outcome"] == "reported-done" and body["comment"].endswith("(truncated)")
    assert len(body["detail"]) == 4000
    assert len(body["commits"]) == 50 and body["commits"][-1].startswith("4999: ")
    assert len(sent["body"]) < 25_000


def test_a_report_the_broker_could_not_take_is_sent_again(pod):
    """It is all the conversation hears of a turn that spent money."""
    server = Scripted([(503, {"reason": "cluster-unavailable"}), (502, None), (204, None)])
    with serve(server) as url:
        pod.at(url)
        broker.report(_report())
    assert len(server.seen) == 3


def test_a_report_is_given_up_on_after_its_attempts(pod):
    server = Scripted([(503, {"reason": "cluster-unavailable"})] * 20)
    with serve(server) as url:
        pod.at(url)
        with pytest.raises(broker.BrokerRefused, match="cluster-unavailable"):
            broker.report(_report())
    assert len(server.seen) == broker.REPORT_ATTEMPTS


@pytest.mark.parametrize("status, reason", [(400, "wrong-step"), (403, "turn-over")])
def test_a_report_the_broker_refused_is_not_sent_again(pod, status, reason):
    server = Scripted([(status, {"reason": reason}), (204, None)])
    with serve(server) as url:
        pod.at(url)
        with pytest.raises(broker.BrokerRefused, match=reason):
            broker.report(_report())
    assert len(server.seen) == 1


@pytest.mark.parametrize("body", ["<html>Bad Gateway</html>", "[1, 2]"],
                         ids=["not-json", "not-an-object"])
def test_a_refusal_not_in_the_brokers_words_is_reported_as_it_came(pod, body):
    """Something between the pod and the broker -- a proxy, a broker of another release --
    answering in its own words: what it said is what the turn reports."""

    async def other(scope, receive, send):
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"text/html")]})
        await send({"type": "http.response.body", "body": body.encode()})

    with serve(other) as url:
        pod.at(url)
        with pytest.raises(broker.BrokerRefused) as refused:
            broker.whoami()
    assert refused.value.status == 403 and refused.value.reason == body


def test_a_broker_out_of_reach_at_the_pods_start_is_waited_for(pod, monkeypatch):
    """Seen on k3s: a CNI applies a pod's network policy a few seconds after it starts, and
    until then its connections are refused. The runner's first call is the one that meets it."""
    answers = iter([(0, b"[Errno 111] Connection refused"), (0, b"refused"),
                    (200, json.dumps(TURN).encode())])
    calls = []

    def _call(method, path, body=None):
        calls.append(path)
        return next(answers)

    monkeypatch.setenv(jobs.ENV_BROKER_HOST, "10.43.0.9")
    monkeypatch.setenv(jobs.ENV_BROKER_PORT, "8080")
    monkeypatch.setattr(broker, "_call", _call)
    assert broker.whoami().turn == 3
    assert calls == ["/whoami"] * 3


def test_the_runner_names_its_version_to_the_broker(pod):
    """The broker serves only a runner of its own release: one that does not say which it
    is would be taken for one from before this release, and refused."""
    server = Scripted([(200, TURN), (204, None)])
    with serve(server) as url:
        pod.at(url)
        broker.whoami()
        broker.report(_report())
    assert [s["headers"].get(RUNNER_VERSION_HEADER.lower()) for s in server.seen] == [
        __version__] * 2
