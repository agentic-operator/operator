"""Deciding what happens to a conversation, by asking the policy (README.md#the-decision-flow).

Every wake comes here: a conversation created, a comment or a label (the receiver's poke), a
turn whose Job has ended. ``handle`` names the event, gathers the facts, asks OPA -- again with
a person's standing when the rule that answers rests on one -- checks the thread before a move,
carries the answer out, logs it, and, after a turn's outcome, asks once more with
``turn-ended``. Nothing here decides: every branch below is on OPA's answer.

**Fail closed.** OPA unreachable, an answer that is not a decision, a precondition a turn cannot
meet: nothing is written, nothing starts, the decision is logged as failed, and the next wake
asks again.

**One writer.** Every write is guarded on the state and turn it was decided from, so two wakes
deciding the same event start one turn: the second finds the world moved and stops.

**Announce, then record.** An approval or a halt is said on the issue before it is written: a
comment that fails to post records nothing, and the next wake asks again. Recorded first, a
lost announcement would let a later comment re-read the same approval command as a new one.
The merge request a completed plan opens is the same: opened, then recorded. So is a turn's
own comment, which its runner reports and the operator posts (``post_turn_comment``), before
anything is decided on the turn's outcome -- a planner turn that wrote no plan asks only where
its outcome leads, to say in that comment what a person can do there.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, cast

import kopf
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common import attribution, jobs
from agentic_operator.common.logging import get_logger
from agentic_operator.common.text import bounded
from agentic_operator.common.version import __version__
from agentic_operator.kube import conversation_status
from agentic_operator.models.crd import (
    AgentConversationStatus,
    AgentWorkspaceSpec,
    TurnReport,
)
from agentic_operator.models.events import Comment, WorkItem
from agentic_operator.models.turn import TurnInput
from agentic_operator.operator import gateway, keys, messages
from agentic_operator.operator.messages import thread_edited
from agentic_operator.policy import apply, events, people
from agentic_operator.policy.facts import facts as facts_of
from agentic_operator.policy.facts import plan as plan_of
from agentic_operator.policy.opa import Opa, PolicyError
from agentic_operator.providers import scm_provider, tracker_provider
from agentic_operator.providers.github import GitHubNotImplementedError
from agentic_operator.workflow.policy import Policy

log = get_logger(__name__)

# The status fields a decision writes. All of them, always: an absent key in a merge patch
# means "leave it", so a field a decision cleared must go out as an explicit null.
DECIDED = (
    "state", "lastTransition", "phase", "waitingFor", "message", "plan", "planApprovedBy",
    "spend", "branch", "mergeRequestUrl", "mergeRequestCommit", "complexity", "conditions",
    "turn", "pvcName", "operatorVersion",
)


class NotStarted(kopf.PermanentError):
    """A turn the operator will not start, and why: logged in English, and said on the issue in
    the person's words (``messages.not_started``). Mechanism, not policy -- a turn with no money
    left, no model for its level, nothing to plan it, an issue too long to hand to an agent or
    a thread whose agent comments were edited cannot do useful work, whatever the flow said.
    ``reason`` is ``budget-exhausted``, ``no-model``, ``no-planner``, ``too-large``,
    ``thread-edited`` or ``runtime-missing``."""

    def __init__(self, reason: str, logged: str, **facts: Any) -> None:
        super().__init__(logged)
        self.reason = reason
        self.facts = facts


class RoleUnknown(Exception):
    """The tracker does not say what role an account has here."""


class Launcher(Protocol):
    """Starting a turn: the operator's, since a turn is a Job, a volume and an input
    (operator.main)."""

    def prepare(
        self, namespace: str, name: str, ws: AgentWorkspaceSpec,
        status: AgentConversationStatus, run: str, step_index: int | None, tracker: Tracker,
    ) -> Any: ...

    def launch(self, body: kopf.Body, ws: AgentWorkspaceSpec, prepared: Any, turn: int) -> Any: ...


def tracker_token(namespace: str, ws: AgentWorkspaceSpec) -> str:
    """The workspace's tracker token, from its Secret; empty when the workspace names none."""
    ref = ws.tracker.gitlab or ws.tracker.github
    token_ref = ref.token_secret_ref if ref else None
    return kube.secret_value(namespace, token_ref.name, token_ref.key) if token_ref else ""


