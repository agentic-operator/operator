import base64
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient
from kubernetes.client.exceptions import ApiException

# Kept self-contained (no cross-test import) so any pytest invocation works.
SIGNING_TOKEN = "whsec_" + base64.b64encode(b"test-signing-key-0123456789").decode()


def sign(body: bytes, token: str = SIGNING_TOKEN, message_id: str = "msg_1") -> dict[str, str]:
    """Build the Standard-Webhooks headers GitLab sends for a signing token."""
    ts = str(int(time.time()))
    key = base64.b64decode(token.removeprefix("whsec_"))
    digest = hmac.new(key, f"{message_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": message_id,
        "webhook-timestamp": ts,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
    }


WORKSPACE = {
    "spec": {
        "tracker": {
            "gitlab": {
                "baseUrl": "https://gitlab.com",
                "projectId": "1",
                "tokenSecretRef": {"name": "t", "key": "token"},
                "webhookSecretRef": {"name": "w", "key": "secret"},
            },
        },
        "scm": {
            "gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}},
        },
        "secrets": {},
        "triggerLabel": "ai-agent",
    }
}


def _patch_common(monkeypatch, r):
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, name, key: SIGNING_TOKEN)


def _issue_payload(labels):
    return {
        "object_kind": "issue",
        "user": {"username": "alice"},
        "project": {"id": 1},
        "labels": labels,
        "object_attributes": {"iid": 7, "action": "open", "title": "X", "url": "http://x/7"},
    }


def test_creates_conversation_when_labeled(monkeypatch):
    from agentic_operator.receiver import main as r

    created: dict = {}
    _patch_common(monkeypatch, r)

    def fake_get(plural, ns, name):
        if plural == r.kube.WORKSPACES:
            return WORKSPACE
        raise ApiException(status=404)

    monkeypatch.setattr(r.kube, "get_cr", fake_get)
    monkeypatch.setattr(r.kube, "create_cr", lambda plural, ns, body: created.update(body=body))

    body = json.dumps(_issue_payload([{"title": "ai-agent"}])).encode()
    with TestClient(r.app) as client:
        resp = client.post("/webhook/ns/myproj", content=body, headers=sign(body))

    assert resp.status_code == 202
    assert created["body"]["metadata"]["name"] == "myproj-issue-7"
    assert created["body"]["spec"]["workspaceRef"] == "myproj"


def test_ignores_unlabeled_issue(monkeypatch):
    from agentic_operator.receiver import main as r

    calls: dict = {"create": 0}
    _patch_common(monkeypatch, r)

    def fake_get(plural, ns, name):
        if plural == r.kube.WORKSPACES:
            return WORKSPACE
        raise ApiException(status=404)

    monkeypatch.setattr(r.kube, "get_cr", fake_get)
    monkeypatch.setattr(
        r.kube, "create_cr", lambda *a, **k: calls.__setitem__("create", calls["create"] + 1)
    )

    body = json.dumps(_issue_payload([])).encode()  # no trigger label
    with TestClient(r.app) as client:
        resp = client.post("/webhook/ns/myproj", content=body, headers=sign(body))

    assert resp.status_code == 204
    assert calls["create"] == 0


def test_rejects_bad_signature(monkeypatch):
    from agentic_operator.receiver import main as r

    _patch_common(monkeypatch, r)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: WORKSPACE)

    body = json.dumps(_issue_payload([{"title": "ai-agent"}])).encode()
    wrong = "whsec_" + base64.b64encode(b"not-the-configured-key").decode()
    with TestClient(r.app) as client:
        resp = client.post("/webhook/ns/myproj", content=body, headers=sign(body, token=wrong))

    assert resp.status_code == 401


def test_rejects_legacy_secret_token(monkeypatch):
    """The plaintext X-Gitlab-Token path is gone: such a request must not authenticate."""
    from agentic_operator.receiver import main as r

    _patch_common(monkeypatch, r)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: WORKSPACE)

    body = json.dumps(_issue_payload([{"title": "ai-agent"}])).encode()
    with TestClient(r.app) as client:
        resp = client.post(
            "/webhook/ns/myproj", content=body, headers={"X-Gitlab-Token": SIGNING_TOKEN}
        )

    assert resp.status_code == 401


