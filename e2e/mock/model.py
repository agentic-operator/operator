"""The mocked Claude API: the Messages API as the pinned Claude CLI calls it, each turn answered
from the script its prompt carries (``e2e.mock.scripts``).

What the CLI sends, as recorded from claude-agent-sdk 0.2.205 -- its CLI 2.1.358 -- by
``e2e/mock/probe.py`` (``e2e/mock/recorded/``):

- ``POST /v1/messages?beta=true``, streamed (server-sent events), with the key and
  ``anthropic-version: 2023-06-01``; the tools it holds ready on every request,
  ``StructuredOutput`` among them when the turn asks for structured output, and the others --
  WebFetch, WebSearch and more -- once the model has loaded them with ``ToolSearch``;
- the runner's prompt as the first user message's last text block, after ``<system-reminder>``
  blocks; to the newest models, more of these in ``system`` messages of their own, after the
  prompt and after each tool's result;
- each tool's result in the next request, as a ``tool_result``: Bash's as ``Exit code N`` and
  the output, flagged ``is_error`` when it exits non-zero. The ``StructuredOutput`` call ends
  the turn: no request follows it;
- a call the model gateway refuses, 429, as it does past an issue's cap, the CLI retries for
  about three minutes, then ends the turn in error;
- a path given to Write relative to the turn's working directory is written there;
- nothing else: no ``count_tokens``, and no other model, with
  ``CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1``.

An answer is one tool action -- ``write``, ``bash``, ``fetch`` or ``result`` -- with the ``say``
texts before it; past the script's last one, a text, which ends the turn. Which answer a request
gets is counted from the answers already in it: the mock keeps no state, and a retry gets the
same answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from e2e.mock import scripts

# USD per input token and per output token, as the operator's price table has them
# (operator/cost.py), which the model gateway counts with: a script's cost is the gateway's count
# (tests/test_e2e_model.py holds them equal). An answer that costs more than USD 0.01 is past
# claude-haiku-5-5's first 100,000 tokens, where the table charges more for each.
# The larger two are the shipped examples' (S36).
PRICES: dict[str, tuple[float, float]] = {"claude-haiku-5-5": (1e-7, 5e-7),
                                          "claude-sonnet-5-5": (2e-6, 1e-5),
                                          "claude-opus-5-5": (4e-6, 2e-5)}
# What an answer costs when its script names no cost: small, never nothing.
DEFAULT_COST = 0.0001
STRUCTURED = "StructuredOutput"
FETCH, SEARCH = "WebFetch", "ToolSearch"
_REMINDER = "<system-reminder>"


class Refused(Exception):
    """An answer the API would refuse to give: said as the API says it."""

    def __init__(self, status: int, kind: str, message: str) -> None:
        super().__init__(message)
        self.status, self.kind, self.message = status, kind, message


def usage_for(cost_usd: float, model: str) -> dict[str, int]:
    """The usage that, at ``model``'s price, comes to ``cost_usd``: all of it input."""
    if model not in PRICES:
        raise Refused(400, "invalid_request_error",
                      f"the mocked model has no price for {model}; add it to PRICES")
    return {"input_tokens": round(cost_usd / PRICES[model][0]), "output_tokens": 0}


def answer(request: dict[str, Any]) -> dict[str, Any]:
    """The message the API answers ``request`` with: the next answer of the turn's script."""
    prompt = _prompt(request)
    try:
        block = scripts.chosen(prompt)
    except scripts.ScriptError as exc:
        raise Refused(400, "invalid_request_error", f"e2e script: {exc}") from exc
    if block is None:
        return _message(request, [_text("ok")], "end_turn", DEFAULT_COST)
    answers = _answers(block.actions)
    given = _given(request)
    if given >= len(answers):
        trailing = _trailing(block.actions)
        return _message(request, [_text("\n".join(a["say"] for a in trailing) or "Done.")],
                        "end_turn", sum(a.get("cost", 0) for a in trailing) or DEFAULT_COST,
                        sum(a.get("searches", 0) for a in trailing))
    says, action = answers[given]
    offered = {tool.get("name") for tool in request.get("tools") or []}
    if "fetch" in action and FETCH not in offered:
        # First the CLI's tool search, which has it offer WebFetch from the next request on.
        return _message(request, [_tool(request, given, SEARCH, {"query": f"select:{FETCH}"})],
                        "tool_use", DEFAULT_COST)
    content = [_text(a["say"]) for a in says]
    if "write" in action:
        content.append(_tool(request, given, "Write", {
            "file_path": action["write"]["path"], "content": action["write"]["content"]}))
    elif "bash" in action:
        content.append(_tool(request, given, "Bash", {
            "command": action["bash"], "description": "e2e script step"}))
    elif "fetch" in action:
        # The CLI's own WebFetch: it fetches the page through the broker's proxy, and asks the
        # model the question about it (S29).
        content.append(_tool(request, given, FETCH, {
            "url": action["fetch"]["url"], "prompt": action["fetch"]["prompt"]}))
    else:
        if STRUCTURED not in offered:
            raise Refused(400, "invalid_request_error",
                          f"the script returns a result, and this turn offers no {STRUCTURED} "
                          f"tool: it asked for no structured output")
        content.append(_tool(request, given, STRUCTURED, action["result"]))
    cost = sum(a.get("cost", 0) for a in [*says, action])
    searches = sum(a.get("searches", 0) for a in [*says, action])
    return _message(request, content, "tool_use", cost or DEFAULT_COST, searches)


