"""FastAPI webhook receiver.

Endpoint: ``POST /webhook/{namespace}/{name}`` for an AgentWorkspace. It resolves the
provider token + webhook secret from Kubernetes Secrets, verifies the signed webhook, and:

* trigger events (issue carrying the workspace ``triggerLabel``) -> create the
  AgentConversation if absent;
* comment events -> "poke" the existing conversation (bump an annotation) so the operator
  reconciles and re-reads the canonical issue thread.

The receiver stays deliberately dumb: it never interprets commands or thread state -- that is
the operator's job, working from the issue thread as the source of truth.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar

from fastapi import FastAPI, HTTPException, Request, Response
from kubernetes.client.exceptions import ApiException
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool

from agentic_operator import kube
from agentic_operator.common.logging import adopt_uvicorn_logs, get_logger
from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.models.events import WorkItemEvent
from agentic_operator.providers import (
    WebhookSecretError,
    WebhookVerificationError,
    tracker_provider,
)

log = get_logger(__name__)

T = TypeVar("T")
POKE_ANNOTATION = f"{kube.GROUP}/poke"
# The largest body any tracker sends: GitLab's own limit on a webhook's payload, and no less than
# GitHub's 25 MB. One refused for a smaller limit here would be lost: neither sends it again.
MAX_BODY = 25 * 1024 * 1024


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    # After uvicorn has installed its own logging config, not before -- otherwise it replaces
    # ours and the stream goes back to being half JSON and half plain text.
    adopt_uvicorn_logs(quiet_paths=frozenset({"/healthz", "/readyz"}))
    kube.load_config()
    yield


# No description of the API: FastAPI would serve one, and two pages drawn from it, to anyone.
app = FastAPI(lifespan=lifespan, openapi_url=None)


# Both ``async``, so they answer on the event loop: webhooks are worked on in a pool of threads,
# and a probe that needed one of those would fail whenever webhooks held them all.
@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhook/{namespace}/{name}")
async def webhook(namespace: str, name: str, request: Request) -> Response:
    """Whatever waits for the API server waits on a thread. The event loop takes in every
    request: held for one, it would hold them all, and a tracker sends no webhook again."""
    try:
        workspace, spec, webhook_secret = await run_in_threadpool(
            _load_workspace, namespace, name)
        event = await run_in_threadpool(
            tracker_provider(spec, "").verify_and_parse_webhook,
            dict(request.headers), await _body(request), webhook_secret)
    except WebhookVerificationError as exc:
        raise HTTPException(status_code=401, detail="invalid webhook token") from exc
    except (_NoWebhook, WebhookSecretError) as why:
        # Nothing is signed for yet, so anyone may be asking. Whether the workspace exists and
        # what is wrong with it is the admin's to know: the log says it, the answer does not.
        log.warning(
            "refused a webhook: the workspace its URL names takes none",
            extra={"context": {"namespace": namespace, "workspace": name, "reason": str(why)}},
        )
        raise HTTPException(status_code=404, detail="no such webhook") from why

    if event is None:
        return Response(status_code=204)
    return await run_in_threadpool(_act_on, event, namespace, name, workspace, spec)


def _act_on(event: WorkItemEvent, namespace: str, name: str, workspace: dict[str, Any],
            spec: AgentWorkspaceSpec) -> Response:
    """Create, wake or delete the event's conversation, as it asks; the answer to its webhook."""
    conversation = f"{name}-issue-{event.work_item_id}"
    if event.kind == "resolved":
        # The tracker owns the notion of "finished" -- that is what a tracker is for. When it
        # says so, the conversation and everything it owns goes: the PVC and any Jobs are
        # garbage-collected by their ownerReferences. The issue thread and the git branch are
        # canonical and survive; this object was only ever the control-plane view of them.
        _delete_conversation(namespace, conversation)
    elif event.kind == "triggered":
        # Only applying the label counts -- adding it, or opening or reopening an issue that
        # carries it. Editing an issue that already has it is not a request for work: it must
        # neither wake the conversation nor make the editor the account later turns rest on.
        if spec.trigger_label not in event.labels_added:
            return Response(status_code=204)
        # Applying the trigger label IS an authorising act -- it commits real spend -- so who
        # performed it has to survive. Unlike a comment it leaves no trace in the thread, so
        # the runner would otherwise have nobody to check. Recorded even when None: absent is
        # a fact the runner acts on, not a gap to paper over.
        _ensure_conversation(namespace, name, conversation, event, _owned_by(workspace))
    elif event.kind == "commented":
        # agentic-operator's own comments must never wake the conversation: every turn ends by
        # commenting, so resuming on them would loop forever at real cost per turn. Without a
        # configured identifier we cannot rule that out, so we do not poke at all.
        operator_id = spec.tracker.operator_account_identifier
        if not operator_id:
            log.info(
                "ignoring comment: tracker operatorAccountIdentifier is not configured",
                extra={"context": {"conversation": conversation}},
            )
            return Response(status_code=204)
        if event.actor_identifier == operator_id:
            return Response(status_code=204)
        # Removing the label stays an off switch on the comment path too.
        if spec.trigger_label not in event.labels:
            return Response(status_code=204)
        _poke_conversation(namespace, conversation, kind="comment")
    return Response(status_code=202)


