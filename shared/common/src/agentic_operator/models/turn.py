"""What the operator hands a turn's runner (docs/DESIGN.md#turns).

Everything the runner used to read from its environment, the API server and the tracker, in one
document: the operator writes it into a Secret before it creates the turn's Job, and the
runner reads it from the file that Secret is mounted as. The runner calls neither the tracker
nor the API server: its git and its report go through the broker (docs/DESIGN.md#the-broker).

The thread is the one the operator read, and checked for edited comments, when it started the
turn: an edit made after that reaches no agent before the operator's next check. What accounts
without a role here wrote is not in it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from agentic_operator.models.crd import AgentRoleSpec, AgentWorkspaceSpec
from agentic_operator.models.events import WorkItem


class _Input(BaseModel):
    """camelCase on the wire, like the CRDs; unknown fields refused, since the operator and the
    runner come from one release and a field one of them does not know is a bug."""

    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid",
        protected_namespaces=(),  # a field named "model"
    )


class ThreadComment(_Input):
    """One comment of the thread, as the agent reads it."""

    # Who it is from: ``human:<username>``, or ``agent:<role>(L<level>)`` with what its signature
    # says (``common.attribution.speaker``).
    speaker: str
    # Its text, without the operator's marker line.
    text: str


class RoleSummary(_Input):
    """An AgentRole the planner may staff, as its prompt's ``{{ Roles }}`` lists it."""

    name: str
    display_name: str
    discipline: str
    available_levels: list[int]
    triage_hints: str = ""

    def for_prompt(self) -> dict[str, Any]:
        """The entry ``{{ Roles }}`` holds: camelCase keys, as a template writes them."""
        return self.model_dump(by_alias=True)


class SkillSource(_Input):
    """An AgentSkill the workspace lists, as the operator read it when it started the turn."""

    name: str
    repository: str = ""
    version: str = ""
    # Why it could not be read -- ``missing`` (no AgentSkill of this name in the namespace) or
    # ``unreadable`` -- and the API's error. Set, the turn's agent does not run.
    unavailable: Literal["missing", "unreadable"] | None = None
    error: str = ""


class TurnInput(_Input):
    namespace: str
    conversation: str
    # Which turn this is. The report carries it back, so the operator can tell this turn's report
    # from an older one -- and a Job that ended with no report for its turn is a lost runner.
    turn: int
    # The plan step this turn works on, by position from 0; None on a planning turn, which works
    # on no step. By position, never by role and level: two steps may share both.
    step: int | None = None
    role: str
    level: int
    model: str
    work_item: WorkItem
    thread: list[ThreadComment] = Field(default_factory=list)
    # How many of the thread's oldest comments were left out so the input fits a Secret.
    omitted: int = 0
    workspace: AgentWorkspaceSpec
    role_spec: AgentRoleSpec
    # Every AgentRole in the namespace, on a planning turn: what it may staff. Empty otherwise.
    roles: list[RoleSummary] = Field(default_factory=list)
    # What the plan asks of this step, written by the planner. None on a planning turn.
    objective: str | None = None
    skills: list[SkillSource] = Field(default_factory=list)
    branch: str
    base_branch: str
    workdir: str
    max_turns: int
    # No money figure: the model gateway holds the per-issue cap on every call, and what a turn
    # spent is the gateway's count, which the operator reads (docs/DESIGN.md#the-model-gateway).
    # Claude Code's own budget is measured at its own prices, which misprice a newer model.
