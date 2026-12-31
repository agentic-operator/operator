"""What the operator says to people: on the issue, and in a conversation's status.

Every string here goes through ``_()`` (``common.i18n``) so it can be translated without a code
change; the operator's log lines stay English and live where they are logged.

What a person can do next is never written here as a fixed sentence. It is the policy's
guidance -- what the flow that runs would do -- rendered by ``next_steps``, so a flow other than
the default is never described as the default.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from agentic_operator.common import attribution
from agentic_operator.common.i18n import _
from agentic_operator.common.text import bounded
from agentic_operator.models.crd import PlanStep
from agentic_operator.operator.cost import shown_amount


def turn_comment(
    role: str, level: int, text: str, amount: float | None, currency: str,
    pushed: tuple[str, str] | None = None, plan: str | None = None,
    capped: tuple[float, float] | None = None,
) -> str:
    """A turn's comment as the operator posts it, above its marker: the role's name and level,
    what the agent wrote, what the turn pushed and what it cost. ``text`` is model output, so
    any marker-shaped line in it goes before ours is added -- two markers would make the comment
    ambiguous. ``pushed``: the commit and the branch the broker saw this turn's push move, in
    the operator's words, beside the agent's (#35). A bare commit id, which the code host links.
    ``plan``: the plan the turn proposes, whole (``proposed``), the one still standing
    (``still_standing``), or that there is none (``no_plan``) -- outside the bound on the agent's
    text, so it is never cut.
    ``amount``: the turn's share of the model gateway's count; None when the gateway could not
    be read as the turn ended. ``capped``: for a turn the cap stopped, what the issue has spent
    and its cap, by the gateway's count -- amounts that tell spent from cap, and never
    Claude Code's own figure, which misprices a model it does not know."""
    lines = [f"**{role} (L{level})**", "", bounded(attribution.strip(text)), ""]
    if plan:
        lines += [plan, ""]
    if pushed is not None:
        commit, branch = pushed
        lines += [_("_Pushed {commit} to `{branch}`._").format(commit=commit[:8], branch=branch),
                  ""]
    if amount is None:
        # Said outright: an unread cost must never look like a free turn.
        lines.append(_(
            "_What this turn spent could not be read from the model gateway. The gateway still "
            "counts it against this issue's budget._"
        ))
    elif capped is not None:
        spent, cap = capped
        lines.append(_(
            "_Spend this turn: ~{amount} {currency}. This issue has spent {spent} of its {cap} "
            "{currency} budget._"
        ).format(amount=shown_amount(amount), spent=shown_amount(spent),
                 cap=shown_amount(cap), currency=currency))
    else:
        lines.append(_("_Spend this turn: ~{amount} {currency}_").format(
            amount=shown_amount(amount), currency=currency))
    return "\n".join(lines)


def plan_text(steps: Sequence[PlanStep], heading: str) -> str:
    """A plan as the issue thread shows it, under ``heading``. It is what a person sees of the
    staffing before it spends money, so it names every role, level and objective -- one way for
    the plan a planner proposes and the plan that still stands. The objectives are the
    planner's text, so a marker-shaped line in one goes: two markers would make the comment
    ambiguous."""
    lines = [heading, ""]
    lines += [
        f"{s.order}. **{s.role}** L{s.level} - {s.objective or _('(no objective given)')}"
        for s in steps
    ]
    return attribution.strip("\n".join(lines))


def proposed(steps: Sequence[PlanStep]) -> str:
    """The plan a planning turn proposes, whole: the comment's own text is bounded and the plan
    is not, so an approval approves no step the thread does not show."""
    return plan_text(steps, _("**Plan**"))


def still_standing(steps: Sequence[PlanStep], after: str) -> str:
    """The plan a person's next move acts on, when a planning turn wrote none -- its revision
    rejected, a question asked, the turn cut off -- and what each move does with it, from the
    flow: so an approval approves the plan the thread shows."""
    shown = plan_text(steps, _("**This plan still stands:**"))
    return "\n\n".join(part for part in (shown, after) if part)


def no_plan(after: str, has_one: bool) -> str:
    """That a planning turn wrote no plan, and what each move does from there, from the flow. The
    planner's own text may read as a plan, so it is said whatever that text says (#94).
    ``has_one``: the conversation holds a plan already, approved, under way or finished. Then only
    a new one is missing: there may be a step to start or resume."""
    said = (_("**There is no new plan.**") if has_one
            else _("**There is no plan yet**, so there is nothing to approve or start."))
    return "\n\n".join(part for part in (said, after) if part)


def thread_edited(count: int, ids: str) -> str:
    return _(
        "{count} comment(s) posted by this agent were edited after posting (id: {ids}). The "
        "recorded signature no longer matches the content, so the thread can no longer be "
        "trusted as the conversation's history."
    ).format(count=count, ids=ids)


def comment_not_posted(error: str) -> str:
    """The status message while a turn's comment cannot be posted, and its outcome waits."""
    return _(
        "The turn's comment could not be posted ({error}); its outcome waits for it, and the "
        "operator tries again within five minutes."
    ).format(error=error)


def _acts(events: Sequence[str], command: str | None) -> str:
    """The acts that make one move, as a person would do it.

    A comment is how people talk to it, so when a comment makes a move, the label and the
    approval command that make the same move are not listed beside it: they are comments by
    another name, and naming them would bury the one thing to do.
    """
    if "commented" in events:
        return _("a comment")
    phrases = {
        "approval-command": _("the approval command `{command}`").format(command=command or ""),
        "relabelled": _("applying the trigger label again"),
        "created": _("applying the trigger label"),
    }
    return _(", or ").join(phrases.get(e, e) for e in events)


def _effect(run: str | None, to: str | None) -> str:
    by_run = {
        "planner": _("sends it to the planner"),
        "first-step": _("starts the plan"),
        "next-step": _("starts the next step"),
        "same-step": _("resumes the step"),
    }
    if run in by_run:
        return by_run[run]
    by_state = {
        "plan-approved": _("approves the plan"),
        "failed": _("stops the work"),
    }
    return by_state.get(str(to), _("moves it to {state}").format(state=to))


def next_steps(guidance: Sequence[Mapping[str, Any]], command: str | None,
               spent: bool = False) -> str:
    """What a person can do next, one sentence per move, from the policy's guidance. ``spent``:
    the issue has spent its budget, so the moves that start a turn come after what has to happen
    first: until somebody raises it, none starts (``not_started``)."""
    if not guidance:
        return _("Nothing a person does moves this conversation on.")
    moves: dict[tuple[Any, ...], list[str]] = {}
    for g in guidance:
        moves.setdefault((g["rule"], g.get("requires"), g.get("run"), g.get("to")), []).append(
            g["event"])
    whom = {
        "member": _(" from a member or above"),
        "approver": _(" from an approver or above"),
        "owner": _(" from an owner"),
    }
    lines: list[str] = []
    held: list[str] = []
    for (_rule, requires, run, to), events in moves.items():
        who = whom.get(str(requires), "") if requires else ""
        line = _("{acts}{who} {effect}.").format(
            acts=_acts(events, command), who=who, effect=_effect(run, to))
        (held if spent and run else lines).append(line[:1].upper() + line[1:])
    parts = ["\n".join(lines)]
    if held:
        parts += [_("This issue's budget is spent. Once it is raised (`budget.perIssueHardCap` on "
                    "the workspace):"), "\n".join(held)]
    return "\n\n".join(part for part in parts if part)


def approved(starting: bool, after: str) -> str:
    """The comment that records an approval. ``after``: what happens next, from the flow."""
    if starting:
        return _("**Plan approved.** Its first step is starting.")
    return "\n\n".join([_("**Plan approved.**"), after])


def not_started(reason: str, facts: Mapping[str, Any], after: str) -> str:
    """Why the operator did not start the turn the flow asked for. ``after``: what a person can
    do from here, from the flow."""
    if reason == "budget-exhausted":
        why = _(
            "This issue has spent {spent} of its {cap} {currency} budget "
            "(`budget.perIssueHardCap` on the workspace). Raise the cap to go on."
        ).format(spent=shown_amount(facts["spent"]), cap=shown_amount(facts["cap"]),
                 currency=facts["currency"])
    elif reason == "no-model":
        why = _(
            "Role `{role}` has no model for level {level}: set `seniorityModels` on the workspace "
            "or `modelOverrideByLevel` on the role."
        ).format(role=facts["role"], level=facts["level"])
    elif reason == "model-unpriced":
        why = _(
            "This release of the operator has no price for model `{model}`, so the model "
            "gateway could not count what its calls cost against this issue's budget. Choose a "
            "model this release prices (the README's Levels and models), or upgrade the operator."
        ).format(model=facts["model"])
    elif reason == "no-planner":
        why = _(
            "The workspace names no planning role (`triage.roleName`), so nothing can plan this "
            "issue."
        )
    elif reason == "too-large":
        why = _(
            "This issue is too long to hand to an agent: without a single comment of its thread, "
            "the turn's input takes {size} bytes, over the {limit} a turn's input can hold. "
            "Shorten the issue's description to go on."
        ).format(size=facts["size"], limit=facts["limit"])
    elif reason == "runtime-missing" and facts["named"]:
        why = _(
            "This workspace's `runtimeName` is `{runtime}`, and no AgentRuntime has that name: "
            "ask a cluster admin to create it, or change `runtimeName`."
        ).format(runtime=facts["runtime"])
    elif reason == "runtime-missing":
        why = _(
            "This workspace names no runtime, and the chart's default AgentRuntime, `{runtime}`, "
            "is missing: upgrade or reinstall the chart to restore it."
        ).format(runtime=facts["runtime"])
    elif reason == "thread-edited":
        why = " ".join([thread_edited(facts["count"], facts["ids"]), _(
            "No agent reads it: restore the original text, or delete the edited comment, to go "
            "on.")])
    else:
        why = _("The operator's log says why.")
    return "\n\n".join(part for part in (_("**No turn started.**"), why, after) if part)


def merge_request_ready(url: str, branch: str, updated: bool, after: str) -> str:
    """The comment that hands a completed plan's work to a person. ``updated``: a merge request
    was already open for the branch. ``after``: what a person can do from here, from the flow."""
    if updated:
        head = _("**Merge request updated** with the follow-up work: {url}, from branch "
                 "`{branch}`.").format(url=url, branch=branch)
    else:
        head = _("**Ready for review:** merge request {url}, from branch `{branch}`.").format(
            url=url, branch=branch)
    # Comments on the merge request reach no agent yet (#24): say where feedback goes.
    rest = _("Merging it closes this issue. Feedback goes on this issue, not on the merge "
             "request.")
    return "\n\n".join(part for part in (head, rest, after) if part)


def merge_request_title(title: str) -> str:
    return _("[agent] {title}").format(title=title)


# A merge request's description lists at most this many commits; the code host lists them all.
MERGE_REQUEST_COMMITS = 50


def merge_request(commits: Sequence[str]) -> str:
    """The merge request's description: what the branch does, commit by commit -- every plan's
    work, where the plan that stands is only the last one's. Which issue merging it closes
    is the code host's to add, in its own words.

    The titles are agents' words, so they are fenced: a code host reads no mention, issue
    reference or closing pattern inside a code block, and a commit titled "Closes #42" must not
    close issue 42 when this merges.
    """
    parts = []
    if commits:
        shown = [title.replace("```", "'''") for title in commits[:MERGE_REQUEST_COMMITS]]
        parts += [_("What this branch does, commit by commit:"),
                  "\n".join(["```", *shown, "```"])]
        if len(commits) > MERGE_REQUEST_COMMITS:
            parts.append(_("...and {count} more; the code host lists them all.").format(
                count=len(commits) - MERGE_REQUEST_COMMITS))
    parts.append(_("What each step did, and why, is in the issue thread."))
    return "\n\n".join(parts)


# Closing the issue deletes the conversation and reopening starts over, whatever the flow: that
# is the receiver's, not the policy's. The branch is the code host's, and survives both.
def _start_over() -> str:
    return _("Close and reopen the issue to start over: the branch keeps what was pushed.")


def work_stopped(why: str) -> str:
    """The comment when a turn that broke stops the work. ``why``: ``runner_lost`` or
    ``runner_errored``, or nothing."""
    return "\n\n".join(part for part in (_("**The work stopped.**"), why, _start_over()) if part)


def turn_over(why: str, after: str) -> str:
    """The comment when a turn that posted none ends and the work can go on: in a flow that lets
    it go on after a turn that broke, or when a runner's report says nothing for the issue.
    ``why``: as ``work_stopped``'s. ``after``: what a person can do from here, from the flow."""
    head = _("**The turn broke.**") if why else _("**The turn is over.**")
    return "\n\n".join(part for part in (head, why, after) if part)


def stopped() -> str:
    """The answer to a person who comments on, or labels, a conversation that has stopped."""
    return "\n\n".join([_("**This work has stopped**, and no agent reads this issue now."),
                        _start_over()])


def runner_lost(cause: str, limit: str | None, deadline: int | None,
                reason: str | None = None, message: str | None = None) -> str:
    """Why a turn's runner is gone without reporting, as Kubernetes recorded it: ``cause`` is
    ``decide.Lost``'s; ``reason`` and ``message`` are its Job's Failed condition's, all there
    is when the pod is gone."""
    if cause == "out-of-memory":
        if limit:
            return _("The turn's pod ran out of memory and was killed (limit {limit}). An admin "
                     "can raise `resources.limits.memory` on the role's AgentRole.").format(
                         limit=limit)
        return _("The turn's pod ran out of memory and was killed.")
    if cause == "deadline":
        if deadline:
            return _("The turn ran past the {minutes} minutes a turn may take.").format(
                minutes=deadline // 60)
        return _("The turn ran past the time a turn may take.")
    if cause == "evicted":
        return _("The turn's pod was evicted from its node before the turn reported.")
    if cause == "deleted":
        return _("The turn's Job was deleted before the turn reported.")
    if cause == "exited":
        return _("The turn's runner exited without reporting.")
    if reason and message:
        return _("The turn's pod failed before the turn reported. Kubernetes recorded "
                 "{reason}: {message}").format(reason=reason, message=message)
    if reason:
        return _("The turn's pod failed before the turn reported. Kubernetes recorded "
                 "{reason}.").format(reason=reason)
    return _("The turn's pod failed before the turn reported; the conversation's status says "
             "what Kubernetes recorded.")


# What a runner reports is the pod's word, which its agent shares: said fenced, so no mention,
# link or closing pattern in it acts, and bounded.
_ERROR_SHOWN = 1000


def runner_errored(detail: str | None) -> str:
    """Why a turn broke, when its runner reported an error."""
    if not detail:
        return _("The turn's runner reported an error.")
    shown = detail[:_ERROR_SHOWN].replace("```", "'''")
    return "\n".join([_("The turn's runner reported an error:"), "", "```", shown, "```"])


def halted(why: str, after: str, stopped: bool) -> str:
    """The comment when an edited thread stops the work."""
    restore = _("Restore the original text, or delete the edited comment.")
    if stopped:
        # Closing the issue deletes the conversation and reopening starts over, whatever the
        # flow: that is the receiver's, not the policy's.
        restore += " " + _("Then close and reopen the issue to start over.")
    parts = [_("**Work halted: comment integrity check failed**"), why,
             _("No agent ran and nothing was spent.") + " " + restore]
    if not stopped:
        parts.append(after)
    return "\n\n".join(parts)


def refusal(
    approving: bool, facts: Mapping[str, str], required: str, workspace: str, after: str
) -> tuple[str, str]:
    """``(comment, status message)`` for a request the policy refused.

    Written for two readers: the person refused, who needs to know why and whether to try
    again, and the operator's admin, who needs to know whether the configuration is wrong.
    ``after`` is what a person can do next, from the flow.
    """
    facts = {**facts, "workspace": workspace, "required": required}
    basis = facts.get("basis")
    if basis == "lookup":
        headline = (_("**Not approved: your role could not be checked**") if approving
                    else _("**Not started: your role could not be checked**"))
        why = _(
            "The tracker did not answer when asked for the role of account `{account}` "
            "({error})."
        ).format(**facts)
        admin = _(
            "For the operator's admin: if this keeps happening, check that AgentWorkspace "
            "`{workspace}` has a valid tracker token that can read the project's members."
        ).format(**facts)
    elif basis == "role":
        headline = (_("**Not approved: your role here does not allow approving a plan**")
                    if approving
                    else _("**Not started: your role here does not allow running the agent**"))
        why = (_("Account `{account}` is `{tracker_role}` on this tracker, which this workspace "
                 "treats as `{role}`; approving a plan needs at least `{required}`.") if approving
               else _("Account `{account}` is `{tracker_role}` on this tracker, which this "
                      "workspace treats as `{role}`; this needs at least `{required}`.")
               ).format(**facts)
        admin = (_("For the operator's admin: AgentWorkspace `{workspace}` maps tracker roles in "
                   "`spec.tracker.{driver}.authority`. If `{tracker_role}` should be allowed, map "
                   "it to `{required}` or above there.") if facts.get("map") == "workspace"
                 else _("For the operator's admin: AgentWorkspace `{workspace}` sets no role "
                        "map, so the built-in default for {driver} applies. If `{tracker_role}` "
                        "should be allowed, set `spec.tracker.{driver}.authority` and map it to "
                        "`{required}` or above.")).format(**facts)
    elif basis == "unattributed":
        headline = (_("**Not approved: the tracker did not say who approved**") if approving
                    else _("**Not started: the tracker did not say who asked**"))
        why = _("The action that asked for this is not attributed to an account, and this "
                "workspace only acts on what it can credit to someone.")
        admin = _(
            "For the operator's admin: if this tracker can never attribute this kind of action, "
            "`spec.tracker.{driver}.requireAttributedTrigger: false` on AgentWorkspace "
            "`{workspace}` accepts it, at the cost of not knowing who asked."
        ).format(**facts)
    elif basis == "operator" and facts.get("known_by") == "token":
        headline = (_("**Not approved: the operator's own account cannot approve a plan**")
                    if approving
                    else _("**Not started: the operator's own account cannot start work**"))
        why = _("Account `{account}` is the one this operator's tracker token acts as. It "
                "never counts as a person, whatever its role on this tracker, so nothing done "
                "with that token starts or approves work.").format(**facts)
        admin = _(
            "For the operator's admin: someone or something acted with the tracker token of "
            "AgentWorkspace `{workspace}`. A person should act with their own account; if "
            "nobody meant to, replace that token."
        ).format(**facts)
    elif basis == "operator":  # the account only the workspace names as the operator's own
        headline = (_("**Not approved: the operator's own account cannot approve a plan**")
                    if approving
                    else _("**Not started: the operator's own account cannot start work**"))
        why = _("Account `{account}` is the one AgentWorkspace `{workspace}` names as this "
                "operator's own. It never counts as a person, whatever its role on this "
                "tracker.").format(**facts)
        admin = _(
            "For the operator's admin: `spec.tracker.{driver}.operatorAccountIdentifier` on "
            "AgentWorkspace `{workspace}` names account `{account}`. If that is a person's "
            "account, set it to the one the tracker token acts as."
        ).format(**facts)
    else:  # absent: the plan has no approver to rest on
        headline = _("**Not started: nobody approved this plan**")
        why = _("This moves on by itself only on the authority of whoever approved the plan, "
                "and nobody did -- the approval gate was turned on after the plan started.")
        admin = _(
            "For the operator's admin: approving the plan with the approval command, or a "
            "comment from someone allowed, continues it."
        )
    nothing = _("Nothing ran and nothing was spent, and the conversation is unchanged.")
    comment = "\n\n".join(part for part in (headline, why, nothing, after, admin) if part)
    return comment, why
