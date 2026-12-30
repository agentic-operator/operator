"""Carrying out the policy's answer on a conversation's status (README.md#the-decision-flow).

The policy decides where a conversation goes and what runs. What going there involves is fixed,
and lives here: the state and the phase it implies, who is waiting and why, what becomes of the
plan's steps, the approval, the record of the transition. Pure -- it changes a status object,
and the operator writes it.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from agentic_operator.models.crd import (
    AgentConversationStatus,
    Condition,
    PlanStep,
    Transition,
    TurnReport,
    WaitingFor,
)
from agentic_operator.policy.facts import SETTLED, cursor

# The phase each kind of state implies: kept beside the state for what already reads it.
PHASE = {"initial": "Pending", "running": "Running", "parked": "AwaitingHuman", "stopped": "Failed"}

# Why a parked conversation is waiting, in waitingFor.reason, by the event that parked it. These
# are the reasons people and alerts already read (README.md#status); a move these do not cover
# gives its rule's name instead.
REASON = {
    "reported-done": "TurnComplete",
    "reported-blocked": "StepBlocked",
    "reported-nothing": "StepOutcomeUnknown",
    "turn-cap-reached": "TurnCapReached",
    "budget-exhausted": "BudgetExhausted",
    "plan-written": "PlanProposed",
    "questions-asked": "AwaitingClarification",
    "plan-rejected": "PlanRejected",
}

# Why a conversation stopped, by the event that stopped it: a condition's reason.
STOPPED = {
    "turn-errored": "TurnErrored",
    "runner-lost": "RunnerLost",
    "thread-edited": "SignatureMismatch",
}

# Why a request was refused, by the policy's `why`.
REFUSAL = {
    "lookup-failed": "RoleLookupFailed",
    "unattributed": "UnattributedTrigger",
    "absent": "ApproverMissing",
}

REFUSED = "TriggerNotAuthorized"


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def metered(status: AgentConversationStatus, amount: float, step: int | None) -> float:
    """The issue's spend as the model gateway counted it (docs/DESIGN.md#the-model-gateway):
    the total set to ``amount``, and what it counted past the total recorded given to ``step``
    -- a turn that died reported nothing, and the gateway counted it. A count below the
    total recorded corrects the total and gives the step nothing: a turn never costs less than
    nothing. Returns what it gave."""
    added = max(0.0, round(amount - (status.spend.amount or 0.0), 4))
    status.spend.amount = round(amount, 4)
    if added and step is not None and 0 <= step < len(status.plan):
        given = status.plan[step].spend
        given.amount = round((given.amount or 0.0) + added, 4)
    return added


def fold(status: AgentConversationStatus, report: TurnReport) -> None:
    """A turn's report, into the status: what it spent, its comment, its plan.

    Whatever the policy then decides. A plan the planner wrote replaces the one that stood and
    clears its approval: consent was given to the plan a person read, not to this one.
    """
    status.spend.input_tokens += report.spend.input_tokens
    status.spend.output_tokens += report.spend.output_tokens
    status.spend.web_searches += report.spend.web_searches
    # An unknown cost leaves the total alone: adding 0.0 would record the turn as free.
    if report.spend.amount is not None:
        status.spend.amount = round((status.spend.amount or 0.0) + report.spend.amount, 4)
    status.spend.currency = report.spend.currency
    if report.branch:
        status.branch = report.branch
    if report.step is not None and 0 <= report.step < len(status.plan):
        step = status.plan[report.step]
        step.spend.input_tokens += report.spend.input_tokens
        step.spend.output_tokens += report.spend.output_tokens
        step.spend.web_searches += report.spend.web_searches
        if report.spend.amount is not None:
            step.spend.amount = round((step.spend.amount or 0.0) + report.spend.amount, 4)
        if report.comment_id is not None:
            step.comment_id = report.comment_id
    written = written_plan(report)
    if written:
        status.plan = [s.model_copy(update={"state": "pending", "job_name": None})
                       for s in written]
        status.plan_approved_by = None
    if report.complexity is not None:
        status.complexity = report.complexity


def written_plan(report: TurnReport) -> list[PlanStep] | None:
    """The plan ``report`` writes: its plan, when its outcome says the planner wrote one. What
    the conversation takes -- and so what the turn's comment shows: one condition for both, or
    the thread could show a plan an approval does not take, and hide the one it does."""
    return report.plan if report.outcome == "plan-written" and report.plan else None


def move(
    status: AgentConversationStatus,
    answer: Mapping[str, Any],
    *,
    event: str,
    actor: str | None,
    kinds: Mapping[str, str],
    policy: str | None,
    detail: str | None = None,
) -> None:
    """Move the conversation where the answer says. ``kinds`` is each state's kind (catalog)."""
    source = status.state or ""
    to = str(answer["to"])
    kind = kinds[to]
    if source == "step-running":
        _settle_step(status, to, kinds)
    if answer.get("approves"):
        status.plan_approved_by = actor
    status.state = to
    status.phase = PHASE[kind]
    status.waiting_for = (
        WaitingFor(kind="human", reason=_reason(event, answer)) if kind == "parked" else None
    )
    status.message = detail
    status.conditions = [c for c in status.conditions if c.type != REFUSED]
    if kind == "stopped":
        _stopped(status, event, detail)
    status.last_transition = Transition.model_validate({
        "name": str(answer["rule"]), "event": event, "from": source, "to": to, "at": now(),
        "policy": policy,
    })


