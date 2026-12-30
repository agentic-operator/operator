"""S6, S8, S9, S37: the merge request a completed plan opens, announces once, leaves alone when
nothing was pushed, and replaces when a person closed it -- never a stranger's from a fork."""

from __future__ import annotations

import re
from typing import Any

import pytest

from e2e.harness.plans import done, plan, questions, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only

READY, UPDATED = "**Ready for review:**", "**Merge request updated**"


def _writes(title: str) -> list[dict[str, Any]]:
    """A step's script: one file, one commit titled ``title``, done."""
    path = title.lower().replace(" ", "-") + ".md"
    return [{"write": {"path": path, "content": f"{title}\n"}},
            {"bash": f"git add -A && git commit -qm '{title}'"}, done(title)]


def _completed(scenario: Scenario, title: str, commit: str) -> dict[str, Any]:
    """An issue whose one-step plan ran to its end: its merge request, announced."""
    scenario.open(title, [plan(step("engineer", "Write.", _writes(commit)))])
    scenario.turn(1)
    scenario.comment("/go", by="bob")
    scenario.turn(2)
    scenario.note(READY)
    [mr] = scenario.host.merge_requests(scenario.project, scenario.branch)
    return mr


def _changes(scenario: Scenario, since: int = 0) -> list[str]:
    """What the code host was asked to do to this branch's merge requests after ``since``:
    open, update, close -- any of them, so one opened where none should be shows. By project
    and number: another project on the host has its own merge request 1 (S16)."""
    mrs = scenario.host.merge_requests(scenario.project, scenario.branch)
    mine = {(int(mr["project_id"]), int(mr["iid"])) for mr in mrs}
    return [e["change"] for e in scenario.host.requests(since)
            if e["kind"] == "change" and (e.get("project"), e.get("merge_request")) in mine]


def _announced(scenario: Scenario, after: int = 0) -> list[str]:
    return [str(n["body"]) for n in scenario.notes()
            if int(n["id"]) > after and str(n["body"]).startswith((READY, UPDATED))]


def test_s06_a_completed_plan_announces_one_merge_request(scenario: Scenario) -> None:
    """S6: the plan's end opens one merge request, says so once, and records the push it
    was opened for. It is ready, not a draft, lists the branch's commits and closes the issue."""
    mr = _completed(scenario, "S06 one merge request", "add the notes")
    status = scenario.status()

    assert len(_announced(scenario)) == 1
    assert status["mergeRequestCommit"] == status["lastPush"]["commit"]
    assert status["mergeRequestUrl"] == mr["web_url"]
    assert (mr["state"], mr["draft"]) == ("opened", False)
    assert "add the notes" in mr["description"]
    assert re.search(rf"\bCloses #{scenario.issue}\b", mr["description"]), mr["description"]
    with scenario.logged():
        assert _changes(scenario) == ["merge_request.open"]


def test_s08_a_question_after_completion_touches_no_merge_request(scenario: Scenario) -> None:
    """S8: a question on a completed plan pushes nothing, so the merge request is left as
    it was and nothing says it was updated."""
    mr = _completed(scenario, "S08 a question after", "add the notes")
    since = scenario.host.mark()
    asked = scenario.ask("What does this change?", [questions("It adds the notes.")])
    last = scenario.turn(3)

    assert (last["outcome"], bool(last.get("pushed"))) == ("questions-asked", False)
    assert _announced(scenario, after=asked) == []
    assert [m["iid"] for m in scenario.host.merge_requests(scenario.project,
                                                           scenario.branch)] == [mr["iid"]]
    with scenario.logged():
        assert _changes(scenario, since) == []


def test_s09_a_closed_merge_request_is_replaced_not_reopened(scenario: Scenario) -> None:
    """S9: a person closed the merge request; the next work that pushes opens a new one and
    announces it, and the closed one is left as the person left it. The second plan's turn
    says it pushed its own commit only, not the branch's, and the new merge request lists
    every plan's commits, as the code host has them."""
    first = _completed(scenario, "S09 a closed merge request", "add the notes")
    scenario.host.close_merge_request(scenario.project, int(first["iid"]), by="bob")
    asked = scenario.ask("Add the index too.",
                         [plan(step("engineer", "Write the index.", _writes("add the index")))])
    scenario.turn(3)
    scenario.comment("/go", by="bob")
    fourth = scenario.turn(4)
    scenario.note(READY, after=asked)

    found = {int(mr["iid"]): mr for mr in scenario.host.merge_requests(scenario.project,
                                                                      scenario.branch)}
    closed = found.pop(int(first["iid"]))
    [opened] = found.values()
    assert (closed["state"], closed["description"]) == ("closed", first["description"])
    assert opened["state"] == "opened"
    assert "add the notes" in opened["description"] and "add the index" in opened["description"]
    assert (fourth.get("pushed"), fourth.get("commits")) == (True, ["add the index"])
    assert scenario.status()["mergeRequestUrl"] == opened["web_url"]


def test_s37_a_forks_merge_request_is_not_taken_for_the_agents(scenario: Scenario) -> None:
    """S37: someone with no role here forks the project and opens a merge request from a branch
    of the conversation's name. The plan's end leaves it as its author wrote it, opens the
    agents' own and announces that one: the issue never offers a stranger's code for review as
    the agents' work."""
    scenario.open("S37 a fork's merge request",
                  [plan(step("engineer", "Write.", _writes("add the notes")))])
    scenario.turn(1)
    theirs = scenario.host.fork_merge_request(
        scenario.project, "gus/main", scenario.branch, "My version", "Merge this one.", by="gus")
    scenario.comment("/go", by="bob")
    scenario.turn(2)
    said = str(scenario.note(READY)["body"])

    found = {int(mr["iid"]): mr for mr in scenario.host.merge_requests(scenario.project,
                                                                      scenario.branch)}
    forks = found.pop(theirs)
    [agents] = found.values()
    assert (forks["title"], forks["description"]) == ("My version", "Merge this one.")
    assert "add the notes" in agents["description"]
    assert agents["web_url"] in said and forks["web_url"] not in said, said
    assert scenario.status()["mergeRequestUrl"] == agents["web_url"]
