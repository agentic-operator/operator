"""The facts a decision is made with (README.md#facts).

Read from the conversation and its workspace. The operator gathers them and the policy decides
with them; nothing here decides anything.
"""

from __future__ import annotations

from agentic_operator.models.crd import AgentConversationStatus, AgentWorkspaceSpec
from agentic_operator.workflow.policy import Policy

# A step behind the conversation: done, or moved past.
SETTLED = frozenset({"done", "skipped"})


def cursor(status: AgentConversationStatus) -> int:
    """The current step: the one that runs or ran last. -1 before any step has started.

    Steps start in order, so every step after it is pending. ``next-step`` is the one after
    it, ``same-step`` this one again.
    """
    started = [i for i, step in enumerate(status.plan) if step.state != "pending"]
    return started[-1] if started else -1


def plan(status: AgentConversationStatus) -> str:
    """The plan that stands: none, proposed, approved, in-progress or complete."""
    if not status.plan:
        return "none"
    if all(step.state in SETTLED for step in status.plan):
        return "complete"
    if cursor(status) < 0:
        return "approved" if status.plan_approved_by else "proposed"
    return "in-progress"


def next_step(status: AgentConversationStatus) -> str:
    """Whether a step follows the current one."""
    if plan(status) == "in-progress" and cursor(status) + 1 < len(status.plan):
        return "exists"
    return "none"


def facts(
    status: AgentConversationStatus, ws: AgentWorkspaceSpec, workflow: Policy
) -> dict[str, str]:
    """Every fact a rule may test, as the catalog spells them."""
    return {
        "approval": "required" if ws.triage.approval_command else "not-required",
        "advance": workflow.advance.value,
        "plan": plan(status),
        "next-step": next_step(status),
    }
