"""How a conversation moves on by itself: the workflow settings, set globally and per workspace.

One setting today, ``advance``: whether a plan step its agent reports done starts the next one
by itself, or waits for a comment. It is a fact the decision policy reads (``advance``, in
README.md#moving-on-by-itself); the default flow reads it, and a workspace says so when a flow
does not.

**Where a value comes from.** The chart's ``workflow`` values set it for every workspace (the
operator's ``WORKFLOW_ADVANCE``). An AgentWorkspace may override it in ``spec.workflow`` field
by field -- unlike ``authority``, which replaces the whole map, because these settings are
independent of each other. Unset everywhere means the default, which is the behaviour before
the setting existed. Every decision logs the value it was made under and where it came from.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Advance(str, Enum):
    ON_COMMENT = "onComment"  # a comment starts every step: the default
    AUTOMATIC = "automatic"  # a step its agent reports done starts the next by itself


class Source(str, Enum):
    DEFAULT = "default"
    GLOBAL = "global"  # the chart's workflow values
    WORKSPACE = "workspace"  # the AgentWorkspace's spec.workflow

    @property
    def described(self) -> str:
        """Where the value came from, as a log reader needs it: where to go to change it."""
        return {
            Source.DEFAULT: "the default",
            Source.GLOBAL: "set in the chart values",
            Source.WORKSPACE: "set on the workspace",
        }[self]


@dataclass(frozen=True)
class Policy:
    advance: Advance = Advance.ON_COMMENT
    advance_from: Source = Source.DEFAULT


def resolve(global_advance: str | None, workspace_advance: str | None) -> Policy:
    """The policy one conversation runs under. The workspace's value wins, then the chart's.

    Empty and None both mean unset: an empty chart value is how a consumer says "the default".
    """
    if workspace_advance:
        return Policy(Advance(workspace_advance), Source.WORKSPACE)
    if global_advance:
        return Policy(Advance(global_advance), Source.GLOBAL)
    return Policy()
