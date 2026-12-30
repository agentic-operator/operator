"""The policy's tooling (README.md#the-decision-flow): the client the operator asks with, the flow's
diagram, and the docs that describe the vocabulary.

Each generated file is compared with what generating it now would produce, so none of them can
drift from the catalog or the flow it is generated from.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from agentic_operator.policy import diagram
from agentic_operator.policy.opa import Opa, PolicyError
from conftest import POLICY

ROOT = Path(__file__).resolve().parents[1]
CATALOG: dict[str, Any] = yaml.safe_load((POLICY / "catalog.yaml").read_text())
DEFAULT: dict[str, Any] = yaml.safe_load((POLICY / "default-flow.yaml").read_text())
REQUIRED = {"approval": "required", "advance": "onComment", "plan": "proposed", "next-step": "none"}


# --- the client ------------------------------------------------------------------------------


def test_a_decision_that_rests_on_a_person_is_asked_twice(opa):
    first = opa.decide("plan-proposed", "approval-command", REQUIRED)
    assert first == {"outcome": "needs-person", "rule": "approve-plan", "as": "actor",
                     "requires": "approver"}
    second = opa.decide("plan-proposed", "approval-command", REQUIRED,
                        {"basis": "role", "role": "approver"})
    assert (second["outcome"], second["rule"], second["to"]) == (
        "move", "approve-plan", "plan-approved"
    )


def test_guidance_is_what_a_person_can_do_from_here(opa):
    guidance = opa.guidance("plan-proposed", REQUIRED)
    moves = {g["event"]: (g["rule"], g["requires"]) for g in guidance}
    assert moves == {
        "approval-command": ("approve-plan", "approver"),
        "commented": ("revise-plan", "member"),
        "relabelled": ("revise-plan", "member"),
    }


def test_the_default_flow_has_no_errors(opa):
    assert opa.errors() == []


def test_an_opa_that_cannot_be_reached_is_an_error_not_an_answer():
    with pytest.raises(PolicyError, match="could not ask OPA"):
        Opa("http://127.0.0.1:9", timeout=1).decide("new", "created", REQUIRED)


def test_an_answer_opa_does_not_have_is_an_error(opa):
    with pytest.raises(PolicyError, match="no answer"):
        opa._ask("agentic/engine/no_such_rule", {})


@pytest.mark.parametrize("answer", ["move", {"rule": "x"}, None])
def test_an_answer_that_is_not_a_decision_is_an_error(monkeypatch, answer):
    client = Opa("http://unused")
    monkeypatch.setattr(client, "_ask", lambda path, question: answer)
    with pytest.raises(PolicyError, match="not a decision"):
        client.decide("new", "created", REQUIRED)


# --- the diagram -----------------------------------------------------------------------------


def test_the_diagram_draws_every_transition_of_a_flow():
    dot = diagram.to_dot(DEFAULT, CATALOG)
    for rule in DEFAULT["transitions"]:
        assert f'label="{rule["name"]}' in dot, rule["name"]
    for state in CATALOG["states"]:
        assert f'"{state}" [' in dot, state


def test_the_drawn_default_flow_is_the_default_flow():
    drawn = (ROOT / "docs" / "diagrams" / "default-flow.dot").read_text()
    assert drawn == diagram.to_dot(DEFAULT, CATALOG), "stale: run `task policy-diagram`"


# --- the docs and the build ------------------------------------------------------------------


def test_one_opa_build_checks_and_runs_the_policy():
    """The dev image, which tests the policy, and the tasks, which check flows, use one build."""
    dockerfile = (ROOT / "docker" / "dev.Dockerfile").read_text()
    taskfile = (ROOT / "Taskfile.yml").read_text()
    [image] = re.findall(r"^FROM (openpolicyagent/opa:\S+) AS opa$", dockerfile, re.M)
    assert f"OPA_IMAGE: {image}" in taskfile
    # The operator's test stage, where the decision tests run.
    operator = (ROOT / "operator" / "Dockerfile").read_text()
    assert re.findall(r"^FROM (openpolicyagent/opa:\S+) AS opa$", operator, re.M) == [image]
    # The end-to-end stack loads it into its k3s, which pulls no image: a build apart from
    # the chart's leaves the operator's pod waiting on one the stack never loaded.
    stack = (ROOT / "e2e" / "stack.sh").read_text()
    assert re.findall(r"^opa=(\S+)$", stack, re.M) == [image]
