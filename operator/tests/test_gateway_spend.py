"""What each issue's key has spent, read by the operator from the model gateway.

The operator asks agentgateway's admin API itself -- ``/api/budgets/status``, by the key's
name -- on the gateway Service's admin port, which the chart's NetworkPolicy opens to the
operator alone (docs/DESIGN.md#the-model-gateway). The answer is the counter that also enforces
the issue's cap, so the figure the issue is told is the figure the gateway holds it to.

The seam this guards: the operator's file names each issue's key and budget, and the operator
asks for that key and that budget by the same names. Two spellings and every reading is
nothing: the operator would fall back to what the runner says it spent, which is what an agent
can forge and what a dead turn never says.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import yaml

from agentic_operator.common import gateway as names
from agentic_operator.operator import gateway

NS = "agentic-system"
CONV = "acme-issue-7"
SERVICE = "agentic-gateway"


class _Admin:
    """agentgateway v1.8.1's ``/api/budgets/status``, as it answered on 2026-12-16: the
    budgets of the key named by ``apiKeyName``, amounts as decimal strings."""

    def __init__(self, budgets: list[dict[str, Any]] | None = None) -> None:
        self.budgets = budgets or []
        self.asked: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request)
        name = request.url.params.get("apiKeyName")
        held = [b for b in self.budgets if name is None or b["apiKeyName"] == name]
        return httpx.Response(200, json={"observedAt": 1797441659236, "budgets": held})


def _budget(name: str, used: str, budget: str = names.BUDGET) -> dict[str, Any]:
    return {"apiKeyName": name, "name": budget,
            "limit": {"unit": "USD", "amount": "10"},
            "usage": {"used": used, "remaining": "9", "exceeded": False},
            "window": {"start": 0, "end": None, "durationMs": None, "expired": False},
            "onBudgetExceeded": "Block", "updatedAt": 1797441651150}


@pytest.fixture(autouse=True)
def _service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gateway.settings, "gateway_service", SERVICE)


@pytest.fixture
def admin(monkeypatch: pytest.MonkeyPatch) -> _Admin:
    fake = _Admin()
    monkeypatch.setattr(gateway, "transport", httpx.MockTransport(fake))
    return fake


def test_spend_is_the_issue_budgets_used_amount(admin: _Admin):
    # Another budget of the same key first: only the issue's is the issue's spend.
    admin.budgets = [_budget(names.key_name(NS, CONV), "5", budget="another"),
                     _budget(names.key_name(NS, CONV), "0.123456789")]
    assert gateway.spent_usd(NS, CONV) == 0.123456789


def test_the_operator_asks_the_admin_api_one_thing(admin: _Admin):
    """One GET, on the gateway Service's admin port, for one key's budgets: nothing else of
    the admin API -- its UI, its configuration, its shutdown -- is ever asked."""
    gateway.spent_usd(NS, CONV)
    [request] = admin.asked
    assert request.method == "GET"
    assert (request.url.scheme, request.url.host, request.url.port, request.url.path) == (
        "http", f"{SERVICE}.{NS}.svc", names.ADMIN_PORT, "/api/budgets/status")
    assert dict(request.url.params) == {"apiKeyName": names.key_name(NS, CONV)}
    assert not request.content


def test_an_unknown_key_reads_as_nothing(admin: _Admin, caplog: pytest.LogCaptureFixture):
    """Not yet in the gateway's file, or its conversation gone: nothing to read, not nothing
    spent."""
    admin.budgets = [_budget(names.key_name(NS, "another-issue-8"), "3")]
    with caplog.at_level("WARNING"):
        assert gateway.spent_usd(NS, CONV) is None
    [line] = [r for r in caplog.records if "spend" in r.getMessage()]
    assert line.__dict__["context"] == {"conversation": CONV, "reason": "unknown-key"}


def test_another_keys_figure_is_never_taken(monkeypatch: pytest.MonkeyPatch):
    """The answer is checked, not trusted to be filtered: a gateway that answered every key's
    budgets would otherwise hand this issue another's spend."""
    unfiltered = [_budget(names.key_name(NS, "another-issue-8"), "3")]
    monkeypatch.setattr(gateway, "transport", httpx.MockTransport(
        lambda request: httpx.Response(200, json={"budgets": unfiltered})))
    assert gateway.spent_usd(NS, CONV) is None


def test_a_redirect_is_not_followed(monkeypatch: pytest.MonkeyPatch):
    """A redirect would take the operator to another admin path: it is an unreadable answer."""
    asked: list[str] = []

    def _redirecting(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/api/budgets/status":
            return httpx.Response(307, headers={"location": "/quitquitquit"})
        return httpx.Response(200, json={"budgets": [_budget(names.key_name(NS, CONV), "0")]})

    monkeypatch.setattr(gateway, "transport", httpx.MockTransport(_redirecting))
    assert gateway.spent_usd(NS, CONV) is None
    assert asked == ["/api/budgets/status"]


def test_an_unreachable_gateway_reads_as_nothing_and_says_why_by_type(
        monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    def _refused(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused to 10.0.0.1", request=request)

    monkeypatch.setattr(gateway, "transport", httpx.MockTransport(_refused))
    with caplog.at_level("WARNING"):
        assert gateway.spent_usd(NS, CONV) is None
    [line] = [r for r in caplog.records if "spend" in r.getMessage()]
    assert line.__dict__["context"]["error"] == "ConnectError"
    assert "10.0.0.1" not in json.dumps(line.__dict__["context"])


@pytest.mark.parametrize("answer", [
    httpx.Response(200, text="<html>the UI</html>"),
    httpx.Response(500, json={"budgets": []}),
    httpx.Response(200, json={"observedAt": 1}),
    httpx.Response(200, json={"budgets": [{"apiKeyName": f"{NS}/{CONV}", "name": "issue"}]}),
    httpx.Response(200, json={"budgets": [_budget(f"{NS}/{CONV}", "not a number")]}),
    httpx.Response(200, json={"budgets": ["issue"]}),
    httpx.Response(200, json=[]),
    httpx.Response(200, json={"budgets": None}),
    httpx.Response(200, json={"budgets": [{"apiKeyName": f"{NS}/{CONV}", "name": "issue",
                                           "usage": None}]}),
], ids=["html", "500", "no-budgets", "no-usage", "not-a-number", "not-a-budget", "a-list",
        "null-budgets", "null-usage"])
def test_an_unreadable_answer_reads_as_nothing(monkeypatch: pytest.MonkeyPatch,
                                              answer: httpx.Response):
    monkeypatch.setattr(gateway, "transport", httpx.MockTransport(lambda request: answer))
    assert gateway.spent_usd(NS, CONV) is None


def test_the_operator_finds_the_key_by_the_names_its_file_gives(admin: _Admin):
    """The seam, in-process: the key name and the budget name the operator's file gives a
    conversation's key are the names it asks the gateway for."""
    text = gateway.render([gateway.GatewayKey(names.key_name(NS, CONV), "sha256:" + "0" * 64,
                                              ("claude-haiku-5-5",), 10.0)], "")
    [entry] = yaml.safe_load(text)["llm"]["policies"]["apiKey"]["keys"]
    [budget] = entry["budgets"]
    admin.budgets = [_budget(entry["metadata"]["name"], "0.5", budget=budget["name"])]
    assert gateway.spent_usd(NS, CONV) == 0.5
