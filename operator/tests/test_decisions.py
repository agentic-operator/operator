"""What the operator does with the policy's answers, through its real handlers.

Each test is a moment in a conversation's life, driven the way the cluster drives it -- a
creation, a comment, a label, a Job ending -- against the real policy in a real OPA, and read
back from what the operator wrote, started and said (tests/world.py). The decisions are the
default flow's; what is tested here is that they are asked, carried out, and recorded.
"""


from __future__ import annotations

import copy
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import kopf
import pytest
import yaml

from agentic_operator.common import attribution
from agentic_operator.models.events import Comment
from agentic_operator.operator import decide
from agentic_operator.operator import main as op
from agentic_operator.policy.opa import Opa
from conftest import POLICY, put_flow
from world import (
    APPROVER,
    MEMBER,
    OPERATOR_ID,
    REPORTER,
    Tracker,
    World,
    build,
    plan,
    plan_posted,
    workspace,
)


def at(state: str, *steps: str, turn: int = 1, approved: str | None = None,
       running: bool = False) -> dict[str, Any]:
    """A conversation's status in ``state``, as the operator would have left it."""
    status: dict[str, Any] = {
        "state": state, "phase": "Running" if running else "AwaitingHuman", "turn": turn,
        "plan": plan(*steps),
    }
    if approved:
        status["planApprovedBy"] = approved
    return status


def ungated() -> dict[str, Any]:
    ws = workspace()
    ws["triage"] = {"roleName": "lead"}
    return ws


