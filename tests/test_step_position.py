"""A plan step is addressed by its position, never by its role and level.

The failure this file exists to prevent: the runner found a step by its role and level, so two
steps sharing both -- an engineer who builds, and the same engineer who later fixes what review
found -- collapsed into one, and the second step's work was recorded on the first. The plan
check then forbade such plans, and the planner learned that rule only by having its plan
rejected, a turn each time.

The decisive tests cross the seam: the position the operator passes is the step the runner
prompts for and records on.
"""

from __future__ import annotations

from typing import Any

import pytest

from agentic_operator.models.plan import PlanProposal, PlanStepProposal
from agentic_operator.runner.plan import unacceptable
from test_step_report import _turn
from world import build

# Steps one and three share role and level, so only their position tells them apart.
TWICE = [
    {"role": "engineer", "level": 1, "order": 1, "state": "done", "objective": "build it"},
    {"role": "reviewer", "level": 1, "order": 2, "state": "done", "objective": "review it"},
    {"role": "engineer", "level": 1, "order": 3, "state": "running", "objective": "fix it"},
]
THIRD_STEP_RUNNING = {"phase": "Running", "turn": 3, "plan": TWICE}
DONE = {"outcome": "done", "summary": "fixed what review found"}


# --- the plan ----------------------------------------------------------------------------------


def test_a_plan_may_staff_the_same_role_at_the_same_level_twice():
    plan = PlanProposal.model_validate({"summary": "s", "steps": [
        {"role": "engineer", "level": 1, "objective": "build it"},
        {"role": "reviewer", "level": 1, "objective": "review it"},
        {"role": "engineer", "level": 1, "objective": "fix what review found"},
    ]})
    catalogue = {"engineer": [1], "reviewer": [1]}
    assert unacceptable(plan, catalogue=catalogue, triage_role="triage") == []


@pytest.mark.parametrize("model", [PlanProposal, PlanStepProposal])
def test_the_plan_schema_explains_every_field(model: Any):
    """The schema is the only part of the contract every provider sees. A rule it does not
    state is one the planner learns by breaking it, as it learned this one."""
    properties = model.model_json_schema()["properties"]
    unexplained = [name for name, prop in properties.items() if not prop.get("description")]
    assert not unexplained


# --- the operator says which step ------------------------------------------------------------


def test_the_operator_tells_the_runner_which_step_by_its_position(monkeypatch, engine):
    """A comment after step two starts step three, whose role and level step one shares. Its
    input names the step by position, and its role, level and objective are that step's: one
    source, so the runner has no second reading of the plan to disagree with."""
    steps = [dict(s, state="done" if i < 2 else "pending") for i, s in enumerate(TWICE)]
    w = build(monkeypatch, engine, status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2, "plan": steps})
    w.says("next please")
    given = w.input()
    assert (given.step, given.role, given.level, given.objective) == (2, "engineer", 1, "fix it")


def test_a_planning_turn_is_told_no_step(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created()  # just created: the planner's turn
    assert (w.input().step, w.input().objective) == (None, None)


# --- the runner works on that step, and only that step ----------------------------------------


def test_a_turn_works_on_and_reports_the_step_it_was_told(monkeypatch):
    seen = _turn(monkeypatch, DONE, status=THIRD_STEP_RUNNING, step_index=2)

    assert "fix it" in seen["prompt"] and "build it" not in seen["prompt"]
    assert seen["written"]["lastTurn"]["step"] == 2


def test_the_report_lands_on_its_own_step(monkeypatch, engine):
    """The seam: what the runner reports for step three is recorded on step three, not on the
    first step with the same role and level."""
    w = build(monkeypatch, engine, status={**THIRD_STEP_RUNNING, "state": "step-running"})
    w.running("conv-engineer-l1-t3")
    w.turn_ends("reported-done", step=2, comment=None, commentId="9")
    first, _, third = w.status.plan
    assert (third.state, third.comment_id) == ("done", "9")
    assert first.comment_id is None, "the third step's turn was recorded on the first"


def test_a_step_turn_that_is_not_told_its_step_does_not_run(monkeypatch):
    """Raised before anything is spent, never guessed past."""
    with pytest.raises(RuntimeError, match="names no plan step"):
        _turn(monkeypatch, DONE, status=THIRD_STEP_RUNNING, step_index=None)
