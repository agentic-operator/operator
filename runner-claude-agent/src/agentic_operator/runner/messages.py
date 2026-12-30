"""What the runner says to people: in its turn's comment, and in the report of its turn.

Every string here goes through ``_()`` (``common.i18n``) so it can be translated without a code
change. The runner's log lines stay English and live in ``runner.main``, not here.

The runner says what happened, never what happens next: that is the policy's, and the operator
says it (``operator.messages``), from the flow that runs. The runner posts nothing itself: its
comment goes in its report, and the operator posts it.
"""

from __future__ import annotations

from agentic_operator.common.i18n import _


def outcome_unknown() -> str:
    """Why a work turn's step is reported as neither done nor blocked."""
    return _("the agent did not say whether its step is done")


def outcome_unknown_note(problems: list[str]) -> str:
    """Added to that turn's comment, so whoever reads the thread next knows."""
    note = _("**This step did not say whether it is done.**")
    return "\n".join(["", note] + [f"- {problem}" for problem in problems])


def plan_unreadable() -> str:
    """Why a planning turn whose model never produced a valid plan is a rejected plan."""
    return _("the planner could not produce a valid plan")


def no_result() -> str:
    return _("the agent produced no result")


def errored(subtype: str) -> str:
    return _("the agent reported an error ({subtype})").format(subtype=subtype)


def budget_exhausted() -> str:
    """Why a turn stopped at the per-issue cap. No amount: the runner knows none it can trust --
    what the issue spent is the model gateway's count, and the operator says it beside this.
    """
    return _(
        "the agent stopped at the per-issue budget cap with the work unfinished; raise "
        "budget.perIssueHardCap or narrow the issue"
    )


def skill_unavailable(name: str, why: str, repository: str, version: str, error: str) -> str:
    """Why a turn's agent did not run: a skill its workspace lists could not be installed.
    ``why`` is ``runner.skills.Why``."""
    if why == "missing":
        return _(
            "the workspace lists skill `{name}`, but this namespace has no AgentSkill of that name"
        ).format(name=name)
    if why == "unreadable":
        return _("skill `{name}`: its AgentSkill could not be read ({error})").format(
            name=name, error=error)
    if why == "empty":
        return _("skill `{name}`: tag `{version}` of {repository} has no skills under `skills/`"
                 ).format(name=name, version=version, repository=repository)
    if why == "unusable":
        return _("skill `{name}`: tag `{version}` of {repository} could not be installed ({error})"
                 ).format(name=name, version=version, repository=repository, error=error)
    return _("skill `{name}`: tag `{version}` of {repository} could not be fetched ({error})"
             ).format(name=name, version=version, repository=repository, error=error)


def gateway_key_unknown(waited: float) -> str:
    """The model gateway still did not know the issue's key when the turn stopped waiting."""
    return _(
        "the model gateway did not know this issue's key after {seconds:.0f} seconds: the "
        "operator writes it there before each turn, and a cluster admin can see in the "
        "gateway's log whether its configuration was loaded"
    ).format(seconds=waited)


def gateway_budget_spent() -> str:
    """The model gateway refuses the issue's calls: its budget is spent."""
    return _("this issue's budget is spent at the model gateway (`budget.perIssueHardCap` on the "
             "workspace)")


def did_not_run(why: str) -> str:
    """The comment of a turn whose agent never ran."""
    return _("**The agent did not run:** {why}. Nothing was spent.").format(why=why)


def cut_off(why: str) -> str:
    """Added to the turn's comment when the turn stopped before its work was done."""
    return _("**This turn stopped before its work was done:** {why}.").format(why=why)


def turn_cap_reached(turns: int) -> str:
    return _(
        "the agent stopped at its turn cap after {turns} turns with the work unfinished; raise "
        "the level's maxTurns or narrow the issue"
    ).format(turns=turns)
