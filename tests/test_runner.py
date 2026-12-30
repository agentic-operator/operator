import asyncio
import json

import pytest
from claude_agent_sdk import ResultMessage

from agentic_operator.models.broker import BrokerTurn
from agentic_operator.models.crd import PLANNING_OUTCOMES, STEP_OUTCOMES
from agentic_operator.models.events import Comment, WorkItem
from agentic_operator.operator import turn_input
from agentic_operator.providers import gitlab as gitlab_driver
from agentic_operator.runner import main as runner
from agentic_operator.runner.report import StepReport


def _result(**kwargs) -> ResultMessage:
    base = dict(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="s",
    )
    base.update(kwargs)
    return ResultMessage(**base)  # type: ignore[arg-type]


def test_the_thread_an_agent_reads_has_no_system_notes():
    """What the operator hands a turn, and what its prompt shows."""
    item = WorkItem(
        provider="gitlab", id="7", project_id="1", title="Fix bug", description="It breaks."
    )
    comments = [
        Comment(id="1", author="alice", body="please fix", system=False),
        Comment(id="2", author="system", body="added label", system=True),
    ]
    prompt = runner._build_user_prompt(
        item, turn_input.thread(comments, None, None, gitlab_driver.visible))
    assert "Fix bug" in prompt
    assert "It breaks." in prompt
    assert "alice: please fix" in prompt
    assert "added label" not in prompt


DONE = StepReport(outcome="done", summary="built it")


BLOCKED = StepReport(outcome="blocked", summary="which database?")


ENDINGS = [None] + [
    _result(subtype=sub, is_error=sub != "success")
    for sub in ("success", "error_max_turns", "error_max_budget_usd", "error_during_execution",
                "error_max_structured_output_retries")
]


def test_every_outcome_a_runner_reports_is_one_the_policy_answers():
    """An outcome no rule answers in the state its turn ran in would end the turn, and nothing
    would decide what follows: the broker refuses it, and takes these, which are the catalog's
    for each kind of turn (tests/test_broker_report.py). And an outcome the catalog has that no
    runner reports is a rule nobody can trigger -- only the operator says a runner is lost.
    A thread edited after posting is the operator's to find too: the agent reads the thread the
    operator checked."""
    planning = {runner._plan_report(result, proposed=proposed, rejected=rejected)[0]
                for result in ENDINGS
                for proposed, rejected in ((True, False), (False, True), (False, False))}
    working = {runner._work_report(result, report)[0]
               for result in ENDINGS for report in (DONE, BLOCKED, None)}
    assert planning == PLANNING_OUTCOMES
    assert working == STEP_OUTCOMES


def _crashed_with(monkeypatch, tmp_path, document: str) -> None:
    path = tmp_path / "turn.json"
    path.write_text(document)
    monkeypatch.setenv(runner.jobs.ENV_INPUT, str(path))


@pytest.mark.parametrize("refusal", [
    runner.broker.BrokerRefused(403, "not-a-runner", "this pod's turn"),
    runner.broker.BrokerRefused(409, "turn-not-started", "this pod's turn"),
    runner.broker.BrokerRefused(0, "connection refused", "this pod's turn"),
], ids=["refused", "never-recorded", "unreachable"])
def test_a_turn_the_broker_would_not_take_spends_nothing(monkeypatch, tmp_path, refusal):
    """Its report goes through the broker, after the agent has spent the turn's money. A pod the
    broker does not take for its conversation's turn -- not a runner's, a turn the operator never
    recorded, a broker that cannot be reached -- fails before the agent starts, not after it:
    its spend would be recorded nowhere, and the per-issue cap would not count it."""
    from test_step_report import given, sdk_client

    _crashed_with(monkeypatch, tmp_path, given(workdir=str(tmp_path)).model_dump_json(
        by_alias=True))
    spent = []

    def _whoami(wait=0):
        raise refusal

    monkeypatch.setattr(runner.broker, "whoami", _whoami)
    for name in ("clone", "point_at", "configure_identity", "ensure_branch", "deliver"):
        monkeypatch.setattr(runner.gitops, name, lambda *a, **k: spent.append("git"))

    async def _query(prompt, options):
        spent.append("agent")
        yield _result()

    monkeypatch.setattr(runner, "ClaudeSDKClient", sdk_client(_query))
    with pytest.raises(runner.broker.BrokerRefused):
        asyncio.run(runner.run_turn())
    assert spent == [], "the turn ran before it knew it could report"


def test_a_runner_of_another_release_is_refused_before_it_reads_its_input(monkeypatch, tmp_path):
    """It may not be able to: the operator writes the input as its own release reads it. Asked
    second, the broker never heard of the runner, and the issue was told of a field that is not
    valid -- not of the image to rebuild, which is what the broker says when it refuses one."""
    _crashed_with(monkeypatch, tmp_path, json.dumps({"turn": 3, "step": 0, "newer": "field"}))

    def _whoami(wait=0):
        raise runner.broker.BrokerRefused(403, "runner-version", "this pod's turn")

    monkeypatch.setattr(runner.broker, "whoami", _whoami)
    with pytest.raises(runner.broker.BrokerRefused, match="runner-version"):
        asyncio.run(runner.run_turn())


@pytest.mark.parametrize("field, value", [
    ("conversation", "another-conv"), ("turn", 99), ("step", 1), ("role", "lead"),
    ("branch", "main"),
])
def test_a_turn_the_broker_takes_for_another_spends_nothing(monkeypatch, tmp_path, field, value):
    """The broker checks the report against its own view of the pod, and pushes only the branch
    it worked out: a turn its input describes otherwise would spend, then be refused."""
    from test_step_report import given

    turn = given(workdir=str(tmp_path))
    _crashed_with(monkeypatch, tmp_path, turn.model_dump_json(by_alias=True))
    seen = {"conversation": turn.conversation, "turn": turn.turn, "step": turn.step,
            "role": turn.role, "scm": "write", "branch": turn.branch, field: value}
    monkeypatch.setattr(runner.broker, "whoami", lambda wait=0: BrokerTurn(**seen))
    spent = []
    for name in ("clone", "point_at", "configure_identity", "ensure_branch", "deliver"):
        monkeypatch.setattr(runner.gitops, name, lambda *a, **k: spent.append("git"))
    with pytest.raises(RuntimeError, match="the broker takes this pod for"):
        asyncio.run(runner.run_turn())
    assert spent == []
