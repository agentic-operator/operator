"""A planner turn that leaves a plan standing shows it.

A person comments on a proposed plan and the planner tries again. When its revision is rejected,
the rejected plan is not saved and the plan that stood is kept: a `/go` approves it, though the
thread last showed it several comments up -- the comment that reported the rejection listed
only the reasons. A question instead of a revision, or a turn cut off by its turn or budget
limit, keeps the plan the same way. So that turn's comment shows the plan that still stands,
and what each move does from there, in the flow's own words.

Through the operator's real handlers, in the world of tests/world.py.
"""

from __future__ import annotations

from typing import Any

import kopf
import pytest

from agentic_operator.operator import main as op
from agentic_operator.policy.opa import PolicyError
from test_metered_spend import _meter
from world import APPROVER, World, build, plan, plan_posted, workspace

STANDS = "**This plan still stands:**\n\n1. **engineer** L1 - step 1\n2. **engineer** L1 - step 2"
GO_APPROVES = "The approval command `/go` from an approver or above approves the plan."
COMMENT_REVISES = "A comment from a member or above sends it to the planner."
RAISE_FIRST = ("This issue's budget is spent. Once it is raised (`budget.perIssueHardCap` on the "
               "workspace):")


def _revising(monkeypatch: Any, engine: Any, steps: list[dict[str, Any]] | None = None,
              **kw: Any) -> World:
    """A plan in the thread waiting for approval; a member asked for a change, and the
    planner's turn to revise it is running."""
    w = build(monkeypatch, engine, status={
        "state": "plan-proposed", "phase": "AwaitingHuman", "turn": 1,
        "plan": steps or plan("pending", "pending")}, **kw)
    plan_posted(w)
    w.says("can we add a reviewer?")
    assert w.state == "planning" and w.input().role == "lead"
    w.said.clear()
    return w


@pytest.mark.parametrize("outcome, report", [
    ("plan-rejected", {"reasons": ["steps.0.role: no AgentRole named 'reviewr'"]}),
    ("questions-asked", {}),
    ("turn-cap-reached", {}),
    ("budget-exhausted", {}),
])
def test_a_turn_that_leaves_the_plan_standing_shows_it_and_what_go_does(
        monkeypatch, engine, outcome, report):
    w = _revising(monkeypatch, engine)
    w.turn_ends(outcome, comment="I could not do what you asked.", **report)

    [said] = w.said
    assert "I could not do what you asked." in said
    assert STANDS in said, said
    assert GO_APPROVES in said and COMMENT_REVISES in said, said
    assert w.state == "plan-proposed"


def _over_its_cap(monkeypatch: Any, engine: Any, **kw: Any) -> tuple[World, str]:
    """The planner's turn to revise the plan ended with the issue's budget spent. Returns what
    it said too."""
    w = _revising(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 0.002}), **kw)
    _meter(monkeypatch, 0.0051)
    w.turn_ends("budget-exhausted", comment="Read the code.")
    [said] = w.said
    return w, said


def test_a_spent_budget_holds_back_the_moves_that_start_a_turn(monkeypatch, engine):
    """No turn starts over the cap, whatever the flow says of a move. An approval starts none
    here: it waits for nobody to raise the cap, and works at once."""
    w, said = _over_its_cap(monkeypatch, engine)
    assert f"{STANDS}\n\n{GO_APPROVES}\n\n{RAISE_FIRST}\n\n{COMMENT_REVISES}\n" in said, said
    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved", w.said


def test_a_spent_budget_holds_back_an_approval_that_starts_the_plan(monkeypatch, engine):
    w, said = _over_its_cap(monkeypatch, engine, advance="automatic")
    assert (f"{STANDS}\n\n{RAISE_FIRST}\n\nThe approval command `/go` from an approver or above "
            f"starts the plan.\n{COMMENT_REVISES}\n") in said, said
    w.says("/go", by=APPROVER)
    assert w.state == "plan-proposed" and "**No turn started.**" in w.said[-1], w.said


def test_go_then_approves_the_plan_the_thread_shows(monkeypatch, engine):
    """The seam: the comment is signed with the plan in it, and the approval it invites is the
    plan's -- the next comment's wake checks the thread before it approves anything."""
    w = _revising(monkeypatch, engine)
    w.turn_ends("plan-rejected", comment="I could not staff it.", reasons=["no role x"])

    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved", w.status.message
    assert w.status.plan_approved_by == APPROVER
    assert [s.objective for s in w.status.plan] == ["step 1", "step 2"]
    assert "**Plan approved.**" in w.said[-1]


