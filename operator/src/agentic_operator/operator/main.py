"""Kopf controller.

What happens to a conversation -- created, commented on, its turn ended -- is the decision
policy's, which OPA holds beside this process (README.md#the-decision-flow). This module wakes
on those events and hands each to ``operator.decide``, which asks the policy and carries the
answer out; it also starts the turns the policy runs, watches their Jobs, and checks workspaces.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Any

import kopf
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common import jobs
from agentic_operator.common.config import Settings
from agentic_operator.common.logging import get_logger, quieten_access_logs
from agentic_operator.common.version import __version__
from agentic_operator.models.crd import (
    AgentConversationStatus,
    AgentRoleSpec,
    AgentRuntimeSpec,
    AgentWorkspaceSpec,
    Budget,
    PlanStep,
    TurnReport,
)
from agentic_operator.models.turn import TurnInput
from agentic_operator.operator import (
    cost,
    decide,
    gateway,
    health,
    keys,
    skills,
    turn_input,
    validate,
)
from agentic_operator.policy.opa import Opa
from agentic_operator.providers import tracker_provider
from agentic_operator.workflow import policy as workflow_policy
from agentic_operator.workflow.policy import Policy

log = get_logger(__name__)
settings = Settings.from_env()

# The policy OPA holds, once startup has found it valid: the client, its catalog, its revision.
ENGINE: decide.Engine | None = None

# How long startup waits for OPA, which starts beside this container, before giving up.
_OPA_WAIT_SECONDS = 60.0


@kopf.on.startup()
def startup(**_: Any) -> None:
    kube.load_config()
    # kopf's liveness endpoint is served by aiohttp, which logs every kubelet probe. At a 20s
    # period those lines are the whole log, so a real event is thousands of lines back.
    quieten_access_logs("aiohttp.access", frozenset({"/healthz", "/readyz"}))
    # Serve /readyz reflecting real Kubernetes-API access, so a broken API connection (e.g. an
    # RBAC 403 on the CRD list) shows NotReady instead of passing as healthy while inert.
    health.serve_readiness()
    check_crd()
    check_broker()
    check_gateway()
    # The gateway pod waits for its file: written before anything else here, so it starts.
    gateway.sync(settings.namespace)
    global ENGINE
    ENGINE = load_policy(settings.opa_url)


def check_gateway() -> None:
    """Refuse to start without the model gateway's Service and configuration Secret.

    Without the first no turn's pod could find the gateway; without the second no issue's key
    would reach it, and every turn would wait for its key, then fail. The chart sets
    ``GATEWAY_SERVICE`` and ``GATEWAY_CONFIG_SECRET``."""
    if not settings.gateway_service or not settings.gateway_config_secret:
        log.error("GATEWAY_SERVICE or GATEWAY_CONFIG_SECRET is not set; no turn could reach "
                  "the model gateway")
        raise kopf.PermanentError(
            "GATEWAY_SERVICE and GATEWAY_CONFIG_SECRET are not both set: name the model "
            "gateway's Service and its configuration Secret, as the chart does"
        )


def check_broker() -> None:
    """Refuse to start without the broker's Service name.

    Every turn's pod finds the broker by the variables Kubernetes sets for that Service
    (``jobs.broker_env``); with no name there is nothing to refer to, and every turn would start,
    spend nothing and fail on its first call. The chart sets ``BROKER_SERVICE``."""
    if not settings.broker_service:
        log.error("BROKER_SERVICE is not set; no turn could reach the broker")
        raise kopf.PermanentError(
            "BROKER_SERVICE is not set: name the broker's Service, as the chart does"
        )


# The status fields the broker writes (broker/report.py, OWNED); the operator writes DECIDED.
BROKER_WRITES = ("lastTurn", "lastPush")


def check_crd() -> None:
    """Refuse to start on an AgentConversation CRD older than this operator.

    The API server prunes what a CRD's schema does not declare, without an error: a field an
    older CRD lacks vanishes on write. For ``lastTurn.comment`` that is every turn's comment,
    never posted; for ``lastPush``, every push, so no turn would read as having pushed and no
    merge request as updated -- and nothing would say why. Helm never upgrades CRDs, so this is
    what a ``helm upgrade`` without applying them first leaves (README.md#upgrade).
    """
    name = f"{kube.CONVERSATIONS}.{kube.GROUP}"
    installed = kube.crd(name)
    [version] = [v for v in installed["spec"]["versions"] if v["name"] == kube.VERSION]
    status = version["schema"]["openAPIV3Schema"]["properties"]["status"]["properties"]
    reported = set((status.get("lastTurn") or {}).get("properties") or {})
    missing = sorted(
        {f for f in (*decide.DECIDED, *BROKER_WRITES) if f not in status}
        | {f"lastTurn.{f}"
           for f in set(TurnReport.model_json_schema(by_alias=True)["properties"]) - reported})
    if missing:
        log.error("the AgentConversation CRD is older than this operator; apply the chart's CRDs",
                  extra={"context": {"crd": name, "undeclared": missing}})
        raise kopf.PermanentError(
            f"CRD {name} does not declare status {', '.join(missing)}, which this release "
            f"writes; apply this release's CRDs (deploy/chart/agentic-operator/crds/)"
        )
    _check_runtime_crds()


def _check_runtime_crds() -> None:
    """Refuse to start without the AgentRuntime CRD, or on an AgentWorkspace CRD that does not
    declare ``spec.runtimeName`` (README.md#runtimes).

    Without the first, no turn has an image to start in. Without the second, the API server
    prunes ``runtimeName`` when a workspace is applied, and the workspace runs on the default
    runtime's image -- without the toolchain it named a runtime for, and nothing says so.
    """
    runtimes = f"{kube.RUNTIMES}.{kube.GROUP}"
    try:
        kube.crd(runtimes)
    except ApiException as exc:
        if exc.status != 404:
            raise
        log.error("the AgentRuntime CRD is not installed; apply the chart's CRDs",
                  extra={"context": {"crd": runtimes}})
        raise kopf.PermanentError(
            f"CRD {runtimes} is not installed; apply this release's CRDs "
            f"(deploy/chart/agentic-operator/crds/)"
        ) from None
    workspaces = f"{kube.WORKSPACES}.{kube.GROUP}"
    [version] = [v for v in kube.crd(workspaces)["spec"]["versions"] if v["name"] == kube.VERSION]
    spec = version["schema"]["openAPIV3Schema"]["properties"]["spec"]["properties"]
    if "runtimeName" not in spec:
        log.error("the AgentWorkspace CRD is older than this operator; apply the chart's CRDs",
                  extra={"context": {"crd": workspaces, "undeclared": ["spec.runtimeName"]}})
        raise kopf.PermanentError(
            f"CRD {workspaces} does not declare spec.runtimeName, which this release reads; "
            f"apply this release's CRDs (deploy/chart/agentic-operator/crds/)"
        )


def load_policy(url: str) -> decide.Engine:
    """The policy OPA holds, checked before this operator decides anything with it.

    The chart's hook checked the flow before the deploy changed anything; this checks the
    policy OPA actually loaded, so an edit made by hand to the ConfigMap is caught too. A flow
    with any error stops the operator from starting: nothing decides on a policy known to be
    wrong.
    """
    opa = Opa(url, timeout=60)  # validating the whole flow takes a second or two
    deadline = time.monotonic() + _OPA_WAIT_SECONDS
    while not opa.healthy():
        if time.monotonic() > deadline:
            raise kopf.PermanentError(f"OPA did not answer at {url}")
        time.sleep(1)
    errors = opa.errors()
    for error in errors:
        log.error("the decision policy's flow is invalid", extra={"context": error})
    if errors:
        raise kopf.PermanentError(
            f"the decision policy's flow has {len(errors)} error(s); see the log above"
        )
    engine = decide.Engine(Opa(url), opa.catalog(), opa.revision())
    read = opa.facts_read()
    if settings.workflow_advance and "advance" not in read:
        log.warning(
            "the chart sets workflow.advance, but the decision policy's flow never reads it",
            extra={"context": {"advance": settings.workflow_advance}},
        )
    log.info("decision policy loaded", extra={"context": {
        "policy": engine.revision, "factsRead": sorted(read)}})
    return engine


# How often a workspace is re-checked against the cluster. Every condition it reports is about
# something OUTSIDE the workspace -- a Secret, an AgentRole -- and none of those touch the
# workspace when they appear. Without this, a workspace validated seconds before its role was
# created stays Ready=false until someone edits it or the operator restarts, which is exactly
# what a GitOps rollout does: the roles and the workspace are separate Applications with
# independent sync loops, so their order is never guaranteed.
_REVALIDATE_SECONDS = 60.0

# How long each request asking the tracker which account a token acts as may take. Less than a
# driver gives a request: the workspace's check, every condition on it, waits for the answer, and
# is made again each minute. A rate limit's Retry-After is python-gitlab's to wait (#92).
_ACCOUNT_LOOKUP_SECONDS = 10.0

# The account each tracker token acts as, by the token's SHA-256, never the token. A token's
# account never changes, so the tracker is asked once per token; a failure is asked again.
_TOKEN_ACCOUNTS: dict[str, str] = {}


@kopf.on.create(kube.GROUP, kube.VERSION, kube.WORKSPACES)
@kopf.on.update(kube.GROUP, kube.VERSION, kube.WORKSPACES)
@kopf.on.resume(kube.GROUP, kube.VERSION, kube.WORKSPACES)
def on_workspace(
    spec: kopf.Spec,
    body: kopf.Body,
    status: kopf.Status,
    name: str,
    namespace: str | None,
    patch: kopf.Patch,
    **_: Any,
) -> None:
    """Report what is wrong with a workspace where an operator will actually see it.

    Runs on resume as well as create/update, so an existing workspace is checked when the
    operator starts rather than only when someone edits it -- the failure this exists to catch
    is one nobody edits, because it looks fine.
    """
    _revalidate(spec, body, status, name, namespace, patch)


@kopf.timer(
    kube.GROUP, kube.VERSION, kube.WORKSPACES, interval=_REVALIDATE_SECONDS,
)
def revalidate_workspace(
    spec: kopf.Spec,
    body: kopf.Body,
    status: kopf.Status,
    name: str,
    namespace: str | None,
    patch: kopf.Patch,
    **_: Any,
) -> None:
    """Re-check a workspace against what is actually in the cluster now.

    Every condition depends on an object the workspace only names, and creating that object
    does not touch the workspace, so an event-driven check alone latches whatever was true the
    first time. A workspace whose AgentRole or Secret arrives a moment later would otherwise
    report a failure that has already been fixed, forever, and the only cure was restarting
    the operator.

    Deliberately not a watch on AgentRole and Secret: that would converge faster but only
    covers the objects we thought to watch, and `Ready` is diagnostic -- nothing gates on it --
    so bounded staleness is the right trade for a check that cannot miss a case.
    """
    _revalidate(spec, body, status, name, namespace, patch)


# --- the model gateway's file (operator/gateway.py) --------------------------------------------


@kopf.on.create(kube.GROUP, kube.VERSION, kube.WORKSPACES)
@kopf.on.update(kube.GROUP, kube.VERSION, kube.WORKSPACES)
@kopf.on.resume(kube.GROUP, kube.VERSION, kube.WORKSPACES)
def sync_gateway(namespace: str | None, **_: Any) -> None:
    """A workspace's cap and models are what its issues' keys may do at the gateway."""
    if namespace:
        gateway.sync(namespace)


@kopf.timer(kube.GROUP, kube.VERSION, kube.WORKSPACES, interval=_REVALIDATE_SECONDS)
def resync_gateway(namespace: str | None, **_: Any) -> None:
    """The file as the cluster stands, every minute: a role's new model, or a conversation whose
    deletion was missed, reaches it within the interval."""
    if namespace:
        gateway.sync(namespace)


@kopf.on.event(kube.GROUP, kube.VERSION, kube.CONVERSATIONS)
def unlist_conversation(type: str | None, namespace: str | None, **_: Any) -> None:  # noqa: A002
    """A closed issue's key stops working at once. A raw event, not ``on.delete``: the receiver
    deletes in the background, so the conversation is gone at once, and an optional delete
    handler -- one that holds no finalizer -- would never run."""
    if type == "DELETED" and namespace:
        gateway.sync(namespace)


def _revalidate(
    spec: kopf.Spec,
    body: kopf.Body,
    status: kopf.Status,
    name: str,
    namespace: str | None,
    patch: kopf.Patch,
) -> None:
    if namespace is None:
        return
    ws = AgentWorkspaceSpec.model_validate(dict(spec))
    conditions = validate.evaluate(
        ws,
        secret_exists=lambda n, k: kube.secret_has_key(namespace, n, k),
        role_exists=lambda r: kube.cr_exists(kube.ROLES, namespace, r),
        skill_exists=lambda s: kube.cr_exists(kube.SKILLS, namespace, s),
        role_template=lambda r: _role_template(namespace, r),
        role_options=lambda: _role_options(namespace),
        facts_read=_facts_read if ENGINE is not None else None,
        token_account=lambda: _token_account(namespace, ws),
        runtime_exists=lambda r: kube.cluster_cr_exists(kube.RUNTIMES, r),
        default_runtime=settings.default_runtime,
    )
    rendered = [c.model_dump(by_alias=True, exclude_none=True) for c in conditions]

    generation = (body.get("metadata") or {}).get("generation")
    previous = status.get("conditions") or []
    conditions_changed = _condition_state(rendered) != _condition_state(previous)
    # A message can change while its status and reason do not -- another id to set, another
    # cause -- and one left as it was names the fix for a state that has passed.
    reworded = _condition_words(rendered) != _condition_words(previous)
    # operatorVersion and observedGeneration are tracked separately from the conditions,
    # because they change without any condition changing. An image-only upgrade of a healthy
    # workspace is exactly that case: the new binary revalidates, finds the same answer, and
    # would otherwise leave the field naming the build it replaced -- for a field whose whole
    # purpose is telling a deployer whether the rollout landed.
    stamps_stale = (
        status.get("operatorVersion") != __version__
        or status.get("observedGeneration") != generation
    )
    if not (conditions_changed or reworded or stamps_stale):
        # This runs on a timer, so patching regardless would churn resourceVersion every
        # minute for every workspace.
        log.debug("workspace unchanged", extra={"context": {"workspace": name}})
        return

    patch.status["observedGeneration"] = generation
    patch.status["operatorVersion"] = __version__
    ready = all(c.status == "True" for c in conditions)

    if not (conditions_changed or reworded):
        # Refreshing the stamps must not re-announce a failure nobody has fixed, or a broken
        # workspace warns on every restart and the Events stop being worth reading.
        log.info("refreshed workspace stamps", extra={"context": {"workspace": name}})
        return

    patch.status["conditions"] = rendered
    patch.status["ready"] = ready
    if not conditions_changed:
        # The same findings in other words: written, so they are current, and not announced
        # again -- a Warning is for a change of status or reason.
        log.info("reworded workspace conditions", extra={"context": {"workspace": name}})
        return
    for cond in conditions:
        if cond.status == "True" or cond.type == "Ready":
            continue
        # An Event as well as the condition: `kubectl describe` shows both, but Events also
        # surface in ArgoCD and in cluster event streams, which is where someone debugging
        # "why did nothing happen" is actually looking.
        kopf.event(
            body, type="Warning",
            reason=cond.reason or cond.type, message=cond.message or "",
        )
    log.info(
        "validated workspace",
        extra={"context": {"workspace": name, "ready": ready,
                           "failing": [c.type for c in conditions if c.status != "True"]}},
    )


def _token_account(namespace: str, ws: AgentWorkspaceSpec) -> str | None:
    """The account the workspace's tracker token acts as, in the tracker's own word; None when
    the tracker does not say. Raises ``validate.TokenUnreadable`` when the token cannot be read,
    and what the tracker's driver raises when it cannot be asked."""
    try:
        token = decide.tracker_token(namespace, ws)
    except Exception as exc:
        raise validate.TokenUnreadable from exc
    digest = hashlib.sha256(token.encode()).hexdigest()
    if digest not in _TOKEN_ACCOUNTS:
        account = tracker_provider(ws, token, timeout=_ACCOUNT_LOOKUP_SECONDS).self_identity()
        if account is None:
            return None
        _TOKEN_ACCOUNTS[digest] = account
    return _TOKEN_ACCOUNTS[digest]


def _facts_read() -> set[str]:
    """What the flow OPA holds tests. Raises if OPA cannot say: a check that guessed would be
    the very thing it exists to catch."""
    assert ENGINE is not None
    return ENGINE.opa.facts_read()


def _role_template(namespace: str, role: str) -> str | None:
    """A role's systemPromptTemplate, or None if it is not readable.

    None rather than an exception: a role that is missing is already reported by
    RolesResolvable, and a validation pass that dies on the second lookup would report nothing
    at all.
    """
    try:
        spec = kube.get_cr(kube.ROLES, namespace, role).get("spec") or {}
    except ApiException:
        return None
    template = spec.get("systemPromptTemplate")
    return str(template) if isinstance(template, str) else None


def _role_options(namespace: str) -> dict[str, dict[str, Any]]:
    """Every AgentRole's agentOptions, by role name. Empty if they cannot be listed."""
    try:
        roles = kube.list_cr(kube.ROLES, namespace)
    except ApiException:
        return {}
    return {
        r["metadata"]["name"]: (r.get("spec") or {}).get("agentOptions") or {}
        for r in roles
    }


def _condition_state(conditions: list[dict[str, Any]]) -> dict[str, tuple[str, str]]:
    """What a condition set says, ignoring when it was said.

    lastTransitionTime is excluded on purpose: it differs on every evaluation, so comparing
    whole conditions would report a change every time and defeat the point.
    """
    return {
        str(c.get("type")): (str(c.get("status")), str(c.get("reason")))
        for c in conditions
    }


def _condition_words(conditions: list[dict[str, Any]]) -> dict[str, str]:
    """What each condition says in words, beside its status and reason."""
    return {str(c.get("type")): str(c.get("message")) for c in conditions}


@kopf.on.create(kube.GROUP, kube.VERSION, kube.CONVERSATIONS)
def on_conversation_create(name: str, namespace: str | None, **_: Any) -> None:
    if namespace is None:
        raise kopf.PermanentError("AgentConversation must be namespaced")
    _handle(namespace, name, decide.Wake("created"), source="created")


@kopf.on.update(
    kube.GROUP, kube.VERSION, kube.CONVERSATIONS,
    annotations={f"{kube.GROUP}/poke": kopf.PRESENT},
)
def on_conversation_poke(
    name: str, namespace: str | None, annotations: kopf.Annotations, **_: Any
) -> None:
    """Someone commented on, or re-labelled, the work item.

    The receiver says which in the poke itself (``comment:...``, ``label:...``); a poke from a
    receiver older than that is a comment. It has already dropped comments from the operator's
    own account, so reaching here means a different account acted. What that does is the
    policy's to say -- most of the time, nothing.
    """
    if namespace is None:
        return
    poke = str(annotations.get(f"{kube.GROUP}/poke", ""))
    kind = "label" if poke.startswith("label:") else "comment"
    _handle(namespace, name, decide.Wake(kind), source=kind)


def _handle(namespace: str, name: str, wake: decide.Wake, *, source: str) -> None:
    if ENGINE is None:
        raise kopf.TemporaryError("the decision policy is not loaded yet", delay=10)
    decide.handle(
        namespace, name, wake, policy=ENGINE, launcher=_LAUNCHER, workflow=_workflow,
        source=source,
    )


def _workflow(ws: AgentWorkspaceSpec) -> Policy:
    """workflow.advance for this workspace: its own, else the chart's (workflow.policy)."""
    return workflow_policy.resolve(settings.workflow_advance, ws.workflow.advance)


# --- watching the runners we start ---------------------------------------------------------
#
# A runner reports its own outcome before it exits, including Python exceptions it catches. It
# cannot report what kills it outright: an OOM kill or a lost node (SIGKILL), an eviction or the
# Job's activeDeadlineSeconds (SIGTERM, which ends the process without running any handler).
# Those left the conversation claiming Running forever, with the reason in a pod log that is
# deleted an hour later.
#
# Kubernetes still knows. The Job controller writes Complete or Failed whatever happened to the
# process, so the operator watches the Jobs it created -- the same way a CronJob watches its
# Jobs -- and records the turn on the runner's behalf when the runner could not.
#
# A Job that ended under a conversation the runner DID report on is the other half: the turn
# is over, and whether the conversation moves on by itself (workflow.advance) is the state
# machine's call.
#
# Edge-triggered wake-up, level-triggered decision. A Job event only says "look at this
# conversation now"; what happens is decided from the conversation's status and its current
# Job as they are, not from the event. That is what makes duplicate, stale and late events
# harmless. The timer is the safety net for events that never arrive: an operator down past the
# Job's TTL loses the event AND the Job, and only re-reading the world catches that.

# How often a Running conversation is re-checked against its Job when no event has said
# anything. The Job watch is the trigger; this only catches what the watch missed.
_RUNNER_CHECK_SECONDS = 300.0


def _job_name(conversation: str, role: str, level: str, turn: int) -> str:
    """The Job for one turn. Deterministic, because two things depend on it.

    Spawning is idempotent because a repeated create collides on this name and the 409 is
    ignored; and the watch finds a turn's Job by the ``-t<turn>`` suffix. Change the format and
    change ``_is_turn_job`` with it -- they are kept side by side for that reason.
    """
    return f"{conversation}-{role}-l{level}-t{turn}"


def _is_turn_job(job_name: str, turn: int) -> bool:
    """Whether a Job name produced by ``_job_name`` is for this turn.

    The hyphen anchors the match: without it, asking for turn 1 would also find turn 11.
    """
    return job_name.endswith(f"-t{turn}")


def _terminal_condition(job: dict[str, Any]) -> dict[str, Any] | None:
    """The condition that ended a Job -- Complete or Failed, set True -- or None if it has not.

    Only those two count. A Job with a failed pod may still be retrying under its backoffLimit,
    and treating that as the end would record a turn as lost while it is still running.
    """
    for cond in (job.get("status") or {}).get("conditions") or []:
        if cond.get("type") in ("Complete", "Failed") and cond.get("status") == "True":
            return dict(cond)
    return None


def runner_lost(
    status: AgentConversationStatus, job: dict[str, Any] | None,
    pod: dict[str, Any] | None = None,
) -> decide.Lost | None:
    """Why the current turn's runner is gone without having recorded an outcome, or None.

    The authority on that question; the other ``Running`` checks in this section are fast paths
    that avoid an API call. Only a Running conversation can have lost its runner: a runner that
    reported anything -- success, a question, its own crash -- has already moved the phase on.

    A Job that failed says which deadline it ran past; its pod, while it is still there, says
    what killed it -- the memory limit, an eviction. Without the pod, the likely causes are
    named, not guessed between.
    """
    if status.phase != "Running":
        return None
    if job is None:
        return decide.Lost("deleted", (
            "the runner's Job no longer exists and the turn never recorded an outcome -- "
            "it was deleted, or it finished and outlived its TTL while nothing was watching"
        ))
    ended = _terminal_condition(job)
    if ended is None:
        return None
    if ended.get("type") != "Failed":
        return decide.Lost("exited", "the runner exited without recording an outcome for the turn")
    reason = ended.get("reason") or "Failed"
    if reason == "DeadlineExceeded":
        seconds = (job.get("spec") or {}).get("active_deadline_seconds")
        return decide.Lost("deadline", (
            f"the runner's Job ran past its deadline (DeadlineExceeded, "
            f"{seconds if seconds else 'activeDeadlineSeconds'} s) before the turn recorded "
            f"an outcome"), deadline=seconds)
    if _killed_for_memory(pod):
        limit = _memory_limit(pod)
        return decide.Lost("out-of-memory", (
            f"the runner's pod was OOM-killed (memory limit {limit or 'unset'}) before the turn "
            f"recorded an outcome ({reason})"), limit=limit)
    evicted = _evicted(pod)
    if evicted:
        return decide.Lost("evicted", (
            f"the runner's pod was evicted ({evicted}) before the turn recorded an outcome "
            f"({reason})"))
    return decide.Lost("failed", (
        f"the runner's Job failed ({reason}) before the turn recorded an outcome -- "
        f"typically an OOM kill, an eviction, a lost node or the Job's deadline"),
        reason=ended.get("reason"), message=ended.get("message"))


def _killed_for_memory(pod: dict[str, Any] | None) -> bool:
    statuses = ((pod or {}).get("status") or {}).get("container_statuses") or []
    return any(((s.get("state") or {}).get("terminated") or {}).get("reason") == "OOMKilled"
               for s in statuses)


def _memory_limit(pod: dict[str, Any] | None) -> str | None:
    for container in ((pod or {}).get("spec") or {}).get("containers") or []:
        limit = ((container.get("resources") or {}).get("limits") or {}).get("memory")
        if limit:
            return str(limit)
    return None


def _evicted(pod: dict[str, Any] | None) -> str | None:
    """Why the pod was taken off its node, or None: the kubelet's eviction, or a disruption --
    preemption, the eviction API, a node gone -- as the pod's DisruptionTarget condition says."""
    status = (pod or {}).get("status") or {}
    if status.get("reason") == "Evicted":
        return "Evicted"
    for condition in status.get("conditions") or []:
        if condition.get("type") == "DisruptionTarget" and condition.get("status") == "True":
            return str(condition.get("reason") or "DisruptionTarget")
    return None


def _turn_pod(namespace: str, job: dict[str, Any]) -> dict[str, Any] | None:
    """The pod the turn's Job ran, as the client lists it, while Kubernetes still keeps it. A
    pod that cannot be read leaves the cause unknown: it never holds the decision up."""
    name = str((job.get("metadata") or {}).get("name") or "")
    try:
        listing = kube.core().list_namespaced_pod(
            namespace, label_selector=f"batch.kubernetes.io/job-name={name}")
    except ApiException as exc:
        log.warning("could not read the lost runner's pod; its cause stays unknown",
                    extra={"context": {"job": name, "status": exc.status}})
        return None
    pods = listing.to_dict().get("items") or []
    return dict(pods[-1]) if pods else None


def _current_job(namespace: str, owner_uid: str, turn: int) -> dict[str, Any] | None:
    """This conversation's Job for this turn, as the Python client lists it.

    Found by ownership plus the turn suffix rather than by a label, so Jobs created before
    this existed are found too -- a lookup that missed them would report every in-flight turn
    as lost on the upgrade that introduced it.

    The client's ``to_dict()`` uses snake_case for multi-word names (``owner_references``), but
    the only part ``runner_lost`` reads -- each condition's ``type``, ``status`` and
    ``reason`` -- is single words and identical in both spellings, so it is passed through as is.
    """
    listing = kube.batch().list_namespaced_job(namespace, label_selector=jobs.RUNNER_SELECTOR)
    for job in listing.to_dict().get("items") or []:
        meta = job.get("metadata") or {}
        owners = meta.get("owner_references") or []
        if any(o.get("uid") == owner_uid for o in owners) and _is_turn_job(
            str(meta.get("name", "")), turn
        ):
            return dict(job)
    return None


def _check_turn(namespace: str, name: str, source: str) -> None:
    """Look at a conversation whose runner Job ended, or that the timer found Running.

    Only a running conversation has a turn to end. Its turn has ended once its Job has --
    Complete or Failed, or gone -- and then what it produced is the policy's to answer: its
    runner's report, or a lost runner if there is none for this turn. A Job still running, or a
    conversation already past its turn, decides nothing.

    Re-reads the conversation rather than trusting whatever woke it, so it is safe to call from
    any trigger, as often as anyone likes.
    """
    try:
        cr = kube.get_cr(kube.CONVERSATIONS, namespace, name)
    except ApiException as exc:
        if exc.status == 404:
            return  # the conversation went first; its Jobs follow by ownerReference
        raise
    status = AgentConversationStatus.model_validate(cr.get("status") or {})
    uid = str((cr.get("metadata") or {}).get("uid") or "")
    job = _current_job(namespace, uid, status.turn)
    if job is not None and _terminal_condition(job) is None:
        # Still running -- or it has reported and its pod has not exited yet. Deciding now
        # would race that pod for the conversation's volume; the Job ending wakes us again.
        return
    if ENGINE is None or ENGINE.kind(status.state or ENGINE.initial) != "running":
        return
    failed = job is not None and (_terminal_condition(job) or {}).get("type") == "Failed"
    pod = _turn_pod(namespace, job) if job is not None and failed else None
    lost = runner_lost(status, job, pod)
    _handle(namespace, name, decide.Wake("turn", lost=lost), source=source)


@kopf.on.event("batch", "v1", "jobs", labels=jobs.RUNNER_LABELS)
def on_runner_job(body: kopf.Body, namespace: str | None, **_: Any) -> None:
    """A runner Job changed. If it has ended, look at the conversation that owns it.

    The Job itself is not passed on: ``_check_turn`` re-reads the conversation and its current
    Job, so a stale or duplicated event costs a GET and decides nothing new.

    An event handler, not a change handler, on purpose: kopf's change handlers persist their
    progress in annotations on the watched object, which would mean an extra write on every
    runner Job for nothing. And no finalizer -- one would block the Job's TTL cleanup.
    """
    if namespace is None or _terminal_condition(dict(body)) is None:
        return
    owners = (body.get("metadata") or {}).get("ownerReferences") or []
    owner = next((o for o in owners if o.get("kind") == "AgentConversation"), None)
    if owner is None:
        return
    _check_turn(namespace, str(owner.get("name")), source="job-event")


@kopf.timer(kube.GROUP, kube.VERSION, kube.CONVERSATIONS, interval=_RUNNER_CHECK_SECONDS)
def recheck_running_conversation(
    name: str, namespace: str | None, status: kopf.Status, **_: Any
) -> None:
    """The safety net: re-check a Running conversation against its Job on a timer.

    Catches what the Job watch cannot -- an operator down when the Job ended and past its TTL,
    so the Job and its event are both gone.
    """
    # Fast path on kopf's cached status: most conversations are parked, and this keeps each
    # of them to one comparison per interval rather than a GET.
    if namespace is None or not status or status.get("phase") != "Running":
        return
    _check_turn(namespace, name, source="timer")


@dataclass(frozen=True)
class Prepared:
    """A turn that can start: its role, level, model and money, all resolved, and the input its
    runner reads."""

    role_name: str
    role: AgentRoleSpec
    level: str
    model: str
    budget: Budget
    step_index: int | None
    input: TurnInput
    # The AgentRuntime the turn runs in, and its image (README.md#runtimes).
    runtime: str
    image: str
    # The issue's spend as the gateway counted it when the turn was prepared, in the
    # workspace's currency -- or, unreadable, as last kept on the issue's key (operator/keys.py);
    # None when neither could say (operator/gateway.py).
    metered: float | None = None
    # The issue's web searches when the turn was prepared: a reopened issue's, kept on its key.
    web_searches: int = 0


@dataclass(frozen=True)
class Launched:
    job: str
    pvc: str
    branch: str


def _prepare(
    namespace: str,
    name: str,
    ws: AgentWorkspaceSpec,
    status: AgentConversationStatus,
    run: str,
    step_index: int | None,
    tracker: decide.Tracker,
) -> Prepared:
    """Resolve the turn ``run`` starts, or refuse to start it.

    Mechanism, not policy: a turn with no money left, no role, no model for its level, no
    runtime to run in, or an issue too long to hand to an agent cannot do useful work, so it is
    not started -- whatever
    the policy said -- and the decision is logged as not started and the issue says why.
    Before anything is created.

    The input is read here, so the thread it holds is the one the integrity check before it
    read: the tracker's thread is read once per wake.
    """
    if ws.tracker.gitlab is None and ws.tracker.github is None:
        raise kopf.PermanentError(
            "workspace.spec.tracker: set a supported block (gitlab or github)"
        )
    if ws.scm.gitlab is None and ws.scm.github is None:
        raise kopf.PermanentError("workspace.spec.scm: set a supported block (gitlab or github)")
    step: PlanStep | None = None
    if run == "planner":
        if not ws.triage.role_name:
            raise decide.NotStarted(
                "no-planner",
                "workspace.spec.triage.roleName is not set, so nothing can plan this work item",
            )
        role_name = ws.triage.role_name
    else:
        if step_index is None or not 0 <= step_index < len(status.plan):
            raise kopf.PermanentError(f"{run} names no step of this plan (position {step_index})")
        step = status.plan[step_index]
        role_name = step.role
    role = AgentRoleSpec.model_validate(kube.get_cr(kube.ROLES, namespace, role_name)["spec"])
    runtime, image = _runtime(ws)

    # What the issue has spent is the gateway's count of its key: every turn of every
    # conversation the issue had, a dead turn's too. The gateway answers only for a
    # key its file lists, and a reopened issue's is listed again only as this turn launches:
    # until then, as whenever the gateway cannot be read, the count last kept on the key --
    # never below what this conversation recorded -- and without one, what it recorded. On top,
    # the fee of the issue's web searches, which the gateway cannot count: this conversation's,
    # or a reopened issue's as kept on its key.
    searches = max(status.spend.web_searches, keys.searched(namespace, name))
    metered = gateway.metered(namespace, name, ws, searches)
    if metered is None:
        kept = keys.recorded(namespace, name)
        if kept is not None:
            metered = max(gateway.converted(gateway.issue_usd(kept, searches), ws),
                          status.spend.amount or 0.0)
    spent = metered if metered is not None else (status.spend.amount or 0.0)
    remaining_usd = _remaining_usd(ws, spent)
    if remaining_usd is not None and remaining_usd <= 0:
        raise decide.NotStarted(
            "budget-exhausted",
            f"per-issue budget exhausted: {spent} of {ws.budget.per_issue_hard_cap} "
            f"{ws.budget.currency} already spent on this work item",
            spent=spent, cap=ws.budget.per_issue_hard_cap, currency=ws.budget.currency,
        )
    # A planned step carries its own level -- triage chose it, and re-picking here would
    # silently overrule the plan the human read.
    level = str(step.level) if step else _select_level(ws, role, role_name)
    model, budget = _resolve_model_budget(ws, role, level, role_name)
    if not cost.priced(model):
        # The gateway would serve it without counting it: spend that no cap sees, and the issue's
        # key does not allow it (operator/gateway.py).
        raise decide.NotStarted(
            "model-unpriced",
            f"model {model!r} has no price in this release's table, so the model gateway could "
            f"not count its calls", model=model,
        )

    # No turn reads a thread whose agent comments were edited. Before a move, the decision has
    # already checked and halted on one -- except on a new conversation's first turn, where the
    # flow answers no edit: a reopened issue's thread holds the comments of the conversation
    # closed before it.
    edited = tracker.edited()
    if edited:
        ids = ", ".join(c.id for c in edited)
        raise decide.NotStarted(
            "thread-edited", f"comments posted by an agent were edited after posting: {ids}",
            count=len(edited), ids=ids,
        )

    given = TurnInput(
        namespace=namespace, conversation=name, turn=status.turn + 1, step=step_index,
        role=role_name, level=int(level), model=model,
        # What the agents read is what a person reading the tracker sees: nobody can give them
        # words nobody else sees.
        work_item=turn_input.work_item(tracker.work_item(), tracker.visible),
        # ...and only what people with a role here wrote.
        thread=turn_input.thread(tracker.heard(), tracker.key(), tracker.self_id(),
                                 tracker.visible),
        workspace=ws, role_spec=role,
        # The planner is told every role it may staff; a step's agent staffs nothing.
        roles=turn_input.roles(namespace) if run == "planner" else [],
        objective=step.objective if step else None,
        skills=skills.sources(namespace, ws.skills),
        branch=ws.branch(tracker.work_item_id),
        base_branch=ws.conversation.base_branch,
        workdir=jobs.DEFAULT_WORKDIR,
        max_turns=budget.max_turns or 30,
    )
    bare = turn_input.size(turn_input.bare(given).model_dump_json(by_alias=True))
    if bare > jobs.INPUT_LIMIT:
        raise decide.NotStarted(
            "too-large",
            f"the turn's input takes {bare} bytes without its thread, over the "
            f"{jobs.INPUT_LIMIT}-byte limit of a Secret",
            size=bare, limit=jobs.INPUT_LIMIT,
        )
    return Prepared(role_name, role, level, model, budget, step_index, given,
                    runtime, image, metered, searches)


def _runtime(ws: AgentWorkspaceSpec) -> tuple[str, str]:
    """The AgentRuntime this workspace's turn runs in, and its image -- read at every turn, so a
    runtime an admin changed or removed counts from the next one. None to run: not started."""
    name = ws.runtime_name or settings.default_runtime
    try:
        runtime = AgentRuntimeSpec.model_validate(
            kube.get_cluster_cr(kube.RUNTIMES, name)["spec"])
    except ApiException as exc:
        if exc.status != 404:
            raise
        raise decide.NotStarted(
            "runtime-missing", f"no AgentRuntime is named {name!r}",
            runtime=name, named=ws.runtime_name is not None,
        ) from None
    return name, runtime.image


def _launch(body: kopf.Body, ws: AgentWorkspaceSpec, prepared: Prepared, turn: int) -> Launched:
    """Start a prepared turn: its volume, its input, then its Job, each idempotent by name.

    Adopted by the conversation explicitly, never by kopf's implicit owner: from the Job watch
    that owner is the Job being handled, and a new turn owned by the last one would be deleted
    with it. The input is written before the Job, so its pod never waits for it.
    """
    name, namespace = str(body.metadata.name), str(body.metadata.namespace)
    pvc_name = f"conv-{name}"
    job_name = _job_name(name, prepared.role_name, prepared.level, turn)

    storage_class = ws.conversation.storage_class_name or settings.default_storage_class or None
    pvc = jobs.build_pvc(pvc_name, namespace, storage_class, ws.conversation.pvc_size)
    kopf.adopt(pvc, owner=body)
    _create(kube.core().create_namespaced_persistent_volume_claim, namespace=namespace, body=pvc)

    given = prepared.input.model_copy(update={"turn": turn})
    document, omitted = turn_input.encode(given)
    if omitted:
        log.warning(
            "the thread does not fit the turn's input; its oldest comments are left out",
            extra={"context": {"conversation": name, "turn": turn, "omitted": omitted,
                               "comments": len(given.thread)}},
        )
    secret = jobs.build_input(jobs.input_name(name, turn), namespace, document)
    kopf.adopt(secret, owner=body)
    _write_input(namespace, secret)

    # The issue's key, and the gateway's file listing it, before the Job: its pod asks the
    # gateway whether it knows the key before the agent starts (docs/DESIGN.md#the-model-gateway).
    keys.ensure(namespace, name, str(body.spec.get("workspaceRef")))
    gateway.sync(namespace)

    job = jobs.build_job(
        name=job_name,
        namespace=namespace,
        image=prepared.image,
        service_account=prepared.role.capabilities.service_account_name,
        workdir=jobs.DEFAULT_WORKDIR,
        pvc_name=pvc_name,
        input_secret=secret["metadata"]["name"],
        env=_runner_env(name),
        turn=turn,
        runtime=prepared.runtime,
        scm=prepared.role.capabilities.scm,
        resources=prepared.role.resources,
    )
    kopf.adopt(job, owner=body)
    _create(kube.batch().create_namespaced_job, namespace=namespace, body=job)
    log.info(
        "spawned role job",
        extra={"context": {"job": job_name, "model": prepared.model, "turn": turn,
                           "planning": prepared.step_index is None}},
    )
    return Launched(job=job_name, pvc=pvc_name, branch=given.branch)


def _write_input(namespace: str, secret: dict[str, Any]) -> None:
    """Write a turn's input, over one already there by that name: this turn's, written before
    by a wake that did not record it, or one left by a conversation of the same name that is
    still being deleted. Either way the turn about to start reads this one."""
    try:
        kube.core().create_namespaced_secret(namespace=namespace, body=secret)
    except ApiException as exc:
        if exc.status != 409:
            raise
        kube.core().replace_namespaced_secret(
            name=secret["metadata"]["name"], namespace=namespace, body=secret)


class _Launcher:
    prepare = staticmethod(_prepare)
    launch = staticmethod(_launch)


_LAUNCHER = _Launcher()


def _remaining_usd(ws: AgentWorkspaceSpec, spent: float) -> float | None:
    """Money left for this work item, in USD, or None when no cap is configured: a turn starts
    only with some left. Once it runs, the model gateway holds the cap on every call.

    The cap is declared in the workspace currency because that is what an owner budgets in;
    the gateway counts in USD because that is what Anthropic bills. fxRate is target units
    per 1 USD, so dividing converts back.
    """
    cap = ws.budget.per_issue_hard_cap
    if cap is None:
        return None
    return (cap - spent) / (ws.budget.fx_rate or 1.0)


def _has_model(ws: AgentWorkspaceSpec, role: AgentRoleSpec, level: str) -> bool:
    return level in role.model_override_by_level or level in ws.seniority_models


def _select_level(ws: AgentWorkspaceSpec, role: AgentRoleSpec, role_name: str) -> str:
    """Pick the seniority level to staff this role at.

    P1 has no triage, so this is deterministic rather than chosen by an LLM: take the *lowest*
    level the role declares that actually has a model configured -- cheapest-first is the safe
    default while budget caps are not yet enforced. Levels are whatever the workspace defines
    (1=junior..N by convention); nothing here assumes a fixed 1..3 range. Triage replaces this.
    """
    candidates = sorted({str(lvl) for lvl in role.available_levels}, key=int)
    for level in candidates:
        if _has_model(ws, role, level):
            return level
    raise decide.NotStarted(
        "no-model",
        f"role {role_name!r}: no model configured for any of its availableLevels {candidates}; "
        f"set workspace.spec.seniorityModels or the role's modelOverrideByLevel for one of them",
        role=role_name, level=", ".join(candidates),
    )


def _resolve_model_budget(
    ws: AgentWorkspaceSpec, role: AgentRoleSpec, level: str, role_name: str
) -> tuple[str, Budget]:
    """Resolve (model, budget) for a level. Fails loudly rather than guessing a model."""
    sm = ws.seniority_models.get(level)
    model = role.model_override_by_level.get(level) or (sm.model if sm else None)
    if not model:
        raise decide.NotStarted(
            "no-model",
            f"role {role_name!r} level {level!r}: no model configured; set "
            f"workspace.spec.seniorityModels[{level!r}].model or "
            f"role.spec.modelOverrideByLevel[{level!r}]",
            role=role_name, level=level,
        )
    budget = role.budget_override_by_level.get(level) or (sm.budget if sm else Budget())
    return model, budget


def _runner_env(conversation: str) -> list[dict[str, Any]]:
    """The issue's model key, where the gateway and the broker are, and Claude Code's calls home
    switched off.

    Never the Anthropic key: the model gateway holds it, and takes the issue's key, for the
    issue's models and budget only. Never a code host's or the tracker's token, nor the
    comment-signing key: the broker clones and pushes for the turn with the code host's token,
    and the operator reads the issue for it and posts its comment. Telemetry, error reports and
    the self-updater off: on the closed network they would only fail, slowly."""
    return [
        jobs.env_secret(jobs.ENV_MODEL_KEY, keys.secret_name(conversation), keys.KEY_DATA),
        *jobs.gateway_env(settings.gateway_service),
        *jobs.broker_env(settings.broker_service),
        jobs.env_value("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", 1),
        jobs.env_value("DISABLE_AUTOUPDATER", 1),
    ]


def _create(create_fn: Any, **kwargs: Any) -> None:
    """Call a kubernetes create_* function, ignoring 409 (already exists) for idempotency."""
    try:
        create_fn(**kwargs)
    except ApiException as exc:
        if exc.status != 409:
            raise
