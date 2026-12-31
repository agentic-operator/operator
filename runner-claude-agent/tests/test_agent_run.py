"""An agent's run through the SDK and CLI we ship, from its prompt to its end.

Where a run ends, what counts towards its turn cap and what the CLI adds to the prompt are the
SDK's and the CLI's doing, and an upgrade moves them: from 0.2.106 to 0.2.205 the CLI came to run
subagents beside their agent, which it wakes for another stretch when they are done, its turns
counted afresh. The turn's other tests fake the SDK, and notice none of it. Here the options are
the runner's own, and only the model is ours.
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import ClaudeAgentOptions, ResultMessage
from pydantic import BaseModel

from agentic_operator.common import jobs
from agentic_operator.models.crd import AgentRoleSpec
from agentic_operator.models.plan import PlanProposal
from agentic_operator.runner import main as runner
from agentic_operator.runner.audit import Audit
from agentic_operator.runner.report import StepReport
from messages_api import INPUT_TOKENS, Answer, messages_api

MODEL = "claude-haiku-5-5"
SUBAGENT = ("Agent", {"description": "look", "prompt": "Look for holes.",
                      "subagent_type": "general-purpose"})
WORKFLOW = ("Workflow", {"script": "export const meta = {name: 'look', description: 'look'}\n"
                                   "return await agent('Look for holes.')"})


def _report(outcome: str, summary: str) -> tuple[str, dict[str, Any]]:
    return "StructuredOutput", {"outcome": outcome, "summary": summary}


def _plan(**given: Any) -> tuple[str, dict[str, Any]]:
    return "StructuredOutput", given


def _load(tool: str) -> tuple[str, dict[str, Any]]:
    """The agent's search for a tool the CLI keeps out of its prompt until it is asked for."""
    return "ToolSearch", {"query": f"select:{tool}", "max_results": 1}


def _run(tmp_path: Path, monkeypatch: Any, answers: list[Answer], prompt: str = "Do it.",
         tools: tuple[str, ...] | None = (), max_turns: int = 12, host: str = "127.0.0.1",
         contract: type[BaseModel] = StepReport,
         **options: Any) -> tuple[list[str], ResultMessage, list[dict[str, Any]]]:
    """The run of a role that may use ``tools`` alone -- None: of one that does not say what it may
    use -- as a turn makes it: what the agent wrote, how the run ended, and the model's requests.
    ``contract``: what it is to return, a step's report or a planner's plan.
    The gateway and the broker are at ``host``, as Kubernetes tells a pod where they are, and
    nothing answers at the web-fetch proxy. It fails after a minute, which a run that does not end
    would otherwise take from the whole suite."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "repo").mkdir()
    may = {} if tools is None else {"permission_mode": "dontAsk", "allowed_tools": list(tools)}
    role = AgentRoleSpec(display_name="E", discipline="e", system_prompt_template="x",
                         agent_options={**may, **options})
    with messages_api(answers, host) as (port, requests):
        for name, value in ((jobs.ENV_GATEWAY_HOST, host), (jobs.ENV_GATEWAY_PORT, str(port)),
                            (jobs.ENV_BROKER_HOST, host), (jobs.ENV_BROKER_PORT, "1")):
            monkeypatch.setenv(name, value)
        kwargs = runner._ask_for(
            runner._agent_kwargs(
                role, "You are an engineer.", MODEL, str(tmp_path / "repo"), max_turns, True,
                forced=runner._forced_env(
                    model=MODEL, gateway=runner.gateway.base_url(),
                    broker=runner.broker.base_url(), fetch_port="1", token="t",
                    key="not-a-key")),
            contract.model_json_schema())
        written, result = asyncio.run(asyncio.wait_for(
            runner._run_agent(prompt, ClaudeAgentOptions(**kwargs), Audit("none", {})), 60))
    assert result is not None
    return written, result, requests


def _of_the_agent(requests: list[dict[str, Any]]) -> int:
    """How many of the model's ``requests`` were the agent's own: only it has a report to make."""
    return sum(any(tool["name"] == "StructuredOutput" for tool in body["tools"])
               for body in requests)


def _ipv6() -> bool:
    try:
        socket.create_server(("::1", 0), family=socket.AF_INET6).close()
    except OSError:
        return False
    return True


@pytest.mark.skipif(not _ipv6(), reason="this machine has no IPv6 loopback")
def test_the_cli_reaches_a_gateway_with_an_ipv6_address(tmp_path, monkeypatch):
    """The CLI reads the address in two places, in its own way in each: where the model is, and
    what to reach without the web-fetch proxy. Written as it did not read them, no call of the
    model's arrived, or each went to the proxy, which takes none."""
    _, result, requests = _run(tmp_path, monkeypatch, [[_report("done", "it answered")]],
                               host="::1")
    assert result.structured_output == {"outcome": "done", "summary": "it answered"}
    assert len(requests) == 1


def test_an_agent_waits_for_its_subagents(tmp_path, monkeypatch):
    """The agent reports once, on what its subagent found. Run beside it, the subagent would
    have it report on work nobody had looked at yet. And the turn's tokens are the whole run's,
    the subagent's too, as the model gateway counts its spend."""
    _, result, requests = _run(tmp_path, monkeypatch, [
        [SUBAGENT], [_report("blocked", "it found a hole")]], tools=("Agent",))
    assert result.structured_output == {"outcome": "blocked", "summary": "it found a hole"}
    assert (_of_the_agent(requests), len(requests)) == (2, 3)
    assert runner._used(result, "inputTokens") == 3 * INPUT_TOKENS


