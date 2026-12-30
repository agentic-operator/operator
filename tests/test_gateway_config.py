"""The model gateway's file: what agentgateway holds for every open issue (release 3).

The operator writes it into a Secret the gateway pod mounts and reloads. What each test guards
is a property the release's spike proved against agentgateway v1.8.1 and the real Claude Code
CLI: the shape the gateway accepts, the key it counts by, the budget that blocks, the rule that
refuses server tools, and that nothing in it ever publishes the gateway's admin listener.
"""


from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
import yaml
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common import gateway as names
from agentic_operator.models.crd import AgentRoleSpec, AgentWorkspaceSpec
from agentic_operator.operator import gateway, keys

NS = "agentic-system"


SECRET = "agentic-gateway-config"


HASH = "sha256:" + "ab" * 32


def _key(name: str = f"{NS}/acme-issue-7", models: tuple[str, ...] = ("claude-haiku-5-5",),
         cap: float | None = 10.0) -> gateway.GatewayKey:
    return gateway.GatewayKey(name=name, key_hash=HASH, models=models, cap_usd=cap)


def _file(keys_: list[gateway.GatewayKey] | None = None, upstream: str = "") -> dict[str, Any]:
    text = gateway.render([_key()] if keys_ is None else keys_, upstream)
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def _keys_of(doc: dict[str, Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = doc["llm"]["policies"]["apiKey"]["keys"]
    return entries


SAMPLE = (Path(__file__).resolve().parents[1] / "deploy" / "examples"
          / "agentworkspace-sample.yaml")


def _ws(models: dict[str, str], cap: float | None = None, fx: float = 1.0) -> AgentWorkspaceSpec:
    """The README's sample workspace, with these models and this budget."""
    spec = yaml.safe_load(SAMPLE.read_text())["spec"]
    spec["seniorityModels"] = {level: {"model": model} for level, model in models.items()}
    spec["budget"] = {"currency": "EUR", "fxRate": fx,
                      **({"perIssueHardCap": cap} if cap is not None else {})}
    return AgentWorkspaceSpec.model_validate(spec)


def _role(overrides: dict[str, str]) -> AgentRoleSpec:
    return AgentRoleSpec.model_validate({
        "displayName": "r", "discipline": "d", "systemPromptTemplate": "x",
        "availableLevels": [1], "modelOverrideByLevel": overrides})


def test_allowed_are_the_workspaces_models_and_every_roles_override():
    ws = _ws({"1": "claude-haiku-5-5", "2": "claude-sonnet-5-5"})
    assert gateway.allowed_models(ws, [_role({"2": "claude-opus-5-5"}), _role({})]) == (
        "claude-haiku-5-5", "claude-opus-5-5", "claude-sonnet-5-5")


def test_an_unpriced_model_is_never_allowed():
    """The gateway serves a model it cannot price without counting it. Left out, its turns
    start nothing (``model-unpriced``); a workspace of only such models allows none -- [] is
    none to the gateway, not every model."""
    ws = _ws({"1": "claude-mythos-preview"})
    assert gateway.allowed_models(ws, [_role({"1": "my-own-model"})]) == ()
    [entry] = _keys_of(_file([_key(models=())]))
    assert entry["allowedModels"] == []


def test_the_cap_is_in_usd():
    """The workspace's cap is in its currency; the gateway counts USD (fxRate: units per USD)."""
    assert gateway.cap_usd(_ws({}, cap=9.0, fx=0.9)) == 10.0
    assert gateway.cap_usd(_ws({}, cap=None)) is None


class _Cluster:
    """Conversations, workspaces, roles and Secrets, as the API serves them."""

    def __init__(self) -> None:
        self.crs: dict[str, dict[str, dict[str, Any]]] = {
            kube.CONVERSATIONS: {}, kube.WORKSPACES: {}, kube.ROLES: {}}
        self.secrets: dict[str, dict[str, Any]] = {}
        self.writes = 0

    def conversation(self, name: str, workspace: str = "acme") -> None:
        self.crs[kube.CONVERSATIONS][name] = {"metadata": {"name": name},
                                              "spec": {"workspaceRef": workspace}}

    def key(self, conversation: str, key: str = "k", searches: str | None = None) -> None:
        kept = {} if searches is None else {keys.SEARCHES: searches}
        self.secrets[keys.secret_name(conversation)] = {
            "metadata": {"name": keys.secret_name(conversation),
                         "labels": {keys.LABEL: "true"},
                         "annotations": {keys.ANNOTATION: conversation, **kept}},
            "data": {keys.KEY_DATA: base64.b64encode(key.encode()).decode()}}

    # kube
    def list_cr(self, plural: str, namespace: str) -> list[dict[str, Any]]:
        return list(self.crs[plural].values())

    def get_cr(self, plural: str, namespace: str, name: str) -> dict[str, Any]:
        try:
            return self.crs[plural][name]
        except KeyError:
            raise ApiException(status=404) from None

    # core
    def list_namespaced_secret(self, namespace: str, label_selector: str) -> Any:
        label, value = label_selector.split("=")
        items = [s for s in self.secrets.values() if s["metadata"]["labels"].get(label) == value]
        return type("L", (), {"items": [type("S", (), {
            "metadata": type("M", (), {"annotations": s["metadata"]["annotations"],
                                       "name": s["metadata"]["name"]})(),
            "data": s["data"]})() for s in items]})()

    def read_namespaced_secret(self, name: str, namespace: str) -> Any:
        if name not in self.secrets:
            raise ApiException(status=404)
        return type("S", (), {"data": dict(self.secrets[name]["data"])})()

    def create_namespaced_secret(self, namespace: str, body: dict[str, Any]) -> None:
        if body["metadata"]["name"] in self.secrets:
            raise ApiException(status=409)
        self.writes += 1
        self.secrets[body["metadata"]["name"]] = {**body, "metadata": {
            **body["metadata"], "labels": {}}}

    def replace_namespaced_secret(self, name: str, namespace: str, body: dict[str, Any]) -> None:
        self.writes += 1
        self.secrets[name] = {**body, "metadata": {**body["metadata"], "labels": {}}}


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch) -> _Cluster:
    c = _Cluster()
    c.crs[kube.WORKSPACES]["acme"] = {"spec": _ws({"1": "claude-haiku-5-5"}, cap=10.0).model_dump(
        by_alias=True, exclude_none=True)}
    monkeypatch.setattr(gateway.kube, "list_cr", c.list_cr)
    monkeypatch.setattr(gateway.kube, "get_cr", c.get_cr)
    monkeypatch.setattr(gateway.kube, "core", lambda: c)
    monkeypatch.setattr(gateway.settings, "gateway_config_secret", SECRET)
    monkeypatch.setattr(gateway.settings, "gateway_upstream", "")
    return c


def test_an_open_issue_with_its_key_is_listed(cluster: _Cluster):
    cluster.conversation("acme-issue-7")
    cluster.key("acme-issue-7", "the-key")
    assert gateway.listed(NS) == [gateway.GatewayKey(
        name=f"{NS}/acme-issue-7", key_hash=names.key_hash("the-key"),
        models=("claude-haiku-5-5",), cap_usd=10.0)]


def test_an_issues_budget_at_the_gateway_is_its_cap_less_its_searches(cluster: _Cluster):
    """The gateway cannot count a web search's fee: what the issue's searches cost is taken
    off the key's budget, so the gateway blocks when tokens and searches reach the cap. 100
    searches at USD 0.01 leave 9 of a 10 USD cap; never below nothing."""
    for n, searches in (("7", "100"), ("8", "2000"), ("9", "abc")):
        cluster.conversation(f"acme-issue-{n}")
        cluster.key(f"acme-issue-{n}", searches=searches)
    assert [key.cap_usd for key in gateway.listed(NS)] == [9.0, 0.0, 10.0]


def test_an_uncapped_issues_budget_stays_uncapped_whatever_it_searched(cluster: _Cluster):
    cluster.crs[kube.WORKSPACES]["acme"] = {"spec": _ws({"1": "claude-haiku-5-5"}, cap=None)
                                            .model_dump(by_alias=True, exclude_none=True)}
    cluster.conversation("acme-issue-7")
    cluster.key("acme-issue-7", searches="100")
    [key] = gateway.listed(NS)
    assert key.cap_usd is None


def test_a_closed_issues_key_is_not_listed(cluster: _Cluster):
    """Its Secret stays, for the issue's next conversation; the key works at the gateway
    only while its conversation exists."""
    cluster.key("acme-issue-3")
    assert gateway.listed(NS) == []


def test_a_conversation_without_its_key_yet_is_not_listed(cluster: _Cluster):
    cluster.conversation("acme-issue-7")
    assert gateway.listed(NS) == []


def test_listed_is_in_a_stable_order(cluster: _Cluster):
    """So an unchanged world renders the same file, and nothing is rewritten for nothing."""
    for n in ("9", "10", "2"):
        cluster.conversation(f"acme-issue-{n}")
        cluster.key(f"acme-issue-{n}")
    assert [k.name for k in gateway.listed(NS)] == sorted(k.name for k in gateway.listed(NS))


def test_sync_writes_only_a_change(cluster: _Cluster):
    cluster.conversation("acme-issue-7")
    cluster.key("acme-issue-7")
    assert gateway.sync(NS) is True
    written = cluster.secrets[SECRET]["data"][names.CONFIG_KEY]
    assert yaml.safe_load(base64.b64decode(written)) == yaml.safe_load(
        gateway.render(gateway.listed(NS), ""))
    assert gateway.sync(NS) is False
    assert cluster.writes == 1
    cluster.conversation("acme-issue-8")
    cluster.key("acme-issue-8")
    assert gateway.sync(NS) is True
    assert cluster.writes == 2
