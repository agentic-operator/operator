"""Each issue's model key: what a turn's runner calls the model gateway with (release 3).

One key per issue, not per conversation: the gateway counts spend by the key, so a reopened
issue -- a new conversation of the same name -- must get the same key back, or its count starts
from nothing and the per-issue cap counts one conversation. So the key's Secret is owned
by the workspace, and outlives the conversation.
"""

from __future__ import annotations

import base64
import string
from types import SimpleNamespace
from typing import Any

import pytest
from kubernetes.client.exceptions import ApiException

from agentic_operator.common import gateway
from agentic_operator.operator import keys

NS = "agentic-system"
WORKSPACE = {"apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentWorkspace",
             "metadata": {"name": "acme", "namespace": NS, "uid": "ws-uid-1"}}


class _Core:
    """Secrets as the API serves them: a name taken is a 409, a name missing a 404, data base64,
    no annotations read as None; a replace stores the Secret it is given, unless refused."""

    def __init__(self, held: dict[str, dict[str, Any]] | None = None,
                 race: dict[str, Any] | None = None) -> None:
        self.held = held or {}
        self.race = race  # a Secret another wake creates first
        self.created: list[dict[str, Any]] = []
        self.attempts = 0
        self.replaced: list[str] = []
        self.refuse: int | None = None  # the status every replace is refused with

    def read_namespaced_secret(self, name: str, namespace: str) -> Any:
        if name not in self.held:
            raise ApiException(status=404)
        meta = self.held[name].get("metadata") or {}
        return SimpleNamespace(data=dict(self.held[name]["data"]), metadata=SimpleNamespace(
            name=name, labels=dict(meta.get("labels") or {}) or None,
            annotations=dict(meta.get("annotations") or {}) or None))

    def replace_namespaced_secret(self, name: str, namespace: str, body: Any) -> None:
        if self.refuse is not None:
            raise ApiException(status=self.refuse)
        self.replaced.append(name)
        meta = self.held[name].setdefault("metadata", {})
        meta["labels"] = dict(body.metadata.labels or {})
        meta["annotations"] = dict(body.metadata.annotations or {})
        self.held[name]["data"] = dict(body.data)

    def create_namespaced_secret(self, namespace: str, body: dict[str, Any]) -> None:
        self.attempts += 1
        name = body["metadata"]["name"]
        if self.race is not None:
            self.held[name], self.race = self.race, None
        if name in self.held:
            raise ApiException(status=409)
        self.created.append(body)
        self.held[name] = body


@pytest.fixture
def core(monkeypatch: pytest.MonkeyPatch) -> _Core:
    fake = _Core()
    monkeypatch.setattr(keys.kube, "core", lambda: fake)
    monkeypatch.setattr(keys.kube, "get_cr", lambda plural, ns, name: WORKSPACE)
    return fake


def _stored(key: str) -> dict[str, Any]:
    return {"data": {keys.KEY_DATA: base64.b64encode(key.encode()).decode()}}


def test_the_hash_is_the_gateways():
    """The hash agentgateway v1.8.1 accepted for this key in the release's spike: sha256 of the
    key's bytes as sent, hex, after "sha256:". Another form, and no turn's call is accepted."""
    assert gateway.key_hash("spike-conversation-key") == (
        "sha256:b742e2fdf1183bbbe67f3373054fd73ed45bdf328e1d7173f5447a4c37b71e34")
    # A key as token_urlsafe makes them, dashes and underscores at both ends: hashed as sent,
    # nothing trimmed (computed with sha256sum).
    assert gateway.key_hash("-_Qx3-key_-") == (
        "sha256:24073496007cc19ec50137cd3c5d69de0d1568c46ea4e7c59fd108bcd707fd17")


def test_the_key_is_named_for_the_issue():
    """A reopened issue's conversation has the same name, so the same key Secret."""
    assert keys.secret_name("acme-issue-7") == "acme-issue-7-model-key"
    assert gateway.key_name(NS, "acme-issue-7") == "agentic-system/acme-issue-7"


def test_a_key_is_owned_by_the_workspace_not_the_conversation():
    """Owned by the conversation, it would go when the issue closes, and the reopened
    issue's new key would start the gateway's count from nothing."""
    secret = keys.build(NS, "acme-issue-7", "k", WORKSPACE)
    assert secret["metadata"]["ownerReferences"] == [{
        "apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentWorkspace",
        "name": "acme", "uid": "ws-uid-1"}]


def test_the_secret_is_found_by_its_label_and_names_its_conversation():
    secret = keys.build(NS, "acme-issue-7", "k", WORKSPACE)
    assert secret["metadata"]["labels"] == {keys.LABEL: "true"}
    assert secret["metadata"]["annotations"] == {keys.ANNOTATION: "acme-issue-7"}
    assert secret["metadata"]["name"] == "acme-issue-7-model-key"
    assert secret["metadata"]["namespace"] == NS


def test_the_key_is_stored_as_the_api_stores_secret_data():
    secret = keys.build(NS, "acme-issue-7", "the-key", WORKSPACE)
    assert secret["type"] == "Opaque"
    assert base64.b64decode(secret["data"][keys.KEY_DATA]).decode() == "the-key"


def test_a_new_issue_gets_a_new_key(core: _Core):
    key = keys.ensure(NS, "acme-issue-7", "acme")
    [created] = core.created
    assert base64.b64decode(created["data"][keys.KEY_DATA]).decode() == key
    assert created["metadata"]["ownerReferences"][0]["uid"] == "ws-uid-1"


