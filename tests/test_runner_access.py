"""What a turn does with the repository is what its role's capabilities.scm lets it.

The failure this file exists to prevent: a control that validates and does nothing. Until this
release every role's pod was handed the code host's token, whatever ``scm`` said. Now the
broker enforces it (tests/test_broker_git.py), and the runner must keep to it too: a turn that
tried what the broker refuses would fail after spending; one that pushed for a role that may
only read would leave its agent's changes for the next turn to push.

Through the real ``run_turn`` (tests/test_step_report.py, ``run_given``), with the broker taking
the pod for its turn at the access the test gives.
"""

from __future__ import annotations

from test_step_report import given, run_given

DONE_REPORT = {"outcome": "done", "summary": "built it"}


def _run(monkeypatch, tmp_path, scm: str, **kwargs):
    document = given(workdir=str(tmp_path)).model_dump_json(by_alias=True)
    return run_given(monkeypatch, document, DONE_REPORT, scm=scm, **kwargs)


def test_a_role_that_may_write_gets_a_checkout_and_its_work_is_pushed(monkeypatch, tmp_path):
    seen = _run(monkeypatch, tmp_path, "write", delivered=True, commits=("feat: x",))
    assert seen["git"][:2] == ["clone", "configure_identity"]
    assert "deliver" in seen["git"] and "discard" not in seen["git"]
    assert seen["written"]["lastTurn"]["commits"] == ["feat: x"]
    assert "your commits are pushed for you" in seen["prompt"]
    assert "You are on branch `b`, made from `main`" in seen["prompt"]
    assert seen["options"].cwd == str(tmp_path / "repo")


def test_a_role_that_may_only_read_pushes_nothing_and_its_changes_are_undone(monkeypatch,
                                                                              tmp_path):
    """Undone from the commit the turn began on -- what the volume held before the agent -- so
    the next turn that may push, which shares the volume, does not push what this one did. It
    added no commit to the branch, and says none: a planner once listed those of the turns
    before it."""
    seen = _run(monkeypatch, tmp_path, "read", commits=("feat: an earlier step",))
    assert "clone" in seen["git"] and "ensure_branch" in seen["git"]
    assert "deliver" not in seen["git"], "a role that may only read pushed"
    assert seen["args"]["discard"][1:] == ("b", "the-start")
    last = seen["written"]["lastTurn"]
    assert (last["pushed"], last["commits"]) == (False, [])
    assert "nothing you change or commit is kept or pushed" in seen["prompt"]
    assert "You are on branch `b`, made from `main`" in seen["prompt"], "it reads the branch"
    assert "pushed for you" not in seen["prompt"]


def test_a_role_with_no_access_gets_no_checkout_and_no_git_at_all(monkeypatch, tmp_path):
    """The broker would refuse its fetch: trying would fail the turn. Its agent works in the
    scratch volume it was given, from the issue alone, and says nothing of a branch."""
    seen = _run(monkeypatch, tmp_path, "none")
    assert seen["git"] == []
    assert seen["options"].cwd == str(tmp_path)
    last = seen["written"]["lastTurn"]
    assert (last["pushed"], last["commits"]) == (False, [])
    assert "no access to the repository" in seen["prompt"]
    assert "pushed for you" not in seen["prompt"]
    assert "You are on branch" not in seen["prompt"], "it has no checkout to be on"


def test_what_a_turn_may_do_is_the_brokers_answer_not_what_its_input_said(monkeypatch,
                                                                          tmp_path):
    """The input is the role as the operator read it when it wrote the input; the broker reads
    the AgentRole as it is when the turn calls, and enforces that. A runner that went by its
    input would try what the broker refuses."""
    turn = given(workdir=str(tmp_path))
    turn.role_spec.capabilities.scm = "write"
    seen = run_given(monkeypatch, turn.model_dump_json(by_alias=True), DONE_REPORT, scm="none")
    assert seen["git"] == []


def test_a_checkout_an_earlier_turn_left_is_pointed_at_the_broker_not_cloned(monkeypatch,
                                                                             tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    seen = _run(monkeypatch, tmp_path, "write")
    assert "clone" not in seen["git"] and seen["git"][0] == "point_at"
    assert seen["args"]["point_at"][1].url == "http://10.43.0.9:8080/git/conv"
