"""A model on localhost, for the tests that run the real SDK and its bundled CLI: the Messages API,
which plays the answers it is given and keeps every request it got."""

from __future__ import annotations

import json
import socket
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# What each answer used, so that a test can count the requests by the tokens reported.
INPUT_TOKENS = 1_000
# An answer: its texts, and its tool calls as (name, input).
Answer = Sequence[str | tuple[str, dict[str, Any]]]


class _Server(ThreadingHTTPServer):
    def __init__(self, host: str, handler: type[BaseHTTPRequestHandler]) -> None:
        self.address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        super().__init__((host, 0), handler)


@contextmanager
def messages_api(answers: Sequence[Answer], host: str = "127.0.0.1",
                 ) -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """Its port on ``host``, and the requests so far. The agent's nth request gets the nth
    answer; a subagent's, which is offered no report to return, gets a line of text."""
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            given = sum(m["role"] == "assistant" for m in body["messages"])
            agents = any(tool["name"] == "StructuredOutput" for tool in body["tools"])
            answer = answers[given] if agents and given < len(answers) else ["looked"]
            sent = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n"
                           for e in _events(body["model"], len(requests), answer)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(sent)))
            self.end_headers()
            self.wfile.write(sent)

        def log_message(self, *_: Any) -> None:
            pass

    server = _Server(host, Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port, requests
    finally:
        server.shutdown()
        server.server_close()


def _events(model: str, number: int, answer: Answer) -> Iterator[dict[str, Any]]:
    """``answer`` as the API streams it."""
    usage = {"input_tokens": INPUT_TOKENS, "output_tokens": 0}
    yield {"type": "message_start", "message": {
        "id": f"msg_{number}", "type": "message", "role": "assistant", "model": model,
        "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}
    for index, part in enumerate(answer):
        block: dict[str, Any]
        delta: dict[str, Any]
        if isinstance(part, str):
            block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": part}
        else:
            name, given = part
            block = {"type": "tool_use", "id": f"toolu_{number}_{index}", "name": name,
                     "input": {}}
            delta = {"type": "input_json_delta", "partial_json": json.dumps(given)}
        yield {"type": "content_block_start", "index": index, "content_block": block}
        yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    stop = "end_turn" if all(isinstance(part, str) for part in answer) else "tool_use"
    yield {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
           "usage": {"output_tokens": 0}}
    yield {"type": "message_stop"}
