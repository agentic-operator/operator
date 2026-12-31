"""The plan a planner may write: its shape and its bounds.

Provider-neutral on purpose. Claude's ``output_format``, OpenAI's ``response_format`` and
grammar-constrained decoding on a local model are each one provider's way of making a model
emit this shape -- none of them is the contract. **This module is the contract**, and it is
applied on every ingest whatever produced the object. A provider that cannot constrain its
model is not excluded; it simply fails validation more often and gets asked again.

Applied twice. The runner holds what its model returned to it, and then to the roles there are
(``runner.plan``). The broker holds a report's plan to it, since a report comes from the agent's
pod: the operator copies the plan onto the conversation, whose CRD has the same bounds
(tests/test_broker_report.py), and could write nothing there again after one past them.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class _Strict(BaseModel):
    """``extra="forbid"``, unlike the CRD mirrors in ``crd.py``.

    Those allow unknown fields so a newer CRD does not break an older operator. Here the input
    is untrusted model output, and a field we do not recognise is a field we cannot reason
    about -- so it is rejected rather than carried.
    """

    model_config = ConfigDict(extra="forbid")


class PlanStepProposal(_Strict):
    """One staffed step. What triage may say about it, and nothing more.

    No ``order`` (it is the array index), no ``model`` (derived from role+level via the
    workspace), no ``state`` or ``spend`` (the operator and runner own those). One writer per
    field: a model that could set its own state could declare its own work done.

    The descriptions carry the rules a planner must follow, as ``StepReport``'s do: the schema
    is the only part of the contract every provider sees, and a rule a planner learns only by
    having its plan rejected costs a turn each time.
    """

    # Resolves to an AgentRole in the conversation's namespace. Bounded at the Kubernetes
    # DNS-subdomain limit because that is what it has to name.
    role: str = Field(
        max_length=253,
        description="The AgentRole that does this step: one of the roles you were given, "
        "never your own.",
    )
    # Lower bound only. The upper bound is per-role (`availableLevels`) and needs the
    # catalogue, so it is checked in `runner.plan.unacceptable`.
    level: int = Field(
        ge=1,
        description="How senior the role is for this step: one of the levels that role offers.",
    )
    # The brief for this step: what this role must accomplish. Bounded because it is untrusted
    # text that goes into ANOTHER agent's prompt and into an etcd object.
    objective: str = Field(
        max_length=2000,
        description="What this role must accomplish in this step, and only that: the other "
        "steps cover the rest.",
    )


class PlanProposal(_Strict):
    """A whole turn's output from triage.

    Note there is no "I am still asking questions" flag. With a schema enforced on every turn
    the model always returns an object, so that state has to be expressible -- and it is:
    ``steps`` empty. That reuses the routing rule the operator already applies (no plan ->
    triage runs again) instead of adding a second signal that could contradict it.

    ``steps`` is required, so that empty is an answer the model gave and not a field it left
    out: a planner told its plan in ``summary`` alone, and was taken to be asking (#94).
    """

    # Prose for the issue thread. When `steps` is empty this carries the questions.
    summary: str = Field(
        max_length=4000,
        description="For the issue thread. With steps, what they add up to, in a few sentences: "
        "each step is shown below it. With no steps, the questions that must be answered before "
        "the work can be planned, or why there is nothing to plan.",
    )
    complexity: int | None = Field(
        default=None, ge=1, le=3,
        description="Optional: how hard the work is, from 1 (simple) to 3 (complex).",
    )
    # A role may appear in several steps, at the same level or another: steps are addressed by
    # their position, never by their role and level.
    steps: list[PlanStepProposal] = Field(
        max_length=10,
        description="The steps, in the order they run; at most 10. This list is the plan: a step "
        "told only in the summary never runs. Give an empty list to ask questions instead, or "
        "when there is nothing to plan. A role may appear in more than one step.",
    )

    @property
    def is_proposed(self) -> bool:
        """Whether this is a plan at all. Empty steps is triage still clarifying, not a fault."""
        return bool(self.steps)
