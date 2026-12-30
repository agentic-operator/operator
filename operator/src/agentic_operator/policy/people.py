"""Whose standing a decision rests on, looked up when the policy asks (README.md#people).

The tracker knows an account's role, the workspace's map translates it, and the policy decides
whether that is enough. The lookup is the operator's, with the workspace's tracker token, before
anything runs -- never in the pod the agent runs in, where what an agent reports about people
could not be trusted.

A ``Standing`` carries two things: ``person``, what the policy is told; and ``facts``, what a
refusal is explained from -- the account, its tracker role, what that maps to and from which
map. Fail closed: a role that cannot be had is ``lookup-failed``, and the policy refuses it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.policy import authority


@dataclass(frozen=True)
class Standing:
    person: dict[str, Any]
    facts: dict[str, str] = field(default_factory=dict)

    @property
    def stranger(self) -> bool:
        """Whether the account is known to have no role here: the agents do not read its
        comments, and what it asks for is refused without an answer on the issue. Not an
        account whose role the tracker did not say, nor the operator's own."""
        return self.facts.get("basis") == "role" and self.person["role"] == "none"

    @property
    def heard(self) -> bool:
        """Whether the account counts here: it has a role, so the agents read what it
        writes, and what it does can move the work. What nobody can be credited with counts
        where the workspace accepts it."""
        return (self.person.get("role", "none") != "none"
                or self.person.get("attribution-required") is False)


def standing(
    account: str | None,
    *,
    account_role: Callable[[str], str | None],
    ws: AgentWorkspaceSpec,
    operator: Mapping[str, str],
) -> Standing:
    """The standing of ``account``: an account id, or None when the tracker named nobody.
    ``operator``: the ids the operator's own account goes by, which never stands, each with
    what says so -- ``token`` or ``configured`` -- for the refusal to say."""
    driver = ws.tracker.driver or ""
    if not account:
        # Whether that is acceptable is the workspace's to say, in writing
        # (tracker.<driver>.requireAttributedTrigger), and the policy's to apply.
        return Standing(
            {"basis": "unattributed",
             "attribution-required": ws.tracker.require_attributed_trigger},
            {"basis": "unattributed", "driver": driver},
        )
    if account in operator:
        # Whatever its role on the tracker: what is done with its token -- a label a
        # person applied with it, a /label an agent's text once carried -- is nobody's
        # act. To the policy it holds "none", which no flow may require (the catalog's floor),
        # so it is refused as any role short of a rule's is; the refusal says whose it is.
        return Standing(
            {"basis": "role", "role": "none"},
            {"basis": "operator", "account": account, "known_by": operator[account],
             "driver": driver},
        )
    try:
        tracker_role = account_role(account)
    except Exception as exc:
        return Standing(
            {"basis": "lookup-failed"},
            {"basis": "lookup", "account": account, "error": type(exc).__name__,
             "driver": driver},
        )
    role = authority.resolve(tracker_role, ws.tracker.authority, driver)
    return Standing(
        {"basis": "role", "role": role},
        {
            "basis": "role", "account": account, "tracker_role": tracker_role or "none",
            "role": role, "map": "default" if ws.tracker.authority is None else "workspace",
            "driver": driver,
        },
    )


def absent() -> Standing:
    """Nobody to rest on: the plan has no approver."""
    return Standing({"basis": "absent"}, {"basis": "absent"})
