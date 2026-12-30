"""Who may make the operator spend, in the operator's own vocabulary.

The operator defines four roles, derived from the transitions a *person* can cause. Every
tracker has its own words for standing -- GitLab access levels, GitHub repo permissions, Trello
board roles -- and the mapping between the two is **consumer configuration**, not driver logic:
a driver reports the fact ("this account is a developer"), the consumer sets the policy ("a
developer may request work here").

Hardcoding that mapping in a driver would be an opinion about someone else's organisation.
Plenty of teams keep product managers at a low tracker level precisely so they cannot push, yet
those are exactly the people who should be able to direct an agent.
"""

from __future__ import annotations

from agentic_operator.common.logging import get_logger

log = get_logger(__name__)

# Ordered, least to most. Each role includes everything below it.
ROLES = ("none", "member", "approver", "owner")

# What each role unlocks. Fixed by design, not configurable: a consumer who wants their members
# to approve spend maps them to `approver` rather than re-pointing a capability.
REQUEST_WORK = "member"
APPROVE_SPEND = "approver"
ADMINISTER = "owner"

# Starting points only, and deliberately conservative -- override per workspace. Every level the
# provider currently defines is listed, so a normal install produces no warnings and an unmapped
# role really does mean "something I have never heard of".
DEFAULTS: dict[str, dict[str, str]] = {
    # Keys are python-gitlab AccessLevel names, lowercased: the driver reports them verbatim.
    "gitlab": {
        "admin": "owner",
        "owner": "owner",
        "maintainer": "approver",
        "developer": "member",
        "security_manager": "none",
        "reporter": "none",
        "planner": "none",
        "guest": "none",
        "minimal_access": "none",
        "no_access": "none",
    },
    "github": {
        "admin": "owner",
        "maintain": "approver",
        "write": "member",
        "triage": "none",
        "read": "none",
    },
}


def at_least(role: str, minimum: str) -> bool:
    """True when ``role`` meets ``minimum``. An unrecognised role is treated as 'none'."""
    try:
        return ROLES.index(role) >= ROLES.index(minimum)
    except ValueError:
        return False


def resolve(tracker_role: str | None, mapping: dict[str, str] | None, driver: str) -> str:
    """Map a tracker's own role onto an operator role.

    ``mapping`` is the consumer's, or None to use this driver's default. A consumer-supplied
    mapping REPLACES the default rather than merging with it: a partial map means the levels
    left out were not considered, and the operator says so rather than quietly filling them in
    with an opinion the consumer never expressed.

    An unmapped role resolves to 'none' -- it can cause nothing -- and is logged, because a
    silent denial hides a configuration mistake. Silence must never grant authority, but it
    must not hide either. An account with no role on the tracker (the drivers' ``none``) has
    none to map: no mistake, and not logged as one.
    """
    table = DEFAULTS.get(driver, {}) if mapping is None else mapping
    if not tracker_role:
        return "none"
    role = tracker_role.strip().lower()
    mapped = table.get(role)
    if mapped is None:
        if role != "none":
            log.warning(
                "tracker role is not mapped to an operator role; ignoring the account",
                extra={"context": {"driver": driver, "tracker_role": tracker_role,
                                   "mapped": sorted(table), "using_defaults": mapping is None}},
            )
        return "none"
    if mapped not in ROLES:
        log.error(
            "tracker role maps to an unknown operator role; ignoring the account",
            extra={"context": {"tracker_role": tracker_role, "mapped_to": mapped,
                               "known": list(ROLES)}},
        )
        return "none"
    return mapped
