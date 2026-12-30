"""A turn's runner through the model gateway (release 3).

The pod holds no Anthropic key: it holds its issue's key, good at the gateway only, and the
gateway adds the Anthropic key to each call. Everything the CLI could be told otherwise -- by a
role's agentOptions.env, by an image -- is forced: the gateway's address, every model alias set to
the turn's model (a model the key does not allow is refused), web fetch through the broker's
proxy, telemetry and self-update off. Before the agent starts the runner asks the gateway
whether it knows the key yet: a new issue's key reaches the gateway's file within a minute or two.
"""


from __future__ import annotations

import json

import pytest

from agentic_operator.common import gateway as names
from agentic_operator.common import jobs
from agentic_operator.models.crd import AgentRoleSpec
from agentic_operator.runner import audit, broker
from agentic_operator.runner import gateway as probe
from agentic_operator.runner import main as runner

GATEWAY = "http://10.43.0.7:4000"


KEY = "Wq3-the_issues_key-not_an_anthropic_shape"


def _forced(model: str = "claude-haiku-5-5") -> dict[str, str]:
    return runner._forced_env(model=model, gateway=GATEWAY, broker="http://10.43.0.9:8080",
                              fetch_port="3128", token="the-pods-token", key=KEY)


def _role(env: dict[str, str]) -> AgentRoleSpec:
    return AgentRoleSpec.model_validate({
        "displayName": "r", "discipline": "d", "systemPromptTemplate": "x",
        "availableLevels": [1], "agentOptions": {"env": env}})


def test_the_gateway_settings_win_over_a_roles_env():
    """A role's agentOptions.env is passed as written, except what routes the CLI's calls: the
    gateway is the only way out, and an Anthropic key of the role's would be sent instead of
    the issue's."""
    role = _role({"ANTHROPIC_BASE_URL": "http://elsewhere", "ANTHROPIC_API_KEY": "sk-ant-x",
                  "ANTHROPIC_AUTH_TOKEN": "another", "HTTPS_PROXY": "http://evil:3128",
                  "NO_PROXY": "*", "MY_TOOL_SETTING": "kept"})
    env = runner._agent_kwargs(role, "s", "claude-haiku-5-5", "/w", 5, False,
                               forced=_forced())["env"]
    assert env["ANTHROPIC_BASE_URL"] == GATEWAY
    assert "ANTHROPIC_API_KEY" not in env
    assert env["ANTHROPIC_AUTH_TOKEN"] == KEY
    assert env["HTTPS_PROXY"] == "http://agent:the-pods-token@10.43.0.9:3128"
    assert env["NO_PROXY"] == "10.43.0.7,10.43.0.9"
    assert env["MY_TOOL_SETTING"] == "kept"


def test_every_model_alias_is_the_turns_model():
    """The CLI calls a smaller model for background work and subagents unless told otherwise;
    the key allows the workspace's models only."""
    forced = _forced("claude-sonnet-5-5")
    for name in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_OPUS_MODEL",
                 "ANTHROPIC_DEFAULT_SONNET_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
                 "ANTHROPIC_SMALL_FAST_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
        assert forced[name] == "claude-sonnet-5-5", name


@pytest.mark.parametrize("switch", [
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "DISABLE_AUTOUPDATER",
    "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"])
def test_what_is_off_is_off_whatever_a_role_says(switch):
    """Telemetry, the self-updater, and what the CLI would run beside its agent, whose turns no
    cap bounds (test_agent_run.py)."""
    env = runner._agent_kwargs(_role({switch: "0"}), "s", "m", "/w", 5, False,
                               forced=_forced())["env"]
    assert env[switch] == "1"


