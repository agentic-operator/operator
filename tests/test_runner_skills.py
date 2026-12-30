"""A turn installs its workspace's skills before the agent, or its agent does not run.

These drive the real ``run_turn`` (``_turn``, tests/test_step_report.py) against real git
remotes (``seed``, tests/test_skills.py): the seam from the AgentSkills in the turn's input,
through the volume, to the options the SDK receives and to what the conversation and the issue
are told.
"""


from __future__ import annotations

import logging

import pytest

from skill_repos import SKILL, SKILL_MD, _commit, seed
from test_step_report import _turn, given, run_given

DONE = {"outcome": "done", "summary": "built it"}


LOG_LINE = "a skill could not be installed; the agent does not run"


def test_a_turn_hands_its_agent_the_workspaces_skills_beside_the_roles_own_plugins(
    monkeypatch, tmp_path
):
    """A role's own plugins are its admin's; the workspace's skills are added, never swapped in."""
    remote = seed(tmp_path, {"v1": {SKILL_MD: SKILL}})

    seen = _turn(monkeypatch, DONE, workdir=str(tmp_path),
                 agent_options={"plugins": [{"type": "local", "path": "/opt/own"}]},
                 skills={"superpowers": {"repository": str(remote), "version": "v1"}})

    plugin = tmp_path / "skills" / "superpowers" / "plugin"
    assert seen["options"].plugins == [
        {"type": "local", "path": "/opt/own"},
        {"type": "local", "path": str(plugin)},
    ]
    assert (plugin / SKILL_MD).read_text() == SKILL
    assert seen["written"]["lastTurn"]["skills"] == [
        {"name": "superpowers", "version": "v1", "commit": _commit(remote, "v1")}]


def test_the_planner_gets_the_skills_too(monkeypatch, tmp_path):
    """Every role of the workspace sees every skill it lists -- the planner included."""
    remote = seed(tmp_path, {"v1": {SKILL_MD: SKILL}})

    seen = _turn(monkeypatch, {"summary": "what is the deadline?", "steps": []}, role="triage",
                 status={"phase": "Running", "turn": 1}, workdir=str(tmp_path),
                 skills={"superpowers": {"repository": str(remote), "version": "v1"}})

    plugin = tmp_path / "skills" / "superpowers" / "plugin"
    assert {"type": "local", "path": str(plugin)} in seen["options"].plugins


@pytest.mark.parametrize("reachable", [False, True], ids=["no-such-agentskill", "unfetchable"])
def test_a_skill_that_cannot_be_installed_stops_the_turn_before_the_agent(
    monkeypatch, tmp_path, caplog, reachable
):
    """Running without the skills its workspace lists would be a different agent from the one
    configured, and nobody would know. So it does not run: the issue says why, the runner logs
    it, and nothing is spent."""
    spec = {"repository": str(tmp_path / "nowhere.git"), "version": "v1"} if reachable else None

    with caplog.at_level(logging.ERROR):
        seen = _turn(monkeypatch, DONE, workdir=str(tmp_path), skills={"superpowers": spec})

    assert "options" not in seen, "the agent ran without the skills its workspace lists"
    report = seen["written"]["lastTurn"]
    assert report["outcome"] == "turn-errored"
    assert "`superpowers`" in report["detail"]
    assert report["spend"]["amount"] == 0.0
    assert "The agent did not run" in seen["comment"], "the issue must hear why"
    [record] = [r for r in caplog.records if r.getMessage() == LOG_LINE]
    assert record.context["skill"] == "superpowers"


def test_an_agentskill_the_operator_could_not_read_stops_the_turn_with_why(
    monkeypatch, tmp_path
):
    """The operator reads the AgentSkills as it starts the turn; one the API would not serve is
    reported by the turn as it always was, with the API's error."""
    from agentic_operator.models.turn import SkillSource

    turn = given(workdir=str(tmp_path)).model_copy(update={"skills": [
        SkillSource(name="superpowers", unavailable="unreadable", error="500 Internal")]})
    seen = run_given(monkeypatch, turn.model_dump_json(by_alias=True), DONE)

    assert "options" not in seen, "the agent ran without the skills its workspace lists"
    assert "500 Internal" in seen["written"]["lastTurn"]["detail"]
    assert "The agent did not run" in seen["comment"]


def test_a_failed_skill_never_puts_credentials_on_the_issue(monkeypatch, tmp_path, caplog):
    with caplog.at_level(logging.ERROR):
        seen = _turn(monkeypatch, DONE, workdir=str(tmp_path), skills={"superpowers": {
            "repository": "https://user:secret@127.0.0.1:9/x.git", "version": "v1"}})

    report = seen["written"]["lastTurn"]
    assert report["outcome"] == "turn-errored"
    assert "secret" not in seen["comment"]
    assert "secret" not in report["detail"]
    assert not [r for r in caplog.records if "secret" in str(getattr(r, "context", ""))]


def test_a_workspace_without_skills_leaves_the_agent_as_it_was(monkeypatch, tmp_path):
    seen = _turn(monkeypatch, DONE, workdir=str(tmp_path))

    assert seen["options"].plugins == []
    assert seen["written"]["lastTurn"]["skills"] == []
    assert not (tmp_path / "skills").exists()