def _settle_step(status: AgentConversationStatus, to: str, kinds: Mapping[str, str]) -> None:
    """What a step's turn ending makes of its step, by where the conversation goes."""
    current = cursor(status)
    if current < 0:
        return
    step = status.plan[current]
    if to in {"step-done", "plan-complete"}:
        step.state = "done"
    elif kinds.get(to) == "stopped":
        step.state = "failed"
    else:
        step.state = "awaiting-human"  # owed: it is resumed, not skipped


def _reason(event: str, answer: Mapping[str, Any]) -> str:
    if answer.get("approves"):
        return "PlanApproved"
    return REASON.get(event, str(answer["rule"]))


def _stopped(status: AgentConversationStatus, event: str, detail: str | None) -> None:
    kind = "CommentIntegrity" if event == "thread-edited" else "TurnFailed"
    status.conditions = [c for c in status.conditions if c.type != kind] + [
        Condition(
            type=kind, status="False" if kind == "CommentIntegrity" else "True",
            reason=STOPPED.get(event, event), message=detail, last_transition_time=now(),
        )
    ]


def step_to_start(status: AgentConversationStatus, run: str | None) -> int | None:
    """Which step a run starts, by position: none for the planner."""
    if run == "first-step":
        return 0
    if run == "next-step":
        return cursor(status) + 1
    if run == "same-step":
        return cursor(status)
    return None


def start(
    status: AgentConversationStatus,
    run: str | None,
    *,
    job_name: str,
    turn: int,
    pvc: str,
    branch: str,
) -> None:
    """Record a turn that has started: its number, its volume, and the step it works on."""
    index = step_to_start(status, run)
    if run == "first-step":
        for step in status.plan:  # a plan started over: every step owed again
            step.state = "pending"
            step.job_name = None
    if run == "next-step":
        current = cursor(status)
        if current >= 0 and status.plan[current].state not in SETTLED:
            status.plan[current].state = "skipped"  # moved past without being done
    if index is not None:
        status.plan[index].state = "running"
        status.plan[index].job_name = job_name
    status.turn = turn
    status.pvc_name = pvc
    status.branch = branch
    status.phase = "Running"
    status.waiting_for = None


def refuse(status: AgentConversationStatus, answer: Mapping[str, Any], *, why: str) -> None:
    """A refused request: the conversation stays where it was, and says why."""
    reason = REFUSAL.get(str(answer.get("why")))
    if reason is None:
        reason = "ApprovalRefused" if answer.get("approves") else "InsufficientRole"
    status.waiting_for = WaitingFor(kind="human", reason=reason)
    status.message = why
    status.conditions = [c for c in status.conditions if c.type != REFUSED] + [
        Condition(type=REFUSED, status="True", reason=reason, message=why,
                  last_transition_time=now())
    ]