def test_a_new_work_item_starts_the_planner(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created(by=MEMBER)
    assert (w.state, w.status.phase, w.status.turn) == ("planning", "Running", 1)
    given = w.input()
    assert given.role == "lead" and given.turn == 1
    assert given.step is None, "the planner works on no step"
    assert w.status.last_transition.name == "start-planning"
    assert w.status.last_transition.policy == engine.revision


def test_a_request_the_asker_may_not_make_is_refused_and_changes_nothing(monkeypatch, engine):
    w = build(monkeypatch, engine, triggered_by=REPORTER)
    w.created(by=REPORTER)
    assert not w.jobs and w.status.turn == 0
    assert w.status.waiting_for.reason == "InsufficientRole"
    assert [c for c in w.status.conditions if c.type == "TriggerNotAuthorized"]
    # ...and the next request from someone who may, starts it.
    w.says("please plan this", by=MEMBER)
    assert w.state == "planning" and len(w.jobs) == 1
    assert not [c for c in w.status.conditions if c.type == "TriggerNotAuthorized"]


@pytest.mark.parametrize("required, started", [(False, True), (True, False)])
def test_a_label_nobody_can_be_credited_with(monkeypatch, engine, required, started):
    ws = workspace()
    ws["tracker"]["gitlab"]["requireAttributedTrigger"] = required
    w = build(monkeypatch, engine, ws=ws, triggered_by=None)
    w.created(by=None)
    assert bool(w.jobs) is started
    if not started:
        assert w.status.waiting_for.reason == "UnattributedTrigger"


def test_a_role_the_tracker_will_not_tell_is_refused_and_says_so(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.lookup_fails.add(MEMBER)
    w.created(by=MEMBER)
    assert not w.jobs
    assert w.status.waiting_for.reason == "RoleLookupFailed"
    assert "could not be checked" in w.said[0]


def test_a_written_plan_waits_for_a_person(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created()
    w.turn_ends("plan-written", plan=plan("pending", "pending"))
    assert w.state == "plan-proposed"
    assert [s.state for s in w.status.plan] == ["pending", "pending"]
    assert w.status.waiting_for.reason == "PlanProposed"
    assert w.status.spend.input_tokens == 10, "the turn's report is folded in"
    assert len(w.jobs) == 1, "a plan is started by a person, never by itself"


def test_a_planner_that_asked_questions_waits_for_answers(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created()
    w.turn_ends("questions-asked")
    assert w.state == "no-plan"
    assert w.status.waiting_for.reason == "AwaitingClarification"
    w.says("the deadline is friday")
    assert w.state == "planning" and len(w.jobs) == 2


def test_a_rewritten_plan_does_not_inherit_the_old_approval(monkeypatch, engine):
    w = build(monkeypatch, engine, status=at("planning", "done", "done", approved=APPROVER,
                                             running=True))
    w.running("conv-lead-l1-t1")
    w.turn_ends("plan-written", plan=plan("pending"))
    assert w.status.plan_approved_by is None


@pytest.mark.parametrize("advance, state, started", [
    ("onComment", "plan-approved", False), ("automatic", "step-running", True)])
def test_an_approvers_go_approves_the_plan(monkeypatch, engine, advance, state, started):
    w = build(monkeypatch, engine, status=at("plan-proposed", "pending", "pending"),
              advance=advance)
    plan_posted(w)
    w.says("/go", by=APPROVER)
    assert w.state == state
    assert w.status.plan_approved_by == APPROVER
    assert "**Plan approved.**" in w.said[0]
    assert bool(w.jobs) is started
    if started:
        assert w.input().step == 0
        assert "first step is starting" in w.said[0]
    else:
        assert "starts" in w.said[0], "what comes next is said, from the flow"


def test_a_go_from_below_approver_is_refused_and_the_plan_stands(monkeypatch, engine):
    w = build(monkeypatch, engine, status=at("plan-proposed", "pending"))
    plan_posted(w)
    w.says("/go", by=MEMBER)
    assert w.state == "plan-proposed" and w.status.plan_approved_by is None
    assert w.status.waiting_for.reason == "ApprovalRefused"
    assert "does not allow approving a plan" in w.said[0]


def test_any_other_comment_on_a_gated_plan_sends_it_back_to_the_planner(monkeypatch, engine):
    w = build(monkeypatch, engine, status=at("plan-proposed", "pending"))
    plan_posted(w)
    w.says("can we add a reviewer?")
    assert w.state == "planning" and w.input().role == "lead"


def test_without_a_gate_a_comment_starts_the_plan(monkeypatch, engine):
    w = build(monkeypatch, engine, ws=ungated(), status=at("plan-proposed", "pending"))
    plan_posted(w)
    w.says("go ahead")
    assert w.state == "step-running" and w.input().step == 0


def test_an_approval_that_cannot_be_announced_is_not_recorded(monkeypatch, engine):
    """Announced, then recorded: recorded first and the comment lost, a later comment would
    read the same /go as a new approval and start the plan."""
    w = build(monkeypatch, engine, status=at("plan-proposed", "pending"))
    plan_posted(w)
    w.comments_fail = True
    with pytest.raises(kopf.TemporaryError):
        w.says("/go", by=APPROVER)
    assert w.status.plan_approved_by is None and w.state == "plan-proposed"
    w.comments_fail = False
    op.on_conversation_poke(name="conv", namespace="ns",
                            annotations={"agentic-operator.github.io/poke": "comment:x"})
    assert w.status.plan_approved_by == APPROVER


def step_running(monkeypatch: Any, engine: Any, *steps: str, advance: str = "onComment",
                 **kw: Any) -> World:
    status = at("step-running", *steps, turn=2, approved=APPROVER, running=True)
    w = build(monkeypatch, engine, status=status, advance=advance, **kw)
    w.running("conv-engineer-l1-t2")
    return w


def test_a_finished_step_waits_for_a_comment_under_on_comment(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running", "pending")
    w.turn_ends("reported-done")
    assert w.state == "step-done"
    assert [s.state for s in w.status.plan] == ["done", "pending"]
    assert w.status.waiting_for.reason == "TurnComplete"
    assert "starts the next step" in (w.status.message or ""), "what moves it on, from the flow"
    w.says("next please")
    assert w.state == "step-running" and w.input().step == 1


def test_a_finished_step_starts_the_next_by_itself_under_automatic(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running", "pending", advance="automatic")
    w.turn_ends("reported-done")
    assert w.state == "step-running"
    assert [s.state for s in w.status.plan] == ["done", "running"]
    assert w.input().step == 1 and w.status.turn == 3


def test_an_automatic_step_is_refused_when_its_approver_no_longer_may(monkeypatch, engine):
    """A status derived from another object must follow it when it changes: the approver was
    demoted after approving, and the plan does not move on by itself on their authority."""
    w = step_running(monkeypatch, engine, "running", "pending", advance="automatic")
    w.tracker_roles[APPROVER] = "reporter"
    w.turn_ends("reported-done")
    assert w.state == "step-done" and len(w.jobs) == 1
    assert w.status.waiting_for.reason == "InsufficientRole"


def test_an_automatic_step_with_nobody_who_approved_waits(monkeypatch, engine):
    """The gate was turned on after the plan started: nobody approved it to rest on."""
    status = at("step-running", "running", "pending", turn=2, running=True)
    w = build(monkeypatch, engine, status=status, advance="automatic")
    w.running("conv-engineer-l1-t2")
    w.turn_ends("reported-done")
    assert w.state == "step-done"
    assert w.status.waiting_for.reason == "ApproverMissing"


@pytest.mark.parametrize("outcome, reason", [
    ("reported-blocked", "StepBlocked"), ("reported-nothing", "StepOutcomeUnknown"),
    ("turn-cap-reached", "TurnCapReached"), ("budget-exhausted", "BudgetExhausted")])
def test_a_step_that_stopped_short_is_resumed_not_skipped(monkeypatch, engine, outcome, reason):
    w = step_running(monkeypatch, engine, "running", "pending", advance="automatic")
    w.turn_ends(outcome)
    assert w.state == "step-unfinished" and w.status.waiting_for.reason == reason
    assert len(w.jobs) == 1, "nothing resumes a step by itself"
    w.says("here is what you needed")
    assert w.state == "step-running" and w.input().step == 0


def test_after_the_last_step_a_comment_goes_to_the_planner(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "done", "running")
    w.turn_ends("reported-done")
    assert w.state == "plan-complete"
    w.says("QA found two issues")
    assert w.state == "planning" and w.input().role == "lead"


def on_branch(monkeypatch: Any, engine: Any, *steps: str) -> World:
    """A step at work on a branch earlier steps pushed, the code host's token its own secret."""
    ws = workspace()
    ws["scm"]["gitlab"]["tokenSecretRef"] = {"name": "push", "key": "k"}
    status = at("step-running", *steps, turn=3, approved=APPROVER, running=True)
    status["branch"] = "agentic/issue-7"
    w = build(monkeypatch, engine, ws=ws, status=status)
    w.secrets[("push", "k")] = "the-push-token"
    w.running("conv-engineer-l1-t3")
    return w


WORK = ["feat(actuator): expose prometheus metrics", "test: verify /actuator/prometheus"]


def test_a_completed_plan_opens_its_merge_request(monkeypatch, engine):
    """The end of the cycle: every step done, the work goes up for a person to review. The
    operator opens it, with the workspace's SCM token -- never the agent, whose pod is where no
    credential belongs (docs/DESIGN.md#threat-model). Merging it stays a person's."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.pushes("c" * 40)
    w.turn_ends("reported-done")
    assert w.state == "plan-complete"
    [mr] = w.merge_requests
    assert (mr["source"], mr["target"], mr["closes"], mr["token"]) == (
        "agentic/issue-7", "main", "7", "the-push-token")
    assert "Expose Prometheus metrics" in mr["title"]
    assert WORK[0] in mr["body"] and WORK[1] in mr["body"]
    assert w.asked_for_commits == [("agentic/issue-7", "main", "the-push-token")]
    assert w.status.merge_request_url == "https://gitlab.example/g/p/-/merge_requests/1"
    assert w.status.merge_request_commit == "c" * 40


def test_the_merge_request_describes_the_branch_the_code_host_holds(monkeypatch, engine):
    """A merge request listed only its follow-up plan -- a one-rule fix -- while it held the
    whole feature from both plans. Every plan's commits, whoever pushed them, are the
    code host's branch: what the merge request shows."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = ["feat: first plan", "fix: second plan"]
    w.turn_ends("reported-done", commits=["fix: second plan"])
    [mr] = w.merge_requests
    assert "first plan" in mr["body"] and "second plan" in mr["body"]
    assert "step 1" not in mr["body"], "the description listed the plan that stands"


def test_a_commit_title_cannot_close_another_issue_through_the_description(monkeypatch,
                                                                         engine):
    """The titles are agents' words. A code host reads closing patterns in a description, but
    not inside a code block: a commit titled "Closes #42" must not close issue 42 on merge."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = ["Closes #42", "``` break out"]
    w.turn_ends("reported-done")
    [mr] = w.merge_requests
    fence_open = mr["body"].index("```")
    fence_close = mr["body"].index("```", fence_open + 3)
    assert fence_open < mr["body"].index("Closes #42") < fence_close
    assert mr["body"].count("```") == 2, "a title broke out of the fence"


def test_a_completed_plan_says_on_the_issue_where_its_merge_request_is(monkeypatch, engine):
    """The merge request opened, and the issue -- where the person who asked is reading --
    said nothing: its link was only in the status."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.turn_ends("reported-done")
    [said] = w.announced
    assert "Ready for review" in said
    assert "https://gitlab.example/g/p/-/merge_requests/1" in said and "agentic/issue-7" in said
    assert "closes this issue" in said
    assert "Feedback goes on this issue" in said, "comments on the MR reach no agent (#24)"
    assert "sends it to the planner" in said, "what a person can do from here, from the flow"


def test_a_plan_whose_last_step_only_read_still_opens_the_merge_request(monkeypatch, engine):
    """A security review as the last step pushes nothing, and the branch it reviewed still has
    the plan's work: what decides is the code host's branch, not the last turn's push."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.pushes("c" * 40, turn=2)  # the engineer's, a turn before this one
    w.turn_ends("reported-done")
    assert w.state == "plan-complete" and len(w.merge_requests) == 1
    assert "Ready for review" in w.announced[0]


def _announced(w: World, commit: str | None) -> None:
    """The issue was told of the merge request when the branch was at ``commit``."""
    w.conversation["status"]["mergeRequestUrl"] = "https://gitlab.example/g/p/-/merge_requests/1"
    if commit:
        w.conversation["status"]["mergeRequestCommit"] = commit
    w.merge_request_open = True


def test_a_follow_up_whose_push_moved_the_branch_says_the_merge_request_was_updated(
        monkeypatch, engine):
    """One merge request per issue: a follow-up plan's work lands in it."""
    w = on_branch(monkeypatch, engine, "done", "running")
    _announced(w, "a" * 40)
    w.branch_commits = list(WORK)
    w.pushes("b" * 40)
    w.turn_ends("reported-done")
    [said] = w.announced
    assert "Merge request updated" in said and "Ready for review" not in said
    assert len(w.merge_requests) == 1, "the description was not brought up to date"
    assert w.status.merge_request_commit == "b" * 40


def test_a_follow_up_that_pushed_nothing_says_nothing_of_the_merge_request(monkeypatch, engine,
                                                                          caplog):
    """The planner, which may only read, answered a question on a finished plan, and the
    operator posted "Merge request updated" -- the branch and the merge request had not moved.
    Nothing is said, nothing is sent to the code host, and the log says why."""
    w = on_branch(monkeypatch, engine, "done", "running")
    _announced(w, "a" * 40)
    w.pushes("a" * 40, turn=2)
    w.turn_ends("reported-done")
    assert w.state == "plan-complete"
    assert not w.announced and not w.merge_requests and not w.asked_for_commits
    assert any(r.getMessage() == "merge request unchanged" for r in caplog.records)


def test_a_merge_request_announced_before_pushes_were_recorded_is_left_alone(monkeypatch,
                                                                            engine):
    """A conversation that completed before this release has a merge request and no record of
    the push it showed: until a turn pushes again, nothing has moved."""
    w = on_branch(monkeypatch, engine, "done", "running")
    _announced(w, None)
    w.turn_ends("reported-done")
    assert not w.announced and not w.merge_requests


def test_a_merge_request_a_person_closed_is_opened_anew_and_said_ready(monkeypatch, engine):
    """Closed without merging, and the work went on: the code host opens another, which is new
    to whoever reads the issue -- not an update of the one they saw closed."""
    w = on_branch(monkeypatch, engine, "done", "running")
    _announced(w, "a" * 40)
    w.merge_request_open = False
    w.merge_request_url = "https://gitlab.example/g/p/-/merge_requests/2"
    w.branch_commits = list(WORK)
    w.pushes("b" * 40)
    w.turn_ends("reported-done")
    [said] = w.announced
    assert "Ready for review" in said and "merge_requests/2" in said
    assert w.status.merge_request_url == "https://gitlab.example/g/p/-/merge_requests/2"


def test_the_log_says_whether_the_merge_request_was_opened_or_updated(monkeypatch, engine,
                                                                       caplog):
    """It said "merge request opened" for both."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.turn_ends("reported-done")
    assert any(r.getMessage() == "merge request opened" for r in caplog.records)

    caplog.clear()
    w2 = on_branch(monkeypatch, engine, "done", "running")
    _announced(w2, "a" * 40)
    w2.branch_commits = list(WORK)
    w2.pushes("b" * 40)
    w2.turn_ends("reported-done")
    assert any(r.getMessage() == "merge request updated" for r in caplog.records)
    assert not any(r.getMessage() == "merge request opened" for r in caplog.records)


def test_a_comment_the_tracker_refused_is_said_on_the_next_wake(monkeypatch, engine):
    """Said, then recorded: a refused comment records nothing, and the timer that re-checks
    running conversations decides it again -- opening the merge request again only updates it."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.comments_fail = True
    with pytest.raises(kopf.TemporaryError, match="comment"):
        w.turn_ends("reported-done")
    assert w.state == "step-running" and w.status.merge_request_url is None

    w.comments_fail = False
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    assert w.state == "plan-complete" and len(w.said) == 2, "the turn's comment, and this one"
    assert "Ready for review" in w.said[1]


def test_a_completed_plan_with_nothing_on_the_branch_opens_none(monkeypatch, engine):
    """A plan that changed nothing has nothing to review, and a merge request of a branch the
    code host does not have would fail on every wake."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.turn_ends("reported-done")
    assert w.state == "plan-complete" and not w.merge_requests and not w.announced
    assert w.status.merge_request_url is None


def test_a_step_with_another_to_follow_opens_none(monkeypatch, engine):
    """Work in progress is not up for review yet."""
    w = on_branch(monkeypatch, engine, "running", "pending")
    w.branch_commits = list(WORK)
    w.pushes("c" * 40)
    w.turn_ends("reported-done")
    assert w.state == "step-done" and not w.merge_requests and not w.announced
    assert not w.asked_for_commits


def test_a_merge_request_the_code_host_refused_is_opened_on_the_next_wake(monkeypatch, engine):
    """Opened, then recorded: a refusal leaves the turn's end undecided, and the timer that
    re-checks running conversations decides it again."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.merge_requests_fail = True
    with pytest.raises(kopf.TemporaryError, match="merge request"):
        w.turn_ends("reported-done")
    assert w.state == "step-running" and w.status.merge_request_url is None

    w.merge_requests_fail = False
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    assert w.state == "plan-complete" and len(w.merge_requests) == 1
    assert w.status.merge_request_url


def test_a_planner_that_answered_on_a_finished_plan_announces_nothing(monkeypatch, engine):
    """All of it together: a comment on a finished plan, the planner's turn, a question back --
    and the plan complete again with the branch where it was."""
    w = on_branch(monkeypatch, engine, "done", "running")
    w.branch_commits = list(WORK)
    w.pushes("c" * 40)
    w.turn_ends("reported-done")
    assert w.state == "plan-complete" and len(w.announced) == 1

    w.says("could you also greet by first name?")
    assert w.state == "planning"
    w.turn_ends("questions-asked", comment="Which name field should it use?")
    assert w.state == "plan-complete"
    assert [s for s in w.said if "Merge request" in s or "Ready for review" in s] == [
        w.announced[0]]
    assert len(w.merge_requests) == 1


def test_a_runner_that_died_without_reporting_is_recorded(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.job_ends(failed=True)
    assert w.state == "failed" and w.status.phase == "Failed"
    [failed] = [c for c in w.status.conditions if c.type == "TurnFailed"]
    assert failed.reason == "RunnerLost" and "OOM" in (failed.message or "")
    assert ("Warning", "RunnerLost") in w.events
    assert w.status.plan[0].state == "failed"


def test_a_turn_that_errored_is_recorded_with_why(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.turn_ends("turn-errored", detail="RuntimeError: git auth failed")
    assert w.state == "failed" and w.status.message == "RuntimeError: git auth failed"


def _stop_notice(w: World) -> str:
    [notice] = [s for s in w.said if "The work stopped" in s]
    assert "Close and reopen the issue to start over" in notice
    return notice


def test_a_runner_killed_for_memory_says_so_on_the_issue_with_its_limit(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.pod_ended(terminated="OOMKilled", memory="1Gi")
    w.job_ends(failed=True)
    assert w.state == "failed"
    notice = _stop_notice(w)
    assert "ran out of memory" in notice and "1Gi" in notice
    assert "resources.limits.memory" in notice
    assert "OOM-killed (memory limit 1Gi)" in (w.status.message or ""), "the status says it too"


def test_a_runner_evicted_from_its_node_says_so(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.pod_ended(reason="Evicted")
    w.job_ends(failed=True)
    assert "evicted from its node" in _stop_notice(w)


def test_a_runner_on_a_node_that_went_away_reads_as_evicted(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.pod_ended(disrupted="DeletionByTaintManager")
    w.job_ends(failed=True)
    assert "evicted from its node" in _stop_notice(w)
    assert "DeletionByTaintManager" in (w.status.message or "")


def test_a_turn_whose_pod_is_gone_says_on_the_issue_what_kubernetes_recorded(monkeypatch,
                                                                              engine):
    """0.17.0: a runner whose pod was deleted at once -- nothing left to read -- stopped
    the work in a sentence naming no cause. The Job's Failed condition still holds one."""
    w = step_running(monkeypatch, engine, "running")
    w.job_ends(failed=True, message="Job has reached the specified backoff limit")
    notice = _stop_notice(w)
    assert "BackoffLimitExceeded" in notice
    assert "Job has reached the specified backoff limit" in notice


def test_a_runner_past_its_deadline_says_how_long_a_turn_may_take(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.job()["spec"] = {"activeDeadlineSeconds": 3600}
    w.job_ends(failed=True, reason="DeadlineExceeded")
    assert "ran past the 60 minutes a turn may take" in _stop_notice(w)


def test_a_runner_whose_pod_is_gone_names_no_cause_it_cannot_know(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.job_ends(failed=True)
    notice = _stop_notice(w)
    assert "failed before the turn reported" in notice and "memory" not in notice


def test_a_runner_that_errored_says_what_it_reported_fenced(monkeypatch, engine):
    """The report is the pod's word, and the agent shares the pod: fenced, no mention or link in
    it acts, and it cannot close the fence to speak in the operator's voice."""
    w = step_running(monkeypatch, engine, "running")
    w.turn_ends("turn-errored", detail="GitError: push failed @owner ``` see https://x.example")
    notice = _stop_notice(w)
    assert "reported an error" in notice
    fence = notice.index("```")
    assert fence < notice.index("GitError: push failed") < notice.index("```", fence + 3)
    assert notice.count("```") == 2, "the detail broke out of the fence"


def test_a_runners_error_is_shown_bounded(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.turn_ends("turn-errored", detail="E" * 5000)
    notice = _stop_notice(w)
    assert "E" * 1000 in notice and "E" * 1001 not in notice


def test_a_turn_ending_into_a_stopped_state_answers_no_one(monkeypatch, engine):
    """Only a person's act is answered: the decision the turn's end asks once the work has
    stopped is not one, even when a person's comment is the thread's latest by then."""
    w = step_running(monkeypatch, engine, "running")
    posting = Tracker.post_comment

    def and_a_person_comments_meanwhile(self, work_item_id, body):
        posted = posting(self, work_item_id, body)
        w.comments.append(Comment(id="p", author="u", author_id=MEMBER, body="still there?"))
        return posted

    monkeypatch.setattr(Tracker, "post_comment", and_a_person_comments_meanwhile)
    w.job_ends(failed=True)
    assert w.state == "failed"
    assert not [s for s in w.said if "This work has stopped" in s]


def test_a_stop_notice_the_tracker_refused_is_said_on_the_next_wake(monkeypatch, engine):
    """Said, then recorded, as every announcement: refused, the turn's end stays undecided and
    the timer that re-checks running conversations says it."""
    w = step_running(monkeypatch, engine, "running")
    w.comments_fail = True
    with pytest.raises(kopf.TemporaryError, match="comment"):
        w.job_ends(failed=True)
    assert w.state == "step-running"
    w.comments_fail = False
    op.recheck_running_conversation(name="conv", namespace="ns", status={"phase": "Running"})
    assert w.state == "failed"
    _stop_notice(w)


def test_a_turn_that_stopped_short_does_not_say_the_work_stopped(monkeypatch, engine):
    """Parked, not stopped: a comment resumes the step, and the turn's own comment says why."""
    w = step_running(monkeypatch, engine, "running")
    w.turn_ends("reported-blocked")
    assert w.state == "step-unfinished"
    assert not [s for s in w.said if "The work stopped" in s]


@contextmanager
def _a_broken_step_can_be_tried_again(opa_url: str) -> Iterator[None]:
    """A flow an organisation might write: a step that broke waits for a comment, and only a
    planner that broke stops the work."""
    flow = copy.deepcopy(DEFAULT)
    [broke] = [t for t in flow["transitions"] if t["name"] == "turn-broke"]
    broke["from"] = "planning"
    flow["transitions"].append({
        "name": "step-broke", "from": "step-running", "event": ["turn-errored", "runner-lost"],
        "to": "step-unfinished"})
    with _holding(opa_url, flow):
        yield


def test_a_broken_turn_that_stops_nothing_is_said_on_the_issue_too(monkeypatch, engine, opa_url):
    """Whoever asked for the step waits for its comment, and a runner that is gone wrote none:
    why, and what a person can do, from the flow."""
    w = step_running(monkeypatch, engine, "running")
    w.pod_ended(terminated="OOMKilled", memory="1Gi")
    with _a_broken_step_can_be_tried_again(opa_url):
        w.job_ends(failed=True)
    assert w.state == "step-unfinished"
    [said] = w.said
    assert "**The turn broke.**" in said
    assert "ran out of memory" in said and "1Gi" in said
    assert "A comment from a member or above resumes the step." in said
    assert "stopped" not in said


def test_a_runner_that_crashed_says_its_error_where_the_work_goes_on(monkeypatch, engine,
                                                                     opa_url):
    w = step_running(monkeypatch, engine, "running")
    with _a_broken_step_can_be_tried_again(opa_url):
        w.turn_ends("turn-errored", detail="OSError: disk full")
    [said] = w.said
    assert "**The turn broke.**" in said and "disk full" in said


def test_a_turn_that_reports_without_a_word_is_said_to_be_over(monkeypatch, engine):
    """No runner of this release leaves its comment out. The report is the pod's word though,
    which its agent shares, and the people waiting for the step must see that it ended."""
    w = step_running(monkeypatch, engine, "running", "pending")
    w.turn_ends("reported-done", comment=None)
    assert w.state == "step-done"
    [said] = w.said
    assert "**The turn is over.**" in said and "starts the next step" in said


def test_a_broken_turn_that_posted_its_own_comment_gets_no_second_one(monkeypatch, engine,
                                                                      opa_url):
    w = step_running(monkeypatch, engine, "running")
    with _a_broken_step_can_be_tried_again(opa_url):
        w.turn_ends("turn-errored", comment="**This turn stopped before its work was done:** x",
                    detail="error_during_execution")
    assert w.state == "step-unfinished"
    [said] = w.said
    assert "This turn stopped before its work was done" in said


def test_a_report_from_an_earlier_turn_is_not_this_turns(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.reports("reported-done")
    w.patch_cr_status("agentconversations", "ns", "conv", {"lastTurn": {
        **w.conversation["status"]["lastTurn"], "turn": 1}})
    w.job_ends()
    assert w.state == "failed", "no report for this turn: the runner is lost"


def test_a_job_still_running_decides_nothing(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    w.reports("reported-done")  # reported, but its pod has not exited
    op._check_turn("ns", "conv", source="timer")
    assert w.state == "step-running"


def signed(world: World, key: str) -> None:
    body = "**engineer (L1)**\n\ndone"
    marker = attribution.render(role="engineer", level=1, turn=1, body=body, key=key)
    world.comments.append(Comment(id="5", author="agentic", author_id=OPERATOR_ID,
                                  body=f"{body} -- edited\n\n{marker}"))
    world.secrets[("m", "k")] = key


def test_an_edited_thread_stops_the_work_before_any_move(monkeypatch, engine):
    ws = workspace()
    ws["secrets"]["markerSigningKeySecretRef"] = {"name": "m", "key": "k"}
    w = build(monkeypatch, engine, ws=ws, status=at("step-done", "done", "pending", turn=2))
    signed(w, "secret")
    w.says("next please")
    assert w.state == "failed" and not w.jobs
    [integrity] = [c for c in w.status.conditions if c.type == "CommentIntegrity"]
    assert integrity.reason == "SignatureMismatch"
    [halt] = w.said
    assert "integrity check failed" in halt and "close and reopen the issue" in halt


def test_a_runner_that_found_the_thread_edited_stops_the_work(monkeypatch, engine):
    """A runner older than v0.15.0-dev checked the thread itself and reported thread-edited;
    one finishing under this operator, as an upgrade lands, still stops the work."""
    w = step_running(monkeypatch, engine, "running")
    w.turn_ends("thread-edited", detail="1 comment(s) posted by this agent were edited")
    assert w.state == "failed"
    assert "integrity check failed" in w.announced[0]


def test_an_edited_thread_stops_a_step_that_would_start_by_itself(monkeypatch, engine):
    """The runner checked before its agent read the thread; the edit landed while it worked.
    Nobody acted -- the next step would start on the approver's authority -- and it must not
    start on a thread that is no longer the one they approved."""
    ws = workspace()
    ws["secrets"]["markerSigningKeySecretRef"] = {"name": "m", "key": "k"}
    w = step_running(monkeypatch, engine, "running", "pending", advance="automatic", ws=ws)
    signed(w, "secret")
    w.turn_ends("reported-done")
    assert w.state == "failed" and len(w.jobs) == 1, "the next step started on an edited thread"
    assert "integrity check failed" in w.announced[0]


def test_a_comment_while_a_turn_runs_changes_nothing(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running")
    before = w.conversation["metadata"]["resourceVersion"]
    w.says("are you done yet?")
    assert w.conversation["metadata"]["resourceVersion"] == before and not w.said


def test_a_comment_on_a_failed_conversation_changes_nothing_and_is_answered(monkeypatch,
                                                                            engine):
    """Someone sent the approval command after the work had stopped, and nothing answered.
    Nothing starts; the issue says why, and how to start over."""
    w = build(monkeypatch, engine, status={"state": "failed", "phase": "Failed", "turn": 2})
    before = copy.deepcopy(w.conversation["status"])
    w.says("/go")
    assert w.state == "failed" and not w.jobs
    assert w.conversation["status"] == before
    [said] = w.said
    assert "This work has stopped" in said and "Close and reopen the issue" in said


def test_a_label_applied_again_on_a_failed_conversation_is_answered_too(monkeypatch, engine):
    w = build(monkeypatch, engine, status={"state": "failed", "phase": "Failed", "turn": 2})
    w.relabels()
    assert [s for s in w.said if "This work has stopped" in s]


def test_the_operators_own_comment_on_a_failed_conversation_is_never_answered(monkeypatch,
                                                                              engine):
    """A workspace whose operatorAccountIdentifier is wrong has the receiver hand the operator
    its own comments as a person's. Answered, each answer would wake it again, without end: the
    token's own account says whose the comment is."""
    ws = workspace()
    ws["tracker"]["gitlab"]["operatorAccountIdentifier"] = "someone-else"
    w = build(monkeypatch, engine, ws=ws,
              status={"state": "failed", "phase": "Failed", "turn": 2})
    w.comments.append(Comment(id="1", author="agentic", author_id=OPERATOR_ID,
                              body="**This work has stopped**"))
    w.says("x", by=OPERATOR_ID)
    assert not w.said


def test_a_token_that_cannot_say_who_it_is_answers_no_comment(monkeypatch, engine):
    """Nothing then tells a person's comment from the operator's own: no answer is safer than
    one that may answer itself."""
    w = build(monkeypatch, engine, status={"state": "failed", "phase": "Failed", "turn": 2})
    monkeypatch.setattr(decide.Tracker, "self_id", lambda self: None)
    w.says("/go")
    assert not w.said


def test_an_answer_the_tracker_refuses_does_not_fail_the_wake(monkeypatch, engine, caplog):
    w = build(monkeypatch, engine, status={"state": "failed", "phase": "Failed", "turn": 2})
    w.comments_fail = True
    w.says("/go")
    assert any(r.getMessage() == "could not say on the issue that the work has stopped"
               for r in caplog.records)


def test_a_turn_that_ends_twice_moves_the_conversation_once(monkeypatch, engine):
    w = step_running(monkeypatch, engine, "running", "pending", advance="automatic")
    w.turn_ends("reported-done")
    jobs = len(w.jobs)
    op.on_runner_job(body=kopf.Body(w.jobs[0]), namespace="ns")  # the old Job's event again
    assert len(w.jobs) == jobs and w.status.turn == 3


def test_a_decision_overtaken_by_another_writes_nothing(monkeypatch, engine):
    """Two wakes decided from the same status; the other wrote first."""
    w = build(monkeypatch, engine, ws=ungated(), status=at("plan-proposed", "pending"))
    plan_posted(w)
    real = w.patch_cr_status
    raced: list[bool] = []

    def first_someone_else(plural, ns, name, body, resource_version=None):
        if not raced:
            raced.append(True)
            real(plural, ns, name, {"state": "step-running", "turn": 2, "phase": "Running"})
        return real(plural, ns, name, body, resource_version)

    monkeypatch.setattr(op.kube, "patch_cr_status", first_someone_else)
    w.says("go ahead")
    assert w.status.turn == 2 and w.state == "step-running"
    assert w.status.last_transition is None, "the overtaken decision wrote nothing"


def _someone_else_writes_first(monkeypatch: Any, w: World, fields: dict[str, Any]) -> None:
    """Between this decision's read and its write, another wake writes ``fields``."""
    real = w.patch_cr_status
    raced: list[bool] = []

    def first_someone_else(plural, ns, name, body, resource_version=None):
        if not raced:
            raced.append(True)
            real(plural, ns, name, fields)
        return real(plural, ns, name, body, resource_version)

    monkeypatch.setattr(op.kube, "patch_cr_status", first_someone_else)


def test_a_refusal_overtaken_by_another_decision_writes_nothing(monkeypatch, engine):
    """Refused on the world as read; by the write, an approver's /go has started the plan. The
    refusal must not mark a running conversation as waiting on someone's role."""
    w = build(monkeypatch, engine, status=at("plan-proposed", "pending"))
    plan_posted(w)
    _someone_else_writes_first(monkeypatch, w, {
        "state": "step-running", "turn": 2, "phase": "Running", "waitingFor": None})
    w.says("go ahead", by=REPORTER)
    assert w.state == "step-running" and w.status.waiting_for is None
    assert not [c for c in w.status.conditions if c.type == "TriggerNotAuthorized"]


def test_no_policy_to_ask_starts_nothing(monkeypatch, engine):
    unreachable = decide.Engine(Opa("http://127.0.0.1:9", timeout=0.5), engine.catalog, "x")
    w = build(monkeypatch, unreachable)
    with pytest.raises(kopf.TemporaryError):
        w.created()
    assert not w.jobs and w.state is None


def test_a_turn_with_no_money_left_is_not_started_and_the_issue_says_why(monkeypatch, engine):
    """Said only in the operator's log, the person who said /go saw nothing happen and had no
    way to learn why."""
    ws = workspace(budget={"perIssueHardCap": 1.0})
    status = at("plan-proposed", "pending")
    status["spend"] = {"amount": 1.5}
    w = build(monkeypatch, engine, ws=ws, status=status, advance="automatic")
    plan_posted(w)
    w.says("/go", by=APPROVER)
    assert not w.jobs and w.status.plan_approved_by is None
    [said] = w.said
    assert "No turn started" in said and "1.50 of its 1.00 USD" in said
    assert "approval command" in said, "what a person can do from here, from the flow"


def test_a_role_with_no_model_for_its_level_is_said_on_the_issue(monkeypatch, engine):
    ws = workspace(seniorityModels={"1": {"model": "claude-haiku-4-5"}})
    w = build(monkeypatch, engine, ws=ws, role_levels=(3,))
    w.created()
    [said] = w.said
    assert "No turn started" in said and "`lead` has no model for level 3" in said


def test_a_tracker_that_refuses_the_explanation_does_not_hide_the_failure(monkeypatch, engine):
    """Best effort: the turn still does not start, and the log still says why."""
    ws = workspace(budget={"perIssueHardCap": 1.0})
    status = at("plan-proposed", "pending")
    status["spend"] = {"amount": 1.5}
    w = build(monkeypatch, engine, ws=ws, status=status, advance="automatic")
    plan_posted(w)
    w.comments_fail = True
    w.says("/go", by=APPROVER)
    assert not w.jobs and not w.said


def test_a_turn_the_operator_will_not_start_is_one_warning_not_errors(monkeypatch, engine,
                                                                      caplog):
    """Expected, and explained on the issue, so not a failure: it was logged as an ERROR and
    raised to kopf, which logged a second ERROR, and error-level alerting fired on each
    refusal."""
    ws = workspace(budget={"perIssueHardCap": 1.0})
    status = at("plan-proposed", "pending")
    status["spend"] = {"amount": 1.5}
    w = build(monkeypatch, engine, ws=ws, status=status, advance="automatic")
    plan_posted(w)
    with caplog.at_level("INFO"):
        w.says("/go", by=APPROVER)  # returns: nothing for kopf to log
    lines = [r for r in caplog.records if r.getMessage().startswith("decision")]
    [line] = lines
    assert line.levelname == "WARNING"
    assert line.__dict__["context"]["outcome"] == "not-started"
    assert "budget exhausted" in line.__dict__["context"]["reason"]


def test_every_wake_is_registered_with_kopf():
    """A handler nothing calls is the bug no direct call can see."""
    registry = kopf.get_default_registry()
    changing = {h.fn for h in registry._changing.get_all_handlers()}
    watching = {h.fn for h in registry._watching.get_all_handlers()}
    spawning = {h.fn for h in registry._spawning.get_all_handlers()}
    assert op.on_conversation_create in changing
    assert op.on_conversation_poke in changing
    assert op.on_runner_job in watching
    assert op.recheck_running_conversation in spawning


def test_every_decision_is_logged_with_its_rule_and_policy(monkeypatch, engine, caplog):
    w = build(monkeypatch, engine)
    with caplog.at_level("INFO"):
        w.created()
    [line] = [r for r in caplog.records if r.getMessage() == "decision"]
    context = line.__dict__["context"]
    assert (context["rule"], context["outcome"], context["policy"]) == (
        "start-planning", "move", engine.revision)
    assert context["facts"]["approval"] == "required"


DEFAULT: dict[str, Any] = yaml.safe_load((POLICY / "default-flow.yaml").read_text())


@contextmanager
def _holding(opa_url: str, flow: Any) -> Iterator[None]:
    """OPA holding ``flow`` while the operator loads it; the default flow goes back after."""
    put_flow(opa_url, flow)
    try:
        yield
    finally:
        put_flow(opa_url, DEFAULT)


def test_an_invalid_flow_stops_the_operator_from_starting(opa_url, caplog):
    """The chart's hook checked the flow before the deploy; this catches a ConfigMap edited by
    hand. Nothing decides on a policy known to be wrong -- and the log says what is wrong."""
    flow = copy.deepcopy(DEFAULT)
    flow["transitions"][0]["requires"] = "nobody"
    with _holding(opa_url, flow), pytest.raises(kopf.PermanentError, match="1 error"):
        op.load_policy(opa_url)
    [line] = [r for r in caplog.records
              if r.getMessage() == "the decision policy's flow is invalid"]
    assert line.__dict__["context"]["code"] == "unknown-role"


def test_an_opa_that_never_answers_stops_the_operator_from_starting(monkeypatch):
    monkeypatch.setattr(op, "_OPA_WAIT_SECONDS", 0.0)
    with pytest.raises(kopf.PermanentError, match="did not answer"):
        op.load_policy("http://127.0.0.1:9")


def _never_automatic() -> dict[str, Any]:
    """A flow an organisation might well write: nothing ever starts by itself, so it never
    reads advance."""
    flow = copy.deepcopy(DEFAULT)
    automatic = {"approve-and-start-plan", "advance-approved-plan", "advance-plan"}
    flow["transitions"] = [t for t in flow["transitions"] if t["name"] not in automatic]
    for rule in flow["transitions"] + flow["ignore"]:
        if rule.get("when") == {"advance": "onComment"}:
            del rule["when"]
    return flow


def test_a_chart_setting_the_flow_never_reads_is_warned_at_startup(opa_url, monkeypatch, caplog):
    """workflow.advance set on the chart, under a flow that never tests it, changes nothing.
    Said once, where whoever set it looks: the operator's log as it starts."""
    monkeypatch.setattr(op.settings, "workflow_advance", "automatic")
    with _holding(opa_url, _never_automatic()):
        engine = op.load_policy(opa_url)
    assert engine.revision
    warned = [r for r in caplog.records if "never reads it" in r.getMessage()]
    assert warned and warned[0].levelname == "WARNING"


def test_a_code_host_whose_driver_is_not_built_does_not_hold_the_plans_end(monkeypatch, engine,
                                                                          caplog):
    """The GitHub driver is a stub (#27). Asking it for the branch raises; raised on, the plan's
    end would be retried for good and never recorded."""
    from agentic_operator.providers.github import GitHubClient

    w = on_branch(monkeypatch, engine, "done", "running")
    monkeypatch.setattr(decide, "scm_provider", lambda ws, token: GitHubClient("u", "o/r", token))
    w.turn_ends("reported-done")
    assert w.state == "plan-complete" and w.status.merge_request_url is None
    assert any(r.getMessage() == "no merge request: the code host's driver is not built"
               for r in caplog.records)
