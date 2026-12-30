"""Who is calling the broker: the pod a token was issued to, and the turn that pod is.

Nothing is taken from the request but the token. The API server reviews it for the broker's
audience and names the pod it is bound to; the rest is read from the cluster, following the
ownership Kubernetes keeps:

    pod --controller--> Job --controller--> AgentConversation --workspaceRef--> AgentWorkspace

The pod must be a runner's (its label), its Job the conversation's (the conversation's uid, so
a pod left from a deleted conversation of the same name is not it), and its turn -- the label
the operator put on it -- the conversation's current one. The step is the plan step the operator
recorded that Job on; none on a planning turn. The role is that step's, or the workspace's
planner; what the turn may do with the repository is that AgentRole's ``capabilities.scm``, as
the cluster holds it now. The branch is worked out from the workspace and the work item, never
taken from anything a turn reported: the broker lets the turn push that branch and no other.

A pod cannot change its labels or owners: it has no API access. Anyone who may create pods in
the namespace can already run as any ServiceAccount in it, and is trusted
(docs/DESIGN.md#threat-model).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common import jobs
from agentic_operator.common.logging import get_logger
from agentic_operator.models.broker import ACCESS, Access, BrokerTurn
from agentic_operator.models.crd import (
    AgentConversationStatus,
    AgentRoleSpec,
    AgentWorkspaceSpec,
)

log = get_logger(__name__)

# What the API server's review says about the pod a bound token was issued to.
POD_NAME = "authentication.kubernetes.io/pod-name"
POD_UID = "authentication.kubernetes.io/pod-uid"
# The answer while the operator has not yet recorded the pod's turn: ask again shortly.
NOT_STARTED = 409

T = TypeVar("T")


class Refused(Exception):
    """A request the broker will not serve. ``reason`` is the one word the caller is told;
    ``detail`` is for the broker's log only."""

    def __init__(self, status: int, reason: str, detail: str = "") -> None:
        self.status = status
        self.reason = reason
        self.detail = detail
        super().__init__(f"{status} {reason}: {detail}")


@dataclass(frozen=True)
class Caller:
    """A runner's pod, as the cluster says it is now."""

    namespace: str
    pod: str
    job: str
    conversation: str
    turn: int
    step: int | None
    role: str
    scm: Access
    branch: str
    workspace: AgentWorkspaceSpec
    # The pod's runner image and the AgentRuntime it came from, as the operator built and
    # labelled the pod: what the issue is told to rebuild when the runner is of another release.
    image: str | None = None
    runtime: str | None = None
    # Whether the conversation already holds a report of this turn: the broker's refusal of a
    # runner of another release, or the runner's own.
    reported: bool = False

    def as_turn(self) -> BrokerTurn:
        return BrokerTurn(conversation=self.conversation, turn=self.turn, step=self.step,
                          role=self.role, scm=self.scm, branch=self.branch)


