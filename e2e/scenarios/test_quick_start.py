"""S36: the shipped examples, set up as README.md#quick-start says, take an issue from its label to
its merge request.

Every other scenario runs on roles and workspaces of the suite's own, which advance by themselves.
The examples are what a newcomer applies first, in the chart's default mode, where a person's
comment starts each step; without this, only their shape is held (tests/test_docs.py).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from e2e.fixtures import SHIPPED
from e2e.harness.plans import done, plan, step
from e2e.harness.scenario import Scenario
from e2e.harness.waits import wait_for

pytestmark = pytest.mark.mocked_only

ROLE = "software-engineer"


def _writes(path: str) -> list[dict[str, Any]]:
    """A step's script for an agent that has no shell: it commits nothing itself."""
    return [{"write": {"path": path, "content": f"{path}\n"}}, done(f"Wrote {path}.")]


def test_s36_the_shipped_examples_take_an_issue_to_its_merge_request(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S36: the example workspace becomes ready. A member has the plan reworked, an approver signs
    it, and nothing is built before that, nor before a member's comment starts each step. The steps
    run at two levels, and each turn on the model the examples name for it, which the model gateway
    takes. The example engineer has no shell, so what it wrote is the runner's to commit and push.
    One merge request then holds both steps' commits."""
    scenario = scenario_on(SHIPPED)
    cluster = scenario.stack.cluster
    wait_for("the example workspace to be ready",
             lambda: (cluster.workspace(SHIPPED).get("status") or {}).get("ready"), timeout=90)

    scenario.open("S36 the quick start", [plan(step(ROLE, "One page.", _writes("one.md")))])
    assert scenario.turn(1)["outcome"] == "plan-written"
    scenario.ask("Two pages, please.", [plan(
        step(ROLE, "The first page.", _writes("first.md"), level=1),
        step(ROLE, "The second page.", _writes("second.md"), level=3))])
    assert scenario.turn(2)["outcome"] == "plan-written"
    assert scenario.status()["state"] == "plan-proposed"

    go = scenario.comment("/go", by="bob")
    scenario.note("**Plan approved.**", after=go)
    scenario.wait("the signed plan to wait for a comment",
                  lambda: scenario.status().get("state") == "plan-approved")
    assert cluster.job(scenario.conversation, 3) is None

    committed: list[str] = []
    for number, state in ((3, "step-done"), (4, "plan-complete")):
        scenario.comment("Go on.")
        last = scenario.turn(number)
        assert (last["outcome"], last.get("pushed"), len(last.get("commits") or [])) == (
            "reported-done", True, 1), last
        committed += last["commits"]
        assert scenario.status()["state"] == state

    scenario.note("**Ready for review:**")
    [mr] = scenario.host.merge_requests(scenario.project, scenario.branch)
    assert mr["state"] == "opened"
    assert "\n".join(["```", *committed, "```"]) in mr["description"], mr["description"]
    with scenario.logged():
        asked = [str(e["model"]) for e in scenario.stack.model.requests(scenario.title)]
        assert list(dict.fromkeys(asked)) == [
            "claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5"]