def test_uvicorn_loggers_are_routed_through_the_json_handler():
    """uvicorn installs its own config with propagate=False, so its records never reach the
    root handler and come out as plain text. A collector parsing JSON silently drops them."""
    import json
    import logging

    from agentic_operator.common.logging import JsonFormatter, adopt_uvicorn_logs

    adopt_uvicorn_logs()
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        assert logger.handlers, f"{name} has no handler, so it falls back to uvicorn's"
        assert isinstance(logger.handlers[0].formatter, JsonFormatter), f"{name} is not JSON"
        assert logger.propagate is False  # would double-log through the root otherwise

    rec = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s", ("x",), None)
    assert json.loads(JsonFormatter().format(rec))["logger"] == "uvicorn.access"


def test_health_probe_requests_are_not_logged():
    """kubelet probes every few seconds forever. Logging them buries everything real."""
    import logging

    from agentic_operator.common.logging import adopt_uvicorn_logs

    adopt_uvicorn_logs(quiet_paths=frozenset({"/healthz", "/readyz"}))
    access = logging.getLogger("uvicorn.access")

    def record(path):
        return logging.LogRecord(
            "uvicorn.access", logging.INFO, "", 0, '%s - "%s %s %s" %d',
            ("1.2.3.4:5", "GET", path, "HTTP/1.1", 200), None,
        )

    assert access.filters, "no filter installed, so every probe is logged"
    assert not all(f.filter(record("/readyz")) for f in access.filters)
    assert not all(f.filter(record("/healthz")) for f in access.filters)
    assert all(f.filter(record("/webhook/ns/ws")) for f in access.filters), (
        "real requests must still be logged"
    )


def test_starting_the_receiver_adopts_the_uvicorn_loggers(monkeypatch):
    """The helper is useless unless the app actually calls it. Only startup can prove that."""
    import logging

    from fastapi.testclient import TestClient

    from agentic_operator.common.logging import JsonFormatter
    from agentic_operator.receiver import main as r

    access = logging.getLogger("uvicorn.access")
    access.handlers[:] = []
    access.filters[:] = []
    access.propagate = True
    monkeypatch.setattr(r.kube, "load_config", lambda: None)

    with TestClient(r.app):          # runs the lifespan
        pass

    assert access.handlers and isinstance(access.handlers[0].formatter, JsonFormatter)
    assert access.filters, "probe filtering was not applied at startup"


def _issue_event(action: str, iid: int = 7) -> bytes:
    import json
    return json.dumps({
        "object_kind": "issue",
        "user": {"username": "someone", "id": 99},
        "project": {"id": 1},
        "labels": [{"title": "ai-agent"}],
        "object_attributes": {"iid": iid, "action": action, "title": "X"},
    }).encode()


def test_a_resolved_work_item_deletes_the_conversation(monkeypatch):
    """Deleting cascades to the PVC and Jobs via ownerReferences. The issue thread and the git
    branch are canonical and survive; this object was only the control-plane view of them."""
    from agentic_operator.receiver import main as r

    deleted = []
    monkeypatch.setattr(r.kube, "delete_cr", lambda plural, ns, name: deleted.append(name))
    r._delete_conversation("ns", "ws-issue-7")
    assert deleted == ["ws-issue-7"]


def test_deleting_a_conversation_that_never_existed_is_not_an_error(monkeypatch):
    """An issue closed without ever being labelled has no conversation to remove."""
    from kubernetes.client.exceptions import ApiException

    from agentic_operator.receiver import main as r

    def _gone(plural, ns, name):
        raise ApiException(status=404)

    monkeypatch.setattr(r.kube, "delete_cr", _gone)
    r._delete_conversation("ns", "ws-issue-7")  # must not raise


def test_a_real_delete_failure_is_not_swallowed(monkeypatch):
    """A 403 means the conversation is still there and still able to spend."""
    import pytest
    from kubernetes.client.exceptions import ApiException

    from agentic_operator.receiver import main as r

    def _denied(plural, ns, name):
        raise ApiException(status=403)

    monkeypatch.setattr(r.kube, "delete_cr", _denied)
    with pytest.raises(ApiException):
        r._delete_conversation("ns", "ws-issue-7")


def test_a_close_webhook_deletes_the_conversation_end_to_end(monkeypatch):
    """The driver, the receiver and the delete must be connected, not just individually right.

    Each half was tested and the wire between them was not: the receiver could have ignored
    the resolved kind entirely and both halves would still pass.
    """
    from fastapi.testclient import TestClient

    from agentic_operator.receiver import main as r

    deleted = []
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: WORKSPACE)
    monkeypatch.setattr(r.kube, "delete_cr", lambda plural, ns, name: deleted.append(name))
    monkeypatch.setattr(r.kube, "create_cr", lambda plural, ns, body: None)
    monkeypatch.setattr(r.kube, "patch_cr", lambda plural, ns, name, patch: None)

    body = _issue_event("close")
    with TestClient(r.app) as client:
        response = client.post("/webhook/ns/ws", content=body, headers=sign(body))

    assert response.status_code == 202
    assert deleted == ["ws-issue-7"], "a closed issue did not remove its conversation"


