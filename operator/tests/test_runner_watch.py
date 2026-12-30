"""The operator noticing a runner that died without saying so.

The failure this file exists to prevent: a runner killed outright -- an OOM kill, an eviction,
a lost node, the Job deadline -- leaves its conversation claiming Running forever, with the
reason in a pod log deleted an hour later. Kubernetes still records the Job as Failed; the
operator has to be listening.

Equally important, and tested as hard: a HEALTHY turn must change nothing. A watch that fires
on every finished Job and misreads a reported outcome would fail work that succeeded.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from kubernetes.client.exceptions import ApiException

from agentic_operator.common.jobs import RUNNER_LABELS
from agentic_operator.models.crd import AgentConversationStatus, TurnReport
from agentic_operator.operator import decide
from agentic_operator.operator import main as op
from agentic_operator.policy import apply
from world import NAME, NS, World, build, plan
from world import UID as UID_IN_WORLD

CONV = "billing-service-issue-7"
UID = "8d6f2c1e-0000-4000-8000-000000000001"


# --- Jobs as each source actually delivers them ---------------------------------------------


def _event_job(*conds: tuple[str, str, str | None], owner_uid: str = UID) -> dict[str, Any]:
    """A Job as kopf hands it to a handler: the API's camelCase wire format."""
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": f"{CONV}-engineer-l3-t2",
            "labels": {"app": "agentic-runner"},
            "ownerReferences": [
                {"apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentConversation",
                 "name": CONV, "uid": owner_uid},
            ],
        },
        "status": {
            "conditions": [
                {"type": t, "status": s, "reason": r} for (t, s, r) in conds
            ],
        },
    }


def _listed_job(name: str, *conds: tuple[str, str, str | None], owner_uid: str = UID):
    """A Job as the Python client's to_dict() returns it: snake_case attribute names."""
    return {
        "api_version": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": name,
            "labels": {"app": "agentic-runner"},
            "owner_references": [{"kind": "AgentConversation", "name": CONV, "uid": owner_uid}],
        },
        "status": {"conditions": [{"type": t, "status": s, "reason": r} for (t, s, r) in conds]},
    }


def _stub_jobs(monkeypatch, *items):
    """A Job API that applies the label selector it is given, as the real one does.

    A stub that returned every item whatever it was asked for could not catch a drifted
    selector -- and in production a drifted selector returns nothing, which reads as every
    running turn's Job being gone and fails them all.
    """

    def matches(item, selector):
        labels = (item.get("metadata") or {}).get("labels") or {}
        pairs = (p.split("=", 1) for p in selector.split(",") if p)
        return all(labels.get(k) == v for k, v in pairs)

    def list_namespaced_job(namespace, label_selector):
        chosen = [i for i in items if matches(i, label_selector)]
        return type("L", (), {"to_dict": lambda self: {"items": chosen}})()

    api = type("B", (), {"list_namespaced_job": staticmethod(list_namespaced_job)})()
    monkeypatch.setattr(op.kube, "batch", lambda: api)


def _running(turn: int = 2) -> AgentConversationStatus:
    return AgentConversationStatus(phase="Running", turn=turn)


FAILED = ("Failed", "True", "DeadlineExceeded")
COMPLETE = ("Complete", "True", None)
THIS_TURN = f"{CONV}-engineer-l3-t2"


def _job(*conds):
    """What runner_lost is actually given in production: _current_job's client listing."""
    return _listed_job(THIS_TURN, *conds)


# --- deciding whether a runner is lost ------------------------------------------------------


def test_a_reported_turn_is_never_called_lost_whatever_its_job_says():
    """The most important negative. The runner reported -- the phase moved on -- so the Job
    finishing is just the process exiting, and must not be second-guessed."""
    for phase in ("AwaitingHuman", "Failed", "Pending"):
        status = AgentConversationStatus(phase=phase, turn=2)
        for job in (_job(FAILED), _job(COMPLETE), None):
            assert op.runner_lost(status, job) is None, (phase, job and job["status"])


def test_a_running_turn_with_a_live_job_is_left_alone():
    assert op.runner_lost(_running(), _job()) is None


def test_a_job_that_failed_under_a_running_turn_is_a_lost_runner():
    lost = op.runner_lost(_running(), _job(FAILED))
    assert lost and lost.cause == "deadline"
    assert "DeadlineExceeded" in lost.why, "the reason is all a reader has once logs expire"


