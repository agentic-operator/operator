"""The model gateway's file: what agentgateway holds for every open issue (release 3).

The operator writes it into a Secret the gateway pod mounts and reloads. What each test guards
is a property the release's spike proved against agentgateway v1.8.1 and the real Claude Code
CLI: the shape the gateway accepts, the key it counts by, the budget that blocks, the rule that
refuses server tools, and that nothing in it ever publishes the gateway's admin listener.
"""


from __future__ import annotations

from typing import Any

import kopf
import pytest
import yaml

from agentic_operator import kube
from agentic_operator.common import gateway as names
from agentic_operator.operator import cost, gateway
from agentic_operator.operator import main as op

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


def test_the_file_is_the_one_the_spike_proved():
    """The attached form (llm.gateways): only there does the request rule see the body."""
    doc = _file()
    assert doc["config"]["database"] == {"url": "sqlite:///var/lib/agentgateway/agw.db"}
    assert doc["config"]["logging"] == {"database": {"enabled": False}}
    assert doc["config"]["storage"] == {"mode": "readOnly"}
    assert doc["config"]["modelCatalog"] == [{"inline": cost.gateway_catalog()}]
    assert doc["gateways"] == {"default": {"port": names.PORT}}
    assert doc["llm"]["gateways"] == ["default"]
    assert doc["llm"]["models"] == [{
        "name": "claude-*", "provider": "anthropic",
        "params": {"apiKey": {"file": names.KEY_FILE}}}]
    assert doc["llm"]["policies"]["apiKey"]["mode"] == "strict"
    assert doc["llm"]["policies"]["authorization"] == {"rules": [{"require": gateway.RULE}]}


def test_the_rule_lets_through_the_messages_api_at_standard_prices_only():
    """The rule as probed against agentgateway v1.8.1 with this module's own file (the release's
    final review). Without the method and path, the gateway passes any request whose body names
    an allowed model on to any path, with the Anthropic key and uncounted: DELETE
    /v1/files/<id>, POST /v1/sessions, batches. Without the body clauses, fast mode and
    US-only inference reach Anthropic, which charges 2x and 1.1x what the gateway counts. The
    path is without its query: the CLI's /v1/messages?beta=true passes. No MCP servers; every
    tool a client tool, custom, or web search. An evaluation error counts as false, so a
    require fails closed. S27 asks the gateway for each of these from a turn's pod."""
    assert gateway.RULE == (
        'request.method == "POST" && '
        'request.path in ["/v1/messages", "/v1/messages/count_tokens"] && '
        '(!has(llmRequest.speed) || llmRequest.speed == "standard") && '
        '(!has(llmRequest.inference_geo) || llmRequest.inference_geo == "global") && '
        '(!has(llmRequest.service_tier) || llmRequest.service_tier == "standard_only") && '
        '!has(llmRequest.mcp_servers) && (!has(llmRequest.tools) || '
        'llmRequest.tools.all(t, !has(t.type) || t.type == "custom" || '
        't.type.startsWith("web_search_")))')


def test_no_request_text_is_kept_on_the_gateways_disk():
    """Request logs would keep every prompt -- repository code, issue text -- in the database."""
    assert _file()["config"]["logging"]["database"]["enabled"] is False


def test_no_admin_address_is_ever_set():
    """The admin API serves a UI, a configuration dump and a shutdown, with no authentication:
    where it listens is the chart's ADMIN_ADDR alone, which agentgateway reads before this file,
    beside the NetworkPolicy that confines it. Two places would be two answers."""
    def every_key(value: Any) -> list[str]:
        if isinstance(value, dict):
            return [*value, *(k for item in value.values() for k in every_key(item))]
        if isinstance(value, list):
            return [k for item in value for k in every_key(item)]
        return []

    found = every_key(_file(upstream="http://model:8080/v1"))
    assert not {"adminAddr", "admin_addr", "ADMIN_ADDR"} & set(found)


def test_no_upstream_is_anthropics_own():
    assert "baseUrl" not in _file()["llm"]["models"][0]["params"]


def test_an_upstream_is_its_base_url():
    """The stand-in seam (gateway.anthropicBaseUrl): Anthropic's paths go after it, so the
    stand-in's is given with /v1, as the spike found."""
    params = _file(upstream="http://model:8080/v1")["llm"]["models"][0]["params"]
    assert params["baseUrl"] == "http://model:8080/v1"


def test_a_capped_key_blocks_at_the_cap_in_usd():
    [entry] = _keys_of(_file([_key(cap=5.0)]))
    assert entry == {
        "keyHash": HASH, "metadata": {"name": f"{NS}/acme-issue-7"},
        "allowedModels": ["claude-haiku-5-5"],
        "budgets": [{"name": names.BUDGET, "limit": {"unit": "USD", "amount": 5.0},
                     "onBudgetExceeded": "Block"}]}


def test_an_uncapped_key_is_counted_and_never_blocked():
    """With no cap there is nothing to block at, but the issue's spend is still the gateway's
    count: an Audit budget counts and only logs."""
    [entry] = _keys_of(_file([_key(cap=None)]))
    assert entry["budgets"] == [{
        "name": names.BUDGET, "limit": {"unit": "USD", "amount": gateway.UNCAPPED_USD},
        "onBudgetExceeded": "Audit"}]


