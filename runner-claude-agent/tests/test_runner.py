

import json

import pytest
from claude_agent_sdk import ResultMessage

from agentic_operator.models.broker import BrokerTurn
from agentic_operator.models.crd import AgentRoleSpec, TurnReport
from agentic_operator.models.events import WorkItem
from agentic_operator.models.turn import ThreadComment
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


def test_a_prompt_says_how_many_comments_were_left_out():
    """A thread too long for one turn loses its oldest comments; the agent must know there
    was more than it sees."""
    item = WorkItem(provider="gitlab", id="7", project_id="1", title="T")
    prompt = runner._build_user_prompt(
        item, [ThreadComment(speaker="human:alice", text="the latest")], omitted=12)
    assert "12 of the oldest comments are left out" in prompt
    assert prompt.index("12 of the oldest") < prompt.index("human:alice: the latest")
    assert "left out" not in runner._build_user_prompt(item, [])


def test_a_prompt_says_whose_comments_it_shows():
    """The operator leaves out what people without a role wrote. A colleague may still
    answer them -- "yes, as they say above" -- and an agent that does not know a comment is
    missing would guess what was meant."""
    item = WorkItem(provider="gitlab", id="7", project_id="1", title="T")
    prompt = runner._build_user_prompt(
        item, [ThreadComment(speaker="human:alice", text="yes, as they say above")])
    whose = "Only comments by people who may direct this work are shown"
    assert whose in prompt and "ask for it to be quoted" in prompt
    assert prompt.index("## Discussion so far") < prompt.index(whose) < prompt.index("human:alice")
    assert whose not in runner._build_user_prompt(item, [])


DONE = StepReport(outcome="done", summary="built it")


def test_a_completed_turn_leaves_its_outcome_to_what_the_agent_returned():
    """The agent stopping is it yielding the floor, not the work item being resolved.

    This once wrote Done with no waitingFor, so a successful conversation could never be
    continued -- the loop only worked when the agent failed to finish.
    """
    assert runner._ended(_result(subtype="success", is_error=False)) is None


def test_the_budget_cap_is_reported_as_such_never_as_done():
    """The cap stopping a turn is the control working, not an error, and the work is
    unfinished: a person has to decide whether to raise the cap or narrow the issue."""
    outcome, detail = runner._work_report(
        _result(subtype="error_max_budget_usd", is_error=True), DONE)
    assert outcome == "budget-exhausted"
    assert "budget cap" in detail and "perIssueHardCap" in detail


def test_the_turn_cap_is_reported_as_such_never_as_done():
    """Hitting the cap leaves the work unfinished, whatever the agent last said."""
    outcome, detail = runner._work_report(
        _result(subtype="error_max_turns", is_error=True, num_turns=40), DONE)
    assert outcome == "turn-cap-reached"
    assert "turn cap" in detail and "40" in detail


def test_an_errored_turn_is_reported_with_why():
    outcome, detail = runner._ended(_result(subtype="error_during_execution", is_error=True))
    assert outcome == "turn-errored" and "error_during_execution" in detail


def test_no_result_is_an_errored_turn_not_a_silent_one():
    outcome, detail = runner._ended(None)
    assert outcome == "turn-errored" and detail


@pytest.mark.parametrize("result", [
    _result(subtype="success", is_error=True),  # Claude Code gave up retrying the 429
    _result(subtype="error_during_execution", is_error=True),
    None,
])
def test_a_turn_that_broke_at_the_cap_is_reported_as_the_cap(result):
    """With no budget of its own, Claude Code ends a turn the gateway stopped -- the call
    past the cap refused, 429, retried until it gave up -- as one that broke. At the cap, that
    is the control working: the work is unfinished, and nothing is broken to look for."""
    outcome, detail = runner._ended(result, at_cap=True)
    assert outcome == "budget-exhausted"
    assert "budget cap" in detail and "perIssueHardCap" in detail


