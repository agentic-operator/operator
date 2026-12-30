"""Writing an AgentConversation's status safely, from whichever process has to.

Two processes write it: the broker, which writes a runner's report of how its turn went
(``lastTurn``), and the operator, which writes everything else from the policy's answer. Both go
through here, because read-modify-write against a shared object loses concurrent updates: each
patch carries the resourceVersion it was based on, so a 409 means someone else wrote first, and
we re-read and re-apply instead of overwriting them.

Lives in ``common`` because both the operator's image and the receiver's, which the broker runs
from, use it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common.logging import get_logger
from agentic_operator.models.crd import AgentConversationStatus

log = get_logger(__name__)

PATCH_ATTEMPTS = 4


def patch(
    namespace: str,
    conversation: str,
    mutate: Callable[[AgentConversationStatus], bool | None],
    owned: Iterable[str],
    *,
    whole: Iterable[str] = (),
) -> bool:
    """Apply ``mutate`` to the conversation's status and write back only the ``owned`` keys.

    Returns whether anything was written. ``mutate`` runs against the status as it is NOW, on
    every attempt, and may return ``False`` to write nothing -- which is how a writer re-checks
    its precondition inside the loop instead of trusting the read it decided on. Returning
    ``None`` (the usual case) means write.

    ``owned`` is what this writer is responsible for. Keys outside it are never sent, so a
    concurrent writer's other fields survive; keys inside it are always sent, because an
    absent key in a merge patch means "leave it" -- a field this writer deliberately CLEARED
    has to go out as an explicit null or the clear silently does nothing.

    ``whole`` are owned keys whose value replaces the stored one entirely: what it leaves empty
    goes out as explicit nulls too, at every depth, because a merge patch leaves any nested key
    it does not mention. A turn's report is one: written over the last, it kept what that one
    said and it did not -- a crash's detail on a turn that succeeded, a step on a planner's
    turn.
    """
    keys = tuple(owned)
    replaced = tuple(whole)

    def build(status: AgentConversationStatus) -> dict[str, Any] | None:
        if mutate(status) is False:
            return None
        # exclude_none is right for NESTED optionals -- an undetermined spend amount, a
        # comment id the provider did not return. The top-level clears are restored below.
        full = status.model_dump(by_alias=True, exclude_none=True)
        scoped = {k: v for k, v in full.items() if k in keys}
        for key in keys:
            scoped.setdefault(key, None)
        if replaced:
            exact = status.model_dump(by_alias=True)
            for key in replaced:
                scoped[key] = exact[key]
        return scoped

    return _guarded(namespace, conversation, build)


def _guarded(
    namespace: str,
    conversation: str,
    build: Callable[[AgentConversationStatus], dict[str, Any] | None],
) -> bool:
    """Read, build the patch from what was read, and write it guarded by that read.

    A 409 means someone wrote in between, so the read is repeated and the patch rebuilt from
    it -- never re-sent from the stale one. ``build`` returning None writes nothing.
    """
    for attempt in range(PATCH_ATTEMPTS):
        cr = kube.get_cr(kube.CONVERSATIONS, namespace, conversation)
        status = AgentConversationStatus.model_validate(cr.get("status") or {})
        body = build(status)
        if body is None:
            return False
        try:
            kube.patch_cr_status(
                kube.CONVERSATIONS, namespace, conversation, body,
                resource_version=cr.get("metadata", {}).get("resourceVersion"),
            )
            return True
        except ApiException as exc:
            if exc.status != 409 or attempt == PATCH_ATTEMPTS - 1:
                raise
            log.info(
                "conversation changed while writing status; retrying",
                extra={"context": {"attempt": attempt + 1}},
            )
    # Unreachable: the last attempt returns or raises. Raising here rather than returning a
    # plausible False means a future change to the loop fails loudly instead of quietly
    # reporting "nothing written" for a write that may have happened.
    raise AssertionError("conversation status patch loop exited without returning")
