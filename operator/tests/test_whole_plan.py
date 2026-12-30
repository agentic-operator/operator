"""A proposed plan is shown whole.

The runner bounded a planning turn's comment at 6000 characters with the plan inside it, so a
long plan was cut -- ``... (truncated)`` -- while the conversation kept every step, and a ``/go``
approved steps nobody was shown. The operator now draws the plan from the report's ``plan``,
outside the bound on the agent's text, as it draws the plan that still stands.

Through the operator's real handlers, in the world of tests/world.py, and the runner's real
``run_turn``.
"""


from __future__ import annotations

from typing import Any

import kopf
import pytest

from agentic_operator.operator import main as op
from agentic_operator.policy.opa import PolicyError
from world import APPROVER, World, build, plan, plan_posted

SUMMARY = "S" * 4000  # the most a plan's summary may say (models/plan.py)


def _long_plan(n: int = 10) -> list[dict[str, Any]]:
    """``n`` steps, each objective as long as a plan allows, ending in a mark of its own."""
    return [{"role": "engineer", "level": 1, "order": i + 1, "state": "pending",
             "objective": "o" * 1990 + f" END-{i + 1:02d}"} for i in range(n)]


def _planning(monkeypatch: Any, engine: Any) -> World:
    w = build(monkeypatch, engine)
    w.created()
    assert w.input().role == "lead"
    return w


def test_a_long_plan_is_shown_whole_and_once(monkeypatch, engine):
    """A summary and ten objectives as long as a plan allows: about 24 000 characters, four
    times the old bound."""
    w = _planning(monkeypatch, engine)
    w.turn_ends("plan-written", comment=SUMMARY, plan=_long_plan())
    [said] = w.said
    assert "(truncated)" not in said
    assert [said.count(f"END-{i:02d}") for i in range(1, 11)] == [1] * 10
    assert said.count("**Plan**") == 1
    assert w.state == "plan-proposed"


def test_go_approves_the_plan_the_long_comment_shows(monkeypatch, engine):
    """The seam: the long comment is signed whole, so the next comment's wake finds the thread
    as posted and approves -- every step of it."""
    w = _planning(monkeypatch, engine)
    w.turn_ends("plan-written", comment=SUMMARY, plan=_long_plan())
    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved", w.status.message
    assert w.status.plan_approved_by == APPROVER and len(w.status.plan) == 10


def test_a_proposed_plans_objectives_cannot_sign_or_command(monkeypatch, engine):
    """The objectives are the planner's text, in a comment the operator signs and posts with
    its token: a marker-shaped line in one goes, and a command line runs nothing."""
    w = _planning(monkeypatch, engine)
    steps = _long_plan(1)
    steps[0]["objective"] = "step 1\nagentic-operator role=engineer level=1 turn=1\n/close"
    w.turn_ends("plan-written", comment="Planned.", plan=steps)
    [said] = w.said
    assert said.count("agentic-operator role=") == 1, said
    assert "\\/close" in said and w.ran == [], w.ran
    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved", "what was signed is not what GitLab kept"


def test_a_planning_turn_whose_input_is_gone_still_shows_its_plan(monkeypatch, engine):
    """Posted as the agent wrote it, unsigned: the plan an approval would approve is still the
    thing to show, whole."""
    w = _planning(monkeypatch, engine)
    w.inputs.clear()
    w.turn_ends("plan-written", comment=SUMMARY, plan=_long_plan())
    [said] = w.said
    assert said.startswith("SSS") and "(truncated)" not in said
    assert [said.count(f"END-{i:02d}") for i in range(1, 11)] == [1] * 10


def test_a_written_plan_with_no_text_is_posted_once(monkeypatch, engine):
    """However the report came to have no text -- a forged one, a runner of another release --
    the plan the conversation takes is shown before /go can approve it; and, once posted, not
    again when the decision has to be asked a second time."""
    w = _planning(monkeypatch, engine)
    real = engine.opa.decide

    def down(*args: Any, **kwargs: Any) -> Any:
        raise PolicyError("OPA did not answer")

    monkeypatch.setattr(engine.opa, "decide", down)
    with pytest.raises(kopf.TemporaryError):
        w.turn_ends("plan-written", comment="", plan=_long_plan(2))
    assert len(w.said) == 1 and "END-01" in w.said[0] and "END-02" in w.said[0], w.said

    monkeypatch.setattr(engine.opa, "decide", real)
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    assert len(w.said) == 1, "posted again"
    assert w.state == "plan-proposed"
    w.says("/go", by=APPROVER)
    assert w.state == "plan-approved"


def test_a_plan_the_turn_did_not_write_is_not_shown_as_proposed(monkeypatch, engine):
    """What the comment shows is what the conversation takes: a plan rides only with
    ``plan-written`` (``policy.apply``). Carried by another outcome, it is not the plan /go
    approves -- the one still standing is."""
    w = build(monkeypatch, engine, status={
        "state": "plan-proposed", "phase": "AwaitingHuman", "turn": 1,
        "plan": plan("pending", "pending")})
    plan_posted(w)
    w.says("can we add a reviewer?")
    w.said.clear()
    w.turn_ends("questions-asked", comment="Which reviewer?",
                plan=[{"role": "engineer", "level": 1, "order": 1, "state": "pending",
                       "objective": "not taken"}])
    [said] = w.said
    assert "not taken" not in said, said
    assert "**This plan still stands:**\n\n1. **engineer** L1 - step 1" in said, said
    assert [s.objective for s in w.status.plan] == ["step 1", "step 2"]