def test_a_job_that_completed_without_the_turn_reporting_is_a_lost_runner():
    """Exited cleanly and said nothing: the status write never landed."""
    lost = op.runner_lost(_running(), _job(COMPLETE))
    assert lost and lost.cause == "exited" and "without recording" in lost.why


def test_a_running_turn_whose_job_is_gone_is_a_lost_runner():
    """The case only the timer can catch: event missed, then the Job outlived its TTL."""
    lost = op.runner_lost(_running(), None)
    assert lost and lost.cause == "deleted" and "no longer exists" in lost.why


# What killed a runner, from its pod as the client lists it: the status once said only
# "typically an OOM kill, an eviction, a lost node or the Job's deadline" -- a guess the pod
# would have settled.

BACKOFF = ("Failed", "True", "BackoffLimitExceeded")


def _pod(*, terminated: str | None = None, limit: str | None = None, reason: str | None = None,
         conditions: list[dict] | None = None) -> dict:
    return {
        "spec": {"containers": [{"name": "runner", "resources": {
            "limits": {"memory": limit} if limit else None, "requests": None}}]},
        "status": {"reason": reason, "conditions": conditions, "container_statuses": [
            {"name": "runner", "state": {"terminated": {"reason": terminated, "exit_code": 137},
                                         "running": None, "waiting": None}}]
            if terminated else None},
    }


def test_a_pod_killed_for_memory_names_its_limit():
    lost = op.runner_lost(_running(), _job(BACKOFF), _pod(terminated="OOMKilled", limit="1Gi"))
    assert lost and (lost.cause, lost.limit) == ("out-of-memory", "1Gi")
    assert "OOM-killed (memory limit 1Gi)" in lost.why and "BackoffLimitExceeded" in lost.why


def test_a_pod_killed_for_memory_with_no_limit_set_says_so():
    lost = op.runner_lost(_running(), _job(BACKOFF), _pod(terminated="OOMKilled"))
    assert lost and (lost.cause, lost.limit) == ("out-of-memory", None)
    assert "memory limit unset" in lost.why


@pytest.mark.parametrize("pod, said", [
    (_pod(reason="Evicted"), "Evicted"),
    (_pod(conditions=[{"type": "DisruptionTarget", "status": "True",
                       "reason": "PreemptionByScheduler"}]), "PreemptionByScheduler"),
], ids=["kubelet", "disruption"])
def test_a_pod_taken_off_its_node_was_evicted(pod, said):
    lost = op.runner_lost(_running(), _job(BACKOFF), pod)
    assert lost and lost.cause == "evicted" and said in lost.why


def test_a_disruption_that_did_not_happen_is_not_one():
    pod = _pod(terminated="Error", conditions=[
        {"type": "DisruptionTarget", "status": "False", "reason": "PreemptionByScheduler"}])
    lost = op.runner_lost(_running(), _job(BACKOFF), pod)
    assert lost and lost.cause == "failed"


def test_a_pod_that_simply_failed_or_is_gone_names_the_likely_causes():
    for pod in (_pod(terminated="Error"), None):
        lost = op.runner_lost(_running(), _job(BACKOFF), pod)
        assert lost and lost.cause == "failed" and "typically an OOM kill" in lost.why


def test_a_failed_job_whose_pod_is_gone_keeps_the_jobs_own_words():
    """0.17.0: a runner deleted at once left no pod to read, and the issue named no cause.
    The Job's Failed condition still says what Kubernetes recorded."""
    job = _job(BACKOFF)
    job["status"]["conditions"][0]["message"] = "Job has reached the specified backoff limit"
    lost = op.runner_lost(_running(), job, None)
    assert lost is not None and lost.cause == "failed"
    assert (lost.reason, lost.message) == (
        "BackoffLimitExceeded", "Job has reached the specified backoff limit")


def test_a_deadline_counts_before_whatever_the_pod_says():
    """A Job past its deadline has its pod killed for that: SIGTERM, not memory."""
    job = _job(FAILED)
    job["spec"] = {"active_deadline_seconds": 3600}
    lost = op.runner_lost(_running(), job, _pod(terminated="OOMKilled", limit="1Gi"))
    assert lost and (lost.cause, lost.deadline) == ("deadline", 3600)
    assert "3600 s" in lost.why


