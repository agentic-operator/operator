"""The model gateway's file: what agentgateway holds for every open issue (release 3).

The operator writes it into the Secret the gateway pod mounts whole, and the gateway reloads it
when the kubelet swaps the mounted file (docs/DESIGN.md#the-model-gateway). In it:

- one Anthropic route, ``claude-*``, its key read from the file the chart mounts;
- one key per open issue: its hash, the models the issue's turns may use -- only priced ones,
  since the gateway serves a model it cannot price without counting it -- and one lifetime USD
  budget, ``issue``: the per-issue cap in USD, blocking, or an uncapped one that only counts;
- the request rule: no MCP servers, no server tool but web search;
- the operator's price table as the gateway's catalog, so one table prices every call;
- request logs off, so no prompt reaches the gateway's disk.

Never an admin address: the chart's ADMIN_ADDR binds the admin API, which agentgateway reads
before this file, and the chart's NetworkPolicy opens it to the operator alone. The operator
reads each issue's spend there (``spent_usd``) and asks it nothing else.

A key is listed while its conversation exists. A closed issue's key Secret stays, for the
issue's next conversation (``operator.keys``), but no call with it is accepted meanwhile.
"""

from __future__ import annotations

import base64
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
import yaml
from kubernetes.client.exceptions import ApiException
from pydantic import ValidationError

from agentic_operator import kube
from agentic_operator.common import gateway as names
from agentic_operator.common.config import Settings
from agentic_operator.common.logging import get_logger
from agentic_operator.models.crd import AgentRoleSpec, AgentWorkspaceSpec
from agentic_operator.operator import cost, keys

log = get_logger(__name__)
settings = Settings.from_env()

# The request rule, a require -- an expression that cannot be evaluated refuses -- as probed
# against agentgateway v1.8.1 with this module's own file (docs/DESIGN.md#the-model-gateway):
# - the Messages API only: the gateway passes a request on to any other path, with the Anthropic
#   key and uncounted, when its body names an allowed model -- files, batches, sessions;
# - the standard speed, region and service tier only: fast mode and US-only inference cost more
#   than the gateway counts;
# - no MCP servers, and every tool a client tool, custom, or web search.
RULE = (
    'request.method == "POST" && '
    'request.path in ["/v1/messages", "/v1/messages/count_tokens"] && '
    '(!has(llmRequest.speed) || llmRequest.speed == "standard") && '
    '(!has(llmRequest.inference_geo) || llmRequest.inference_geo == "global") && '
    '(!has(llmRequest.service_tier) || llmRequest.service_tier == "standard_only") && '
    '!has(llmRequest.mcp_servers) && (!has(llmRequest.tools) || '
    'llmRequest.tools.all(t, !has(t.type) || t.type == "custom" || '
    't.type.startsWith("web_search_")))'
)
# An uncapped issue's budget: never reached, so it only counts (Audit) -- the issue's spend is
# still the gateway's count.
UNCAPPED_USD = 1_000_000_000
# How long the operator waits for a spend reading before it falls back (operator/main.py).
SPEND_TIMEOUT = 5.0
# How the operator reaches the gateway's admin API; tests replace it.
transport: httpx.BaseTransport | None = None
_HEADER = (
    "# The model gateway's configuration, written by the agentic operator\n"
    "# (operator/gateway.py) and rewritten whenever an issue opens or closes: do not edit.\n"
)

# One writer at a time: two syncs reading the cluster a moment apart must not write the older.
_LOCK = threading.Lock()


@dataclass(frozen=True)
class GatewayKey:
    """An open issue's key as the gateway's file lists it."""

    name: str  # names.key_name(namespace, conversation)
    key_hash: str
    models: tuple[str, ...]
    cap_usd: float | None


def allowed_models(ws: AgentWorkspaceSpec, roles: Iterable[AgentRoleSpec]) -> tuple[str, ...]:
    """Every model an issue's turns may use -- the workspace's levels' and every role's
    overrides' -- that the price table prices, sorted."""
    models = {level.model for level in ws.seniority_models.values()}
    models |= {model for role in roles for model in role.model_override_by_level.values()}
    return tuple(sorted(model for model in models if cost.priced(model)))


