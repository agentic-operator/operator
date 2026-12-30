"""What the broker tells a runner about the turn it takes the runner's pod for.

One definition for both sides: the broker answers ``GET /whoami`` with it, and the runner reads
it before anything is spent (docs/DESIGN.md#the-broker).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel

# The runner's release, when it asks the broker who it is and when it reports. The broker serves
# only a runner of its own release there (README.md#runtimes): an image an admin built FROM an
# older runner and did not rebuild is refused before it spends, and the issue is told what to
# rebuild.
RUNNER_VERSION_HEADER = "X-Agentic-Runner-Version"

# What a role's capabilities.scm lets its turn's pod do through the broker: nothing, fetch, or
# fetch and push its conversation's branch.
Access = Literal["none", "read", "write"]
ACCESS: tuple[Access, ...] = ("none", "read", "write")


class BrokerTurn(BaseModel):
    """The turn a pod is, as the broker worked it out from the pod itself and the cluster.

    camelCase on the wire; unknown fields refused, since the broker and the runner come from
    one release and a field one of them does not know is a bug."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")

    conversation: str
    turn: int
    # The plan step it works on, by position from 0; None on a planning turn.
    step: int | None = None
    role: str
    # What its role's capabilities.scm lets it do with the repository.
    scm: Access
    # The one branch it may push: the conversation's, worked out from its workspace.
    branch: str