@dataclass
class Tracker:
    """The workspace's tracker, opened only if a decision needs it, and read once per wake."""

    namespace: str
    ws: AgentWorkspaceSpec
    work_item_id: str
    _provider: Any = None
    _comments: list[Comment] | None = None
    _work_item: WorkItem | None = None
    _self_id: str | None = None
    _self_read: bool = False
    _key: str | None = field(default=None)
    _key_read: bool = False
    _standings: dict[str | None, people.Standing] = field(default_factory=dict)
    # The comments this wake has posted, by id: the operator's own, whatever account the
    # workspace names as its own and whether or not the tracker says whose the token is.
    posted: set[str] = field(default_factory=set)

    def provider(self) -> Any:
        if self._provider is None:
            self._provider = tracker_provider(self.ws, tracker_token(self.namespace, self.ws))
        return self._provider

    def comments(self) -> list[Comment]:
        if self._comments is None:
            self._comments = self.provider().list_comments(self.work_item_id)
        return self._comments

    def work_item(self) -> WorkItem:
        if self._work_item is None:
            self._work_item = self.provider().get_work_item(self.work_item_id)
        return self._work_item

    def account_role(self, account: str) -> str | None:
        role: str | None = self.provider().account_role(account)
        return role

    def standing(self, account: str | None) -> people.Standing:
        """The standing of ``account`` here, asked for once per wake: one answer holds for all
        that the wake makes of the account -- whom it hears, what it decides, what the agents
        read."""
        if account not in self._standings:
            self._standings[account] = people.standing(
                account, account_role=self.account_role, ws=self.ws, operator=self.own())
        return self._standings[account]

    def heard(self) -> list[Comment]:
        """What the agents read of the thread: the operator's own comments, and those of
        people who have a role here -- the one they hold now, whenever they wrote.

        Raises ``RoleUnknown`` when the tracker does not say an author's. Left out, a
        colleague's correction would be lost without a word; read, it could be a stranger's.
        """
        own, heard, strangers = self.own(), [], []
        for comment in self.comments():
            if comment.system:
                continue
            if comment.author_id not in own:
                standing = self.standing(comment.author_id)
                if standing.person["basis"] == "lookup-failed":
                    raise RoleUnknown(f"the tracker does not say the role of account "
                                      f"{comment.author_id}, who commented on the issue")
                if not standing.heard:
                    strangers.append(comment.author_id)
                    continue
            heard.append(comment)
        if strangers:
            log.info("comments of accounts without a role here are left out of what the agents "
                     "read", extra={"context": {"issue": self.work_item_id,
                                                "accounts": list(dict.fromkeys(strangers))}})
        return heard

    def key(self) -> str | None:
        """The key that signs the turns' comments, or None when the workspace names none."""
        if not self._key_read:
            ref = self.ws.secrets.marker_signing_key_secret_ref
            self._key = kube.secret_value(self.namespace, ref.name, ref.key) if ref else None
            self._key_read = True
        return self._key

    def self_id(self) -> str | None:
        """The account the tracker token acts as -- who the operator's own comments are by --
        read once; None when the tracker will not say."""
        if not self._self_read:
            self._self_read = True
            try:
                self._self_id = str(self.provider().self_identity() or "") or None
            except Exception:
                self._self_id = None
        return self._self_id

    def own(self) -> dict[str, str]:
        """The ids the operator's own account goes by, each with what says so: ``token``,
        the account the tracker token acts as, when the tracker says -- so a wrong or missing
        identifier cannot lend the operator a role -- or else ``configured``, the one the
        workspace names."""
        configured, token = self.ws.tracker.operator_account_identifier, self.self_id()
        return {**({configured: "configured"} if configured else {}),
                **({token: "token"} if token else {})}

    def inert(self, text: str) -> str:
        """``text`` as the tracker must receive it to run none of it as a command, and to
        hide none of it from its reader."""
        inert: str = self.provider().inert(text)
        return inert

    def visible(self, text: str) -> str:
        """``text`` as a person reading the tracker sees it: what the agents read."""
        seen: str = self.provider().visible(text)
        return seen

    def edited(self) -> list[Comment]:
        """The turns' comments edited after posting (``attribution.edited``)."""
        if self.key():
            self.self_id()
        return attribution.edited(self.comments(), self._self_id, self.key())

    def say(self, body: str) -> str | None:
        """Post ``body``; the provider's id for it, or None when it gives none. The thread read
        before is stale from here, so the next read lists it again."""
        posted: str | None = self.provider().post_comment(self.work_item_id, body)
        if posted is not None:
            self.posted.add(posted)
        self._comments = None
        return posted

    def title(self) -> str:
        return str(self.work_item().title)


@dataclass(frozen=True)
class Engine:
    """The policy as the operator holds it: the OPA that decides, its catalog, its revision."""

    opa: Opa
    catalog: Mapping[str, Any]
    revision: str | None

    @property
    def initial(self) -> str:
        """Where a conversation is before its first decision, which has stored none yet."""
        [state] = [s for s, v in self.catalog["states"].items() if v["kind"] == "initial"]
        return str(state)

    def kind(self, state: str) -> str:
        return str(self.catalog["states"][state]["kind"])

    def kinds(self) -> dict[str, str]:
        return {s: str(v["kind"]) for s, v in self.catalog["states"].items()}

    def event_kind(self, event: str) -> str:
        return str(self.catalog["events"][event]["kind"])


@dataclass(frozen=True)
class Lost:
    """Why a turn's runner is gone without having reported, from what Kubernetes kept: its Job,
    and the Job's pod while there is one.

    ``cause`` is ``deleted``, ``deadline``, ``out-of-memory``, ``evicted``, ``failed`` or
    ``exited``; ``why`` says it in English, for the status and the log. The issue hears it in
    the person's words (``messages.runner_lost``)."""

    cause: str
    why: str
    limit: str | None = None  # the runner's memory limit, when it ran out of memory
    deadline: int | None = None  # the seconds its Job may run, when it ran past them
    # The Job's Failed condition, as Kubernetes recorded it: the cause there is when the pod is
    # gone and said nothing of its own.
    reason: str | None = None
    message: str | None = None


@dataclass
class Wake:
    """What woke the conversation: created, comment, label, or turn (its Job ended)."""

    kind: str
    lost: Lost | None = None  # for a turn: why its runner is lost, if it is


