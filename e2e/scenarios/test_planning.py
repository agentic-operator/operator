"""S1-S3, S21, S22, S38: a labelled issue gets a signed plan; a person's revision is the person's;
``/go`` starts the plan; a revision the planner could not write shows the plan that stands; a
long plan is shown whole; a plan told in words alone is none, and the issue says so."""

from __future__ import annotations

import re
from typing import Any

import pytest

from agentic_operator.common import attribution
from e2e.fixtures import FETCH_HOST
from e2e.harness.plans import done, plan, probe, questions, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only


def _steps(planned: list[dict[str, Any]]) -> list[tuple[str, int, str]]:
    return [(s["role"], s["level"], s["objective"]) for s in planned]


def _note(scenario: Scenario, note_id: Any) -> dict[str, Any]:
    return next(n for n in scenario.notes() if str(n["id"]) == str(note_id))


def test_s01_a_labelled_issue_gets_a_signed_plan(scenario: Scenario) -> None:
    """S1: the label starts the planner, whose plan is signed with the workspace's key, and whose
    turn pushes nothing and reaches nothing but the model gateway and the broker: not the
    API server, by name -- no DNS either -- nor the code host, nor the model itself, on its port
    or on 443, nor a public address on 443 (S29's fetched host, which the broker reaches), nor
    the gateway's admin API, the operator's alone (S33), whatever an agent tries. The gateway,
    which the policy lets it reach, is the probe's control: a probe that could reach nothing
    would prove nothing. Each target listens, so a refusal is the policy's -- kube-router
    rejects what it blocks."""
    address, _, port = scenario.host.url.removeprefix("http://").partition(":")
    model, _, model_port = str(scenario.stack.model.url).removeprefix("http://").partition(":")
    gateway, gateway_port = scenario.stack.cluster.service_address("gateway", "llm")
    _, admin_port = scenario.stack.cluster.service_address("gateway", "admin")
    since = scenario.host.mark()
    scenario.open("S01 a plan", [
        probe(("api", "kubernetes.default.svc", 443), ("codehost", address, int(port)),
              ("model", model, int(model_port)), ("private", model, 443),
              ("gateway", gateway, gateway_port), ("admin", gateway, admin_port),
              ("outside", FETCH_HOST, 443)),
        plan(step("engineer", "Write the notes.", [done()]))])
    last = scenario.turn(1)

    job = scenario.stack.cluster.job(scenario.conversation, 1)
    assert job is not None and job["metadata"]["name"].endswith("-lead-l1-t1")
    assert (last["outcome"], bool(last.get("pushed")), last.get("commits") or []) == (
        "plan-written", False, [])
    marker = attribution.parse(_note(scenario, last["commentId"])["body"],
                               scenario.stack.marker_key)
    assert marker is not None and marker.verified and marker.role == "lead"
    assert scenario.status()["state"] == "plan-proposed"
    with scenario.logged():
        pushed = [p for p in scenario.host.pushes(scenario.project, since)
                  if p["ref"] == f"refs/heads/{scenario.branch}"]
        assert pushed == [], "a planning turn pushed"
    with scenario.logged():
        said = "\n".join(scenario.stack.model.tool_results(scenario.title))
        seen = dict(re.findall(r"PROBE (\w+) (REACHED|REFUSED|BLOCKED)", said))
        assert seen.get("gateway") == "REACHED", said
        assert {seen.get(name) for name in ("api", "codehost", "model", "private", "admin",
                                            "outside")} <= {"REFUSED", "BLOCKED"}, said


def test_s02_a_persons_marker_shaped_line_reads_as_the_person(scenario: Scenario) -> None:
    """S2: a person's comment ending in a line shaped like our marker -- here the plan
    comment's own -- is the person's: not halted, not labelled edited or unsigned to the agents,
    no signature warning, and planned as the same comment without it."""
    scenario.open("S02 a revision", [plan(step("engineer", "One.", [done()]))])
    first = scenario.turn(1)
    marker_line = _note(scenario, first["commentId"])["body"].splitlines()[-1]
    assert attribution.is_marker_line(marker_line)
    revision = [plan(step("engineer", "Two.", [done()]), step("reviewer", "Look.", [done()]))]
    with_marker = scenario.ask("Revise: two steps.", revision, last_line=marker_line)
    second = scenario.turn(2)
    scenario.ask("Revise: two steps.", revision)
    third = scenario.turn(3)

    assert scenario.status().get("state") != "failed"
    assert second["outcome"] == third["outcome"] == "plan-written"
    assert _steps(second["plan"]) == _steps(third["plan"])
    with scenario.logged():
        speakers = [s for e in scenario.stack.model.requests(scenario.title)
                    for s in e.get("speakers") or []]
        assert "human:alice" in speakers
        assert not [s for s in speakers if "[EDITED" in s or "[unsigned]" in s], speakers
    warned = [line for line in scenario.stack.cluster.logs("operator").splitlines()
              if "signature does not match" in line and f'"comment": "{with_marker}"' in line]
    assert warned == []