def test_the_pod_of_a_failed_job_is_read_with_its_jobs_label(monkeypatch):
    """The pod is found by the label the Job controller puts on it; one that cannot be read
    leaves the cause unknown and never holds the decision up."""
    from kubernetes.client.exceptions import ApiException

    seen: dict[str, str] = {}

    def listing(namespace, label_selector):
        seen["selector"] = label_selector
        return type("L", (), {"to_dict": lambda self: {"items": [_pod(reason="Evicted")]}})()

    monkeypatch.setattr(op.kube, "core", lambda: type(
        "C", (), {"list_namespaced_pod": staticmethod(listing)})())
    pod = op._turn_pod("ns", _job(BACKOFF))
    assert seen["selector"] == f"batch.kubernetes.io/job-name={THIS_TURN}"
    assert pod and pod["status"]["reason"] == "Evicted"

    def refused(namespace, label_selector):
        raise ApiException(status=403)

    monkeypatch.setattr(op.kube, "core", lambda: type(
        "C", (), {"list_namespaced_pod": staticmethod(refused)})())
    assert op._turn_pod("ns", _job(BACKOFF)) is None


def test_a_failed_pod_still_inside_its_backoff_is_not_the_end():
    """backoffLimit may retry. Calling it lost here would fail a turn that is still running."""
    retrying = _job(("Failed", "False", "BackoffLimitExceeded"))
    assert op._terminal_condition(retrying) is None
    assert op.runner_lost(_running(), retrying) is None


def test_only_complete_or_failed_count_as_ended():
    assert op._terminal_condition(_event_job(COMPLETE))["type"] == "Complete"
    assert op._terminal_condition(_event_job(FAILED))["type"] == "Failed"
    assert op._terminal_condition(_event_job()) is None
    assert op._terminal_condition(_event_job(("Suspended", "True", None))) is None


def test_a_job_with_no_status_yet_has_not_ended():
    """A just-created Job lists with status.conditions null, not an empty list."""
    fresh = _job()
    fresh["status"]["conditions"] = None
    assert op._terminal_condition(fresh) is None
    assert op.runner_lost(_running(), fresh) is None


# --- finding the current turn's Job ---------------------------------------------------------


def test_the_current_job_is_this_conversations_and_this_turns(monkeypatch):
    _stub_jobs(
        monkeypatch,
        _listed_job(f"{CONV}-triage-l1-t1", COMPLETE),               # an earlier turn
        _listed_job(f"{CONV}-engineer-l3-t2", FAILED, owner_uid="someone-else"),
        _listed_job(f"{CONV}-engineer-l3-t2", FAILED),               # the one
    )
    job = op._current_job("ns", UID, 2)
    assert job is not None
    assert job["metadata"]["name"].endswith("-t2")
    assert op.runner_lost(_running(2), job), "the snake_case listing must read like an event"


def test_another_conversations_job_is_never_mistaken_for_ours(monkeypatch):
    _stub_jobs(monkeypatch, _listed_job(f"{CONV}-engineer-l3-t2", FAILED, owner_uid="other"))
    assert op._current_job("ns", UID, 2) is None


def test_the_matcher_recognises_exactly_what_the_builder_builds():
    """The name format is free to change, as long as builder and matcher change together."""
    for turn in (1, 2, 9, 10, 11, 21, 110):
        name = op._job_name(CONV, "engineer", "3", turn)
        assert op._is_turn_job(name, turn), name
        for other in (turn - 1, turn + 1, turn * 10, turn * 10 + 1):
            if other > 0:
                assert not op._is_turn_job(name, other), (name, other)


def test_turn_one_does_not_match_turn_eleven(monkeypatch):
    """A suffix match that dropped the hyphen anchor would find turn 11 when asked for 1.

    Asked for turn 1 with ONLY turn 11 present -- so a sloppy match has something wrong to
    find, which a fixture holding only the right Job could never show."""
    _stub_jobs(monkeypatch, _listed_job(f"{CONV}-engineer-l3-t11", FAILED))
    assert op._current_job("ns", UID, 1) is None


# --- the whole check, end to end ------------------------------------------------------------
#
# Through the real handlers and the real policy (tests/world.py). What a lost runner MEANS --
# where the conversation goes -- is the policy's, and tests/test_decisions.py holds it; these
# hold that the watch asks only when a turn has really ended, and writes once.


def _step_running(monkeypatch, engine) -> World:
    status = {"state": "step-running", "phase": "Running", "turn": 2, "plan": plan("running")}
    w = build(monkeypatch, engine, status=status)
    w.running(THIS_TURN_IN_WORLD)
    return w


THIS_TURN_IN_WORLD = "conv-engineer-l1-t2"