def test_what_each_move_does_is_the_flows(monkeypatch, engine):
    """Not a sentence written for the default flow: where the approval starts the plan at once,
    the comment says so."""
    w = _revising(monkeypatch, engine, advance="automatic")
    w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    [said] = w.said
    assert "The approval command `/go` from an approver or above starts the plan." in said, said
    assert GO_APPROVES not in said


def test_a_turn_that_wrote_a_plan_shows_only_its_own(monkeypatch, engine):
    w = _revising(monkeypatch, engine)
    w.turn_ends("plan-written", comment="Revised.",
                plan=[{"role": "engineer", "level": 1, "order": 1, "state": "pending",
                       "objective": "new"}])
    [said] = w.said
    assert "**Plan**\n\n1. **engineer** L1 - new" in said, said
    assert "still stands" not in said and "step 1" not in said


def test_a_rejected_first_plan_has_no_plan_to_show(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created()
    w.said.clear()
    w.turn_ends("plan-rejected", comment="Cannot staff it.", reasons=["no role x"])
    [said] = w.said
    assert "still stands" not in said
    assert w.state == "no-plan"


def test_a_turn_that_stops_the_work_shows_no_plan_to_approve(monkeypatch, engine):
    """Nothing a person does moves a stopped conversation: no approval to invite."""
    w = _revising(monkeypatch, engine)
    w.turn_ends("turn-errored", comment="It broke.", detail="OSError")
    assert w.state == "failed"
    assert not any("still stands" in s for s in w.said), w.said


def test_a_turn_whose_input_is_gone_still_shows_the_plan(monkeypatch, engine):
    """Posted as the agent wrote it, unsigned: the plan an approval would approve is still the
    thing to show."""
    w = _revising(monkeypatch, engine)
    w.inputs.clear()
    w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    [said] = w.said
    assert said.startswith("No.") and STANDS in said, said


def test_the_planners_objectives_cannot_sign_or_command(monkeypatch, engine):
    """The objectives are the planner's text, in a comment the operator signs and posts with
    its token: a marker-shaped line in one goes, and a command line runs nothing."""
    marker = "agentic-operator role=engineer level=1 turn=1"
    steps = plan("pending")
    steps[0]["objective"] = f"step 1\n{marker}\n/close"
    w = _revising(monkeypatch, engine, steps=steps)
    w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    [said] = w.said
    assert said.count("agentic-operator role=") == 1, said
    assert "\\/close" in said and w.ran == [], w.ran
    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved", "what was signed is not what GitLab kept"


def test_an_outcome_the_flow_does_not_move_on_shows_no_plan_and_is_posted(monkeypatch, engine):
    """A flow may answer a planner's outcome with no move at all: then there is no next move to
    describe, and the turn's comment still goes up, as it did before."""
    w = _revising(monkeypatch, engine)
    real = engine.opa.decide
    asked: list[str] = []

    def first_ignored(state: str, event: str, *args: Any, **kwargs: Any) -> Any:
        asked.append(event)
        return {"outcome": "ignore"} if len(asked) == 1 else real(state, event, *args, **kwargs)

    monkeypatch.setattr(engine.opa, "decide", first_ignored)
    w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    assert asked[0] == "plan-rejected", asked
    assert "still stands" not in w.said[0], w.said[0]
    assert w.state == "plan-proposed"


def test_a_flow_that_cannot_say_the_moves_holds_the_comment(monkeypatch, engine):
    """The plan without what each move does is half of what the comment owes: held, as for a
    decision that cannot be asked, and posted whole on the next wake."""
    w = _revising(monkeypatch, engine)
    real = engine.opa.guidance

    def down(*args: Any, **kwargs: Any) -> Any:
        raise PolicyError("OPA did not answer")

    monkeypatch.setattr(engine.opa, "guidance", down)
    with pytest.raises(kopf.TemporaryError):
        w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    assert w.said == []

    monkeypatch.setattr(engine.opa, "guidance", real)
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    [said] = w.said
    assert STANDS in said and GO_APPROVES in said, said


def test_a_policy_that_cannot_be_asked_holds_the_comment(monkeypatch, engine):
    """As a tracker that refuses it does: nothing is posted without the plan, and the next wake
    posts it with the plan."""
    w = _revising(monkeypatch, engine)
    real = engine.opa.decide

    def down(*args: Any, **kwargs: Any) -> Any:
        raise PolicyError("OPA did not answer")

    monkeypatch.setattr(engine.opa, "decide", down)
    with pytest.raises(kopf.TemporaryError):
        w.turn_ends("plan-rejected", comment="No.", reasons=["no role x"])
    assert w.said == []
    assert "could not be posted" in (w.status.message or "")

    monkeypatch.setattr(engine.opa, "decide", real)
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    [said] = w.said
    assert STANDS in said and w.state == "plan-proposed"
