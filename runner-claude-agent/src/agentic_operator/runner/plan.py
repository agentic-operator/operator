"""Whether a plan the model returned can be run here: the rules its contract (``models.plan``:
shape, types and bounds) cannot express -- does the role exist, and is the level one that role
offers.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from agentic_operator.models.plan import PlanProposal


def unacceptable(
    plan: PlanProposal,
    *,
    catalogue: Mapping[str, Iterable[int]],
    triage_role: str,
) -> list[str]:
    """Why this plan cannot be executed. Empty list means it can.

    Returned as reasons rather than raised, because they are told back to triage so the next
    turn can fix them -- a rejection the model cannot read is a loop.

    Args:
        catalogue: every AgentRole in the conversation's namespace -> the levels it offers.
            Triage may staff any of them; a role signals when it should be involved through
            its own `triageHints`, so there is no second allow-list to keep in step with the
            role catalogue.
        triage_role: the role doing the triaging, which may not staff itself.
    """
    if not plan.is_proposed:
        return []  # still clarifying; nothing to accept or reject yet

    reasons: list[str] = []

    for i, step in enumerate(plan.steps):
        where = f"step {i + 1} ({step.role} L{step.level})"
        if step.role == triage_role:
            reasons.append(f"{where}: triage cannot staff itself")
            continue
        levels = catalogue.get(step.role)
        if levels is None:
            reasons.append(f"{where}: no AgentRole named {step.role!r} exists here")
            continue
        if step.level not in set(levels):
            reasons.append(
                f"{where}: level {step.level} is not one of {sorted(levels)} for this role"
            )

    return reasons