class _NoWebhook(Exception):
    """The workspace a URL names takes no webhook, and why."""


def _load_workspace(namespace: str, name: str) -> tuple[dict[str, Any], AgentWorkspaceSpec, str]:
    """The workspace a webhook's URL names -- the whole CR, since creating a conversation needs
    its uid --, its spec, and the token its webhooks are signed with."""
    workspace: dict[str, Any] = _read(
        "the workspace", lambda: kube.get_cr(kube.WORKSPACES, namespace, name))
    try:
        spec = AgentWorkspaceSpec.model_validate(workspace.get("spec", {}))
    except ValidationError as exc:
        fields = ", ".join(".".join(map(str, error["loc"])) for error in exc.errors())
        raise _NoWebhook(f"its spec is not valid: {fields}") from exc
    gl = spec.tracker.gitlab
    if gl is None:
        raise _NoWebhook("its tracker has no driver")
    if gl.token_secret_ref is None or gl.webhook_secret_ref is None:
        raise _NoWebhook("its tracker does not set both tokenSecretRef and webhookSecretRef")

    # Webhook verification only needs the shared webhook secret. Do NOT read the SCM/provider
    # token here: the public-facing receiver never calls the provider API, so reading it would
    # only widen what a compromised receiver can exfiltrate.
    ref = gl.webhook_secret_ref
    try:
        return workspace, spec, _read(
            f"Secret {ref.name!r}", lambda: kube.secret_value(namespace, ref.name, ref.key))
    except KeyError as exc:
        raise _NoWebhook(f"Secret {ref.name!r} has no key {ref.key!r}") from exc
    except UnicodeDecodeError as exc:
        raise _NoWebhook(f"Secret {ref.name!r} holds no text under {ref.key!r}") from exc


def _read(what: str, read: Callable[[], T]) -> T:
    """What the API server holds. An object that is not there, or not the receiver's to read,
    is the workspace's fault; anything else is the cluster's."""
    try:
        return read()
    except ApiException as exc:
        if exc.status in (403, 404):
            raise _NoWebhook(f"{what} cannot be read: {exc.status}") from exc
        raise HTTPException(status_code=502, detail="kube error") from exc


async def _body(request: Request) -> bytes:
    """The request's body, refused as soon as it is known to be over ``MAX_BODY``: by the length
    it declares or, sent chunked, by what has come. It is read before its signature can be
    checked, so without a limit anyone's one request could fill the pod's memory."""
    too_large = HTTPException(status_code=413, detail="body too large")
    declared = request.headers.get("content-length", "")
    if declared.isdecimal() and int(declared) > MAX_BODY:
        raise too_large
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            raise too_large
    return bytes(body)


