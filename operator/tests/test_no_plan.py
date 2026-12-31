"""A planning turn that wrote no plan says so, in the operator's words.

A planner's comment can read as a plan that is none: it told its steps in the summary and gave
none. Nothing on the issue said so, so people waited for a plan nobody held, and the approval
command would only have paid for another planning turn (#94). What a model writes cannot be
relied on to say it, so the operator does: that there is no plan, and what a person can do from
there, from the flow. A plan that still waits for approval is shown instead
(tests/test_standing_plan.py).

Through the operator's real handlers, in the world of tests/world.py.
"""

from __future__ import annotations

from typing import Any

import pytest

from test_metered_spend import _meter
from world import APPROVER, World, build, plan, workspace

NO_PLAN = "**There is no plan yet**, so there is nothing to approve or start."
NO_NEW_PLAN = "**There is no new plan.**"
COMMENT_PLANS = "A comment from a member or above sends it to the planner."
RAISE_FIRST = ("This issue's budget is spent. Once it is raised (`budget.perIssueHardCap` on the "
               "workspace):")
# A plan in words alone, as a planner writes one.
PROSE = ("Two sequential steps. (1) engineer, level 1: add the endpoint. (2) reviewer, level 1: "
         "look it over.")
WITHOUT_A_PLAN = ["questions-asked", "plan-rejected", "turn-cap-reached", "budget-exhausted"]


def _planning(monkeypatch: Any, engine: Any, cap: float | None = None) -> World:
    """A new issue, its first planning turn running. ``cap``: what the issue may spend, in USD."""
    budget = {"currency": "USD", "fxRate": 1.0, "perIssueHardCap": cap}
    w = build(monkeypatch, engine, ws=workspace(budget=budget) if cap else None)
    w.created()
    assert w.state == "planning" and w.input().role == "lead"
    return w


@pytest.mark.parametrize("outcome", WITHOUT_A_PLAN)
def test_a_planning_turn_without_a_plan_says_there_is_none_and_what_a_person_can_do(
        monkeypatch, engine, outcome):
    w = _planning(monkeypatch, engine)
    w.turn_ends(outcome, comment=PROSE)
    [said] = w.said
    assert f"{PROSE}\n\n{NO_PLAN}\n\n{COMMENT_PLANS}\n" in said, said
    assert w.state == "no-plan"


def test_the_approval_command_then_does_what_the_comment_said(monkeypatch, engine):
    """The seam: with no plan the command is a comment like any other. It approves nothing, and
    goes to the planner."""
    w = _planning(monkeypatch, engine)
    w.turn_ends("questions-asked", comment=PROSE)
    assert NO_PLAN in w.said[0] and COMMENT_PLANS in w.said[0], w.said
    w.says("/go", by=APPROVER)
    assert w.state == "planning" and w.input().role == "lead"
    assert w.status.plan_approved_by is None
    assert len(w.said) == 1, w.said


@pytest.mark.parametrize("outcome, counted", [
    ("budget-exhausted", 0.0051),
    ("questions-asked", 0.0051),  # its last call crossed the cap, and it ended by itself
    ("questions-asked", 0.002),  # it spent the budget to the last
    ("budget-exhausted", None),  # the gateway cannot be read as the turn ends
])
def test_a_spent_budget_has_to_be_raised_before_a_comment_plans(monkeypatch, engine, outcome,
                                                                counted):
    """No turn starts over the cap, whatever the flow says of a comment."""
    w = _planning(monkeypatch, engine, cap=0.002)
    _meter(monkeypatch, counted)
    w.turn_ends(outcome, comment=PROSE)
    [said] = w.said
    assert f"{NO_PLAN}\n\n{RAISE_FIRST}\n\n{COMMENT_PLANS}\n" in said, said


def test_a_comment_before_that_starts_nothing(monkeypatch, engine):
    """The seam: what the operator says of the cap is what it then does."""
    w = _planning(monkeypatch, engine, cap=0.002)
    _meter(monkeypatch, 0.0051)
    w.turn_ends("budget-exhausted", comment=PROSE)
    assert RAISE_FIRST in w.said[0], w.said
    w.says("Please go on.")
    assert w.state == "no-plan" and "**No turn started.**" in w.said[-1], w.said