def handle(
    namespace: str,
    name: str,
    wake: Wake,
    *,
    policy: Engine,
    launcher: Launcher,
    workflow: Callable[[AgentWorkspaceSpec], Policy],
    source: str,
) -> None:
    """Decide what ``wake`` does to the conversation, and carry it out."""
    try:
        cr = kube.get_cr(kube.CONVERSATIONS, namespace, name)
    except ApiException as exc:
        if exc.status == 404:
            return  # the conversation went first; its Jobs follow by ownerReference
        raise
    body = kopf.Body(cast(kopf.RawBody, cr))
    status = AgentConversationStatus.model_validate(cr.get("status") or {})
    spec = cr.get("spec") or {}
    ws = AgentWorkspaceSpec.model_validate(
        kube.get_cr(kube.WORKSPACES, namespace, str(spec.get("workspaceRef")))["spec"]
    )
    tracker = Tracker(namespace, ws, str((spec.get("workItem") or {}).get("id")))
    state = status.state or policy.initial
    step = _Step(namespace, name, body, ws, tracker, policy, launcher, workflow(ws), spec, source)

    if wake.kind == "turn":
        event = events.turn_outcome(status)
        report = status.last_turn if event != "runner-lost" else None
        # What the turn spent is what the gateway counted past what the issue had recorded, and
        # the fee of the web searches it reported, which the gateway cannot count -- never less
        # than nothing. The runner reports no figure: the gateway unread, it is unknown.
        searches = status.spend.web_searches + (report.spend.web_searches if report else 0)
        metered = step.metered(searches)
        if report is not None:
            amount = (None if metered is None
                      else max(0.0, round(metered - (status.spend.amount or 0.0), 4)))
            # Whatever the policy then makes of it: the turn's comment is its record on the
            # issue, said before anything follows from it.
            report = step.post_turn_comment(report, amount=amount, spent=metered)
            if report is None:
                return
        step.forget_input(status.turn)
        # Why the runner is lost says nothing about a turn that reported.
        lost = None if report else wake.lost
        detail = report.detail if report else (lost.why if lost else None)
        step.decide(status, state, event, actor=None, report=report, detail=detail, lost=lost,
                    metered=metered)
        return

    if wake.kind == "comment":
        step.requests(status, state)
        return

    # created, label: the label leaves no trace in the thread, so the receiver recorded who.
    event = "created" if wake.kind == "created" else "relabelled"
    step.decide(status, state, event, actor=spec.get("triggeredBy"), report=None, detail=None)