def test_a_lost_runner_is_logged_as_a_warning_naming_the_turn(monkeypatch, engine, caplog):
    """Whoever alerts on warnings must see a lost turn, which turn it was, and why: the reason
    is all a reader has once the runner's pod log has gone."""
    w = _step_running(monkeypatch, engine)
    w.jobs.clear()  # outlived its TTL while nothing was watching
    with caplog.at_level("INFO"):
        op.recheck_running_conversation(name=NAME, namespace=NS, status={"phase": "Running"})

    # Then turn-ended, answered in failed: a decision of its own.
    [line] = [r for r in caplog.records if r.getMessage() == "decision"
              and r.__dict__["context"]["event"] == "runner-lost"]
    context = line.__dict__["context"]
    assert line.levelname == "WARNING"
    assert (context["event"], context["rule"], context["to"]) == (
        "runner-lost", "turn-broke", "failed")
    assert context["turn"] == 2 and context["source"] == "timer"
    assert "no longer exists" in context["detail"]


def test_a_healthy_finished_turn_writes_nothing(monkeypatch, engine, caplog):
    """The runner reported, the operator moved the conversation on, and then its Job
    completed: the expected end, which must not be decided a second time -- not even as a
    failed decision in the log, which is what asking would produce."""
    w = build(monkeypatch, engine, status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2, "plan": plan("done", "pending"),
        "lastTurn": {"turn": 2, "step": 0, "outcome": "reported-done"}})
    w.running(THIS_TURN_IN_WORLD)
    before = w.conversation["metadata"]["resourceVersion"]
    with caplog.at_level("INFO"):
        w.job_ends()
    assert w.conversation["metadata"]["resourceVersion"] == before and not w.events
    assert not [r for r in caplog.records if r.getMessage().startswith("decision")]


def test_a_turn_still_running_writes_nothing(monkeypatch, engine):
    """No report yet and the Job not ended: that is a turn at work, not a lost runner."""
    w = _step_running(monkeypatch, engine)
    op.recheck_running_conversation(name=NAME, namespace=NS, status={"phase": "Running"})
    assert w.state == "step-running" and not w.events


def test_a_job_listing_that_fails_is_never_read_as_the_job_being_gone(monkeypatch, engine):
    """Failing to look is not finding nothing.

    A missing Job is one of the ways a runner counts as lost, so an error that degraded into
    "no Job found" would fail every Running turn the moment the API server hiccupped or RBAC
    changed. The error has to surface, and nothing may be written on the strength of it.
    """
    w = _step_running(monkeypatch, engine)

    def refused(*a, **kw):
        raise ApiException(status=403, reason="Forbidden")

    api = type("B", (), {"list_namespaced_job": staticmethod(refused)})()
    monkeypatch.setattr(op.kube, "batch", lambda: api)

    with pytest.raises(ApiException):
        op.recheck_running_conversation(name=NAME, namespace=NS, status={"phase": "Running"})
    assert w.state == "step-running" and not w.events


def test_a_conversation_already_gone_is_not_an_error(monkeypatch):
    def gone(plural, ns, name):
        raise ApiException(status=404)

    monkeypatch.setattr(op.kube, "get_cr", gone)
    op._check_turn("ns", CONV, source="test")


def test_two_triggers_finding_the_same_dead_runner_record_it_once(monkeypatch, engine):
    """The Job event and the timer can both arrive. The second must find it already recorded
    -- not rewrite the failure, move its lastTransition, and raise the Warning again."""
    w = _step_running(monkeypatch, engine)
    w.job_ends(failed=True, reason="DeadlineExceeded")
    recorded = copy.deepcopy(w.conversation)
    op._check_turn(NS, NAME, source="timer")  # the timer, unaware the event got there first
    assert w.conversation == recorded
    assert w.events == [("Warning", "RunnerLost")]


def _another_writer(monkeypatch, w: World, after_reads: int, writes: dict[str, Any]) -> None:
    """Someone else writes ``writes`` once the conversation has been read ``after_reads``
    times: between the decision and its guarded write."""
    reads = {"n": 0}
    real = w.get_cr

    def get_cr(plural, ns, name):
        if plural == "agentconversations":
            reads["n"] += 1
            if reads["n"] == after_reads + 1:
                w.patch_cr_status(plural, ns, name, writes)
        return real(plural, ns, name)

    monkeypatch.setattr(op.kube, "get_cr", get_cr)


# The watch reads the conversation, the decision reads it again; the guarded write's read is
# the third.
DECIDED_FROM = 2