@pytest.mark.parametrize("result, outcome", [
    (_result(subtype="success", is_error=False), None),
    (_result(subtype="error_max_turns", is_error=True, num_turns=40), "turn-cap-reached"),
])
def test_a_turn_that_ended_for_another_reason_is_not_the_cap(result, outcome):
    """A turn that ran to its end, or hit its turn cap, ended for that, whatever the budget."""
    ended = runner._ended(result, at_cap=True)
    assert (ended[0] if ended else None) == outcome


def _gateway(monkeypatch, status: int) -> list[str]:
    """The gateway answering the probe ``status``; returns the keys it was asked about."""
    asked: list[str] = []

    def spent(base_url: str, key: str) -> bool:
        asked.append(key)
        return status == 429

    monkeypatch.setattr(runner.gateway, "budget_spent", spent)
    return asked


def test_the_gateway_is_asked_whether_a_turn_that_broke_was_the_cap(monkeypatch):
    asked = _gateway(monkeypatch, 429)
    assert runner._at_cap(_result(subtype="success", is_error=True), "http://g:4000", "sk-issue")
    assert asked == ["sk-issue"]


def test_a_turn_that_broke_with_money_left_is_not_the_cap(monkeypatch):
    _gateway(monkeypatch, 403)
    assert not runner._at_cap(_result(subtype="success", is_error=True), "http://g:4000", "k")


@pytest.mark.parametrize("result", [
    _result(subtype="success", is_error=False),
    _result(subtype="error_max_turns", is_error=True, num_turns=40),
])
def test_the_gateway_is_not_asked_about_a_turn_that_did_not_break(monkeypatch, result):
    """Only a turn that broke may have been the cap's: asking about any other costs a call and
    could turn a finished turn into a stopped one."""
    asked = _gateway(monkeypatch, 429)
    assert not runner._at_cap(result, "http://g:4000", "k")
    assert asked == []


def _crashed_with(monkeypatch, tmp_path, document: str) -> None:
    path = tmp_path / "turn.json"
    path.write_text(document)
    monkeypatch.setenv(runner.jobs.ENV_INPUT, str(path))


def _reports(monkeypatch) -> list[TurnReport]:
    sent: list[TurnReport] = []
    monkeypatch.setattr(runner.broker, "report", sent.append)
    return sent


def test_a_crash_is_reported_as_the_turns_outcome(monkeypatch, tmp_path):
    """A refused push or a broken checkout must reach the conversation, not only a pod log
    deleted an hour later -- and as this turn's outcome, on this turn's step, so the policy can
    answer it. Through the broker, as every report is. Read from the input as plain JSON: one
    this runner cannot validate is a crash it must report."""
    sent = _reports(monkeypatch)
    _crashed_with(monkeypatch, tmp_path, json.dumps(
        {"namespace": "ns", "conversation": "conv", "turn": 3, "step": 1, "future": "field"}))
    runner._record_crash(RuntimeError("git push failed: ! [remote rejected]"))

    [report] = sent
    assert (report.turn, report.step, report.outcome) == (3, 1, "turn-errored")
    assert report.detail == "RuntimeError: git push failed: ! [remote rejected]"


def test_crash_reporting_never_masks_the_original_error(monkeypatch, tmp_path):
    """If the broker cannot take it, the crash report must not raise over the real failure."""
    _crashed_with(monkeypatch, tmp_path,
                  json.dumps({"namespace": "ns", "conversation": "conv", "turn": 3}))
    reached = []

    def _refused(report):
        reached.append(report)
        raise runner.broker.BrokerRefused(403, "turn-over", "this turn's report")

    monkeypatch.setattr(runner.broker, "report", _refused)
    runner._record_crash(RuntimeError("original"))  # must not raise
    assert reached, "the report never got as far as the broker"