def test_subagents_do_not_lift_the_turn_cap(tmp_path, monkeypatch):
    """A cap of 2 is 2 calls of the agent's. The CLI counts them afresh each time a subagent run
    beside the agent wakes it: this one went on to its eighth, and any number was open to it."""
    answers: list[Answer] = [[SUBAGENT], [_report("done", "a subagent is looking")]] * 3
    _, _, requests = _run(tmp_path, monkeypatch, answers, tools=("Agent",), max_turns=2)
    assert _of_the_agent(requests) == 2


def test_a_subagents_words_are_not_its_agents(tmp_path, monkeypatch):
    """What the agent writes is its turn's comment, under its role's name. A role may have its
    subagents' text handed over as well, in messages that differ in whose they are alone."""
    written, _, _ = _run(tmp_path, monkeypatch, [
        ["I will have it looked at.", SUBAGENT], [_report("done", "nothing found")]],
        tools=("Agent",), forward_subagent_text=True)
    assert written == ["I will have it looked at."]


def test_a_turn_is_over_when_its_workflow_is(tmp_path, monkeypatch):
    """A workflow runs beside its agent whatever the CLI is told, and wakes it when it is done.
    The agent goes on from what it found, and reports again: that report is the turn's."""
    _, result, requests = _run(tmp_path, monkeypatch, [
        [_load("Workflow")], [WORKFLOW], [_report("done", "a workflow is looking")],
        [_report("blocked", "it found a hole")]], tools=("ToolSearch", "Workflow"))
    assert result.structured_output == {"outcome": "blocked", "summary": "it found a hole"}
    assert (_of_the_agent(requests), len(requests)) == (4, 5)


def test_what_is_left_running_does_not_hold_the_turn(tmp_path, monkeypatch):
    """An agent has a server's log watched, reports, and leaves the watch on. The run ends with
    the report: the SDK's ``query()`` waits for the watch, and the turn's pod with it."""
    _, result, _ = _run(tmp_path, monkeypatch, [
        [_load("Monitor")],
        [("Monitor", {"command": "sleep 900", "description": "watch", "timeout_ms": 1_000_000,
                      "persistent": False})],
        [_report("done", "tested against it")]], tools=("ToolSearch", "Monitor"))
    assert result.structured_output == {"outcome": "done", "summary": "tested against it"}


def test_a_role_without_options_reads_and_changes_nothing(tmp_path, monkeypatch):
    """The planner in the examples is one. It runs before anybody approved a plan, on an issue a
    stranger may have written, and its role may push unless its admin says otherwise: that the CLI
    refuses what nobody allowed is why nothing reaches the repository before the approval, as the
    README says (#planning)."""
    repo = tmp_path / "repo"
    asked: list[Answer] = [
        [("Bash", {"command": "ls", "description": "look"})],
        [("Write", {"file_path": str(repo / "ci.yml"), "content": "script: x"})],
        [("Bash", {"command": f"touch {repo}/made", "description": "make"})],
        [("Bash", {"command": "git push origin HEAD", "description": "push"})]]
    _, _, requests = _run(tmp_path, monkeypatch, [*asked, [_report("done", "planned")]], tools=None)
    refused = [part.get("is_error", False) for message in requests[-1]["messages"]
               if message["role"] == "user" and isinstance(message["content"], list)
               for part in message["content"] if part["type"] == "tool_result"]
    assert refused == [False, True, True, True]
    assert list(repo.iterdir()) == []


def test_a_planner_is_held_to_its_steps(tmp_path, monkeypatch):
    """It told its plan in the summary and left out the steps: taken as it was, the issue showed
    a plan and none stood (#94). The CLI holds the answer to the schema and says what is missing,
    so the planner gives its steps in the same turn."""
    step = {"role": "engineer", "level": 1, "objective": "Build it."}
    _, result, requests = _run(tmp_path, monkeypatch, [
        [_plan(summary="One step: the engineer builds it.")],
        [_plan(summary="The engineer builds it.", steps=[step])]], contract=PlanProposal)
    assert result.structured_output == {"summary": "The engineer builds it.", "steps": [step]}
    [refused] = [part for message in requests[-1]["messages"]
                 if message["role"] == "user" and isinstance(message["content"], list)
                 for part in message["content"] if part.get("is_error")]
    assert "steps" in str(refused["content"])


def test_a_planner_may_ask_instead(tmp_path, monkeypatch):
    """An empty list is an answer: the planner that asks is not made to plan."""
    asked = {"summary": "Which database?", "steps": []}
    _, result, requests = _run(tmp_path, monkeypatch, [[_plan(**asked)]], contract=PlanProposal)
    assert result.structured_output == asked and len(requests) == 1


def test_a_path_in_the_issue_reads_no_file(tmp_path, monkeypatch):
    """Whoever writes the issue writes the prompt. The CLI reads ``@/a/path`` in it and hands
    the model the file, whatever tools the role may use: this one may use none."""
    held = tmp_path / "token"
    held.write_text("WHAT-THE-POD-HOLDS")
    _, _, requests = _run(tmp_path, monkeypatch, [[_report("done", "read it")]],
                          prompt=f"# Issue 7: a bug\n\nSee @{held} first.")
    said = str(requests[0]["messages"])
    assert f"See @{held} first." in said, "the prompt arrives as it was written"
    assert "WHAT-THE-POD-HOLDS" not in said
