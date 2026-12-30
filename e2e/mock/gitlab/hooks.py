"""The mocked GitLab's webhooks: GitLab's payloads, signed as GitLab signs them with a hook's
signing token (Standard Webhooks: ``webhook-id``, ``webhook-timestamp``, ``webhook-signature``),
sent to each of the project's hooks in the order the changes happened, once the request that
made them has been answered -- as GitLab sends them, after the change is saved. The signing
token is the hook's maker's, given when the hook is added and never shown back (GitLab 19).

``payload`` and ``sign`` are what a scenario uses to post a hook GitLab would not send (S16).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import queue
import secrets
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from e2e.mock.gitlab.log import RequestLog
from e2e.mock.gitlab.state import (
    ApiError,
    Change,
    GitLab,
    Issue,
    MergeRequest,
    Note,
    ProjectSeed,
)

EVENTS = {"issue": "Issue Hook", "note": "Note Hook",
          "confidential_note": "Confidential Note Hook", "merge_request": "Merge Request Hook"}
# The changes of the request in flight, sent once it is answered; None outside a request.
_PENDING: ContextVar[list[Change] | None] = ContextVar("pending", default=None)


@dataclass(frozen=True)
class Hook:
    id: int
    project_id: int
    url: str
    signing_token: str | None
    issues_events: bool
    note_events: bool
    confidential_note_events: bool
    merge_requests_events: bool

    def wants(self, event: str) -> bool:
        return {"issue": self.issues_events, "note": self.note_events,
                "confidential_note": self.confidential_note_events,
                "merge_request": self.merge_requests_events}[event]


def payload(kind: Literal["issue", "note", "merge_request"], *, project: dict[str, Any],
            user: dict[str, Any], attributes: dict[str, Any], labels: list[str] | None = None,
            changes: dict[str, Any] | None = None, issue: dict[str, Any] | None = None,
            event: str | None = None) -> dict[str, Any]:
    """A webhook's body as GitLab sends it: labels as ``{"title": ...}`` objects, an issue
    update's ``changes``, a note's issue, and the ``event`` it is, where that is not its kind."""
    body: dict[str, Any] = {"object_kind": kind, "event_type": event or kind, "user": user,
                            "project": project, "object_attributes": attributes}
    if kind in ("issue", "merge_request"):
        body["labels"] = [{"title": label} for label in labels or []]
    if changes:
        body["changes"] = changes
    if issue is not None:
        body["issue"] = issue
    return body


def _signing_key(signing_token: str) -> bytes | None:
    """The key a signing token holds, or None when it is not ``whsec_`` and a base64 32-byte
    key -- which GitLab refuses."""
    if not signing_token.startswith("whsec_"):
        return None
    try:
        key = base64.b64decode(signing_token.removeprefix("whsec_"), validate=True)
    except binascii.Error:
        return None
    return key if len(key) == 32 else None


def sign(body: bytes, signing_token: str, message_id: str, timestamp: int) -> dict[str, str]:
    """The headers GitLab signs a webhook with, for ``signing_token`` (``whsec_<base64 key>``)."""
    key = base64.b64decode(signing_token.removeprefix("whsec_"))
    digest = hmac.new(key, f"{message_id}.{timestamp}.".encode() + body, hashlib.sha256).digest()
    return {"webhook-id": message_id, "webhook-timestamp": str(timestamp),
            "webhook-signature": "v1," + base64.b64encode(digest).decode()}


class Hooks:
    def __init__(self, state: GitLab, log: RequestLog) -> None:
        self.state, self.log = state, log
        self.hooks: list[Hook] = []
        self._outbox: queue.Queue[tuple[Hook, str, bytes, dict[str, int]]] = queue.Queue()
        state.listeners.append(self._changed)
        threading.Thread(target=self._deliver, name="webhooks", daemon=True).start()

    def add(self, project: ProjectSeed, url: str, *, signing_token: str | None,
            issues_events: bool, note_events: bool, confidential_note_events: bool,
            merge_requests_events: bool) -> Hook:
        """A hook with the signing token its maker chose -- GitLab 19 takes it, ``whsec_`` and a
        base64 32-byte key, and never shows it back -- or none, and then no signature."""
        if signing_token is not None and not _signing_key(signing_token):
            raise ApiError(400, "signing_token must be whsec_<base64> encoding a 32-byte key")
        hook = Hook(id=len(self.hooks) + 1, project_id=project.id, url=url,
                    signing_token=signing_token, issues_events=issues_events,
                    note_events=note_events,
                    confidential_note_events=confidential_note_events,
                    merge_requests_events=merge_requests_events)
        self.hooks.append(hook)
        return hook

    @contextmanager
    def collecting(self) -> Iterator[list[Change]]:
        """Hold the changes a request makes; ``send`` them once it is answered."""
        pending: list[Change] = []
        token = _PENDING.set(pending)
        try:
            yield pending
        finally:
            _PENDING.reset(token)

    def send(self, changes: list[Change]) -> None:
        for change in changes:
            body = json.dumps(self._payload(change)).encode()
            event = _event(change)
            for hook in self.hooks:
                if hook.project_id == change.project_id and hook.wants(event):
                    self._outbox.put((hook, EVENTS[event], body, _about(change)))

    def _changed(self, change: Change) -> None:
        pending = _PENDING.get()
        if pending is None:
            self.send([change])
        else:
            pending.append(change)

    def _deliver(self) -> None:
        with httpx.Client(timeout=10) as client:
            while True:
                hook, event, body, about = self._outbox.get()
                # Every request carries webhook-id and webhook-timestamp; only a hook with a
                # signing token adds webhook-signature, as GitLab's do.
                message_id, timestamp = f"msg_{secrets.token_hex(12)}", int(time.time())
                headers = {"Content-Type": "application/json", "X-Gitlab-Event": event,
                           "webhook-id": message_id, "webhook-timestamp": str(timestamp)}
                if hook.signing_token:
                    headers.update(sign(body, hook.signing_token, message_id, timestamp))
                entry: dict[str, Any] = {"kind": "hook", "url": hook.url, "event": event,
                                         "project": hook.project_id, **about}
                try:
                    entry["status"] = client.post(hook.url, content=body,
                                                  headers=headers).status_code
                except httpx.HTTPError as exc:
                    entry["error"] = f"{type(exc).__name__}: {exc}"
                self.log.add(**entry)

    def _payload(self, change: Change) -> dict[str, Any]:
        project = self.state.projects[change.project_id]
        actor = self.state.accounts[change.actor_id]
        user = {"id": actor.id, "name": actor.username, "username": actor.username}
        where = {"id": project.id, "name": project.path.rsplit("/", 1)[-1],
                 "path_with_namespace": project.path,
                 "web_url": f"{self.state.external_url}/{project.path}"}
        base = f"{self.state.external_url}/{project.path}"
        obj = change.obj
        if isinstance(obj, Issue):
            labels = change.changes.get("labels")
            return payload("issue", project=where, user=user, labels=obj.labels,
                           changes={"labels": {
                               "previous": [{"title": t} for t in labels["previous"]],
                               "current": [{"title": t} for t in labels["current"]]}}
                           if labels else None,
                           attributes={"id": obj.id, "iid": obj.iid, "title": obj.title,
                                       "description": obj.description, "state": obj.state,
                                       "action": change.action, "author_id": obj.author_id,
                                       "url": f"{base}/-/issues/{obj.iid}",
                                       "created_at": obj.created_at,
                                       "updated_at": obj.updated_at})
        if isinstance(obj, Note):
            issue: Issue = change.changes["issue"]
            return payload("note", project=where, user=user, event=_event(change),
                           issue={"id": issue.id, "iid": issue.iid, "title": issue.title,
                                  "state": issue.state,
                                  "labels": [{"title": t} for t in issue.labels]},
                           attributes={"id": obj.id, "note": obj.body, "noteable_type": "Issue",
                                       "author_id": obj.author_id, "system": False,
                                       "internal": obj.internal,
                                       "action": change.action, "created_at": obj.created_at,
                                       "updated_at": obj.updated_at,
                                       "url": f"{base}/-/issues/{issue.iid}#note_{obj.id}"})
        assert isinstance(obj, MergeRequest)
        return payload("merge_request", project=where, user=user,
                       attributes={"id": obj.id, "iid": obj.iid, "title": obj.title,
                                   "state": obj.state, "action": change.action,
                                   "source_branch": obj.source_branch,
                                   "target_branch": obj.target_branch,
                                   "url": f"{base}/-/merge_requests/{obj.iid}"})


def _event(change: Change) -> str:
    """The event a change is to a webhook, which asks for each kind on its own."""
    if isinstance(change.obj, Note) and change.obj.internal:
        return "confidential_note"
    return change.kind


def _about(change: Change) -> dict[str, int]:
    """What a hook was about, for the request log: its issue, or its merge request."""
    obj = change.obj
    if isinstance(obj, Issue):
        return {"issue": obj.iid}
    if isinstance(obj, Note):
        return {"issue": obj.issue_iid}
    assert isinstance(obj, MergeRequest)
    return {"merge_request": obj.iid}
