"""S27, S29: a turn's pod holds no Anthropic key, its model calls go through the
model gateway, which holds it, and its web fetch through the broker, to listed hosts only -- on
the built images and the chart, where the pod's env, the gateway's file, the operator's spend
reading and the CLI's proxy are one path."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Callable

import pytest

from e2e.fixtures import FETCH_HOST, MODEL
from e2e.harness.plans import done, gateway_probe, plan, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only

UPSTREAM_KEY = "e2e-model-key"  # e2e/compose.yaml's E2E_MODEL_KEY, in Secret anthropic


def test_s27_the_runner_holds_no_model_key_and_its_turn_runs_through_the_gateway(
        scenario: Scenario) -> None:
    """S27: the turn's pod holds its issue's key, never the Anthropic key; the model sees the
    Anthropic key only -- it refuses any other -- and only the turn's model; the issue's key,
    used by the agent itself, is refused at the gateway MCP servers, code execution, fast mode,
    US-only inference, a service tier and every path but the Messages API -- a file deleted, a
    session, a batch, /v1/messages/ -- and given web search; and the issue's spend is what the
    gateway counted, the agent's own calls included."""
    scenario.open("S27 the gateway", [gateway_probe(MODEL),
                                      plan(step("engineer", "Write.", [done()]))])
    last = scenario.turn(1)
    assert last["outcome"] == "plan-written"

    cluster = scenario.stack.cluster
    job = cluster.job(scenario.conversation, 1)
    assert job is not None
    [container] = job["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e for e in container["env"]}
    assert "ANTHROPIC_API_KEY" not in env
    # As the client lists it: snake_case.
    ref = env["ANTHROPIC_AUTH_TOKEN"]["value_from"]["secret_key_ref"]
    assert ref["name"] == f"{scenario.conversation}-model-key"
    held = cluster.core.read_namespaced_secret(ref["name"], cluster.namespace).data[ref["key"]]
    key = base64.b64decode(held).decode()
    assert key != UPSTREAM_KEY and len(key) == 43

    with scenario.logged():
        asked = scenario.stack.model.requests(scenario.title)
        assert asked and all(r["status"] == 200 for r in asked), asked
        assert {r["model"] for r in asked} == {MODEL}
        said = "\n".join(scenario.stack.model.tool_results(scenario.title))
        assert dict(re.findall(r"GATEWAY (\w+) (\d+)", said)) == {
            "mcp": "403", "code": "403", "fast": "403", "geo": "403", "tier": "403",
            "files": "403", "sessions": "403", "batches": "403", "slash": "403",
            "search": "200"}, said
        # Every answer costs the mocked model's default, 0.0001 USD; the probe's search is
        # counted against the issue's key too, though its prompt names no issue.
        assert scenario.status()["spend"]["amount"] == round((len(asked) + 1) * 0.0001, 4)


def test_s29_web_fetch_goes_through_the_broker_to_listed_hosts_only(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S29: the agent's WebFetch goes through the broker's proxy, with the pod's token. The listed
    host's page reaches the model, which the CLI asks about it; an unlisted host is refused at
    the broker. On a runtime whose image trusts the run's CA, as an admin adds a corporate one --
    and with the runner image's managed settings, without which the CLI first asks
    api.anthropic.com, which the broker refuses, and fetches nothing."""
    scenario = scenario_on("fetch")
    scenario.open("S29 web fetch", [
        {"fetch": {"url": f"https://{FETCH_HOST}/S29-page", "prompt": "What does it say?"}},
        {"fetch": {"url": "https://unlisted.example/S29", "prompt": "And this one?"}},
        plan(step("engineer", "Write.", [done()]))])
    assert scenario.turn(1)["outcome"] == "plan-written"

    with scenario.logged():
        # Asked about the page, the model is given its text: WebFetch's own request, which names
        # no issue.
        asked = "\n".join(str(r.get("prompt") or "") for r in scenario.stack.model.requests())
        assert "E2E-FETCHED S29-page" in asked
    decided = set()
    for line in scenario.stack.cluster.logs("broker").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        context = entry.get("context") or {}
        if entry.get("message") == "fetch" and context.get("conversation") == scenario.conversation:
            decided.add((context.get("host"), context.get("decision")))
    assert (FETCH_HOST, "tunnelled") in decided, decided
    assert ("unlisted.example", "host-not-listed") in decided, decided


def test_s32_a_turns_web_searches_count_at_their_fee(scenario: Scenario) -> None:
    """S32: Anthropic charges each web search on top of tokens, and the model gateway cannot
    count it: the CLI's count reaches the issue's spend through the runner's report, at USD 0.01
    a search, on top of what the gateway counted (operator/cost.py WEB_SEARCH_USD). The mocked
    model reports 3 searches in the usage of the turn's first answer, as the API reports them."""
    scenario.open("S32 web searches", [{"bash": "true", "searches": 3},
                                       plan(step("engineer", "Write.", [done()]))])
    last = scenario.turn(1)
    assert last["outcome"] == "plan-written"
    assert last["spend"]["webSearches"] == 3
    answered = [r for r in scenario.stack.model.requests(scenario.title)
                if r.get("status") == 200]
    assert answered
    # Every answer costs the mocked model's default, 0.0001 USD, as the gateway counts.
    status = scenario.status()
    assert status["spend"]["amount"] == round(len(answered) * 0.0001 + 0.03, 4), answered
    assert status["spend"]["webSearches"] == 3
    assert last["spend"]["amount"] == status["spend"]["amount"]