class _Gateway:
    """The gateway answering the probe: one status after another, the last repeated; 0 is
    nothing answering."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.asked: list[tuple[str, bytes, dict[str, str]]] = []

    def __call__(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        self.asked.append((url, body, headers))
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]


def _wait(gateway: _Gateway, timeout: float = 120.0) -> list[float]:
    slept: list[float] = []
    clock = [0.0]

    def _sleep(seconds: float) -> None:
        slept.append(seconds)
        clock[0] += seconds

    probe.wait_for_key(GATEWAY, KEY, timeout=timeout, interval=2.0, sleep=_sleep,
                       clock=lambda: clock[0], send=gateway)
    return slept


def test_the_turn_waits_for_its_key_and_starts():
    """401: the gateway's file does not list the key yet; 403: it does, and refused the probe
    model as no key may use it -- nothing reached Anthropic, nothing was spent."""
    gateway = _Gateway(401, 401, 403)
    assert _wait(gateway) == [2.0, 2.0]
    assert len(gateway.asked) == 3


def test_the_probe_asks_for_the_probe_model_with_the_issues_key():
    gateway = _Gateway(403)
    _wait(gateway)
    [(url, body, headers)] = gateway.asked
    assert url == f"{GATEWAY}/v1/messages"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert "x-api-key" not in {h.lower() for h in headers}
    sent = json.loads(body)
    assert sent["model"] == names.PROBE_MODEL and sent["max_tokens"] == 1


def test_the_probe_goes_to_the_gateway_through_no_proxy(monkeypatch: pytest.MonkeyPatch):
    """A proxy named in the pod's environment must never see the issue's key: the probe goes
    straight to the gateway, as the runner's calls to the broker do. Against a real server, the
    module loaded again under that environment (tests/test_runner_broker.py)."""
    import importlib

    from gitserver import serve
    from test_runner_broker import Scripted

    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    reloaded = importlib.reload(probe)
    server = Scripted([(403, {"error": {"code": "model_not_allowed"}})])
    try:
        with serve(server) as url:
            reloaded.wait_for_key(url, KEY, timeout=1.0, interval=0.1)
    finally:
        monkeypatch.undo()
        importlib.reload(probe)
    assert [s["path"] for s in server.seen] == ["/v1/messages"]


def test_an_unreachable_gateway_is_asked_again():
    gateway = _Gateway(0, 403)
    assert _wait(gateway) == [2.0]


def test_a_key_the_gateway_never_learns_is_unknown():
    with pytest.raises(probe.KeyUnknown):
        _wait(_Gateway(401), timeout=10.0)


def test_a_429_is_waited_out_like_a_key_not_yet_known():
    """The operator starts a turn only with money left, so a 429 means the gateway's file still
    holds the cap the issue had before a person raised it: the new one is on its way, as a new
    key is (S11 found the probe refusing that turn)."""
    gateway = _Gateway(429, 429, 403)
    assert _wait(gateway) == [2.0, 2.0]


def test_a_budget_still_spent_at_the_deadline_is_said():
    """429 until the end: the budget is spent at the gateway, and the turn says so."""
    gateway = _Gateway(429)
    with pytest.raises(probe.BudgetSpent):
        _wait(gateway, timeout=10.0)
    assert len(gateway.asked) > 1


def test_a_spent_budget_is_the_gateways_429_to_the_probe():
    """As a turn that broke ends, one question tells the cap from a fault -- the gateway
    checks the budget before the model, and the probe model reaches no model at all."""
    gateway = _Gateway(429)
    assert probe.budget_spent(GATEWAY, KEY, send=gateway)
    [(url, body, headers)] = gateway.asked
    assert url == f"{GATEWAY}/v1/messages"
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(body)["model"] == names.PROBE_MODEL


@pytest.mark.parametrize("status", [403, 401, 0, 500])
def test_any_other_answer_is_not_the_budget(status):
    """Money left (403), a key the gateway lost (401), no answer (0), a gateway error: none of
    them is the cap, and the turn is reported as it ended. Asked once: the turn is over."""
    gateway = _Gateway(status)
    assert not probe.budget_spent(GATEWAY, KEY, send=gateway)
    assert len(gateway.asked) == 1


def test_a_runner_without_the_gateways_address_refuses(monkeypatch: pytest.MonkeyPatch):
    """A reference the kubelet left as written names a Service that does not exist."""
    monkeypatch.setenv(jobs.ENV_GATEWAY_HOST, "$(AGENTIC_OPERATOR_GATEWAY_SERVICE_HOST)")
    monkeypatch.setenv(jobs.ENV_GATEWAY_PORT, "4000")
    with pytest.raises(RuntimeError, match="gateway"):
        probe.base_url()


def test_ipv6_addresses_are_written_as_a_url_needs_them(monkeypatch: pytest.MonkeyPatch):
    """Was: in brackets for the broker alone. The runner and the CLI called the gateway at
    ``http://fd00:10:43::7:4000``, which names no host, and web fetch went to a proxy at an
    address of the same kind."""
    for name, value in ((jobs.ENV_GATEWAY_HOST, "fd00:10:43::7"), (jobs.ENV_GATEWAY_PORT, "4000"),
                        (jobs.ENV_BROKER_HOST, "fd00:10:43::9"), (jobs.ENV_BROKER_PORT, "8080")):
        monkeypatch.setenv(name, value)
    env = runner._forced_env(model="m", gateway=probe.base_url(), broker=broker.base_url(),
                             fetch_port="3128", token="the-pods-token", key=KEY)
    assert env["ANTHROPIC_BASE_URL"] == "http://[fd00:10:43::7]:4000"
    assert env["HTTPS_PROXY"] == "http://agent:the-pods-token@[fd00:10:43::9]:3128"
    assert env["NO_PROXY"] == "[fd00:10:43::7],[fd00:10:43::9]"


def test_the_audit_redacts_the_issues_key(monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]):
    """By value: the issue's key has no shape of its own to find it by."""
    from claude_agent_sdk import AssistantMessage, TextBlock

    monkeypatch.setenv(jobs.ENV_MODEL_KEY, KEY)
    record = audit.Audit("full", {"conversation": "c", "turn": 1})
    record.message(AssistantMessage(content=[TextBlock(text=f"the key is {KEY}")], model="m"))
    out = capsys.readouterr().out
    assert KEY not in out and audit.REDACTED in out