def test_a_crash_on_an_input_it_cannot_read_is_still_reported(monkeypatch, tmp_path):
    """Through the runner's entrypoint, as soon as the broker has taken it."""
    sent = _reports(monkeypatch)
    monkeypatch.setattr(runner.broker, "whoami", lambda: BrokerTurn(
        conversation="conv", turn=3, step=1, role="engineer", scm="write", branch="agentic/x"))
    _crashed_with(monkeypatch, tmp_path, json.dumps(
        {"namespace": "ns", "conversation": "conv", "turn": 3, "role": "engineer"}))
    with pytest.raises(Exception, match="validation error"):
        runner.main()
    [report] = sent
    assert (report.turn, report.outcome) == (3, "turn-errored")
    assert "ValidationError" in report.detail


def _role(**opts) -> AgentRoleSpec:
    return AgentRoleSpec(
        display_name="Eng", discipline="eng", system_prompt_template="x", agent_options=opts
    )


def test_a_capped_workspace_gives_claude_code_no_budget():
    """The model gateway holds the cap on every call. Claude Code measures a budget at its
    own prices, which misprice a model newer than it is: once fifty times over for
    claude-haiku-5-5, so that one stopped the turn at a fiftieth of the money left."""
    kwargs = runner._agent_kwargs(_role(), "sys", "m", "/repo", 30, True)
    assert "max_budget_usd" not in kwargs


def test_a_roles_own_budget_is_dropped_on_a_capped_workspace():
    """A role's max_budget_usd is in Claude Code's prices too: on a capped workspace it would
    stop turns the cap lets run, and it could never raise the cap, which is the gateway's."""
    kwargs = runner._agent_kwargs(_role(max_budget_usd=1.0), "sys", "m", "/repo", 30, True)
    assert "max_budget_usd" not in kwargs


def test_a_roles_own_budget_stands_when_no_cap_is_configured():
    """With no cap there is no policy to enforce: the role's own bound is the only one."""
    kwargs = runner._agent_kwargs(_role(max_budget_usd=2.0), "sys", "m", "/repo", 30, False)
    assert kwargs["max_budget_usd"] == 2.0


def test_no_budget_is_passed_when_no_cap_is_configured():
    """An unset cap must mean unbounded, not a zero budget that stops every turn instantly."""
    kwargs = runner._agent_kwargs(_role(), "sys", "m", "/repo", 30, False)
    assert "max_budget_usd" not in kwargs


def test_a_role_may_still_raise_its_own_turn_cap():
    """Turns are about how the work is done; a role knows its shape better than the workspace."""
    kwargs = runner._agent_kwargs(_role(max_turns=80), "sys", "m", "/repo", 30, False)
    assert kwargs["max_turns"] == 80


def test_the_operator_owns_the_runtime_fields():
    kwargs = runner._agent_kwargs(_role(model="sneaky", cwd="/etc"), "sys", "m", "/repo", 30, False)
    assert kwargs["model"] == "m" and kwargs["cwd"] == "/repo"


def test_what_a_turn_used_is_its_whole_runs():
    """The result's ``usage`` is its agent's last stretch alone: without its subagents, and
    without what the agent did before they were done."""
    result = _result(usage={"input_tokens": 10, "output_tokens": 5},
                     model_usage={"a": {"inputTokens": 900, "outputTokens": 40},
                                  "b": {"inputTokens": 99, "outputTokens": 2}})
    assert runner._used(result, "inputTokens") == 999
    assert runner._used(result, "outputTokens") == 42
    assert runner._used(None, "inputTokens") == 0


def test_the_operator_owns_how_a_run_is_prompted_and_when_it_ends():
    """A role that turned these off would have files read into its prompt by whoever writes the
    issue, and turns that end while their workflows work."""
    kwargs = runner._agent_kwargs(
        _role(verbatim_prompts=False, wait_for_background_agents=False),
        "sys", "m", "/repo", 30, False)
    assert kwargs["verbatim_prompts"] is True and kwargs["wait_for_background_agents"] is True