def resolve(token: str, namespace: str) -> Caller:
    """The pod ``token`` belongs to, and its turn, or ``Refused`` with why not."""
    pod_name, pod_uid = _reviewed(token, namespace)
    pod = _read("pod", lambda: kube.core().read_namespaced_pod(pod_name, namespace))
    if pod.metadata.uid != pod_uid:
        raise Refused(403, "not-a-runner", f"pod {pod_name} is not the one the token names")
    labels: dict[str, str] = dict(pod.metadata.labels or {})
    if any(labels.get(key) != value for key, value in jobs.RUNNER_LABELS.items()):
        raise Refused(403, "not-a-runner", f"pod {pod_name} is not a runner's")
    turn = _number(labels.get(jobs.LABEL_TURN))
    if turn is None:
        raise Refused(403, "not-a-runner", f"pod {pod_name} names no turn")

    job_ref = _controller(pod.metadata.owner_references, "Job", "batch/v1")
    if job_ref is None:
        raise Refused(403, "not-a-runner", f"pod {pod_name} is not a Job's")
    job = _read("job", lambda: kube.batch().read_namespaced_job(job_ref.name, namespace))
    if job.metadata.uid != job_ref.uid:
        raise Refused(403, "not-a-runner", f"job {job_ref.name} is not the pod's")
    conversation_ref = _controller(
        job.metadata.owner_references, "AgentConversation", f"{kube.GROUP}/{kube.VERSION}")
    if conversation_ref is None:
        raise Refused(403, "not-a-runner", f"job {job_ref.name} is not a conversation's")
    conversation: dict[str, Any] = _read("conversation", lambda: kube.get_cr(
        kube.CONVERSATIONS, namespace, conversation_ref.name))
    if (conversation.get("metadata") or {}).get("uid") != conversation_ref.uid:
        raise Refused(403, "not-a-runner",
                      f"conversation {conversation_ref.name} is not the one job {job_ref.name} "
                      f"was started for")

    status = AgentConversationStatus.model_validate(conversation.get("status") or {})
    if status.turn < turn:
        raise Refused(NOT_STARTED, "turn-not-started",
                      f"conversation {conversation_ref.name} has not recorded turn {turn} yet")
    if status.turn > turn or status.phase != "Running":
        raise Refused(403, "turn-over",
                      f"conversation {conversation_ref.name} is at turn {status.turn}, "
                      f"{status.phase}; the pod is turn {turn}")

    spec = conversation.get("spec") or {}
    workspace = AgentWorkspaceSpec.model_validate(
        _read("workspace", lambda: kube.get_cr(
            kube.WORKSPACES, namespace, str(spec.get("workspaceRef"))))["spec"])
    step = next((i for i, s in enumerate(status.plan) if s.job_name == job_ref.name), None)
    role = status.plan[step].role if step is not None else workspace.triage.role_name
    if not role:
        raise Refused(403, "no-role", f"turn {turn} of {conversation_ref.name} names no role")
    role_spec = AgentRoleSpec.model_validate(
        _read("role", lambda: kube.get_cr(kube.ROLES, namespace, role))["spec"])
    return Caller(
        namespace=namespace, pod=pod_name, job=job_ref.name,
        conversation=conversation_ref.name, turn=turn, step=step, role=role,
        scm=_access(role, role_spec.capabilities.scm),
        branch=workspace.branch(str((spec.get("workItem") or {}).get("id"))),
        workspace=workspace,
        image=next((c.image for c in (pod.spec.containers if pod.spec else None) or []
                    if c.name == "runner"), None),
        runtime=labels.get(jobs.LABEL_RUNTIME),
        reported=status.last_turn is not None and status.last_turn.turn == turn,
    )


def _reviewed(token: str, namespace: str) -> tuple[str, str]:
    """The pod a token was issued to, by the API server's review for the broker's audience."""
    try:
        review = kube.review_token(token, jobs.BROKER_AUDIENCE)
    except ApiException as exc:
        raise Refused(503, "cluster-unavailable", f"token review: {exc.status}") from exc
    if review is None or not review.authenticated:
        raise Refused(403, "token-refused", str(getattr(review, "error", "") or ""))
    # Checked, not assumed: an authenticator that ignores audiences reviews a token for any.
    if jobs.BROKER_AUDIENCE not in (review.audiences or []):
        raise Refused(403, "token-refused", f"audiences {review.audiences}")
    user = review.user
    if not str(getattr(user, "username", "") or "").startswith(
            f"system:serviceaccount:{namespace}:"):
        raise Refused(403, "wrong-namespace", str(getattr(user, "username", "")))
    extra: dict[str, list[str]] = dict(getattr(user, "extra", None) or {})
    names, uids = extra.get(POD_NAME) or [], extra.get(POD_UID) or []
    if len(names) != 1 or len(uids) != 1:
        raise Refused(403, "not-a-pod", "the token is not bound to a pod")
    return names[0], uids[0]


def _read(what: str, read: Callable[[], T]) -> T:
    try:
        return read()
    except ApiException as exc:
        if exc.status == 404:
            raise Refused(403, f"no-{what}", f"the {what} does not exist") from exc
        raise Refused(503, "cluster-unavailable", f"reading the {what}: {exc.status}") from exc


def _controller(references: list[Any] | None, kind: str, api_version: str) -> Any:
    """The owner reference that controls an object, if it is a ``kind``; None otherwise."""
    for ref in references or []:
        if ref.controller and ref.kind == kind and ref.api_version == api_version:
            return ref
    return None


def _number(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _access(role: str, scm: str) -> Access:
    """A role's capabilities.scm. A value the CRD would not have let through gives no access:
    unread, it must not mean the most."""
    for access in ACCESS:
        if scm == access:
            return access
    log.warning("an AgentRole's capabilities.scm is not one the broker knows; it gets no access",
                extra={"context": {"role": role, "scm": scm}})
    return "none"
