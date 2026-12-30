"""What a turn's runner logs of what its agent did, at the workspace's auditLogsVerbosity.

The records are the only account of a turn's work besides the agent's own summary: what it
read, ran and fetched. Each test here guards one way that account could say too much -- a file's
contents at ``actions``, a secret at any level -- or too little: a record cut past parsing, a
level that writes nothing, a record the technical log level silences.
"""


from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    ToolUseBlock,
)

from agentic_operator.runner import audit

CONTEXT = {"conversation": "conv", "turn": 3, "role": "engineer", "level": 2, "step": 0}


CONTENT = "AUDIT-CONTENT-7f3"


def _records(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    """Every audit record written to stdout, as a collector would parse it."""
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    parsed = [json.loads(line) for line in lines]
    return [p for p in parsed if p.get("logger") == audit.LOGGER]


def _assistant(*blocks: Any, parent: str | None = None) -> AssistantMessage:
    return AssistantMessage(content=list(blocks), model="m", parent_tool_use_id=parent)


def _write(verbosity: str, messages: list[Any], *, prompt: bool = True) -> None:
    writer = audit.Audit(verbosity, CONTEXT)  # type: ignore[arg-type]
    if prompt:
        writer.prompt("the system prompt", "the user prompt")
    for message in messages:
        writer.message(message)


@pytest.mark.parametrize("tool, given, target", [
    ("Read", {"file_path": "/r/a.py", "offset": 1}, {"file_path": "/r/a.py"}),
    ("NotebookEdit", {"notebook_path": "/r/n.ipynb", "new_source": CONTENT},
     {"notebook_path": "/r/n.ipynb"}),
    ("Grep", {"pattern": "def ", "path": "/r"}, {"pattern": "def ", "path": "/r"}),
    ("WebFetch", {"url": "https://example.org", "prompt": CONTENT},
     {"url": "https://example.org"}),
    ("WebSearch", {"query": "kopf"}, {"query": "kopf"}),
    ("Skill", {"skill": "superpowers:brainstorming"}, {"skill": "superpowers:brainstorming"}),
    ("Agent", {"subagent_type": "Explore", "prompt": CONTENT}, {"subagent_type": "Explore"}),
    ("mcp__x__y", {"body": CONTENT}, {}),
    ("TaskCreate", {"subject": "s", "description": CONTENT}, {}),
], ids=lambda v: v if isinstance(v, str) else None)
def test_actions_narrows_each_tool_to_what_it_acted_on(capsys, tool, given, target):
    """The keys checked against the CLI the runner ships (2.1.358); a tool with none of them --
    an MCP tool, TaskCreate -- is logged by its name alone."""
    _write("actions", [_assistant(ToolUseBlock(id="t", name=tool, input=given))])
    [record] = _records(capsys)
    assert record["context"]["tool"] == tool
    assert record["context"]["target"] == target


WRITE = AssistantMessage(content=[ToolUseBlock(id="t1", name="Write", input={
    "file_path": "/workspace/repo/notes.md", "content": CONTENT})], model="m")


DONE = {"outcome": "done", "summary": "built it"}


def _step_document(verbosity: str | None, **given_args: Any) -> str:
    """A step turn's input as its pod reads it, its workspace at ``verbosity``: set on the
    wire, as the operator's Secret carries it."""
    from test_step_report import given

    document = json.loads(given(**given_args).model_dump_json(by_alias=True))
    if verbosity is not None:
        document["workspace"]["auditLogsVerbosity"] = verbosity
    return json.dumps(document)


def test_the_workspaces_level_reaches_the_runner_from_the_operator(monkeypatch, engine, capsys):
    """Operator to runner: the level set on the AgentWorkspace is the one the turn's runner
    writes at -- read by the operator, carried in the turn's input, read by the runner."""
    from test_step_report import run_given
    from world import build, workspace

    w = build(monkeypatch, engine, ws=workspace(auditLogsVerbosity="actions"))
    w.created()
    capsys.readouterr()
    run_given(monkeypatch, w.document(), {"summary": "s", "steps": []}, messages=(WRITE,))

    [record] = [r["context"] for r in _records(capsys)]
    assert (record["kind"], record["tool"], record["target"]) == (
        "tool-call", "Write", {"file_path": "/workspace/repo/notes.md"})
    assert (record["role"], record["step"]) == ("lead", None), "a planner's turn has no step"
    assert CONTENT not in json.dumps(record)


def test_a_workspace_that_sets_no_level_logs_nothing(monkeypatch, engine, capsys):
    from test_step_report import run_given
    from world import build, workspace

    w = build(monkeypatch, engine, ws=workspace())
    w.created()
    capsys.readouterr()
    run_given(monkeypatch, w.document(), {"summary": "s", "steps": []}, messages=(WRITE,))
    assert _records(capsys) == []


def test_a_step_turn_says_which_step_it_is(monkeypatch, capsys):
    from test_step_report import run_given

    document = _step_document("actions", step_index=1)
    run_given(monkeypatch, document, DONE, messages=(WRITE,))
    [record] = [r["context"] for r in _records(capsys)]
    assert {k: record[k] for k in ("conversation", "turn", "role", "level", "step")} == {
        "conversation": "conv", "turn": json.loads(document)["turn"], "role": "engineer",
        "level": 1, "step": 1}


def test_a_full_turn_logs_the_prompt_its_agent_was_given(monkeypatch, capsys):
    from test_step_report import run_given

    seen = run_given(monkeypatch, _step_document("full"), DONE, messages=(WRITE,))
    records = [r["context"] for r in _records(capsys)]
    assert [r["kind"] for r in records] == ["prompt", "tool-call"]
    assert records[0]["user"] == seen["prompt"]
    assert records[0]["system"] == seen["options"].system_prompt


def test_a_turn_whose_skills_cannot_be_installed_logs_nothing(monkeypatch, capsys, tmp_path):
    """Its agent never runs: there is nothing it did to record."""
    from agentic_operator.models.turn import SkillSource
    from test_step_report import given, run_given

    turn = given(workdir=str(tmp_path)).model_copy(update={"skills": [
        SkillSource(name="superpowers", unavailable="missing")]})
    document = json.loads(turn.model_dump_json(by_alias=True))
    document["workspace"]["auditLogsVerbosity"] = "full"
    run_given(monkeypatch, json.dumps(document), DONE, messages=(WRITE,))
    assert _records(capsys) == []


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


def test_a_record_of_long_keys_ends_and_fits(capsys):
    """Keys are never cut: a tool input of many long keys must still end, and fit."""
    given = {f"{i:03d}" + "k" * 200: "v" for i in range(150)}
    _ends(lambda: _write("full", [_assistant(ToolUseBlock(
        id="t", name="mcp__x__y", input=given))], prompt=False))
    record = _one_line(capsys)
    assert (record["tool"], record["conversation"]) == ("mcp__x__y", "conv")


def test_a_writer_that_fails_does_not_fail_the_turn(monkeypatch, capsys, caplog):
    """A record that cannot be written costs the record, never the agent's work: the turn
    reports as it would have, and the technical log says what was lost."""
    from test_step_report import run_given

    def broken(self: Any, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the writer broke")

    monkeypatch.setattr(audit.Audit, "_write", broken)
    with caplog.at_level(logging.WARNING):
        seen = run_given(monkeypatch, _step_document("full"), DONE, messages=(WRITE,))
    assert seen["written"]["lastTurn"]["outcome"] == "reported-done"
    assert "an audit record could not be written" in caplog.text
