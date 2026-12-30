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

from agentic_operator.runner import gateway as probe
from test_step_report import given, run_given


def test_the_runner_image_skips_webfetchs_preflight():
    """The CLI's WebFetch asks api.anthropic.com directly whether a host may be fetched -- not
    through the model gateway, so on the closed network the question fails, and every fetch with
    it. Managed settings, which no role and no repository file can change, skip it: the broker's
    fetch proxy decides, by the chart's list. The built image's WebFetch is S29's."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    settings = json.loads((root / "runner-claude-agent" / "managed-settings.json").read_text())
    assert settings == {"skipWebFetchPreflight": True}
    dockerfile = (root / "runner-claude-agent" / "Dockerfile").read_text()
    assert "COPY managed-settings.json /etc/claude-code/managed-settings.json" in dockerfile


DONE = {"outcome": "done", "summary": "ok"}


@pytest.fixture
def document(tmp_path: Any) -> str:
    """A step's turn input, as the operator writes it (tests/test_step_report.py)."""
    return given(workdir=str(tmp_path)).model_dump_json(by_alias=True)


def test_the_turn_is_run_with_the_forced_env(monkeypatch: pytest.MonkeyPatch, document: str):
    """The seam: what the runner works out is what the CLI is started with."""
    seen = run_given(monkeypatch, document, structured=DONE)
    env = seen["options"].env
    assert env["ANTHROPIC_BASE_URL"] == "http://10.43.0.7:4000"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "the-issues-key"
    assert env["HTTPS_PROXY"] == "http://agent:the-pods-token@10.43.0.9:3128"
    assert seen["probed"] == [("http://10.43.0.7:4000", "the-issues-key")]


def test_a_key_the_gateway_never_learns_errors_the_turn_before_the_agent(
        monkeypatch: pytest.MonkeyPatch, document: str):
    seen = run_given(monkeypatch, document, structured=DONE,
                     probe_raises=probe.KeyUnknown(120.0))
    assert "options" not in seen, "the agent ran"
    last = seen["written"]["lastTurn"]
    assert last["outcome"] == "turn-errored"
    assert "model gateway" in last["detail"] and "120" in last["detail"]
    assert last["spend"]["amount"] == 0.0


def test_a_spent_budget_errors_the_turn_before_the_agent(monkeypatch: pytest.MonkeyPatch,
                                                         document: str):
    seen = run_given(monkeypatch, document, structured=DONE,
                     probe_raises=probe.BudgetSpent())
    assert "options" not in seen, "the agent ran"
    last = seen["written"]["lastTurn"]
    assert last["outcome"] == "turn-errored"
    assert "budget" in last["detail"]
