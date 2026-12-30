"""The stack stands: a person's label, sent by the code host as a signed webhook through the
node's port 80, becomes a conversation in the cluster. When this fails, nothing else can pass:
the hook did not reach the receiver, the receiver did not verify it, or the workspace is not
the hook's."""

from __future__ import annotations

import pytest

from e2e.harness.scenario import Scenario

# The live flows take the same path -- label, hook, conversation -- on their first turn.
pytestmark = pytest.mark.mocked_only


def test_smoke_a_label_starts_a_conversation(scenario: Scenario) -> None:
    since = scenario.host.mark()
    scenario.open("smoke: a label")
    scenario.wait("the conversation",
                  lambda: scenario.stack.cluster.conversation(scenario.conversation), 60)
    project = int(scenario.host.project(scenario.project).id)
    hooks = [e for e in scenario.host.requests(since) if e["kind"] == "hook"
             and (e.get("project"), e.get("issue")) == (project, scenario.issue)]
    assert [h["status"] for h in hooks][:1] == [202], hooks