def _owned_by(workspace: dict[str, Any]) -> list[dict[str, Any]]:
    """An ownerReference to the workspace, so deleting it takes its conversations with it.

    Without this a deleted workspace leaves every conversation it ever created behind, each
    holding a PVC, and nothing can ever reach them again -- every trigger path is keyed on a
    workspace that no longer resolves.

    Returns nothing when the uid is missing. An ownerReference is matched on uid, so a wrong
    or empty one does not fail loudly: Kubernetes garbage-collects the dependent almost at
    once, and conversations would silently disappear seconds after being created.
    """
    meta = workspace.get("metadata") or {}
    uid, name = meta.get("uid"), meta.get("name")
    if not uid or not name:
        log.warning(
            "workspace has no uid; conversation will not be owned by it and will outlive it",
            extra={"context": {"workspace": name}},
        )
        return []
    return [
        {
            "apiVersion": f"{kube.GROUP}/{kube.VERSION}",
            "kind": "AgentWorkspace",
            "name": name,
            "uid": uid,
            # The workspace owns the conversation for cleanup; it does not reconcile it, and
            # its own deletion must not wait on one.
            "controller": False,
            "blockOwnerDeletion": False,
        }
    ]


def _ensure_conversation(
    namespace: str,
    workspace: str,
    conversation: str,
    event: WorkItemEvent,
    owner: list[dict[str, Any]] | None = None,
) -> None:
    if _conversation_exists(namespace, conversation):
        # Re-triggering an existing conversation is a fresh authorising act by whoever did it,
        # so the recorded trigger is replaced rather than kept from the original label.
        _poke_conversation(namespace, conversation, kind="label",
                           triggered_by=event.actor_identifier)
        return
    attrs = event.raw.get("object_attributes", {})
    body: dict[str, Any] = {
        "apiVersion": f"{kube.GROUP}/{kube.VERSION}",
        "kind": "AgentConversation",
        "metadata": {
            "name": conversation,
            "namespace": namespace,
            "labels": {"workspace": workspace},
            "ownerReferences": owner or [],
        },
        "spec": {
            "workspaceRef": workspace,
            "workItem": {
                "id": event.work_item_id,
                "url": attrs.get("url"),
                "title": attrs.get("title"),
            },
            "triggeredBy": event.actor_identifier,
        },
    }
    try:
        kube.create_cr(kube.CONVERSATIONS, namespace, body)
        log.info("created conversation", extra={"context": {"conversation": conversation}})
    except ApiException as exc:
        if exc.status == 409:  # created concurrently
            _poke_conversation(namespace, conversation, kind="label",
                               triggered_by=event.actor_identifier)
            return
        log.error(
            "failed to create conversation",
            extra={"context": {"conversation": conversation, "status": exc.status}},
        )
        raise HTTPException(status_code=502, detail="failed to create conversation") from exc


def _delete_conversation(namespace: str, conversation: str) -> None:
    try:
        kube.delete_cr(kube.CONVERSATIONS, namespace, conversation)
        log.info(
            "work item resolved; deleted the conversation and everything it owns",
            extra={"context": {"conversation": conversation}},
        )
    except ApiException as exc:
        if exc.status == 404:  # never started, or already gone
            return
        raise


def _conversation_exists(namespace: str, conversation: str) -> bool:
    try:
        kube.get_cr(kube.CONVERSATIONS, namespace, conversation)
        return True
    except ApiException as exc:
        if exc.status == 404:
            return False
        raise


def _poke_conversation(
    namespace: str, conversation: str, *, kind: str, triggered_by: str | None = None
) -> None:
    """Wake the conversation, say whether a comment or a label did, and on a label record who.

    ``kind`` (``comment`` or ``label``) is what the operator names the event by. Who
    *commented* is deliberately never passed on: the thread names its own author and the
    operator reads the thread, so carrying it would only add a value that can go stale. A label
    is different -- it leaves nothing in the thread -- so the trigger path, and only the trigger
    path, records its actor.
    """
    poke = f"{kind}:{uuid.uuid4().hex}"
    patch: dict[str, Any] = {"metadata": {"annotations": {POKE_ANNOTATION: poke}}}
    if kind == "label":
        # Null, when the tracker names nobody, takes away who applied the label before: they did
        # not ask for this.
        patch["spec"] = {"triggeredBy": triggered_by}
    try:
        kube.patch_cr(kube.CONVERSATIONS, namespace, conversation, patch)
    except ApiException as exc:
        if exc.status == 404:
            log.debug(
                "no conversation to poke",
                extra={"context": {"conversation": conversation}},
            )
            return
        raise