def test_a_reopened_issue_gets_its_key_back(core: _Core):
    """The Secret outlived the closed conversation; the new one calls with the same key."""
    core.held["acme-issue-7-model-key"] = _stored("kept")
    assert keys.ensure(NS, "acme-issue-7", "acme") == "kept"
    # Read, never written again: one call a turn, and the workspace not even read.
    assert core.attempts == 0


def test_two_wakes_minting_at_once_agree(core: _Core):
    """The other wake's key was written first: this wake's would be a key the gateway never
    lists, so it takes the stored one."""
    core.race = _stored("first")
    assert keys.ensure(NS, "acme-issue-7", "acme") == "first"
    assert core.created == []


def test_a_key_is_32_random_bytes():
    """token_urlsafe(32): 43 characters of base64url, and never the same twice."""
    first, second = keys.mint(), keys.mint()
    assert len(first) == 43 and set(first) <= set(string.ascii_letters + string.digits + "-_")
    assert first != second


# --- what the gateway counted, kept on the key ---------------------------------------------


HELD_KEY = "Qx3-the-issues-key-9f"


def _held(core: _Core, conversation: str = "acme-issue-7") -> str:
    """The issue's key Secret as ``ensure`` writes it: labelled, annotated, owned."""
    name = keys.secret_name(conversation)
    core.held[name] = keys.build(NS, conversation, HELD_KEY, WORKSPACE)
    return name


def test_the_gateways_count_is_kept_on_the_issues_key(core: _Core):
    """The gateway answers for a key only while its file lists it, and a reopened issue's key
    is listed again only as its first turn launches: until then, what the issue spent is what
    the operator last read, kept on the key's Secret, which outlived the conversation -- in USD,
    as the gateway counts, whatever the workspace's currency."""
    name = _held(core)
    keys.record(NS, "acme-issue-7", 0.0044, 0)
    assert keys.recorded(NS, "acme-issue-7") == 0.0044
    assert core.held[name]["metadata"]["annotations"][keys.SPENT] == "0.0044"


def test_keeping_the_count_keeps_the_key_and_how_it_is_found(core: _Core):
    """The gateway's file lists a key by its label and the conversation its annotation names:
    a record that dropped either would take the issue's key out of the gateway's file."""
    name = _held(core)
    keys.record(NS, "acme-issue-7", 0.0044, 0)
    stored = core.held[name]
    assert stored["metadata"]["labels"] == {keys.LABEL: "true"}
    assert stored["metadata"]["annotations"][keys.ANNOTATION] == "acme-issue-7"
    assert base64.b64decode(stored["data"][keys.KEY_DATA]).decode() == HELD_KEY


def test_a_count_unchanged_is_not_written_again(core: _Core):
    """Read at every turn's end, written only when the gateway counted something new."""
    name = _held(core)
    keys.record(NS, "acme-issue-7", 0.0044, 0)
    keys.record(NS, "acme-issue-7", 0.0044, 0)
    keys.record(NS, "acme-issue-7", 0.0051, 0)
    assert core.replaced == [name, name]
    assert keys.recorded(NS, "acme-issue-7") == 0.0051


def test_no_key_records_nothing_and_reads_as_nothing(core: _Core):
    """A key is made only by a launch: without one, nothing is kept, and none is made."""
    keys.record(NS, "acme-issue-7", 0.0044, 0)
    assert core.replaced == [] and core.created == []
    assert keys.recorded(NS, "acme-issue-7") is None


def test_a_count_not_kept_is_logged_and_the_turn_goes_on(core: _Core,
                                                         caplog: pytest.LogCaptureFixture):
    """The record is what the operator falls back on, not the count itself: a write the API
    refuses -- another writer first, a server's error -- is logged, and the next turn's end
    writes again. The log names the conversation and the status, never the key."""
    _held(core)
    core.refuse = 409
    with caplog.at_level("WARNING"):
        keys.record(NS, "acme-issue-7", 0.0044, 0)
    assert keys.recorded(NS, "acme-issue-7") is None
    [line] = [r for r in caplog.records if "model key" in r.getMessage()]
    assert line.levelname == "WARNING"
    assert HELD_KEY not in str(line.__dict__)


@pytest.mark.parametrize("kept", ["", "abc", "nan", "inf", "-0.5"])
def test_a_record_that_is_no_count_reads_as_nothing(core: _Core, kept: str):
    """Only the operator writes it; whatever else wrote one, a value that is not a count of
    money spent counts as no record."""
    name = _held(core)
    core.held[name]["metadata"]["annotations"][keys.SPENT] = kept
    assert keys.recorded(NS, "acme-issue-7") is None


def test_the_searches_are_kept_beside_the_count(core: _Core):
    """What the gateway cannot count: the issue's web searches, each charged on top of tokens.
    Kept on the key too, so a reopened issue's next conversation goes on from them."""
    name = _held(core)
    keys.record(NS, "acme-issue-7", 0.0044, 3)
    assert keys.searched(NS, "acme-issue-7") == 3
    assert core.held[name]["metadata"]["annotations"][keys.SEARCHES] == "3"


def test_a_new_search_count_alone_is_written(core: _Core):
    name = _held(core)
    keys.record(NS, "acme-issue-7", 0.0044, 3)
    keys.record(NS, "acme-issue-7", 0.0044, 4)
    assert core.replaced == [name, name]
    assert keys.searched(NS, "acme-issue-7") == 4


def test_no_key_has_no_searches(core: _Core):
    assert keys.searched(NS, "acme-issue-7") == 0


@pytest.mark.parametrize("kept", ["", "abc", "-1", "2.5"])
def test_a_searches_record_that_is_no_count_reads_as_none(core: _Core, kept: str):
    name = _held(core)
    core.held[name]["metadata"]["annotations"][keys.SEARCHES] = kept
    assert keys.searched(NS, "acme-issue-7") == 0