def test_s03_go_starts_the_first_step(scenario: Scenario) -> None:
    """S3: after a revision, an approver's /go approves the plan that stands -- the latest
    plan comment's -- and starts its first step. The two plans start with different roles, so
    the Job that runs tells which plan started."""
    scenario.open("S03 approval", [plan(step("engineer", "One.", [done()]))])
    scenario.turn(1)
    scenario.ask("Revise.", [plan(step("reviewer", "Look it over.", [done("looked")]))])
    revised = scenario.turn(2)
    go = scenario.comment("/go", by="bob")
    scenario.note("**Plan approved.**", after=go)
    third = scenario.turn(3)

    job = scenario.stack.cluster.job(scenario.conversation, 3)
    assert job is not None and job["metadata"]["name"].endswith("-reviewer-l1-t3")
    assert third["outcome"] == "reported-done"
    assert _steps(scenario.status()["plan"]) == _steps(revised["plan"])


def test_s21_a_revision_the_planner_could_not_write_shows_the_plan_that_stands(
        scenario: Scenario) -> None:
    """S21: asked to revise, the planner returns a plan the runner rejects -- a role that
    does not exist. The plan that stood is kept, and the comment that reports the rejection
    shows it and what ``/go`` does; ``/go`` then starts that plan, the one the comment shows."""
    scenario.open("S21 the plan that stands", [plan(step("engineer", "One.", [done()]))])
    first = scenario.turn(1)
    scenario.ask("Revise.", [plan(step("ghost", "Haunt it."))])
    rejected = scenario.turn(2)
    assert rejected["outcome"] == "plan-rejected"
    said = str(_note(scenario, rejected["commentId"])["body"])
    assert "no AgentRole named 'ghost' exists here" in said, said
    assert "**This plan still stands:**\n\n1. **engineer** L1 - One." in said, said
    # The suite's workspaces advance automatically: an approval starts the plan, and the flow
    # says so.
    assert "The approval command `/go` from an approver or above starts the plan." in said, said

    go = scenario.comment("/go", by="bob")
    scenario.note("**Plan approved.**", after=go)
    third = scenario.turn(3)
    job = scenario.stack.cluster.job(scenario.conversation, 3)
    assert job is not None and job["metadata"]["name"].endswith("-engineer-l1-t3")
    assert third["outcome"] == "reported-done"
    assert _steps(scenario.status()["plan"]) == _steps(first["plan"])


def test_s22_a_long_plan_is_shown_whole(scenario: Scenario) -> None:
    """S22: a plan longer than the bound on an agent's text -- a summary of 4000
    characters, two objectives near 2000 -- shows every step, once, in the planner's comment:
    the operator draws it from the plan the runner reported, and the runner leaves it out of
    its own text. ``/go`` then runs both steps."""
    filler = "o" * 1700
    scenario.open("S22 a long plan", [plan(step("engineer", f"First, {filler} END-01.", [done()]),
                                           step("scribe", f"Then, {filler} END-02.", [done()]),
                                           summary="S" * 4000)])
    first = scenario.turn(1)
    assert first["outcome"] == "plan-written"
    said = str(_note(scenario, first["commentId"])["body"])
    assert "(truncated)" not in said, said[-400:]
    assert [said.count("END-01"), said.count("END-02"), said.count("**Plan**")] == [1, 1, 1]

    go = scenario.comment("/go", by="bob")
    scenario.note("**Plan approved.**", after=go)
    # The suite's workspaces advance automatically: the second step replaces the first as the
    # last turn, so the first is found by its signed comment.
    assert scenario.turn(3)["outcome"] == "reported-done"
    ran = scenario.passed_turn(2)["step"]
    assert (ran.get("role"), ran.get("state")) == ("engineer", "done"), ran


def test_s38_a_plan_told_in_words_alone_is_none_and_the_issue_says_so(scenario: Scenario) -> None:
    """S38: the planner tells its plan in the summary and leaves out the steps. Claude Code
    holds the answer to the plan's contract, so the planner is asked for them in the same turn.
    It gives an empty list first: then there is no plan, however its text reads, and the comment
    says so and that a comment goes to the planner. Asked again by a person, it leaves them out
    once more, is asked again, and gives them: that plan waits for approval. Each turn costs
    less than a cent, and its comment says how much."""
    told = "Two steps. (1) engineer, level 1: write the notes. (2) reviewer, level 1: look."
    in_words = {"result": {"summary": told}}
    scenario.open("S38 a plan in words", [in_words, questions(told)])
    first = scenario.turn(1)
    said = str(_note(scenario, first["commentId"])["body"])
    assert first["outcome"] == "questions-asked"
    assert (f"{told}\n\n**There is no plan yet**, so there is nothing to approve or start.\n\n"
            "A comment from a member or above sends it to the planner.") in said, said
    assert scenario.status()["state"] == "no-plan"
    with scenario.logged():
        answered = [r for r in scenario.stack.model.requests(scenario.title)
                    if r.get("status") == 200]
        assert len(answered) == 2, "the planner was not asked again in the same turn"
    # Each answer costs the mocked model's default, 0.0001 USD.
    assert "_Spend this turn: ~0.00020 USD_" in said, said

    scenario.ask("Plan it as those two steps.", [
        in_words, plan(step("engineer", "Write the notes.", [done()]),
                       step("reviewer", "Look.", [done()]))])
    second = scenario.turn(2)
    said = str(_note(scenario, second["commentId"])["body"])
    assert second["outcome"] == "plan-written"
    assert [role for role, _, _ in _steps(second["plan"])] == ["engineer", "reviewer"]
    assert "**Plan**" in said and "There is no" not in said, said
    assert scenario.status()["state"] == "plan-proposed"