def test_a_failure_recorded_between_the_check_and_the_write_is_not_overwritten(
    monkeypatch, engine
):
    """The decision is made on one read and the write retries on fresh ones. If another
    writer recorded the turn in between, the write must notice and stand down."""
    w = _step_running(monkeypatch, engine)
    already = {"state": "failed", "phase": "Failed", "conditions": [
        {"type": "TurnFailed", "status": "True", "reason": "OOMKilled",
         "lastTransitionTime": "2026-01-01T00:00:00+00:00"}]}
    _another_writer(monkeypatch, w, DECIDED_FROM, already)
    w.job_ends(failed=True)
    [failed] = w.status.conditions
    assert failed.reason == "OOMKilled", "a recorded failure was rewritten"
    assert w.status.last_transition is None and not w.events


def test_a_new_turn_started_between_the_check_and_the_write_is_not_failed(monkeypatch, engine):
    """The lost runner belonged to turn 2. By the time the write runs, turn 3 may own the
    conversation -- failing it would kill live work for a dead runner's sake."""
    w = _step_running(monkeypatch, engine)
    _another_writer(monkeypatch, w, DECIDED_FROM, {"turn": 3})
    w.job_ends(failed=True)
    assert (w.state, w.status.turn) == ("step-running", 3) and not w.events


# --- the triggers -----------------------------------------------------------------------------


def test_a_job_that_has_not_ended_wakes_nothing(monkeypatch):
    checked: list = []
    monkeypatch.setattr(op, "_check_turn", lambda ns, name, source: checked.append(name))
    op.on_runner_job(body=_event_job(), namespace="ns")
    assert checked == []


def test_a_job_that_ended_wakes_the_conversation_that_owns_it(monkeypatch):
    checked: list = []
    monkeypatch.setattr(op, "_check_turn", lambda ns, name, source: checked.append(name))
    op.on_runner_job(body=_event_job(FAILED), namespace="ns")
    assert checked == [CONV]


def test_a_job_owned_by_something_else_is_ignored(monkeypatch):
    checked: list = []
    monkeypatch.setattr(op, "_check_turn", lambda ns, name, source: checked.append(name))
    job = _event_job(FAILED)
    job["metadata"]["ownerReferences"] = [{"kind": "CronJob", "name": "x", "uid": "y"}]
    op.on_runner_job(body=job, namespace="ns")
    assert checked == []


def test_the_timer_skips_anything_not_running(monkeypatch):
    """Parked conversations are most of them; they must cost no API calls per interval."""
    checked: list = []
    monkeypatch.setattr(op, "_check_turn", lambda ns, name, source: checked.append(name))
    op.recheck_running_conversation(name=CONV, namespace="ns", status={"phase": "AwaitingHuman"})
    assert checked == []
    op.recheck_running_conversation(name=CONV, namespace="ns", status={"phase": "Running"})
    assert checked == [CONV]


def test_both_triggers_are_actually_registered_with_kopf():
    """Every test above calls a handler directly, so none of them can see nothing calling it.

    The decorators ARE the feature here: without the Job watch nothing notices a Job end, and
    without the timer a missed event is missed forever.

    Reads kopf's registry through private attributes, because kopf has no public API for it.
    kopf is pinned, so an upgrade that moves them fails here loudly rather than silently.
    """
    import kopf

    registry = kopf.get_default_registry()
    watchers = list(registry._watching.get_all_handlers())
    job_watch = [
        h for h in watchers
        if h.selector is not None and h.selector.group == "batch"
        and h.selector.any_name == "jobs"
    ]
    assert job_watch, "nothing watches runner Jobs"
    from agentic_operator.common.jobs import RUNNER_LABELS

    assert all(dict(h.labels or {}) == RUNNER_LABELS for h in job_watch), (
        "the watch must select exactly the runner label: unfiltered it wakes on every Job in "
        "the cluster, and on a drifted spelling it wakes on none"
    )

    timers = list(registry._spawning.get_all_handlers())
    conv_timer = [
        t for t in timers
        if t.selector is not None and t.selector.any_name == op.kube.CONVERSATIONS
    ]
    assert conv_timer and all(t.interval for t in conv_timer), "no safety-net timer"


# --- one shape for a stopped turn -----------------------------------------------------------