def create_app(api_key: str) -> FastAPI:
    app = FastAPI(title="mocked Claude API")
    log: list[dict[str, Any]] = []
    lock = threading.Lock()

    def record(entry: dict[str, Any]) -> None:
        with lock:
            log.append({"id": len(log) + 1, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                time.gmtime()), **entry})

    @app.get("/_e2e/requests")
    def requests(since: int = 0) -> list[dict[str, Any]]:
        with lock:
            return [entry for entry in log if entry["id"] > since]

    @app.post("/v1/messages")
    async def messages(request: Request) -> Response:
        body: dict[str, Any] = await request.json()
        prompt = _prompt(body)
        entry: dict[str, Any] = {
            "path": "/v1/messages", "model": body.get("model"),
            "issue": next((line for line in prompt.splitlines() if line.startswith("# Issue")),
                          None),
            "speakers": scripts.speakers(prompt), "tool_results": _tool_results(body),
            # What reached the model -- the issue as the runner rendered it (S23).
            "prompt": prompt}
        if request.headers.get("x-api-key") != api_key:
            return _refuse(record, entry, Refused(401, "authentication_error",
                                                  "invalid x-api-key"))
        try:
            message = answer(body)
            block = scripts.chosen(prompt)
        except Refused as refused:
            return _refuse(record, entry, refused)
        record({**entry, "status": 200, "script": block.section if block else None,
                "action": _given(body) if block else None, "answered": _answered(message)})
        if body.get("stream"):
            return StreamingResponse(_events(message), media_type="text/event-stream")
        return JSONResponse(message)

    @app.post("/v1/messages/count_tokens")
    async def count_tokens(request: Request) -> Response:
        body = await request.json()
        record({"path": "/v1/messages/count_tokens", "status": 200, "answered": "count"})
        return JSONResponse({"input_tokens": max(1, len(json.dumps(body)) // 4)})

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"])
    def unknown(path: str) -> Response:
        record({"path": f"/{path}", "status": 404, "answered": "unknown"})
        return JSONResponse({"type": "error", "error": {
            "type": "not_found_error", "message": f"the mocked API has no /{path}"}},
            status_code=404)

    return app


def from_env() -> FastAPI:
    """For ``uvicorn --factory``: the key the workspace's Secret holds, from ``E2E_MODEL_KEY``."""
    return create_app(os.environ["E2E_MODEL_KEY"])


def _answers(
    actions: list[dict[str, Any]],
) -> list[tuple[list[dict[str, Any]], dict[str, Any]]]:
    """The script's answers: each tool action with the ``say`` actions before it."""
    grouped: list[tuple[list[dict[str, Any]], dict[str, Any]]] = []
    says: list[dict[str, Any]] = []
    for action in actions:
        if "say" in action:
            says.append(action)
        else:
            grouped.append((says, action))
            says = []
    return grouped


def _given(request: dict[str, Any]) -> int:
    """How many of its script's answers ``request`` holds: all but the tool searches."""
    return sum(message.get("role") == "assistant"
               and not any(block.get("name") == SEARCH for block in message["content"])
               for message in request.get("messages") or [])


def _trailing(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The ``say`` actions after the last tool action: the text of the turn's last answer."""
    trailing: list[dict[str, Any]] = []
    for action in actions:
        trailing = [*trailing, action] if "say" in action else []
    return trailing


def _prompt(request: dict[str, Any]) -> str:
    """The runner's prompt: the first user message's text, its system reminders left out."""
    messages = request.get("messages") or []
    if not messages:
        return ""
    content = messages[0].get("content")
    if isinstance(content, str):
        return content
    return "\n".join(block.get("text", "") for block in content or []
                     if block.get("type") == "text"
                     and not block.get("text", "").startswith(_REMINDER))


def _tool_results(request: dict[str, Any]) -> list[str]:
    """What the last request carried back from the tools, each without its system reminder."""
    messages = [m for m in request.get("messages") or [] if m.get("role") != "system"]
    if len(messages) < 2 or not isinstance(messages[-1].get("content"), list):
        return []
    results = []
    for block in messages[-1]["content"]:
        if block.get("type") != "tool_result":
            continue
        content = block.get("content")
        if isinstance(content, list):
            content = "\n".join(part.get("text", "") for part in content)
        results.append(str(content or "").split(_REMINDER)[0].strip())
    return results


def _text(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def _tool(request: dict[str, Any], index: int, name: str,
          tool_input: dict[str, Any]) -> dict[str, Any]:
    return {"type": "tool_use", "id": f"toolu_{_digest(request, index, name)}", "name": name,
            "input": tool_input}


def _message(request: dict[str, Any], content: list[dict[str, Any]], stop: str,
             cost: float, searches: int = 0) -> dict[str, Any]:
    model = str(request.get("model"))
    usage: dict[str, Any] = {**usage_for(cost, model), "cache_creation_input_tokens": 0,
                             "cache_read_input_tokens": 0}
    if searches:
        # As Anthropic reports a turn's web searches: the CLI adds them up and prices each, and
        # the gateway cannot count them (S32).
        usage["server_tool_use"] = {"web_search_requests": searches}
    return {"id": f"msg_{_digest(request, len(content), stop)}", "type": "message",
            "role": "assistant", "model": model, "content": content, "stop_reason": stop,
            "stop_sequence": None, "usage": usage}


def _digest(request: dict[str, Any], index: int, name: str) -> str:
    """The same for a retry of the same request: the mock keeps no state."""
    seed = json.dumps(request.get("messages"), sort_keys=True) + f"|{index}|{name}"
    return hashlib.sha256(seed.encode()).hexdigest()[:24]


def _answered(message: dict[str, Any]) -> str:
    tools = [block["name"] for block in message["content"] if block["type"] == "tool_use"]
    if not tools:
        return "text"
    return "result" if tools[-1] == STRUCTURED else f"tool_use:{tools[-1]}"


def _refuse(record: Any, entry: dict[str, Any], refused: Refused) -> Response:
    record({**entry, "status": refused.status, "answered": "error", "error": refused.message})
    return JSONResponse({"type": "error", "error": {"type": refused.kind,
                                                    "message": refused.message}},
                        status_code=refused.status)


def _events(message: dict[str, Any]) -> Iterator[str]:
    """``message`` as the API streams one: start, each block's start, delta and stop, the
    stop reason with the output usage, stop."""

    def event(name: str, data: dict[str, Any]) -> str:
        return f"event: {name}\ndata: {json.dumps(data)}\n\n"

    usage = message["usage"]
    yield event("message_start", {"type": "message_start", "message": {
        **message, "content": [], "stop_reason": None, "usage": {**usage, "output_tokens": 1}}})
    for index, block in enumerate(message["content"]):
        if block["type"] == "text":
            start: dict[str, Any] = {"type": "text", "text": ""}
            delta: dict[str, Any] = {"type": "text_delta", "text": block["text"]}
        else:
            start = {"type": "tool_use", "id": block["id"], "name": block["name"], "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(block["input"])}
        yield event("content_block_start", {"type": "content_block_start", "index": index,
                                            "content_block": start})
        yield event("content_block_delta", {"type": "content_block_delta", "index": index,
                                            "delta": delta})
        yield event("content_block_stop", {"type": "content_block_stop", "index": index})
    yield event("message_delta", {"type": "message_delta",
                                  "delta": {"stop_reason": message["stop_reason"],
                                            "stop_sequence": None},
                                  "usage": {"output_tokens": usage["output_tokens"]}})
    yield event("message_stop", {"type": "message_stop"})