@dataclass
class _Step:
    namespace: str
    name: str
    body: kopf.Body
    ws: AgentWorkspaceSpec
    tracker: Tracker
    policy: Engine
    launcher: Launcher
    workflow: Policy
    spec: Mapping[str, Any]
    source: str

    # --- hearing ----------------------------------------------------------------------------

    def requests(self, status: AgentConversationStatus, state: str) -> None:
        """Decide what people said on the issue since the operator last spoke there, whatever
        comment woke it (``policy.events``).

        A refusal said on the issue is the operator's last comment, so the next wake takes all
        that stands before it as answered: an approver's command sent moments after a
        colleague's, who may not approve, too. So what else was said is decided here, before
        the wake ends.
        """
        tracker, own = self.tracker, self.tracker.own()
        # Before its first decision, a label may have been refused without a word.
        since = self.body.metadata.creation_timestamp if state == self.policy.initial else None
        settled = events.settled(tracker.comments(), own, since)
        refused = False
        while said := events.comment(
                tracker.comments(), self.ws, own=own, settled=settled | tracker.posted,
                stranger=lambda account: tracker.standing(account).stranger):
            event, comment = said
            refused = self.decide(status, state, event, actor=comment.author_id, report=None,
                                  detail=None)
            if not refused:
                return
            settled.add(comment.id)
        if not refused:
            self.nobody_spoke()

    def nobody_spoke(self) -> None:
        """A comment woke the conversation, and none on the issue asks for anything."""
        configured, token = self.ws.tracker.operator_account_identifier, self.tracker.self_id()
        if token is not None and token != configured:
            # The receiver skips the comments of the account the workspace names as the
            # operator's own; named wrongly, the operator's own comments wake it.
            log.warning(
                "the operator's own comments wake it: the workspace's operatorAccountIdentifier "
                "names another account than the tracker token's; they are nobody's request",
                extra={"context": {"conversation": self.name, "token_account": token,
                                   "configured": configured}})
            return
        log.info("nobody has said anything since the operator last spoke: the comment that woke "
                 "the conversation is deleted, or an older one was edited",
                 extra={"context": {"conversation": self.name}})

    # --- asking -----------------------------------------------------------------------------

    def ask(
        self, status: AgentConversationStatus, state: str, event: str, actor: str | None
    ) -> tuple[dict[str, Any], people.Standing | None, dict[str, str]]:
        facts = facts_of(status, self.ws, self.workflow)
        answer = self.policy.opa.decide(state, event, facts)
        standing = None
        if answer["outcome"] == "needs-person":
            standing = self.standing(status, event, str(answer["as"]), actor)
            answer = self.policy.opa.decide(state, event, facts, standing.person)
        return answer, standing, facts

    def standing(
        self, status: AgentConversationStatus, event: str, whose: str, actor: str | None
    ) -> people.Standing:
        """The standing the rule that answers ``event`` is judged by: that of ``whose`` it
        names -- unless a person did it who does not count here. A flow may rest a step on the
        labeller or the plan's approver, so that any colleague can start it; that lets in no
        account without a role, nor the operator's own."""
        if self.policy.event_kind(event) == "person":
            did = self.tracker.standing(actor)
            if not did.heard:
                return did
        if whose == "plan-approver":
            account = status.plan_approved_by
            if not account:
                return people.absent()
        elif whose == "labeller":
            account = self.spec.get("triggeredBy")
        else:
            account = actor
        return self.tracker.standing(account)

    # --- deciding ---------------------------------------------------------------------------

    def decide(
        self,
        status: AgentConversationStatus,
        state: str,
        event: str,
        *,
        actor: str | None,
        report: TurnReport | None,
        detail: str | None,
        lost: Lost | None = None,
        metered: float | None = None,
    ) -> bool:
        """Ask the policy what ``event`` does, and do it. True when that was a refusal, said on
        the issue and recorded: whatever else people said there is still to be decided."""
        try:
            answer, standing, facts = self.ask(status, state, event, actor)
        except PolicyError as exc:
            self.log(status, state, event, {"outcome": "failed"}, failed=str(exc), actor=actor,
                     detail=detail)
            raise kopf.TemporaryError(f"the policy could not be asked: {exc}", delay=10) from exc
        asked = _Asked(facts, standing, actor, detail, lost, metered)

        outcome = answer["outcome"]
        if outcome == "ignore":
            self.log(status, state, event, answer, asked)
            if (self.policy.kind(state) == "stopped"
                    and self.policy.event_kind(event) == "person"):
                self.say_stopped(event, actor)
            return False
        if outcome == "refuse":
            return self.refuse(status, state, event, answer, asked)
        if outcome != "move":
            # An error: no rule, or several, answer this. A valid flow never allows it; fail
            # closed and say so.
            self.log(status, state, event, answer, asked, failed=str(answer.get("why", answer)))
            return False

        # Before a move a person caused, or one that starts a turn: is the thread still ours?
        person_caused = self.policy.event_kind(event) == "person"
        if (person_caused or answer.get("run")) and state != self.policy.initial:
            edited = self.tracker.edited()
            if edited:
                why = thread_edited(len(edited), ", ".join(c.id for c in edited))
                self.log(status, state, event, answer, asked, superseded="thread-edited")
                self.decide(status, state, "thread-edited", actor=None, report=None, detail=why)
                return False

        self.carry_out(status, state, event, answer, asked, report=report)
        return False

    def carry_out(
        self,
        status: AgentConversationStatus,
        state: str,
        event: str,
        answer: dict[str, Any],
        asked: _Asked,
        *,
        report: TurnReport | None,
    ) -> None:
        actor, detail = asked.actor, asked.detail
        run = answer.get("run")
        prepared = None
        if run:
            try:
                prepared = self.launcher.prepare(
                    self.namespace, self.name, self.ws, status, run,
                    apply.step_to_start(status, run), self.tracker,
                )
            except NotStarted as exc:
                # A turn that cannot start -- no money left, no model for the level -- is not
                # started, and the issue says why: whoever asked, or expects the plan to
                # move on by itself, would otherwise see nothing happen. Expected and explained,
                # so a warning, and not raised: kopf would log it as a failure again.
                self.log(status, state, event, answer, asked, not_started=str(exc))
                self.say_not_started(status, exc)
                return
            except kopf.PermanentError as exc:
                self.log(status, state, event, answer, asked, failed=str(exc))
                raise
            except Exception as exc:
                # The turn's input could not be read -- the tracker or the API server did not
                # answer. Nothing was created; the next wake asks again.
                self.log(status, state, event, answer, asked,
                         failed=f"could not prepare the turn: {type(exc).__name__}")
                raise

        to = str(answer["to"])
        stopped = self.policy.kind(to) == "stopped"
        try:
            if answer.get("approves"):
                self.tracker.say(messages.approved(bool(run), self.next_steps(status, answer)))
            if event == "thread-edited":
                self.tracker.say(messages.halted(
                    detail or "", self.next_steps(status, answer), stopped))
            elif self.policy.event_kind(event) == "turn-outcome":
                # Said where the person who asked is reading, or they see an agent that went
                # quiet: that a turn that broke stopped the work -- or, in a flow that goes
                # on after it, that it is over. So every turn ends with a comment of the
                # operator's, and what was asked for before it is settled (``policy.events``).
                why = _why_broke(event, report, asked.lost)
                if stopped:
                    self.tracker.say(messages.work_stopped(why))
                elif report is None or report.comment_id is None:
                    self.tracker.say(messages.turn_over(why, self.next_steps(status, answer)))
        except Exception as exc:
            self.log(status, state, event, answer, asked,
                     failed=f"could not comment: {type(exc).__name__}")
            raise kopf.TemporaryError(f"could not comment on the issue: {exc}", delay=30) from exc

        # Whatever moved it there: the code host's branch says whether there is work to review.
        handed = (self.hand_over(status, state, event, answer, asked, status.branch)
                  if to == "plan-complete" and status.branch else None)

        turn = status.turn + 1 if run else status.turn
        launched = self.launcher.launch(self.body, self.ws, prepared, turn) if run else None

        def _apply(now: AgentConversationStatus) -> bool:
            if (now.state or self.policy.initial) != state or now.turn != status.turn:
                return False  # another wake decided first, from the same world
            now.state = state
            if report is not None:
                apply.fold(now, report)
            if asked.metered is not None:
                # The gateway's count is the issue's spend. A turn that reported was given its
                # share above; one that died is given what the gateway counted, before
                # its step stops running.
                running = [i for i, s in enumerate(now.plan) if s.state == "running"]
                apply.metered(now, asked.metered,
                              running[0] if report is None and running else None)
            apply.move(now, answer, event=event, actor=actor, kinds=self.policy.kinds(),
                       policy=self.policy.revision, detail=detail or self.waiting(now, answer))
            if launched is not None:
                apply.start(now, run, job_name=launched.job, turn=turn, pvc=launched.pvc,
                            branch=launched.branch)
                if prepared is not None and prepared.metered is not None:
                    # What the gateway counted before this turn: a reopened issue's spend so
                    # far, which a new conversation had not recorded.
                    apply.metered(now, prepared.metered, None)
                if prepared is not None:
                    # A reopened issue's web searches so far, likewise: the next turn's go on
                    # from them.
                    now.spend.web_searches = max(now.spend.web_searches, prepared.web_searches)
            if handed is not None:
                now.merge_request_url, now.merge_request_commit = handed
            now.operator_version = __version__
            return True

        if not conversation_status.patch(self.namespace, self.name, _apply, DECIDED):
            self.log(status, state, event, answer, asked,
                     superseded="another decision got there first")
            return
        if stopped:
            # An Event as well as the status: `kubectl describe`, ArgoCD and cluster event
            # streams are where someone asking why the work stopped is looking.
            kopf.event(self.body, type="Warning", reason=apply.STOPPED.get(event, event),
                       message=detail or "")
        self.log(status, state, event, answer, asked)
        if self.policy.kind(state) == "running":
            # The turn is over and recorded: does the conversation move on by itself?
            fresh = AgentConversationStatus.model_validate(
                kube.get_cr(kube.CONVERSATIONS, self.namespace, self.name).get("status") or {})
            self.decide(fresh, to, "turn-ended", actor=None, report=None, detail=None)

    def hand_over(
        self,
        status: AgentConversationStatus,
        state: str,
        event: str,
        answer: dict[str, Any],
        asked: _Asked,
        branch: str,
    ) -> tuple[str, str | None] | None:
        """A completed plan's merge request, for a person to review: what to record of it --
        its URL and the commit the issue was told it shows -- or None when nothing changed.

        Opened once the code host's branch holds commits beyond the base, and said on the issue.
        Once open, updated and said again only when a turn's push has moved the branch past
        what the issue was last told (``status.mergeRequestCommit``): a follow-up that pushed
        nothing announced an update that never happened, every time.

        Said before it is recorded, so a refused comment records nothing and the next check
        says it. The operator's, with the workspace's code-host token: never the agent's, whose
        pod is where no credential belongs (docs/DESIGN.md#threat-model). Merging it is a
        person's.
        """
        context = {"conversation": self.name, "branch": branch}
        pushed = status.last_push.commit if status.last_push else None
        if status.merge_request_url and pushed == status.merge_request_commit:
            log.info("merge request unchanged", extra={"context": {
                **context, "url": status.merge_request_url, "commit": pushed}})
            return None
        try:
            code_host = self.code_host()
            commits = code_host.branch_commits(branch, self.ws.conversation.base_branch)
            if not commits:
                log.info("no merge request: the branch holds nothing beyond the base",
                         extra={"context": context})
                return None
            opened = code_host.open_or_update_merge_request(
                source=branch,
                target=self.ws.conversation.base_branch,
                title=messages.merge_request_title(self.tracker.title()),
                body=messages.merge_request(commits),
                close_work_item_id=self.tracker.work_item_id,
            )
        except GitHubNotImplementedError:
            # Its driver is a stub (#27): no branch to ask about, and no merge request to open.
            # Asking again would hold the plan's end for good.
            log.warning("no merge request: the code host's driver is not built", extra={
                "context": context})
            return None
        except Exception as exc:
            self.log(status, state, event, answer, asked,
                     failed=f"could not open the merge request: {type(exc).__name__}")
            raise kopf.TemporaryError(
                f"could not open the merge request: {exc}", delay=30) from exc
        log.info("merge request opened" if opened.created else "merge request updated",
                 extra={"context": {**context, "url": opened.url, "commit": pushed}})
        try:
            self.tracker.say(messages.merge_request_ready(
                opened.url, branch, updated=bool(status.merge_request_url) and not opened.created,
                after=self.next_steps(status, answer)))
        except Exception as exc:
            self.log(status, state, event, answer, asked,
                     failed=f"could not comment: {type(exc).__name__}")
            raise kopf.TemporaryError(
                f"could not comment on the issue: {exc}", delay=30) from exc
        return opened.url, pushed

    def code_host(self) -> Any:
        """The workspace's code host, with its token -- the one the broker pushes with."""
        ref = self.ws.code_host_token_ref()
        token = kube.secret_value(self.namespace, ref.name, ref.key) if ref else ""
        return scm_provider(self.ws, token)

    # --- the turn's comment ---------------------------------------------------------------

    def post_turn_comment(self, report: TurnReport, amount: float | None = None,
                          spent: float | None = None) -> TurnReport | None:
        """Post what the turn's agent wrote, once, and return the report as it now stands -- None
        when the conversation holds another turn's since: this wake is behind, and whatever it
        made of its turn would be said on the issue and never recorded.

        The operator's to post, so the tracker's token and the comment-signing key never enter
        a runner's pod. Under the role's name and level and signed with the marker -- from the
        input the operator wrote for the turn, never from the report, so what is signed is what
        the operator knows -- with what the turn spent: ``amount``, its share of the gateway's
        count, when the operator could read it, else unknown: the runner reports none.
        ``spent``: the issue's spend by that count, which a turn the cap stopped shows against
        the cap. Then the report's text is cleared and the comment's id recorded in its place:
        a report still holding text has not been posted, whichever wake reads it next. The
        report keeps the gateway's count too, as the comment says it.

        Read again just before it posts, so a wake holding an older read of the report finds
        it posted and posts nothing: only a comment posted and not yet recorded -- the operator
        stopped between the two, or two wakes posted within moments -- is said twice.

        A comment that cannot be posted -- the tracker refuses it, the signing key cannot be
        read -- holds the turn's outcome: nothing is recorded, ``status.message`` says why, and
        the next wake tries again.
        """
        report = _spent(report, amount)
        if not _unposted(report):
            return report
        try:
            given = self.given(report.turn)
            now, status = self.current(report.turn)
            if now is None:
                log.info("another turn has ended since: this wake decides nothing", extra={
                    "context": {"conversation": self.name, "turn": report.turn}})
                return None
            now = _spent(now, amount)
            if not _unposted(now):
                log.info("the turn's comment was posted by another wake", extra={
                    "context": {"conversation": self.name, "turn": report.turn}})
                return now
            push = status.last_push
            pushed = push.commit if now.pushed and push and push.turn == now.turn else None
            comment_id = self.tracker.say(
                self.turn_comment(now, given, pushed, self.plan_shown(status, now, spent), spent))
        except Exception as exc:
            log.error("could not post the turn's comment; the next wake tries again", extra={
                "context": {"conversation": self.name, "turn": report.turn,
                            "error": type(exc).__name__}})
            self.say_held(messages.comment_not_posted(type(exc).__name__))
            raise kopf.TemporaryError(
                f"could not post the turn's comment: {exc}", delay=30) from exc

        def _posted(status: AgentConversationStatus) -> bool:
            last = status.last_turn
            if last is None or last.turn != report.turn or not _unposted(last):
                return False  # another wake posted it, or a later turn reported
            last.comment = None
            last.comment_id = comment_id
            if amount is not None:
                # What the turn spent, as its comment says: the gateway's count, not its runner's
                # figure, which the CLI can misprice and the agent in the pod could write.
                last.spend.amount = amount
            return True

        if not conversation_status.patch(self.namespace, self.name, _posted, ("lastTurn",),
                                         whole=("lastTurn",)):
            log.warning("the turn's comment was posted by another wake as well", extra={
                "context": {"conversation": self.name, "turn": report.turn,
                            "comment": comment_id}})
        else:
            log.info("posted the turn's comment", extra={"context": {
                "conversation": self.name, "turn": report.turn, "comment": comment_id}})
        return now.model_copy(update={"comment": None, "comment_id": comment_id})

    def turn_comment(self, report: TurnReport, given: TurnInput | None,
                     pushed: str | None = None, plan: str | None = None,
                     spent: float | None = None) -> str:
        """The comment as it is posted: signed from ``given``, the turn's input -- or, with that
        gone, the agent's text as it wrote it. ``pushed``: the commit the broker saw this turn's
        push move the branch to, said in the operator's words (#35). ``plan``: the plan the
        comment shows (``plan_shown``). ``spent``: the issue's spend by the gateway's count,
        shown against the cap when the cap stopped the turn.

        Made inert before it is signed. Not inert, a line of the agent's could run as a
        command with the operator's token; made inert only as the driver posts it, the tracker
        would keep a body the signature does not match, and the next comment would halt the
        work as edited."""
        if given is None:
            log.warning(
                "the turn's input is gone; its comment is posted as the agent wrote it, without "
                "the role, the spend or the signature",
                extra={"context": {"conversation": self.name, "turn": report.turn}},
            )
            said = bounded(attribution.strip(report.comment or ""))
            return "\n\n".join(part for part in (said, plan) if part)
        body = self.tracker.inert(messages.turn_comment(
            given.role_spec.display_name, given.level, report.comment or "",
            report.spend.amount, report.spend.currency,
            pushed=(pushed, given.branch) if pushed else None, plan=plan,
            capped=_capped(report, spent, self.ws),
        ))
        marker = attribution.render(role=given.role, level=given.level, turn=report.turn,
                                    body=body, key=self.tracker.key())
        return f"{body}\n\n{marker}"

    def plan_shown(self, status: AgentConversationStatus, report: TurnReport,
                   spent: float | None = None) -> str | None:
        """What a turn's comment says of the plan: the one the turn writes, whole -- the one the
        conversation takes (``apply.written_plan``) -- or, for a planning turn that writes
        none, what that leaves. A step's turn changes no plan, and says nothing of it.
        ``spent``: the issue's spend by the gateway's count."""
        written = apply.written_plan(report)
        if written:
            return messages.proposed(written)
        return self.left_by_planner(status, report, spent) if report.step is None else None

    def left_by_planner(self, status: AgentConversationStatus, report: TurnReport,
                        spent: float | None) -> str | None:
        """What a planning turn that wrote no plan leaves to a person: the plan still waiting for
        approval, or that there is none -- and what each move does from there. Only when
        the turn's outcome leaves the conversation waiting for a person. The flow says where
        the outcome leads, asked before the decision: the turn's comment is posted before
        anything follows from it. A flow that cannot be asked -- where it leads, or what each
        move does there -- holds the comment, as a tracker that refuses it does."""
        state = status.state or self.policy.initial
        answer = self.policy.opa.decide(state, report.outcome,
                                        facts_of(status, self.ws, self.workflow))
        if answer["outcome"] != "move" or self.policy.kind(str(answer["to"])) != "parked":
            return None
        after = self.moves(status, str(answer["to"]), _cap_reached(report, spent, self.ws))
        plan = plan_of(status)
        if plan == "proposed":
            return messages.still_standing(status.plan, after)
        return messages.no_plan(after, has_one=plan != "none")

    def current(self, turn: int) -> tuple[TurnReport | None, AgentConversationStatus]:
        """The conversation's report for ``turn`` as it stands now -- None if it holds another
        turn's -- and the status it stands in: the last push the broker recorded, the plan."""
        cr = kube.get_cr(kube.CONVERSATIONS, self.namespace, self.name)
        status = AgentConversationStatus.model_validate(cr.get("status") or {})
        last = status.last_turn
        return (last if last is not None and last.turn == turn else None), status

    def say_held(self, why: str) -> None:
        """Best effort: the conversation's status says why its turn's outcome waits."""

        def _held(status: AgentConversationStatus) -> None:
            status.message = why

        try:
            conversation_status.patch(self.namespace, self.name, _held, ("message",))
        except Exception as err:
            log.error("could not say why the turn's outcome waits", extra={
                "context": {"conversation": self.name, "error": type(err).__name__}})

    def given(self, turn: int) -> TurnInput | None:
        """The input the operator wrote for ``turn``, or None if it is gone or not that turn's."""
        name = jobs.input_name(self.name, turn)
        try:
            secret = kube.core().read_namespaced_secret(name, self.namespace)
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise
        try:
            document = jobs.read_input(secret.data)
            given = TurnInput.model_validate_json(document) if document is not None else None
        except ValueError:  # not base64, or not an input: as good as gone
            return None
        return given if given is not None and given.turn == turn else None

    def metered(self, searches: int) -> float | None:
        """The issue's spend, in the workspace's currency: what the model gateway counted and
        the fee of the issue's ``searches`` web searches; None when the gateway cannot be read
        (docs/DESIGN.md#the-model-gateway). Read at a turn's end, and kept on the issue's key as
        read, in USD, with the searches: what a reopened issue spent, while the gateway does not
        list its key yet (operator/keys.py)."""
        usd = gateway.spent_usd(self.namespace, self.name)
        if usd is None:
            return None
        keys.record(self.namespace, self.name, usd, searches)
        return gateway.converted(gateway.issue_usd(usd, searches), self.ws)

    def forget_input(self, turn: int) -> None:
        """Delete the turn's input once nothing needs it: its runner has ended, and its comment
        is posted. One that stays goes with the conversation."""
        try:
            kube.core().delete_namespaced_secret(jobs.input_name(self.name, turn), self.namespace)
        except ApiException as exc:
            if exc.status != 404:
                log.warning("could not delete the turn's input; it goes with the conversation",
                            extra={"context": {"conversation": self.name, "turn": turn,
                                               "status": exc.status}})

    def say_stopped(self, event: str, actor: str | None) -> None:
        """Best effort: tell whoever spoke to a conversation that has stopped that nothing reads
        it now, and how to start over: an owner's approval went unanswered for good. A
        stranger is not told: the log says what they did.

        No comment is answered when the tracker token cannot say whose account it acts as. Were
        the identifier the workspace configured wrong, the receiver would hand the operator its
        own reply back as a person's, and it would answer that, without end."""
        if self.tracker.standing(actor).stranger:
            return
        if event != "relabelled" and self.tracker.self_id() is None:
            log.info("not answering on a stopped conversation: the tracker token cannot say "
                     "whose account it acts as, so the comment may be the operator's own",
                     extra={"context": {"conversation": self.name, "event": event}})
            return
        try:
            self.tracker.say(messages.stopped())
        except Exception as err:
            log.error("could not say on the issue that the work has stopped", extra={
                "context": {"conversation": self.name, "error": type(err).__name__}})

    def say_not_started(self, status: AgentConversationStatus, exc: NotStarted) -> None:
        """Best effort: a tracker that will not take the comment leaves the log to say it."""
        try:
            self.tracker.say(
                messages.not_started(exc.reason, exc.facts, self.next_steps(status, None)))
        except Exception as err:
            log.error("could not say on the issue why no turn started", extra={
                "context": {"conversation": self.name, "error": type(err).__name__}})

    def refuse(
        self,
        status: AgentConversationStatus,
        state: str,
        event: str,
        answer: dict[str, Any],
        asked: _Asked,
    ) -> bool:
        """Refuse what was asked for: say why on the issue, record it, log it. True when all of
        that was done.

        A stranger is not answered: on a public project anyone could have the operator
        comment, without end. The status and the log say what they asked for, and why not. Only
        who asked decides that -- a colleague is answered whosever role the rule rests on, and
        so are the people waiting for a plan that was to go on by itself."""
        facts = asked.standing.facts if asked.standing else {}
        comment, why = messages.refusal(
            bool(answer.get("approves")), facts, str(answer.get("requires")),
            str(self.spec.get("workspaceRef")), self.next_steps(status, None),
        )
        answered = not (self.policy.event_kind(event) == "person"
                        and self.tracker.standing(asked.actor).stranger)
        if answered:
            try:
                self.tracker.say(comment)
            except Exception as exc:
                self.log(status, state, event, answer, asked,
                         failed=f"could not comment: {type(exc).__name__}")
                raise kopf.TemporaryError(
                    f"could not comment on the issue: {exc}", delay=30) from exc

        def _apply(now: AgentConversationStatus) -> bool:
            if (now.state or self.policy.initial) != state or now.turn != status.turn:
                return False
            apply.refuse(now, answer, why=why)
            return True

        if not conversation_status.patch(self.namespace, self.name, _apply,
                                         ("waitingFor", "message", "conditions")):
            self.log(status, state, event, answer, asked,
                     superseded="another decision got there first")
            return False
        self.log(status, state, event, answer, asked)
        return answered

    # --- telling ----------------------------------------------------------------------------

    def next_steps(self, status: AgentConversationStatus, answer: Mapping[str, Any] | None) -> str:
        """What a person can do from where the conversation is, or is going; nothing when the
        flow cannot say."""
        state = str(answer["to"]) if answer else (status.state or self.policy.initial)
        try:
            return self.moves(status, state)
        except PolicyError:
            return ""

    def moves(self, status: AgentConversationStatus, state: str, spent: bool = False) -> str:
        """What a person can do from ``state``, from the flow's guidance; ``spent``: with the
        issue's cap reached, which is not the flow's. Raises PolicyError when the flow cannot
        say."""
        guidance = self.policy.opa.guidance(state, facts_of(status, self.ws, self.workflow))
        return messages.next_steps(guidance, self.ws.triage.approval_command, spent)

    def waiting(self, status: AgentConversationStatus, answer: Mapping[str, Any]) -> str | None:
        """For a parked conversation with nothing else to say: what moves it on."""
        if self.policy.kind(str(answer["to"])) != "parked":
            return None
        return self.next_steps(status, answer) or None

    def log(
        self,
        status: AgentConversationStatus,
        state: str,
        event: str,
        answer: Mapping[str, Any],
        asked: _Asked | None = None,
        *,
        failed: str | None = None,
        superseded: str | None = None,
        actor: str | None = None,
        detail: str | None = None,
        not_started: str | None = None,
    ) -> None:
        """One line per decision: what was decided, by which rule, from what, and whether it
        happened. ``outcome`` is always there, so nobody infers from silence.

        ``state``, ``event``, ``facts`` and ``person`` are exactly what OPA was asked, so the
        decision can be asked again of the running policy (README.md#the-decision-log).
        """
        asked = asked or _Asked({}, None, actor, detail)
        context: dict[str, Any] = {
            "conversation": self.name,
            "turn": status.turn,
            "state": state,
            "event": event,
            "outcome": ("failed" if failed else "not-started" if not_started
                        else answer.get("outcome")),
            "rule": answer.get("rule"),
            "policy": self.policy.revision,
            "source": self.source,
        }
        if answer.get("description"):
            context["description"] = answer["description"]
        for key in ("to", "run", "as", "requires", "why"):
            if answer.get(key) is not None:
                context[key] = answer[key]
        if answer.get("run"):
            step = apply.step_to_start(status, str(answer["run"]))
            if step is not None:
                context["step"] = step
        if asked.actor:
            context["actor"] = asked.actor
        if asked.standing is not None:
            context["person"] = asked.standing.person
            if asked.standing.facts.get("account"):
                context["account"] = asked.standing.facts["account"]
        if asked.facts:
            context["facts"] = dict(asked.facts)
            context["advanceFrom"] = self.workflow.advance_from.value
        if asked.detail:
            context["detail"] = asked.detail
        to = answer.get("to")
        stopped = to is not None and self.policy.catalog["states"].get(str(to), {}).get(
            "kind") == "stopped"
        if failed:
            context["reason"] = failed
            log.error("decision failed", extra={"context": context})
        elif not_started:
            context["reason"] = not_started
            log.warning("decision", extra={"context": context})
        elif superseded:
            context["superseded"] = superseded
            log.info("decision", extra={"context": context})
        elif answer.get("outcome") == "refuse" or stopped:
            log.warning("decision", extra={"context": context})
        else:
            log.info("decision", extra={"context": context})


