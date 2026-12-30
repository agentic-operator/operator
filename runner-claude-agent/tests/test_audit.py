"""What a turn's runner logs of what its agent did, at the workspace's auditLogsVerbosity.

The records are the only account of a turn's work besides the agent's own summary: what it
read, ran and fetched. Each test here guards one way that account could say too much -- a file's
contents at ``actions``, a secret at any level -- or too little: a record cut past parsing, a
level that writes nothing, a record the technical log level silences.
"""


from __future__ import annotations

import base64
import json
import logging
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from agentic_operator.common import jobs
from agentic_operator.runner import audit

CONTEXT = {"conversation": "conv", "turn": 3, "role": "engineer", "level": 2, "step": 0}


CONTENT = "AUDIT-CONTENT-7f3"


RESULT = "RESULT-TEXT-9d1"


# A JWT the runner never read: the kubelet rotates the broker's token during a long turn. Put
# together here, since a secret scanner takes one written out for a leak.
JWT = ".".join(base64.urlsafe_b64encode(part).decode().rstrip("=")
               for part in (b'{"alg":"RS256"}', b'{"sub":"x"}', b"signature"))


API_KEY = "sk-ant-api03-EXAMPLE-the-pods-own-key"


def _records(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    """Every audit record written to stdout, as a collector would parse it."""
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    parsed = [json.loads(line) for line in lines]
    return [p for p in parsed if p.get("logger") == audit.LOGGER]


def _assistant(*blocks: Any, parent: str | None = None) -> AssistantMessage:
    return AssistantMessage(content=list(blocks), model="m", parent_tool_use_id=parent)


def _every_kind() -> list[Any]:
    """One message of each kind a turn's agent produces, with contents a level may not log."""
    return [
        _assistant(TextBlock(text="I will write the notes.")),
        _assistant(ThinkingBlock(thinking="the notes go first", signature="sig-123")),
        _assistant(ToolUseBlock(id="t1", name="Write", input={
            "file_path": "/workspace/repo/notes.md", "content": CONTENT})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content=RESULT, is_error=False)]),
        _assistant(ServerToolUseBlock(id="s1", name="web_search", input={"query": "notes"})),
        _assistant(ServerToolResultBlock(tool_use_id="s1", content={"type": "web_search_result"})),
    ]


def _write(verbosity: str, messages: list[Any], *, prompt: bool = True) -> None:
    writer = audit.Audit(verbosity, CONTEXT)  # type: ignore[arg-type]
    if prompt:
        writer.prompt("the system prompt", "the user prompt")
    for message in messages:
        writer.message(message)


def test_none_writes_nothing(capsys):
    """Unset, a workspace logs no more than it did before the field existed."""
    _write("none", _every_kind())
    assert capsys.readouterr().out == ""


