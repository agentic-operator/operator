"""What carrying out the policy's answer does to a conversation's status (policy/apply.py).

The policy says where a conversation goes and what runs; what that involves -- the money, the
plan's steps, the approval -- is fixed, and these are the parts no flow can change. The
decisions themselves are tests/test_decisions.py's.
"""

from __future__ import annotations

from agentic_operator.models.crd import AgentConversationStatus, TurnReport
from agentic_operator.policy import apply


def _status(*steps: str, amount: float | None = 1.0) -> AgentConversationStatus:
    return AgentConversationStatus.model_validate({
        "turn": 2, "spend": {"amount": amount, "currency": "USD"},
        "plan": [{"role": "engineer", "level": 1, "order": i + 1, "state": s}
                 for i, s in enumerate(steps)]})


def _report(**fields) -> TurnReport:
    return TurnReport.model_validate({"turn": 2, "outcome": "reported-done", **fields})


def test_a_turn_of_unknown_cost_leaves_the_total_alone():
    """Adding 0.0 would record the turn as free, and the budget cap would trust it."""
    status = _status("running", amount=None)
    apply.fold(status, _report(step=0, spend={"inputTokens": 5, "currency": "USD"}))
    assert status.spend.amount is None, "an unknown cost was recorded as a known one"
    assert status.spend.input_tokens == 5 and status.plan[0].spend.amount is None


def test_a_turns_spend_is_counted_on_the_conversation_and_on_its_step():
    status = _status("done", "running")
    apply.fold(status, _report(step=1, spend={"amount": 0.25, "currency": "USD"}))
    assert status.spend.amount == 1.25
    assert (status.plan[0].spend.amount, status.plan[1].spend.amount) == (None, 0.25)


def test_a_turns_web_searches_are_counted_on_the_conversation_and_on_its_step():
    """Each is charged on top of tokens; the issue's spend adds their fee (operator/decide.py)."""
    status = _status("done", "running")
    status.spend.web_searches = 2
    apply.fold(status, _report(step=1, spend={"amount": 0.25, "currency": "USD",
                                              "webSearches": 3}))
    assert status.spend.web_searches == 5
    assert (status.plan[0].spend.web_searches, status.plan[1].spend.web_searches) == (0, 3)


def test_a_report_naming_a_step_the_plan_does_not_have_is_counted_but_lands_nowhere():
    """A plan rewritten while the turn ran: the money was spent, but on no step that stands."""
    status = _status("running")
    apply.fold(status, _report(step=4, commentId="9", spend={"amount": 0.5, "currency": "USD"}))
    assert status.spend.amount == 1.5 and status.plan[0].comment_id is None


def test_starting_the_plan_over_owes_every_step_again():
    status = _status("done", "done")
    apply.start(status, "first-step", job_name="j", turn=3, pvc="v", branch="b")
    assert [s.state for s in status.plan] == ["running", "pending"]
    assert (status.plan[0].job_name, status.turn, status.phase) == ("j", 3, "Running")


def test_moving_past_a_step_that_is_owed_records_it_skipped():
    """Only a flow that skips a step does this. The step is not done, and the record says so
    rather than leaving it owed behind a later one."""
    status = _status("awaiting-human", "pending")
    apply.start(status, "next-step", job_name="j", turn=3, pvc="v", branch="b")
    assert [s.state for s in status.plan] == ["skipped", "running"]


def test_a_step_that_stopped_short_is_owed_not_done():
    status = _status("running", "pending")
    status.state = "step-running"
    apply.move(status, {"rule": "r", "to": "step-unfinished"}, event="reported-blocked",
               actor=None, kinds={"step-unfinished": "parked"}, policy=None)
    assert status.plan[0].state == "awaiting-human"
    assert status.waiting_for is not None and status.waiting_for.reason == "StepBlocked"
