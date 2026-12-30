"""The mocked Claude API (e2e/mock/model.py), held to the Messages API as the pinned CLI calls it.

Every scenario's turn runs the real runner, SDK and CLI against this mock, so a mock that answers
what the CLI would not accept -- or accepts what the API would refuse -- fails or passes every
scenario for the wrong reason. The requests here are shaped as the CLI shapes them, and
``e2e/mock/recorded/`` holds the ones the pinned CLI actually sent: each must be answered.
"""

from __future__ import annotations

import json
from importlib.metadata import version
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agentic_operator.models.events import WorkItem
from agentic_operator.models.turn import ThreadComment
from agentic_operator.operator import cost
from agentic_operator.runner.main import _build_user_prompt
from e2e.mock import model, scripts

KEY = "e2e-dummy-key"
# The installed SDK's own: an upgrade fails here until what its CLI sends is recorded.
RECORDED = (Path(__file__).parent.parent / "e2e/mock/recorded"
            / f"claude-agent-sdk-{version('claude-agent-sdk')}.json")
RESULT = {"outcome": "done", "summary": "added a"}
SCRIPT = [{"say": "Working on it."}, {"write": {"path": "a.txt", "content": "hi"}},
          {"bash": "git add -A && git commit -qm a"}, {"result": RESULT}]


def _prompt(description: str = "", thread: tuple[tuple[str, str], ...] = ()) -> str:
    item = WorkItem(provider="gitlab", id="7", project_id="1", title="S4 a pushing turn",
                    description=description)
    said = [ThreadComment(speaker=speaker, text=text) for speaker, text in thread]
    return _build_user_prompt(item, said, None, 0, "write", "agent/issue-7", "main")


def _request(prompt: str, answered: int = 0, *, stream: bool = False,
             tools: tuple[str, ...] = ("Bash", "Read", "StructuredOutput", "ToolSearch", "Write"),
             result: str = "done", model_id: str = "claude-haiku-5-5") -> dict[str, Any]:
    """A request as the CLI sends one: reminders, then the prompt; ``answered`` earlier answers,
    each followed by its tool's result. To the newest models the CLI gives more reminders in
    system messages of their own, after the prompt and after each result."""
    said = {"role": "system", "content": [{"type": "text", "text": "14999000 tokens left"}]}
    messages: list[dict[str, Any]] = [{"role": "user", "content": [
        {"type": "text", "text": "<system-reminder>\nUSD budget: $0/$1\n</system-reminder>\n"},
        {"type": "text", "text": prompt}]}, said]
    for i in range(answered):
        messages += [
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": f"toolu_{i}", "name": "Bash", "input": {}}]},
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": f"toolu_{i}",
                 "content": f"{result}\n\n<system-reminder>\nUSD budget\n</system-reminder>"}]},
            said,
        ]
    return {"model": model_id, "max_tokens": 32000, "stream": stream,
            "system": [{"type": "text", "text": "You are an engineer."}],
            "tools": [{"name": name, "input_schema": {"type": "object"}} for name in tools],
            "messages": messages}


def _post(client: TestClient, body: dict[str, Any], key: str | None = KEY) -> Any:
    headers = {"anthropic-version": "2023-06-01"}
    if key is not None:
        headers["x-api-key"] = key
    return client.post("/v1/messages?beta=true", json=body, headers=headers)


@pytest.fixture
def client() -> TestClient:
    return TestClient(model.create_app(KEY))


def test_each_answer_is_the_scripts_next_action(client):
    prompt = _prompt(scripts.fenced(SCRIPT))
    answers = [_post(client, _request(prompt, n)).json() for n in range(4)]
    first, second, third, last = answers
    assert [b["type"] for b in first["content"]] == ["text", "tool_use"]
    assert first["content"][0]["text"] == "Working on it."
    assert (first["content"][1]["name"], first["content"][1]["input"]) == (
        "Write", {"file_path": "a.txt", "content": "hi"})
    assert first["stop_reason"] == "tool_use"
    assert (second["content"][0]["name"], second["content"][0]["input"]["command"]) == (
        "Bash", "git add -A && git commit -qm a")
    assert (third["content"][0]["name"], third["content"][0]["input"]) == (
        "StructuredOutput", RESULT)
    assert last["stop_reason"] == "end_turn" and last["content"][0]["type"] == "text"


