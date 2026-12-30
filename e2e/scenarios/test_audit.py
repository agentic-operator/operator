"""S26: a turn's runner logs what its agent did, at its workspace's auditLogsVerbosity."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from e2e.harness.plans import done, plan, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only

AUDIT = "agentic_operator.audit"
CONTENT = "AUDIT-CONTENT-7f3"


def _audit(log: str) -> list[dict[str, Any]]:
    """The audit records in a runner's log, as a collector parses them."""
    records = []
    for line in log.splitlines():
        if AUDIT in line:
            parsed = json.loads(line)
            if parsed.get("logger") == AUDIT:
                records.append(parsed["context"])
    return records


def test_s26_a_turn_logs_what_its_agent_did_at_the_workspace_level(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S26: with ``actions``, the step's runner logs its Write by the file it wrote, never
    what it wrote; set to ``none``, the next turn -- whose agent ran a command -- logs no audit
    record. The level is read from the workspace when each turn starts, in the built runner
    image: only here are the operator's Secret, the runner's stdout and the pod's log one path.
    """
    scenario = scenario_on("audit")
    cluster = scenario.stack.cluster
    cluster.patch_workspace("audit", {"auditLogsVerbosity": "actions"})
    scenario.open("S26 audit logs", [plan(step("engineer", "Write the notes.", [
        {"write": {"path": "notes.md", "content": CONTENT}},
        {"bash": "git add -A && git commit -qm notes"},
        done("wrote the notes")]))])
    scenario.turn(1)
    scenario.comment("/go", by="bob")
    scenario.turn(2)

    log = cluster.turn_log(scenario.conversation, 2)
    writes = [r for r in _audit(log) if r["kind"] == "tool-call" and r["tool"] == "Write"]
    assert len(writes) == 1, _audit(log)
    [write] = writes
    # The path as the agent gave it: the mocked model's is relative, the real CLI's absolute.
    assert str(write["target"]["file_path"]).rsplit("/", 1)[-1] == "notes.md", write
    assert (write["conversation"], write["turn"], write["role"], write["step"]) == (
        scenario.conversation, 2, "engineer", 0), write
    assert CONTENT not in log, "actions logged what the agent wrote"

    cluster.patch_workspace("audit", {"auditLogsVerbosity": "none"})
    scenario.ask("One more thing.", [{"bash": "true"},
                                     plan(step("engineer", "Write.", [done()]))])
    scenario.turn(3)

    log = cluster.turn_log(scenario.conversation, 3)
    assert "turn complete" in log, "not the runner's log of turn 3"
    assert _audit(log) == [], "a workspace set to none logged its agent's work"