@pytest.mark.parametrize("outcome, cap, counted", [
    ("budget-exhausted", 10.0, 0.0051),  # the cap stopped the turn, and was raised as it ended
    ("questions-asked", 0.002, None),  # the gateway cannot be read, and nothing says it is spent
])
def test_a_budget_not_known_to_be_spent_holds_no_comment_back(monkeypatch, engine, outcome, cap,
                                                              counted):
    w = _planning(monkeypatch, engine, cap=cap)
    _meter(monkeypatch, counted)
    w.turn_ends(outcome, comment=PROSE)
    [said] = w.said
    assert f"{NO_PLAN}\n\n{COMMENT_PLANS}\n" in said, said
    w.says("Please go on.")
    assert w.state == "planning"


def test_a_turn_after_a_finished_plan_says_there_is_no_new_one(monkeypatch, engine):
    """There was a plan, and its steps ran: what this turn wrote added none to it."""
    w = build(monkeypatch, engine, status={
        "state": "plan-complete", "phase": "AwaitingHuman", "turn": 3,
        "plan": plan("done", "done")})
    w.says("could it greet people by first name?")
    assert w.state == "planning"
    w.turn_ends("questions-asked", comment="One more step: engineer, level 1.")
    [said] = w.said
    assert f"{NO_NEW_PLAN}\n\n{COMMENT_PLANS}\n" in said, said
    assert w.state == "plan-complete"


def test_what_a_person_can_do_is_the_flows(monkeypatch, engine, changed_flow):
    """Not a sentence written for the default flow."""
    changed_flow({"replan-from-thread": {"requires": "approver"}})
    w = _planning(monkeypatch, engine)
    w.turn_ends("questions-asked", comment="Which database?")
    [said] = w.said
    assert f"{NO_PLAN}\n\nA comment from an approver or above sends it to the planner." in said


def test_a_plan_under_way_is_not_said_to_leave_nothing_to_start(monkeypatch, engine,
                                                                 changed_flow):
    """A flow may ask the planner about a step that stopped short. The plan is under way, and a
    person's comment may resume it: only the new plan is missing."""
    changed_flow({"resume-step": {"event": "relabelled"}},
                 {"name": "ask-the-planner", "from": "step-unfinished",
                  "event": ["commented", "approval-command"], "requires": "member",
                  "as": "actor", "to": "planning", "run": "planner"},
                 {"name": "plan-under-way-kept", "from": "planning", "event": WITHOUT_A_PLAN,
                  "when": {"plan": "in-progress"}, "to": "step-unfinished"})
    w = build(monkeypatch, engine, status={
        "state": "step-unfinished", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("blocked", "pending")})
    w.says("is this step still needed?")
    assert w.state == "planning"
    w.turn_ends("questions-asked", comment="It is.")
    [said] = w.said
    assert NO_NEW_PLAN in said and "nothing to approve or start" not in said, said
    assert w.state == "step-unfinished"


def test_a_turn_that_wrote_its_plan_does_not_say_there_is_none(monkeypatch, engine):
    w = _planning(monkeypatch, engine)
    w.turn_ends("plan-written", comment="Planned.", plan=plan("pending"))
    [said] = w.said
    assert "**Plan**" in said and "There is no" not in said, said


def test_a_steps_turn_says_nothing_of_a_plan(monkeypatch, engine):
    """It changes none, so there is none to miss."""
    w = build(monkeypatch, engine, status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("done", "pending")})
    w.says("next")
    assert w.state == "step-running"
    w.turn_ends("reported-blocked", comment="Which database?")
    [said] = w.said
    assert "Which database?" in said and "There is no" not in said, said


def test_a_turn_that_stops_the_work_invites_no_comment(monkeypatch, engine):
    """Nothing a person writes moves a stopped conversation: what stopped it is said instead."""
    w = _planning(monkeypatch, engine)
    w.turn_ends("turn-errored", comment="It broke.", detail="OSError")
    assert w.state == "failed"
    assert not any("There is no" in s for s in w.said), w.said


def test_a_turn_whose_input_is_gone_still_says_there_is_no_plan(monkeypatch, engine):
    """Posted as the agent wrote it, unsigned: what it wrote may still read as a plan."""
    w = _planning(monkeypatch, engine)
    w.inputs.clear()
    w.turn_ends("questions-asked", comment=PROSE)
    [said] = w.said
    assert said.startswith(PROSE) and NO_PLAN in said, said