def test_a_retried_request_gets_the_same_answer(client):
    body = _request(_prompt(scripts.fenced(SCRIPT)), 1)
    assert _post(client, body).json() == _post(client, body).json()


def test_the_result_calls_the_structured_output_tool_the_request_offers(client):
    """A turn that asked for no structured output cannot be given one: said, not guessed."""
    body = _request(_prompt(scripts.fenced([{"result": RESULT}])), tools=("Bash", "Write"))
    refused = _post(client, body)
    assert refused.status_code == 400 and "StructuredOutput" in refused.json()["error"]["message"]


def test_a_stream_is_the_messages_api_event_sequence(client):
    body = _request(_prompt(scripts.fenced(SCRIPT)), stream=True)
    with client.stream("POST", "/v1/messages?beta=true", json=body,
                       headers={"x-api-key": KEY, "anthropic-version": "2023-06-01"}) as streamed:
        assert streamed.headers["content-type"].startswith("text/event-stream")
        events = _events(streamed.read().decode())
    assert [name for name, _ in events] == [
        "message_start", "content_block_start", "content_block_delta", "content_block_stop",
        "content_block_start", "content_block_delta", "content_block_stop", "message_delta",
        "message_stop"]
    assert events[2][1]["delta"] == {"type": "text_delta", "text": "Working on it."}
    assert events[4][1]["content_block"]["name"] == "Write"
    assert json.loads(events[5][1]["delta"]["partial_json"]) == {
        "file_path": "a.txt", "content": "hi"}
    assert events[7][1]["delta"]["stop_reason"] == "tool_use"


def test_usage_comes_to_the_scripts_cost(client):
    """A script's cost is what the model gateway counts for the answer (S11, S34)."""
    assert model.usage_for(0.0044, "claude-haiku-5-5") == {"input_tokens": 44_000,
                                                           "output_tokens": 0}
    script = [{"bash": "true", "cost": 0.0044}, {"result": RESULT}]
    answer = _post(client, _request(_prompt(scripts.fenced(script)))).json()
    assert answer["usage"]["input_tokens"] == 44_000


def test_a_scripts_searches_reach_the_usage_as_the_api_reports_them(client):
    """Anthropic reports a turn's web searches in the answer's usage; the CLI adds them up and
    prices each at USD 0.01 (S32). An answer that names none reports none."""
    script = [{"bash": "true", "searches": 3}, {"result": RESULT}]
    answer = _post(client, _request(_prompt(scripts.fenced(script)))).json()
    assert answer["usage"]["server_tool_use"] == {"web_search_requests": 3}
    plain = _post(client, _request(_prompt(scripts.fenced(SCRIPT)))).json()
    assert "server_tool_use" not in plain["usage"]


def test_a_price_the_mock_does_not_know_is_refused(client):
    body = _request(_prompt(scripts.fenced(SCRIPT)), model_id="claude-not-priced")
    assert _post(client, body).status_code == 400


def test_a_request_without_the_key_is_refused_as_the_api_refuses_it(client):
    body = _request(_prompt(scripts.fenced(SCRIPT)))
    for key in (None, "another-key"):
        refused = _post(client, body, key)
        assert refused.status_code == 401
        assert refused.json()["error"]["type"] == "authentication_error"


def test_an_unknown_endpoint_is_404_and_logged(client):
    """After an SDK upgrade a new call fails the turn and names itself, instead of a hang."""
    assert client.post("/v1/complete", json={}).status_code == 404
    [entry] = [e for e in client.get("/_e2e/requests").json() if e["path"] == "/v1/complete"]
    assert entry["status"] == 404


def test_a_request_with_no_script_gets_a_minimal_answer(client):
    answer = _post(client, _request(_prompt("Add a /metrics endpoint."))).json()
    assert answer["stop_reason"] == "end_turn" and answer["content"][0]["type"] == "text"
    [entry] = client.get("/_e2e/requests").json()
    assert entry["script"] is None


def test_a_malformed_script_fails_the_turn_loudly(client):
    refused = _post(client, _request(_prompt("```e2e-script\n- sing: x\n```")))
    assert refused.status_code == 400 and "action" in refused.json()["error"]["message"]


