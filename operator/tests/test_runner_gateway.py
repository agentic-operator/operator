"""A turn's runner through the model gateway (release 3).

The pod holds no Anthropic key: it holds its issue's key, good at the gateway only, and the
gateway adds the Anthropic key to each call. Everything the CLI could be told otherwise -- by a
role's agentOptions.env, by an image -- is forced: the gateway's address, every model alias set to
the turn's model (a model the key does not allow is refused), web fetch through the broker's
proxy, telemetry and self-update off. Before the agent starts the runner asks the gateway
whether it knows the key yet: a new issue's key reaches the gateway's file within a minute or two.
"""


from __future__ import annotations

import json
from typing import Any

import pytest

from agentic_operator.common import jobs
from agentic_operator.operator import keys
from world import build


def _job_env(monkeypatch: pytest.MonkeyPatch, engine: Any) -> dict[str, Any]:
    w = build(monkeypatch, engine)
    w.created()
    [job] = w.jobs
    [container] = job["spec"]["template"]["spec"]["containers"]
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container["env"]}


def test_no_anthropic_key_in_the_job(monkeypatch, engine):
    """The point of the gateway: nothing in the pod is worth stealing."""
    w = build(monkeypatch, engine)
    w.created()
    assert "ANTHROPIC_API_KEY" not in json.dumps(w.jobs)


def test_the_model_key_is_the_issues(monkeypatch, engine):
    env = _job_env(monkeypatch, engine)
    assert env[jobs.ENV_MODEL_KEY] == {"secretKeyRef": {
        "name": keys.secret_name("conv"), "key": keys.KEY_DATA}}


def test_telemetry_and_updates_are_off(monkeypatch, engine):
    """Claude Code reports to Statsig and Sentry unless told not to; on the closed network
    those calls would only fail, slowly."""
    env = _job_env(monkeypatch, engine)
    assert env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert env["DISABLE_AUTOUPDATER"] == "1"


def test_the_gateway_and_the_fetch_port_are_service_references(monkeypatch, engine):
    """The kubelet fills them in from the Services' variables: no DNS in the pod."""
    env = _job_env(monkeypatch, engine)
    assert env[jobs.ENV_GATEWAY_HOST] == "$(AGENTIC_OPERATOR_GATEWAY_SERVICE_HOST)"
    assert env[jobs.ENV_GATEWAY_PORT] == "$(AGENTIC_OPERATOR_GATEWAY_SERVICE_PORT_LLM)"
    assert env[jobs.ENV_BROKER_FETCH_PORT] == "$(AGENTIC_OPERATOR_BROKER_SERVICE_PORT_FETCH)"
