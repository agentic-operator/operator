"""Who acted, and what they may do: the facts a decision about a person rests on.

The receiver records who applied a label and never wakes a conversation for the operator's own
comments; the operator names who commented and looks their role up through the workspace's
map. What a role may then do is the policy's (tests/test_decisions.py, tests/policy).
"""


import base64
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

OPERATOR_ID = "4471"


SIGNING_TOKEN = "whsec_" + base64.b64encode(b"test-signing-key-0123456789").decode()


WORKSPACE = {
    "spec": {
        "tracker": {
            "gitlab": {
                "projectId": "1",
                "tokenSecretRef": {"name": "t", "key": "token"},
                "webhookSecretRef": {"name": "w", "key": "secret"},
                "operatorAccountIdentifier": OPERATOR_ID,
            }
        },
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}}},
        "secrets": {},
        "triggerLabel": "ai-agent",
    }
}


def _sign(body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    key = base64.b64decode(SIGNING_TOKEN.removeprefix("whsec_"))
    digest = hmac.new(key, f"m.{ts}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": "m",
        "webhook-timestamp": ts,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
    }


def _issue(author_id: str | None, labels=(("title", "ai-agent"),)) -> bytes:
    """An issue-update webhook adding the trigger label, as GitLab sends it."""
    user = {"username": "someone"}
    if author_id is not None:
        user["id"] = int(author_id)
    return json.dumps({
        "object_kind": "issue",
        "user": user,
        "project": {"id": 1},
        "labels": [dict(labels)] if labels else [],
        "object_attributes": {"iid": 7, "action": "update", "title": "X"},
        "changes": {"labels": {"previous": [], "current": [dict(labels)] if labels else []}},
    }).encode()


def _post_issue(monkeypatch, body, exists: bool):
    """Deliver a label webhook; return (created_body, patches)."""
    from kubernetes.client.exceptions import ApiException

    from agentic_operator.receiver import main as r

    created, patches = {}, []

    def _get(plural, ns, name):
        if plural == r.kube.WORKSPACES:
            return WORKSPACE
        if exists:
            return {"spec": {}}
        raise ApiException(status=404)

    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", _get)
    monkeypatch.setattr(r.kube, "create_cr", lambda plural, ns, b: created.update(b))
    monkeypatch.setattr(
        r.kube, "patch_cr", lambda plural, ns, name, patch: patches.append(patch)
    )
    with TestClient(r.app) as client:
        client.post("/webhook/ns/ws", content=body, headers=_sign(body))
    return created, patches


def test_labelling_records_who_did_it_on_the_conversation(monkeypatch):
    """A label leaves no comment, so who applied it must survive on the CR or it is lost."""
    created, _ = _post_issue(monkeypatch, _issue("4242"), exists=False)
    assert created["spec"]["triggeredBy"] == "4242"


def test_a_tracker_that_will_not_name_the_labeller_records_nothing(monkeypatch):
    """Absent must stay absent -- the runner fails closed on it rather than inventing a value."""
    created, _ = _post_issue(monkeypatch, _issue(None), exists=False)
    assert created["spec"]["triggeredBy"] is None


def test_re_labelling_replaces_the_recorded_trigger(monkeypatch):
    """Re-triggering is a fresh authorising act by whoever did it, not the original labeller."""
    _, patches = _post_issue(monkeypatch, _issue("777"), exists=True)
    assert patches and patches[0]["spec"]["triggeredBy"] == "777"


def test_re_labelling_by_nobody_the_tracker_names_forgets_who_asked_before(monkeypatch):
    """Kept, the earlier labeller would answer for a label somebody else applied: the turn it
    starts would run on the role of a person who did not ask for it. Recorded as nobody, it is
    refused unless the workspace takes labels nobody can be credited with
    (requireAttributedTrigger). A null in a merge patch takes the field away."""
    _, patches = _post_issue(monkeypatch, _issue(None), exists=True)
    assert [patch.get("spec") for patch in patches] == [{"triggeredBy": None}]


def test_a_comment_leaves_who_labelled_the_issue(monkeypatch):
    """The turns that start by themselves rest on that person's role. The thread names who
    commented, and the operator reads it there."""
    comment = json.dumps({
        "object_kind": "note",
        "user": {"username": "someone", "id": 555},
        "project": {"id": 1},
        "issue": {"iid": 7, "labels": [{"title": "ai-agent"}], "state": "opened"},
        "object_attributes": {"noteable_type": "Issue", "note": "go on", "system": False},
    }).encode()
    _, patches = _post_issue(monkeypatch, comment, exists=True)
    assert [list(patch) for patch in patches] == [["metadata"]]


def _edit(author_id: str) -> bytes:
    """An edit to an issue that already carries the label: a new description, say."""
    return json.dumps({
        "object_kind": "issue",
        "user": {"username": "someone", "id": int(author_id)},
        "project": {"id": 1},
        "labels": [{"title": "ai-agent"}],
        "object_attributes": {"iid": 7, "action": "update", "title": "X"},
        "changes": {"description": {"previous": "a", "current": "b"}},
    }).encode()


def test_editing_a_labelled_issue_neither_wakes_it_nor_changes_who_asked(monkeypatch):
    """Was: any edit woke the conversation and made the editor the account automatic turns
    rest on, so a Reporter fixing a typo could get the next step refused."""
    created, patches = _post_issue(monkeypatch, _edit("555"), exists=True)
    assert patches == [], "an edit woke the conversation or rewrote who asked"
    created, _ = _post_issue(monkeypatch, _edit("555"), exists=False)
    assert created == {}, "an edit started work the label never asked for"