def test_the_log_keeps_the_threads_speakers_and_the_tool_results(client):
    prompt = _prompt(scripts.fenced(SCRIPT), (("human:alice", "go on"),
                                              ("agent:lead(L1)", "the plan")))
    _post(client, _request(prompt, 1, result="Exit code 3\nhello"))
    [entry] = client.get("/_e2e/requests").json()
    assert entry["issue"] == "# Issue 7: S4 a pushing turn"
    assert entry["speakers"] == ["human:alice", "agent:lead(L1)"]
    assert entry["tool_results"] == ["Exit code 3\nhello"]
    assert (entry["script"], entry["action"], entry["answered"]) == (
        "description", 1, "tool_use:Bash")


def test_the_log_keeps_what_the_model_was_given(client):
    """S23 asks what reached the model: the prompt as the runner sent it."""
    prompt = _prompt("Add metrics, as the page shows it.")
    _post(client, _request(prompt))
    [entry] = client.get("/_e2e/requests").json()
    assert entry["prompt"] == prompt


def test_every_request_the_pinned_cli_made_gets_its_scripts_answer(client):
    """Recorded with e2e/mock/probe.py, four runs: each request is answered with its script's
    next action. A prompt the mock no longer found where the CLI puts it would be answered too,
    with an "ok" that ends the turn. And what a tool returned is logged, which scenarios read."""
    recorded = json.loads(RECORDED.read_text())
    for request in recorded["requests"]:
        assert request["method"] == "POST", request
        answer = client.post(f"{request['path']}?{request['query']}", json=request["body"],
                             headers={**request["headers"], "x-api-key": KEY})
        assert answer.status_code == 200, answer.text
        assert answer.headers["content-type"].startswith("text/event-stream")
        assert _events(answer.text)[-1][0] == "message_stop"
    log = client.get("/_e2e/requests").json()
    assert log[3]["tool_results"] == ["Exit code 3\nhello-from-bash\nto-stderr"]
    assert [entry["answered"] for entry in log] == [
        "tool_use:Write", "result",
        "tool_use:Bash", "result",
        "tool_use:Bash",  # past its budget, the CLI asks no more
        "tool_use:ToolSearch", "tool_use:WebFetch", "result"]


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events = []
    for chunk in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in chunk.splitlines())
        events.append((lines["event"], json.loads(lines["data"])))
    return events


def test_a_fetch_is_the_clis_webfetch_of_the_url_with_the_question(client):
    """S29's action: the CLI fetches the page itself -- through the broker's proxy -- and asks the
    model about it (release 3). It offers WebFetch once the model has loaded it with its tool
    search, which is no action of the script's: the fetch is still the next one."""
    fetch = {"fetch": {"url": "https://11.250.0.20/S29", "prompt": "What does it say?"}}
    body = _request(_prompt(scripts.fenced([fetch, {"result": RESULT}])))

    def then(loaded: list[dict[str, Any]]) -> dict[str, Any]:
        """The next answer, the last one's tool having returned ``loaded``."""
        answer = _post(client, body).json()
        [call] = answer["content"]
        body["messages"] += [{"role": "assistant", "content": [call]}, {
            "role": "user", "content": [
                {"type": "tool_result", "tool_use_id": call["id"], "content": loaded}]}]
        assert answer["stop_reason"] == "tool_use"
        return call

    search = then([{"type": "tool_reference", "tool_name": "WebFetch"}])
    assert (search["name"], search["input"]) == ("ToolSearch", {"query": "select:WebFetch"})
    body["tools"].append({"name": "WebFetch", "defer_loading": True})
    call = then([{"type": "text", "text": "It says so."}])
    assert (call["name"], call["input"]) == (
        "WebFetch", {"url": "https://11.250.0.20/S29", "prompt": "What does it say?"})
    assert then([])["name"] == "StructuredOutput"


def test_the_mocks_prices_are_the_operators():
    """The gateway prices every answer with the operator's table (operator/cost.py), and a
    script's cost is that count: a mock price apart from the table makes every spend a scenario
    asserts wrong, and S34 could not tell Claude Code's figure from the gateway's."""
    for name, (per_input, per_output) in model.PRICES.items():
        price = cost.PRICES[name]
        assert (per_input * 1e6, per_output * 1e6) == pytest.approx(
            (price.input_per_mtok_usd, price.output_per_mtok_usd)), name