def _unposted(report: TurnReport) -> bool:
    """Whether ``report`` holds a comment the operator has not posted: its text -- or, with no
    text, the plan it writes, which the thread must show before an approval can take it.
    Posting clears the text and records the comment's id."""
    return bool(report.comment) or (
        apply.written_plan(report) is not None and report.comment_id is None)


def _capped(report: TurnReport, spent: float | None,
            ws: AgentWorkspaceSpec) -> tuple[float, float] | None:
    """What the issue has spent, by the gateway's count, and its cap -- for the comment of a
    turn the cap stopped. None for any other turn, or when either is unknown."""
    cap = ws.budget.per_issue_hard_cap
    if report.outcome != "budget-exhausted" or spent is None or cap is None:
        return None
    return spent, cap


def _cap_reached(report: TurnReport, spent: float | None, ws: AgentWorkspaceSpec) -> bool:
    """Whether the issue has spent its cap, so that no turn starts before somebody raises it
    (``NotStarted``): by the gateway's count, or, with that unread, by how the turn ended."""
    cap = ws.budget.per_issue_hard_cap
    if cap is None:
        return False
    return report.outcome == "budget-exhausted" if spent is None else spent >= cap


def _spent(report: TurnReport, amount: float | None) -> TurnReport:
    """``report`` saying it spent ``amount`` -- the gateway's count -- or as it reported, when
    the gateway could not be read: unknown, since the runner reports no amount."""
    if amount is None:
        return report
    return report.model_copy(update={"spend": report.spend.model_copy(update={"amount": amount})})


def _why_broke(event: str, report: TurnReport | None, lost: Lost | None) -> str:
    """Why a turn broke, for the issue: what Kubernetes kept of a runner lost, what a runner
    that errored reported."""
    if lost is not None:
        return messages.runner_lost(lost.cause, lost.limit, lost.deadline, lost.reason,
                                    lost.message)
    if event == "turn-errored":
        return messages.runner_errored(report.detail if report else None)
    return ""


@dataclass(frozen=True)
class _Asked:
    """What a decision was asked from and about: the facts, whose standing, the act, why --
    and, for a runner lost, why as Kubernetes recorded it."""

    facts: Mapping[str, str]
    standing: people.Standing | None
    actor: str | None
    detail: str | None
    lost: Lost | None = None
    # The issue's spend as the gateway counted it when the turn ended, in the workspace's
    # currency; None when it could not be read (operator/gateway.py).
    metered: float | None = None

