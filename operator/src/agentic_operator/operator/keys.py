"""Each issue's model key: the credential a turn's runner calls the model gateway with.

One per issue, kept in Secret ``<conversation>-model-key``: a conversation is named for its issue
(``<workspace>-issue-<n>``), so a reopened issue's conversation finds its key again. The gateway
counts spend by the key, so the issue's count carries on across a close and a reopen, and the
per-issue cap counts every conversation the issue had. The Secret is owned by the
workspace, not the conversation, for that reason; it goes with the workspace.

The key is good at the gateway only, and only while its issue's conversation exists: the
operator lists it in the gateway's file then, and not otherwise (``operator.gateway``). The
gateway answers for a key's count only while it lists the key, so the operator keeps its last
reading on the key's Secret too: what a reopened issue had spent, until its first turn launches
and the gateway lists the key again (``record``).
"""

from __future__ import annotations

import base64
import math
import secrets
from collections.abc import Mapping
from typing import Any

from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common.logging import get_logger

log = get_logger(__name__)

KEY_DATA = "key"
# How the operator finds every issue's key, and which conversation each is for: a label value
# holds 63 characters, which a conversation's name may pass.
LABEL = "agentic-operator.github.io/model-key"
ANNOTATION = "agentic-operator.github.io/conversation"
# What the gateway last counted against the key, in USD (``record``).
SPENT = "agentic-operator.github.io/spent-usd"
# The issue's web searches, whose fee the gateway cannot count (``record``).
SEARCHES = "agentic-operator.github.io/web-searches"


def secret_name(conversation: str) -> str:
    return f"{conversation}-model-key"


def mint() -> str:
    """A new key: 32 random bytes, URL-safe, as a header carries it."""
    return secrets.token_urlsafe(32)


def build(namespace: str, conversation: str, key: str,
          workspace: Mapping[str, Any]) -> dict[str, Any]:
    """The Secret holding ``conversation``'s issue's key, owned by ``workspace`` (its object)."""
    meta = workspace["metadata"]
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {
            "name": secret_name(conversation),
            "namespace": namespace,
            "labels": {LABEL: "true"},
            "annotations": {ANNOTATION: conversation},
            "ownerReferences": [{
                "apiVersion": workspace["apiVersion"], "kind": workspace["kind"],
                "name": meta["name"], "uid": meta["uid"]}],
        },
        "data": {KEY_DATA: base64.b64encode(key.encode()).decode()},
    }


def _read(namespace: str, conversation: str) -> str | None:
    try:
        secret = kube.core().read_namespaced_secret(secret_name(conversation), namespace)
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise
    encoded = (secret.data or {}).get(KEY_DATA)
    return base64.b64decode(encoded).decode() if encoded else None


def ensure(namespace: str, conversation: str, workspace: str) -> str:
    """``conversation``'s issue's key: the one kept, or a new one minted and kept. Two wakes
    minting at once agree: the second finds the name taken and takes the key written first."""
    kept = _read(namespace, conversation)
    if kept is not None:
        return kept
    owner = kube.get_cr(kube.WORKSPACES, namespace, workspace)
    key = mint()
    try:
        kube.core().create_namespaced_secret(namespace, build(namespace, conversation, key, owner))
    except ApiException as exc:
        if exc.status != 409:
            raise
        stored = _read(namespace, conversation)
        if stored is None:
            raise
        return stored
    return key


def record(namespace: str, conversation: str, usd: float, searches: int) -> None:
    """Keep what the gateway counted against ``conversation``'s issue's key, in USD, and the
    issue's web searches, whose fee it cannot count, on the key's Secret: the operator reads them
    back when the gateway cannot say (``recorded``), and as a reopened issue's searches so far
    (``searched``). Written only when either changed, onto the Secret as read, so its key, label
    and annotations stay. A key not made yet keeps nothing; a write the API refuses is logged,
    and the next reading writes again -- the record is a fallback, never the count."""
    name = secret_name(conversation)
    kept = {SPENT: repr(float(usd)), SEARCHES: str(int(searches))}
    try:
        secret = kube.core().read_namespaced_secret(name, namespace)
        annotations = dict(secret.metadata.annotations or {})
        if all(annotations.get(field) == value for field, value in kept.items()):
            return
        annotations.update(kept)
        secret.metadata.annotations = annotations
        kube.core().replace_namespaced_secret(name, namespace, secret)
    except ApiException as exc:
        if exc.status == 404:
            return
        log.warning("the issue's spend could not be kept on its model key", extra={
            "context": {"conversation": conversation, "status": exc.status}})


def recorded(namespace: str, conversation: str) -> float | None:
    """What ``record`` last kept for ``conversation``'s issue, in USD; None without a key, a
    record, or a record that is not an amount of money spent."""
    try:
        secret = kube.core().read_namespaced_secret(secret_name(conversation), namespace)
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise
    try:
        usd = float((secret.metadata.annotations or {}).get(SPENT, ""))
    except ValueError:
        return None
    return usd if math.isfinite(usd) and usd >= 0 else None


def searched(namespace: str, conversation: str) -> int:
    """The issue's web searches as ``record`` last kept them; 0 without a key, a record, or a
    record that is not a count."""
    try:
        secret = kube.core().read_namespaced_secret(secret_name(conversation), namespace)
    except ApiException as exc:
        if exc.status == 404:
            return 0
        raise
    kept = str((secret.metadata.annotations or {}).get(SEARCHES, ""))
    return int(kept) if kept.isascii() and kept.isdecimal() else 0