def test_no_open_issue_is_a_file_with_no_keys():
    assert _keys_of(_file([])) == []


def _handlers(kind: str) -> list[Any]:
    registry = kopf.get_default_registry()
    return list(getattr(registry, kind).get_all_handlers())


def test_a_workspace_change_resyncs():
    """A workspace's cap or models change what its issues' keys may do: its create, update and
    resume each sync the file."""
    on_ws = [h for h in _handlers("_changing")
             if h.fn is op.sync_gateway and h.selector is not None
             and h.selector.any_name == kube.WORKSPACES]
    assert {h.reason.value for h in on_ws if h.reason} == {"create", "update"}
    assert any(h.initial for h in on_ws), "a workspace that existed before a restart: resume"


def test_a_timer_resyncs():
    """A deleted conversation's event can be missed; the file converges within the interval."""
    timers = [h for h in _handlers("_spawning") if h.fn is op.resync_gateway]
    assert timers and all(t.interval for t in timers)


def test_a_deleted_conversation_is_unlisted():
    """Unlisted at once on its delete, without a finalizer: a conversation is never held back
    from deletion for the gateway's file. A raw event, not ``on.delete``: the receiver deletes
    in the background, the conversation is gone at once, and an optional delete handler would
    never run."""
    watching = [h for h in _handlers("_watching") if h.fn is op.unlist_conversation]
    assert [h.selector.any_name for h in watching] == [kube.CONVERSATIONS]


def test_only_a_deletion_resyncs(monkeypatch: pytest.MonkeyPatch):
    """Every status patch is an event: only the last one, DELETED, changes the file."""
    synced: list[str] = []
    monkeypatch.setattr(op.gateway, "sync", synced.append)
    op.unlist_conversation(type="MODIFIED", namespace=NS)
    op.unlist_conversation(type="ADDED", namespace=NS)
    assert synced == []
    op.unlist_conversation(type="DELETED", namespace=NS)
    assert synced == [NS]


def test_a_launch_writes_the_key_and_the_file_before_its_job(monkeypatch: pytest.MonkeyPatch,
                                                             engine: Any):
    """The seam: a Job created first would start a pod whose key the gateway has never heard
    of; it waits, but a key never written would fail every first turn."""
    from world import NAME, build

    w = build(monkeypatch, engine)
    order: list[tuple[str, ...]] = []
    monkeypatch.setattr(op.keys, "ensure",
                        lambda ns, conv, ws: order.append(("key", conv, ws)) or "k")
    monkeypatch.setattr(op.gateway, "sync", lambda ns: order.append(("file", ns)) or True)
    batch = op.kube.batch()

    class _Batch:
        @staticmethod
        def create_namespaced_job(**kwargs: Any) -> None:
            order.append(("job",))
            batch.create_namespaced_job(**kwargs)

    monkeypatch.setattr(op.kube, "batch", lambda: _Batch())
    w.created()
    assert order == [("key", NAME, "ws"), ("file", "ns"), ("job",)]


def test_startup_syncs(monkeypatch: pytest.MonkeyPatch):
    synced: list[str] = []
    monkeypatch.setattr(op.gateway, "sync", synced.append)
    for check in ("check_crd", "check_broker", "check_gateway", "load_policy"):
        monkeypatch.setattr(op, check, lambda *a, **k: None)
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "quieten_access_logs", lambda *a: None)
    op.startup()
    assert synced == [op.settings.namespace]


def test_startup_refuses_without_the_gateways_names(monkeypatch: pytest.MonkeyPatch):
    """Through the startup handler, which is what runs the check."""
    for check in ("check_crd", "check_broker", "load_policy"):
        monkeypatch.setattr(op, check, lambda *a, **k: None)
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op.gateway, "sync", lambda ns: True)
    monkeypatch.setattr(op.settings, "gateway_service", "")
    monkeypatch.setattr(op.settings, "gateway_config_secret", SECRET)
    with pytest.raises(kopf.PermanentError, match="GATEWAY_SERVICE"):
        op.startup()


def test_the_operator_does_not_start_without_the_gateways_names(monkeypatch: pytest.MonkeyPatch):
    """Without them no key would ever reach the gateway, and every turn would wait its two
    minutes for a key, then fail."""
    monkeypatch.setattr(op.settings, "gateway_service", "")
    monkeypatch.setattr(op.settings, "gateway_config_secret", SECRET)
    with pytest.raises(kopf.PermanentError):
        op.check_gateway()
    monkeypatch.setattr(op.settings, "gateway_service", "agentic-gateway")
    monkeypatch.setattr(op.settings, "gateway_config_secret", "")
    with pytest.raises(kopf.PermanentError):
        op.check_gateway()


def test_a_turn_on_an_unpriced_model_does_not_start(monkeypatch: pytest.MonkeyPatch, engine: Any):
    """The gateway would serve a model the price table lacks without counting it -- spend no cap
    sees. So the operator starts no turn on it, and the issue says which model and why."""
    from world import build, workspace

    w = build(monkeypatch, engine, ws=workspace(
        seniorityModels={"1": {"model": "claude-mythos-preview"}}))
    w.created()
    assert not w.jobs
    [said] = [s for s in w.said if "No turn started" in s]
    assert "claude-mythos-preview" in said and "price" in said