def cap_usd(ws: AgentWorkspaceSpec) -> float | None:
    """The per-issue cap in USD, which the gateway counts in; None when there is no cap."""
    cap = ws.budget.per_issue_hard_cap
    if cap is None:
        return None
    return round(cap / (ws.budget.fx_rate or 1.0), 6)


def _budget_usd(ws: AgentWorkspaceSpec, searches: int) -> float | None:
    """What an issue's key may spend at the gateway: its cap less what its web searches cost,
    which the gateway cannot count -- so it blocks when tokens and searches reach the cap.
    Never below nothing; None when there is no cap."""
    cap = cap_usd(ws)
    if cap is None:
        return None
    return max(0.0, round(cap - searches * cost.WEB_SEARCH_USD, 6))


def _entry(key: GatewayKey) -> dict[str, Any]:
    capped = key.cap_usd is not None
    return {
        "keyHash": key.key_hash,
        "metadata": {"name": key.name},
        "allowedModels": list(key.models),
        "budgets": [{
            "name": names.BUDGET,
            "limit": {"unit": "USD", "amount": key.cap_usd if capped else UNCAPPED_USD},
            "onBudgetExceeded": "Block" if capped else "Audit",
        }],
    }


def render(keys_: Sequence[GatewayKey], upstream: str) -> str:
    """The gateway's file for ``keys_``. ``upstream``: Anthropic's API when empty, else the base
    URL its paths go after (the end-to-end suite's stand-in)."""
    params: dict[str, Any] = {"apiKey": {"file": names.KEY_FILE}}
    if upstream:
        params["baseUrl"] = upstream
    doc = {
        "config": {
            "database": {"url": f"sqlite://{names.DATA_DIR}/agw.db"},
            "logging": {"database": {"enabled": False}},
            "storage": {"mode": "readOnly"},
            "modelCatalog": [{"inline": cost.gateway_catalog()}],
        },
        "gateways": {"default": {"port": names.PORT}},
        "llm": {
            "gateways": ["default"],
            "models": [{"name": "claude-*", "provider": "anthropic", "params": params}],
            "policies": {
                "apiKey": {"mode": "strict", "keys": [_entry(key) for key in keys_]},
                "authorization": {"rules": [{"require": RULE}]},
            },
        },
    }
    text: str = yaml.safe_dump(doc, sort_keys=False)
    return _HEADER + text


def _held(namespace: str) -> dict[str, tuple[str, int]]:
    """Every issue's key hash and web searches so far (operator/keys.py), by the conversation
    it is for."""
    found = kube.core().list_namespaced_secret(namespace, label_selector=f"{keys.LABEL}=true")
    held: dict[str, tuple[str, int]] = {}
    for secret in found.items:
        annotations = secret.metadata.annotations or {}
        conversation = annotations.get(keys.ANNOTATION)
        encoded = (secret.data or {}).get(keys.KEY_DATA)
        if conversation and encoded:
            kept = str(annotations.get(keys.SEARCHES, ""))
            searches = int(kept) if kept.isascii() and kept.isdecimal() else 0
            held[conversation] = (names.key_hash(base64.b64decode(encoded).decode()), searches)
    return held


def _roles(namespace: str) -> list[AgentRoleSpec]:
    roles = []
    for role in kube.list_cr(kube.ROLES, namespace):
        try:
            roles.append(AgentRoleSpec.model_validate(role.get("spec") or {}))
        except ValidationError:
            log.warning("an AgentRole that does not validate gives no model to the gateway",
                        extra={"context": {"role": (role.get("metadata") or {}).get("name")}})
    return roles


def listed(namespace: str) -> list[GatewayKey]:
    """The keys the gateway's file lists: one per conversation in ``namespace`` that has its
    issue's key, with what its workspace allows. A conversation whose workspace is gone or does
    not validate is left out: nothing says what it may do."""
    held = _held(namespace)
    roles = _roles(namespace)
    workspaces: dict[str, AgentWorkspaceSpec | None] = {}
    out = []
    for conversation in kube.list_cr(kube.CONVERSATIONS, namespace):
        name = str(conversation["metadata"]["name"])
        if name not in held:
            continue
        ref = str((conversation.get("spec") or {}).get("workspaceRef"))
        if ref not in workspaces:
            workspaces[ref] = _workspace(namespace, ref)
        ws = workspaces[ref]
        if ws is None:
            continue
        key_hash, searches = held[name]
        out.append(GatewayKey(names.key_name(namespace, name), key_hash,
                              allowed_models(ws, roles), _budget_usd(ws, searches)))
    return sorted(out, key=lambda key: key.name)