def test_a_close_from_another_project_leaves_this_workspaces_conversation(monkeypatch):
    """Through the receiver: closing issue 7 of another project, in a hook signed with
    this workspace's token, deleted this workspace's conversation for issue 7, PVC and all."""
    from agentic_operator.receiver import main as r

    deleted = []
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: WORKSPACE)
    monkeypatch.setattr(r.kube, "delete_cr", lambda plural, ns, name: deleted.append(name))

    body = json.dumps({**json.loads(_issue_event("close")), "project": {"id": 2}}).encode()
    with TestClient(r.app) as client:
        response = client.post("/webhook/ns/ws", content=body, headers=sign(body))

    assert response.status_code == 204
    assert deleted == [], "another project's close deleted this workspace's conversation"


def test_a_comment_on_a_closed_issue_cleans_up_instead_of_resuming(monkeypatch):
    """Ordering: the resolved check must come BEFORE the operator-identity guard.

    This workspace has no operatorAccountIdentifier, so the comment path bails out early. If
    resolution were handled after it, a closed issue on such a workspace would never clean up.
    """
    import json

    from fastapi.testclient import TestClient

    from agentic_operator.receiver import main as r

    deleted, poked = [], []
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: WORKSPACE)
    monkeypatch.setattr(r.kube, "delete_cr", lambda plural, ns, name: deleted.append(name))
    monkeypatch.setattr(r.kube, "patch_cr", lambda plural, ns, name, patch: poked.append(name))

    body = json.dumps({
        "object_kind": "note",
        "user": {"username": "bob", "id": 99},
        "project": {"id": 1},
        "issue": {"iid": 7, "labels": [{"title": "ai-agent"}], "state": "closed"},
        "object_attributes": {"noteable_type": "Issue", "note": "nice", "system": False},
    }).encode()
    with TestClient(r.app) as client:
        response = client.post("/webhook/ns/ws", content=body, headers=sign(body))

    assert response.status_code == 202
    assert deleted == ["ws-issue-7"]
    assert poked == [], "a closed issue was resumed instead of cleaned up"


WORKSPACE_WITH_UID = {
    **WORKSPACE,
    "metadata": {"name": "ws", "namespace": "ns", "uid": "3f2b1c00-dead-4beef-8ace-000000000001"},
}


def _created(monkeypatch, workspace):
    import json

    from fastapi.testclient import TestClient

    from agentic_operator.receiver import main as r

    made: dict = {}
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: (
        workspace if plural == r.kube.WORKSPACES else _missing()))
    monkeypatch.setattr(r.kube, "create_cr",
                        lambda plural, ns, body: made.update(body) or body)

    body = json.dumps({
        "object_kind": "issue",
        "user": {"username": "alice", "id": 4242},
        "project": {"id": 1},
        "labels": [{"title": "ai-agent"}],
        "object_attributes": {"iid": 7, "action": "open", "state": "opened", "title": "X"},
    }).encode()
    with TestClient(r.app) as client:
        assert client.post("/webhook/ns/ws", content=body, headers=sign(body)).status_code == 202
    return made


def _missing():
    from kubernetes.client.exceptions import ApiException

    raise ApiException(status=404)


def test_a_new_conversation_is_owned_by_its_workspace(monkeypatch):
    """Otherwise deleting a workspace leaves every conversation it created behind, each
    holding a PVC, unreachable -- every trigger path is keyed on a workspace that is gone."""
    owners = _created(monkeypatch, WORKSPACE_WITH_UID)["metadata"]["ownerReferences"]
    assert len(owners) == 1
    owner = owners[0]
    assert owner["kind"] == "AgentWorkspace" and owner["name"] == "ws"
    assert owner["uid"] == WORKSPACE_WITH_UID["metadata"]["uid"], "GC matches on uid, not name"
    assert owner["blockOwnerDeletion"] is False, "deleting a workspace must not wait on this"


def test_a_workspace_with_no_uid_owns_nothing_rather_than_guessing(monkeypatch):
    """An ownerReference is matched on uid, so a wrong one does not fail loudly: Kubernetes
    garbage-collects the dependent within seconds and conversations vanish after creation."""
    assert _created(monkeypatch, WORKSPACE)["metadata"]["ownerReferences"] == []
