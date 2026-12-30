"""S24, S25: a workspace's turns run in its AgentRuntime's image, and a runner of another
release stops before it spends, telling the issue what to rebuild (README.md#runtimes)."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from e2e.fixtures import RUNNER, RUNTIME_IMAGES
from e2e.harness.plans import done, plan, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only


def test_s24_a_workspace_runs_its_turns_in_its_runtimes_image(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S24: the workspace names a runtime, and its turn's pod runs that runtime's image -- the
    seam from runtimeName through the operator to the Job -- and the turn works there."""
    scenario = scenario_on("runtime")
    scenario.open("S24 a named runtime", [plan(step("engineer", "Write.", [done()]))])
    last = scenario.turn(1)
    assert last["outcome"] != "turn-errored", last

    pod = scenario.stack.cluster.turn_pod(scenario.conversation, 1)
    assert pod is not None
    [container] = pod["spec"]["containers"]
    assert container["image"] == RUNTIME_IMAGES["e2e-named"]
    assert pod["metadata"]["labels"]["agentic-operator.github.io/runtime"] == "e2e-named"


def test_s25_a_runner_of_another_release_stops_before_it_spends(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S25: the runtime's image says it is of an older release, as one built FROM an older
    runner and not rebuilt does. The broker refuses it at its first call: the turn errs, the
    issue says which image to rebuild and FROM what, and the model is never asked."""
    scenario = scenario_on("older")
    scenario.open("S25 an older runner")
    last = scenario.turn(1)
    assert last["outcome"] == "turn-errored", last

    comment = next(str(n["body"]) for n in scenario.notes()
                   if str(n["id"]) == str(last["commentId"]))
    for named in ("0.0.1-older", RUNTIME_IMAGES["e2e-older"], "`e2e-older`",
                  f"FROM `{RUNNER}:e2e`"):
        assert named in comment, (named, comment)
    assert scenario.stack.model.requests(scenario.title) == []
