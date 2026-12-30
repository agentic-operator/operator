"""What the broker writes on a conversation: a turn's report, checked against the pod's own turn,
as ``status.lastTurn``; and each push it relayed that the code host took, as ``status.lastPush``.

The runner's pod used to write its report with a Role that let any pod patch any field of any
conversation's status -- its approval, its plan, its state. Now the pod can only hand
the broker a report, and the broker writes it if it is that pod's turn's:

* the TurnReport schema, and no field beyond it;
* the turn and the step the broker worked out for the pod, and the branch it would push;
* no ``commentId``: that is the operator's, once it has posted the comment. A report carrying
  one would read as already posted, and its comment would never be;
* nothing the operator could not carry out (``_unusable``): an outcome the catalog has for that
  kind of turn, and not the operator's own ``runner-lost``; what the turn used, as counts of
  zero or more, and no amount, which is the model gateway's to count; a plan a planner may write
  (``models.plan``), and no more of it than a planner says.

What the turn says is cut to what its conversation can hold (``common.text.fitted``), and its
spend is in the workspace's currency, whatever the report names.

Whether the turn pushed is not the report's to say. The broker relayed the push, read the code
host's answer to it and recorded it (``record_push``), or it did not: ``pushed`` is that record,
and ``commits`` -- the titles the runner read from its checkout -- stand only beside a push the
broker saw. A pod the agent shares cannot make the operator announce work that is not on
the branch.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ValidationError

from agentic_operator.broker.identity import Caller, Refused
from agentic_operator.common.logging import get_logger
from agentic_operator.common.text import fitted
from agentic_operator.kube import conversation_status
from agentic_operator.models.crd import (
    PLANNING_OUTCOMES,
    STEP_OUTCOMES,
    AgentConversationStatus,
    LastPush,
    PlanStep,
    TurnReport,
)
from agentic_operator.models.plan import PlanProposal

log = get_logger(__name__)

# What the broker writes on a conversation, each as a whole: what the last one said and this
# one does not is cleared, at every depth.
REPORTED = ("lastTurn",)
PUSHED = ("lastPush",)
OWNED = REPORTED + PUSHED
# The longest report the broker reads: more than the longest a runner sends, and little enough
# that the operator can write the conversation back. etcd takes 1.5 MiB an object, in which the
# API server writes one `<` as six bytes, and the operator keeps a report's detail three times and
# its plan twice (tests/test_broker_report.py does the sum).
LIMIT = 192 * 1024
# The most a count may be: the largest whole number that JSON's readers all keep whole. The API
# server refuses a larger one where the CRD has a whole number.
MAX_COUNT = 2**53 - 1


def check(raw: bytes, me: Caller) -> TurnReport:
    """The report in ``raw``, if it is ``me``'s turn's; ``Refused`` with why not."""
    try:
        report = TurnReport.model_validate(json.loads(raw))
    except (ValueError, ValidationError) as exc:
        raise Refused(400, "bad-report", str(exc)[:500]) from exc
    unknown = _unknown(report)
    if unknown:
        raise Refused(400, "bad-report", f"fields the report does not have: {unknown}")
    if report.turn != me.turn:
        raise Refused(400, "wrong-turn", f"report for turn {report.turn}, pod is {me.turn}")
    if report.step != me.step:
        raise Refused(400, "wrong-step", f"report for step {report.step}, pod is {me.step}")
    if report.branch is not None and report.branch != me.branch:
        raise Refused(400, "wrong-branch", f"report names {report.branch}, not {me.branch}")
    if report.comment_id is not None:
        raise Refused(400, "comment-id", "a report's comment id is the operator's to record")
    unusable = _unusable(report)
    if unusable:
        raise Refused(400, "bad-report", unusable[:500])
    return report


def _unusable(report: TurnReport) -> str | None:
    """What of ``report`` the operator could not carry out, or None. It asks the policy about the
    outcome, adds what the turn used to what the issue has spent, and copies the plan onto the
    conversation. With an outcome no rule answers there, or a number or a plan the CRD does not
    take, it could do none of it, now or later: the conversation would say it is running for
    good. And a count below zero would lower the spend the issue's cap is held against."""
    kind, outcomes = (("planning", PLANNING_OUTCOMES) if report.step is None
                      else ("step", STEP_OUTCOMES))
    if report.outcome not in outcomes:
        return f"outcome {report.outcome!r} is no {kind} turn's to report"
    spend, steps = report.spend, report.plan or []
    if spend.amount not in (None, 0):  # 0: the agent never ran
        return f"amount {spend.amount}: what a turn cost is the model gateway's to count"
    for count in (spend.input_tokens, spend.output_tokens, spend.web_searches,
                  *(step.level for step in steps)):
        if not 0 <= count <= MAX_COUNT:
            return f"{count} is no count"
    written = [{"role": s.role, "level": s.level, "objective": s.objective} for s in steps]
    try:
        PlanProposal.model_validate(
            {"summary": "", "complexity": report.complexity, "steps": written})
    except ValidationError as exc:
        return f"plan: {exc}"
    if steps != [PlanStep.model_validate({**step, "order": i + 1})
                 for i, step in enumerate(written)]:
        return "a step of the plan says more than a planner may: the rest of it is the operator's"
    if report.outcome == "plan-written" and not steps:
        return "plan-written, and no plan"
    return None


def write(me: Caller, report: TurnReport) -> None:
    """Write ``report`` as the conversation's last turn -- while it is still ``me``'s turn --
    cut to what the conversation can hold, its spend in the workspace's currency, and with
    whether it pushed as the broker recorded it."""
    report = fitted(report)
    spend = report.spend.model_copy(update={"currency": me.workspace.budget.currency})

    def _apply(status: AgentConversationStatus) -> bool | None:
        if status.turn != me.turn or status.phase != "Running":
            return False  # decided meanwhile: the report is no longer this turn's to give
        pushed = status.last_push is not None and status.last_push.turn == me.turn
        if not pushed and report.commits:
            log.warning("the report names commits, and the broker relayed no push for its "
                        "turn: they are left out", extra={"context": {
                            "conversation": me.conversation, "turn": me.turn,
                            "commits": len(report.commits)}})
        status.last_turn = report.model_copy(update={
            "spend": spend, "pushed": pushed, "commits": list(report.commits) if pushed else []})
        return None

    if not conversation_status.patch(me.namespace, me.conversation, _apply, REPORTED,
                                     whole=REPORTED):
        raise Refused(403, "turn-over", f"turn {me.turn} of {me.conversation} was decided "
                                        f"before its report arrived")


def record_push(me: Caller, commit: str) -> bool:
    """Record that the code host moved ``me``'s branch to ``commit`` on ``me``'s push -- while it
    is still ``me``'s turn. Whether it was recorded: a turn decided meanwhile is not this pod's
    to speak for."""

    def _apply(status: AgentConversationStatus) -> bool | None:
        if status.turn != me.turn or status.phase != "Running":
            return False
        status.last_push = LastPush(turn=me.turn, commit=commit)
        return None

    return conversation_status.patch(me.namespace, me.conversation, _apply, PUSHED,
                                     whole=PUSHED)


def _unknown(model: BaseModel, path: str = "") -> list[str]:
    """Fields ``model`` holds beyond its schema, at any depth. The CRD models keep what they do
    not know, so a written report would carry it into the status."""
    found = [f"{path}{key}" for key in (model.model_extra or {})]
    for name, value in model:
        items: list[Any] = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, BaseModel):
                found += _unknown(item, f"{path}{name}.")
    return found