def _workspace(namespace: str, name: str) -> AgentWorkspaceSpec | None:
    try:
        return AgentWorkspaceSpec.model_validate(
            kube.get_cr(kube.WORKSPACES, namespace, name).get("spec") or {})
    except ApiException as exc:
        if exc.status != 404:
            raise
    except ValidationError:
        log.warning("a workspace that does not validate gives its issues' keys nothing",
                    extra={"context": {"workspace": name}})
    return None


def _secret(name: str, namespace: str, encoded: str) -> dict[str, Any]:
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": namespace},
            "data": {names.CONFIG_KEY: encoded}}


def spent_usd(namespace: str, conversation: str) -> float | None:
    """What the gateway has counted against ``conversation``'s issue's key, in USD -- every call
    of every turn the issue had, a dead one's too -- or None when it cannot say: the key is not
    in its file yet, or the gateway cannot be read (logged, by the error's type only).

    Asked of the gateway's admin API, by the name its file gives the key, for the key's
    ``issue`` budget: the counter that also holds the issue to its cap. One GET, no redirect:
    nothing else of the admin API is ever asked."""
    name = names.key_name(namespace, conversation)
    url = (f"http://{settings.gateway_service}.{namespace}.svc:{names.ADMIN_PORT}"
           "/api/budgets/status")
    try:
        with httpx.Client(transport=transport, timeout=SPEND_TIMEOUT,
                          follow_redirects=False) as client:
            answer = client.get(url, params={"apiKeyName": name})
        if answer.status_code != 200:
            log.warning("the model gateway's spend for an issue could not be read", extra={
                "context": {"conversation": conversation, "status": answer.status_code}})
            return None
        used = next((b["usage"]["used"] for b in answer.json()["budgets"]
                     if b.get("apiKeyName") == name and b.get("name") == names.BUDGET), None)
        if used is None:
            log.warning("the model gateway's spend for an issue could not be read", extra={
                "context": {"conversation": conversation, "reason": "unknown-key"}})
            return None
        return float(Decimal(str(used)))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError,
            ArithmeticError) as exc:
        log.warning("the model gateway's spend for an issue could not be read", extra={
            "context": {"conversation": conversation, "error": type(exc).__name__}})
        return None


def converted(usd: float, ws: AgentWorkspaceSpec) -> float:
    """``usd`` in the workspace's currency (fxRate: units per USD), to four decimals as the
    status keeps it."""
    return round(usd * (ws.budget.fx_rate or 1.0), 4)


def issue_usd(counted: float, searches: int) -> float:
    """The issue's spend in USD: what the gateway counted, and the fee of the web searches it
    cannot count (operator/cost.py)."""
    return counted + searches * cost.WEB_SEARCH_USD


def metered(namespace: str, conversation: str, ws: AgentWorkspaceSpec,
            searches: int) -> float | None:
    """The issue's spend, in the workspace's currency: what the gateway counted, and the fee of
    ``searches`` web searches; None when the gateway cannot be read."""
    usd = spent_usd(namespace, conversation)
    return None if usd is None else converted(issue_usd(usd, searches), ws)


def sync(namespace: str) -> bool:
    """Write the gateway's file for ``namespace`` as the cluster stands: True if it changed."""
    with _LOCK:
        listed_ = listed(namespace)
        encoded = base64.b64encode(render(listed_, settings.gateway_upstream).encode()).decode()
        name = settings.gateway_config_secret
        core = kube.core()
        try:
            current = core.read_namespaced_secret(name, namespace)
        except ApiException as exc:
            if exc.status != 404:
                raise
            core.create_namespaced_secret(namespace, _secret(name, namespace, encoded))
        else:
            if (current.data or {}).get(names.CONFIG_KEY) == encoded:
                return False
            core.replace_namespaced_secret(name, namespace, _secret(name, namespace, encoded))
        log.info("wrote the model gateway's configuration",
                 extra={"context": {"secret": name, "keys": len(listed_)}})
        return True