def test_actions_names_what_a_tool_acted_on_and_nothing_it_carried(capsys):
    """``actions`` is the level that keeps code and issue text out of the cluster's logs: a
    Write's content, an Edit's strings and a tool's result must not reach a record."""
    _write("actions", [
        _assistant(ToolUseBlock(id="t1", name="Write", input={
            "file_path": "/workspace/repo/notes.md", "content": CONTENT})),
        _assistant(ToolUseBlock(id="t2", name="Edit", input={
            "file_path": "/workspace/repo/a.py", "old_string": CONTENT, "new_string": CONTENT})),
        _assistant(ToolUseBlock(id="t3", name="Bash", input={
            "command": "git add -A", "description": CONTENT})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t1", content=RESULT, is_error=True)]),
    ])
    out = capsys.readouterr().out
    assert CONTENT not in out and RESULT not in out
    records = [json.loads(line)["context"] for line in out.splitlines()]
    calls = [(r["kind"], r["tool"], r["id"], r["target"]) for r in records[:3]]
    assert calls == [
        ("tool-call", "Write", "t1", {"file_path": "/workspace/repo/notes.md"}),
        ("tool-call", "Edit", "t2", {"file_path": "/workspace/repo/a.py"}),
        ("tool-call", "Bash", "t3", {"command": "git add -A"}),
    ]
    assert "input" not in records[0]
    assert {k: records[3][k] for k in ("kind", "id", "error")} == {
        "kind": "tool-result", "id": "t1", "error": True}
    assert "content" not in records[3]


def test_actions_writes_no_text_thinking_or_prompt(capsys):
    _write("actions", [_every_kind()[0], _every_kind()[1]])
    assert _records(capsys) == []


def test_full_writes_every_kind(capsys):
    """``full`` is the whole account: what the agent was told, thought, wrote and did."""
    _write("full", _every_kind())
    records = [r["context"] for r in _records(capsys)]
    assert [r["kind"] for r in records] == [
        "prompt", "text", "thinking", "tool-call", "tool-result", "tool-call", "tool-result"]
    prompt, text, thinking, call, result, server_call, server_result = records
    assert (prompt["system"], prompt["user"]) == ("the system prompt", "the user prompt")
    assert (text["text"], text["by"]) == ("I will write the notes.", "agent")
    assert thinking["thinking"] == "the notes go first" and "signature" not in thinking
    assert call["input"] == {"file_path": "/workspace/repo/notes.md", "content": CONTENT}
    assert "target" not in call
    assert (result["content"], result["error"]) == (RESULT, False)
    assert (server_call["tool"], server_call["input"]) == ("web_search", {"query": "notes"})
    assert server_result["content"] == {"type": "web_search_result"}


def test_full_logs_a_listed_result_as_its_text(capsys):
    """A tool's result may be a list of blocks; an image is named, never dumped."""
    _write("full", [UserMessage(content=[ToolResultBlock(tool_use_id="t", content=[
        {"type": "text", "text": "a"}, {"type": "image", "source": {"data": "AAAA"}}])])],
           prompt=False)
    [record] = _records(capsys)
    assert record["context"]["content"] == "a\n[image]"


def test_a_server_tool_error_is_logged_as_an_error(capsys):
    _write("actions", [_assistant(ServerToolResultBlock(tool_use_id="s", content={
        "type": "web_search_tool_result_error", "error_code": "unavailable"}))])
    [record] = _records(capsys)
    assert record["context"]["error"] is True


def test_a_user_message_given_as_text_is_logged_by_user(capsys):
    _write("full", [UserMessage(content="go on")], prompt=False)
    [record] = _records(capsys)
    assert (record["context"]["kind"], record["context"]["by"]) == ("text", "user")


def test_every_record_says_whose_turn_it_is(capsys):
    """A collector holds every runner's lines in one stream: each record names its turn."""
    _write("full", [_assistant(TextBlock(text="x")),
                    _assistant(ToolUseBlock(id="t", name="Read", input={"file_path": "/a"}),
                               parent="toolu_parent")])
    own, subagent = (r["context"] for r in _records(capsys)[1:])
    for record in (own, subagent):
        assert {k: record[k] for k in CONTEXT} == CONTEXT
    assert "parent" not in own
    assert subagent["parent"] == "toolu_parent"


def test_records_are_info_lines_of_their_own_logger(capsys):
    _write("actions", [_every_kind()[2]])
    [record] = _records(capsys)
    assert (record["logger"], record["message"], record["level"]) == (
        "agentic_operator.audit", "audit", "INFO")


@pytest.mark.parametrize("verbosity", ["actions", "full"])
def test_secrets_are_redacted_at_every_level(capsys, monkeypatch, verbosity):
    """The two secrets the pod holds by design -- the model key, the broker's token -- must
    not leave it in a log line, whichever tool an agent echoed them through."""
    monkeypatch.setenv(jobs.ENV_MODEL_KEY, "plain-key-without-a-prefix-0123")
    command = (f"echo plain-key-without-a-prefix-0123 {JWT} {API_KEY} && "
               "curl -H 'Authorization: Bearer x'")
    _write(verbosity, [
        _assistant(ToolUseBlock(id="t", name="Bash", input={"command": command})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t", content=command)]),
    ], prompt=False)
    out = capsys.readouterr().out
    for secret in ("plain-key-without-a-prefix-0123", JWT, API_KEY):
        assert secret not in out
    assert "[redacted]" in out


def test_a_secret_a_cut_would_split_is_redacted_whole(capsys, monkeypatch):
    """Redacted before it is cut: a key cut in half matches neither its value nor its shape."""
    monkeypatch.setenv(jobs.ENV_MODEL_KEY, "plain-key-without-a-prefix-0123")
    _write("actions", [_assistant(ToolUseBlock(id="t", name="Bash", input={
        "command": "y" * 990 + "plain-key-without-a-prefix-0123"}))])
    out = capsys.readouterr().out
    assert "plain-key-" not in out


def test_a_long_record_stays_under_one_log_line(capsys):
    """containerd splits a line over 16 KiB into parts a collector may keep as separate,
    unparseable lines: the record, not each field, must fit."""
    _write("full", [_assistant(ToolUseBlock(id="t", name="Write", input={
        "file_path": "/workspace/repo/big.md", "content": "x" * 100_000}))], prompt=False)
    [line] = capsys.readouterr().out.splitlines()
    assert len(line.encode()) < 16_384
    record = json.loads(line)["context"]
    assert record["input"]["file_path"] == "/workspace/repo/big.md"
    cut = record["input"]["content"]
    assert cut.startswith("xxx")
    left_out = 100_000 - cut.count("x")
    assert cut.endswith(f"... [{left_out} characters not logged]")


def test_many_long_fields_together_stay_under_one_log_line(capsys):
    _write("full", [_assistant(ToolUseBlock(id="t", name="Edit", input={
        "file_path": "/a", "old_string": "o" * 12_000, "new_string": "n" * 12_000}))],
           prompt=False)
    [line] = capsys.readouterr().out.splitlines()
    assert len(line.encode()) < 16_384
    assert json.loads(line)["context"]["input"]["file_path"] == "/a"


def test_a_long_multibyte_record_stays_under_one_log_line(capsys):
    """The limit is in bytes; a character can be four."""
    _write("full", [_assistant(TextBlock(text="\U0001F600" * 20_000))], prompt=False)
    [line] = capsys.readouterr().out.splitlines()
    assert len(line.encode()) < 16_384


def test_a_long_target_is_cut_at_a_thousand(capsys):
    _write("actions", [_assistant(ToolUseBlock(id="t", name="Bash", input={
        "command": "y" * 5_000}))])
    [record] = _records(capsys)
    command = record["context"]["target"]["command"]
    assert command == "y" * 1_000 + "... [4000 characters not logged]"


def test_records_ignore_log_level(capsys):
    """The workspace's level alone decides: a runner whose technical log is set to warnings
    still writes the audit the workspace asked for."""
    logging.getLogger().setLevel(logging.WARNING)
    try:
        _write("actions", [_every_kind()[2]])
    finally:
        logging.getLogger().setLevel(logging.INFO)
    assert len(_records(capsys)) == 1


def test_records_are_not_written_twice(capsys):
    """The root logger writes to stdout too: an audit record that reached it would be logged
    twice."""
    import sys

    from agentic_operator.common.logging import JsonFormatter

    root = logging.getLogger()
    kept = root.handlers[:]
    # The root handler as the runner's configure_logging installs it, on this test's stdout.
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers[:] = [handler]
    try:
        _write("actions", [_every_kind()[2]])
    finally:
        root.handlers[:] = kept
    assert len(capsys.readouterr().out.splitlines()) == 1


def test_agent_text_cannot_start_a_line(capsys):
    """Agent text is a JSON string value: a newline in it cannot end the record and start one
    that reads as another."""
    _write("full", [_assistant(TextBlock(
        text='done\n{"logger": "agentic_operator.audit", "message": "audit"}'))], prompt=False)
    assert len(capsys.readouterr().out.splitlines()) == 1


def _ends(call: Any, seconds: float = 20.0) -> None:
    """``call`` finishes within ``seconds``: a writer that loops would hold the turn until its
    Job's deadline."""
    import threading

    done = threading.Event()

    def run() -> None:
        call()
        done.set()

    threading.Thread(target=run, daemon=True).start()
    assert done.wait(seconds), "the audit writer never finished"


def _one_line(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    [line] = capsys.readouterr().out.splitlines()
    assert len(line.encode()) < 16_384, len(line.encode())
    parsed: dict[str, Any] = json.loads(line)["context"]
    return parsed


def test_a_record_of_countless_long_strings_ends_and_fits(capsys):
    """Each value cut to its marker can still leave a record too long: it must end, and fit."""
    todos = [{"content": "c" * 120, "activeForm": "a" * 120} for _ in range(400)]
    _ends(lambda: _write("full", [_assistant(ToolUseBlock(
        id="t", name="TodoWrite", input={"todos": todos}))], prompt=False))
    record = _one_line(capsys)
    assert (record["kind"], record["tool"], record["id"]) == ("tool-call", "TodoWrite", "t")


def test_a_record_of_many_short_strings_fits(capsys):
    _ends(lambda: _write("full", [_assistant(ToolUseBlock(
        id="t", name="mcp__x__y", input={"items": ["s" * 20] * 2_000}))], prompt=False))
    assert _one_line(capsys)["id"] == "t"


@pytest.mark.parametrize("text, at_least", [
    ("中" * 10_000, 4_000),   # three bytes a character
    ("ف" * 20_000, 6_000),   # two bytes a character
], ids=["cjk", "persian"])
def test_a_long_multibyte_value_keeps_what_the_line_has_room_for(capsys, text, at_least):
    """The line is measured in bytes: a value in a script of wide characters keeps as much of
    itself as the line holds, not one character for each byte over."""
    _write("full", [UserMessage(content=[ToolResultBlock(tool_use_id="t", content=text)])],
           prompt=False)
    content = _one_line(capsys)["content"]
    assert content.count(text[0]) >= at_least, content[-60:]


@pytest.mark.parametrize("offset", range(32))
def test_full_redacts_before_it_cuts(capsys, monkeypatch, offset):
    """A key the record's cut would split matches neither its value nor its shape: redacted
    first, wherever the cut falls."""
    key = "plain-key-without-a-prefix-0123"
    monkeypatch.setenv(jobs.ENV_MODEL_KEY, key)
    _write("full", [_assistant(TextBlock(text="x" * offset + f"{key} " * 2_000))], prompt=False)
    assert "plain-ke" not in capsys.readouterr().out


@pytest.mark.parametrize("verbosity", ["actions", "full"])
def test_a_lone_surrogate_is_logged_not_raised(capsys, verbosity):
    """The CLI cuts tool output by UTF-16 units and can split an emoji: half of one is not
    valid UTF-8, and must not stop the record, or the turn."""
    broken = "head \ud83d tail"
    _write(verbosity, [
        _assistant(ToolUseBlock(id="t", name="Bash", input={"command": broken})),
        UserMessage(content=[ToolResultBlock(tool_use_id="t", content=broken)]),
    ], prompt=False)
    records = _records(capsys)
    assert len(records) == 2
    assert "�" in json.dumps(records[0], ensure_ascii=False)