def test_a_lost_runner_looks_exactly_like_a_crash_the_runner_caught_itself(monkeypatch, engine):
    """Whoever reads the status should not need to know which process noticed the failure:
    a runner that caught its own crash, or the operator finding the runner gone."""
    crashed = _step_running(monkeypatch, engine)
    crashed.turn_ends("turn-errored", detail="OSError: disk full")
    crashed_status = crashed.status

    lost = _step_running(monkeypatch, engine)
    lost.job_ends(failed=True)

    for status, reason in ((crashed_status, "TurnErrored"), (lost.status, "RunnerLost")):
        assert (status.state, status.phase, status.plan[0].state) == (
            "failed", "Failed", "failed")
        assert [(c.type, c.reason) for c in status.conditions] == [("TurnFailed", reason)]


# --- what a decision writes -------------------------------------------------------------------


def test_a_decision_sends_every_field_it_changes():
    """A writer whose owned keys miss a field it changes drops that field without a word.

    Not hypothetical: the runner computed triage's complexity rating and threw it away for a
    release because its owned keys did not list it. So rather than trusting DECIDED, compare it
    with what a decision actually changes -- a report folded, a move, a turn started.
    """
    before = AgentConversationStatus.model_validate({
        "state": "planning", "phase": "Running", "turn": 1,
        "plan": [{"role": "engineer", "level": 1, "order": 1, "state": "done"}],
        "planApprovedBy": "9", "message": "x", "waitingFor": {"kind": "human", "reason": "R"},
        "conditions": [{"type": "TriggerNotAuthorized", "status": "True", "reason": "R"}]})
    after = before.model_copy(deep=True)
    report = TurnReport.model_validate({
        "turn": 1, "outcome": "plan-written", "complexity": 3, "branch": "agentic/issue-7",
        "mergeRequestUrl": "https://mr/1", "commentId": "5",
        "plan": [{"role": "engineer", "level": 1, "order": 1}],
        "spend": {"inputTokens": 1, "outputTokens": 1, "amount": 0.5, "currency": "USD"}})
    apply.fold(after, report)
    kinds = {"planning": "running", "plan-approved": "parked", "step-running": "running",
             "failed": "stopped"}
    apply.move(after, {"rule": "r", "to": "plan-approved", "approves": True}, event="e",
               actor="9", kinds=kinds, policy="p", detail="d")
    apply.start(after, "first-step", job_name="j", turn=2, pvc="v", branch="b")
    after.operator_version = "v"
    apply.move(after, {"rule": "r", "to": "failed"}, event="turn-errored", actor=None,
               kinds={**kinds, "plan-approved": "parked"}, policy="p", detail="d")

    old, new = before.model_dump(by_alias=True), after.model_dump(by_alias=True)
    changed = {k for k in new if new[k] != old.get(k)}
    assert changed - set(decide.DECIDED) == set(), "a decision changes a field it never sends"


def test_a_refusal_sends_every_field_it_changes():
    before = AgentConversationStatus.model_validate({"state": "plan-proposed", "turn": 1})
    after = before.model_copy(deep=True)
    apply.refuse(after, {"outcome": "refuse", "why": "role"}, why="needs an approver")
    old, new = before.model_dump(by_alias=True), after.model_dump(by_alias=True)
    assert {k for k in new if new[k] != old.get(k)} <= {"waitingFor", "message", "conditions"}


# --- the seam: what the operator spawns is what the watch can find ---------------------------


def test_a_job_the_operator_starts_is_one_the_watch_can_find(monkeypatch, engine):
    """Spawning and watching agree on three things, each enforced in a different place: the
    label the watch filters on, the turn suffix the lookup matches, and ownership by the
    conversation. Break any one and every runner becomes invisible -- with every unit test
    above still green, because each fixture is built by hand to the shape the watch expects.
    """
    w = build(monkeypatch, engine)
    w.created()
    [job] = w.jobs
    labels = job["metadata"]["labels"]
    assert all(labels.get(k) == v for k, v in RUNNER_LABELS.items()), "the watch skips it"
    found = op._current_job(NS, UID_IN_WORLD, w.status.turn)
    assert found is not None and found["metadata"]["name"] == job["metadata"]["name"], (
        "the turn lookup does not find the Job the operator started")


def test_a_turn_is_never_retried(monkeypatch, engine):
    """A turn spends money and posts comments. Retried, a second pod ran the same turn on the
    same allowance -- past the per-issue cap, the first pod's spend never recorded. A
    turn that fails is the policy's to answer, as turn-errored or runner-lost."""
    w = build(monkeypatch, engine)
    w.created()
    [job] = w.jobs
    assert job["spec"]["backoffLimit"] == 0
    assert job["spec"]["template"]["spec"]["restartPolicy"] == "Never"
