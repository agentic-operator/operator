"""A turn's report reaches its conversation through the broker, and only its own turn's.

The failure this file exists to prevent: a runner's pod that can write any field of any
conversation's status -- approve its own plan, move its state, write another conversation's
report. Through the broker's HTTP app, with a cluster behind it (``broker_world``): the pod
hands over a report, and what lands in the status is what the broker let through.
"""


from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anyio.to_thread
import pytest
from fastapi.testclient import TestClient

from agentic_operator import kube
from agentic_operator.broker import main as broker
from agentic_operator.broker import report as broker_report
from agentic_operator.broker.identity import Refused
from agentic_operator.common.version import __version__
from agentic_operator.models.broker import RUNNER_VERSION_HEADER
from broker_world import (
    CONVERSATION,
    NAMESPACE,
    RUNNER_IMAGE,
    RUNTIME,
    TOKEN,
    Cluster,
    install,
    workspace_spec,
)

# A runner of this release, as every runner pod calls the broker.
AUTH = {"Authorization": f"Bearer {TOKEN}", RUNNER_VERSION_HEADER: __version__}


# This release's runner image, as the chart tells the broker.
RELEASE_RUNNER = "ghcr.io/agentic-operator/runner-claude-agent:0.25.0"


@pytest.fixture
def cluster(monkeypatch) -> Cluster:
    monkeypatch.setattr(broker.settings, "namespace", NAMESPACE)
    monkeypatch.setattr(broker.settings, "runner_base_image", RELEASE_RUNNER)
    return install(monkeypatch, Cluster())


@pytest.fixture
def http(cluster):
    with TestClient(broker.app) as client:
        yield client


def report(**fields: Any) -> dict[str, Any]:
    """A report as a runner sends it: a planning turn's, or with a ``step`` that step's."""
    outcome = "questions-asked" if fields.get("step") is None else "reported-done"
    return {"turn": 3, "outcome": outcome, "comment": "built it",
            "spend": {"inputTokens": 1200, "outputTokens": 340, "webSearches": 1,
                      "currency": "USD"},
            "branch": "agentic/issue-7", "pushed": True, "commits": ["feat: x"], **fields}


def planned(**step: Any) -> dict[str, Any]:
    """A plan's step as a runner reports it."""
    return {"role": "engineer", "level": 1, "order": 1, "objective": "Write it.",
            "state": "pending", "spend": {"inputTokens": 0, "outputTokens": 0, "webSearches": 0,
                                          "currency": "USD"}, **step}


def last_turn(cluster: Cluster) -> dict[str, Any] | None:
    return cluster.conversation["status"].get("lastTurn")


def test_the_probes_answer_when_every_thread_waits(cluster, http, monkeypatch):
    """Requests are looked up on a pool of threads, as slowly as the cluster or the code host
    answers. A probe that needed one of them would fail whenever they filled it, and the broker
    be restarted under every turn that is running."""
    waiting, answered = threading.Event(), threading.Event()

    def review(token: str, audience: str) -> None:
        waiting.set()
        answered.wait(20)

    async def one_thread() -> None:
        anyio.to_thread.current_default_thread_limiter().total_tokens = 1

    monkeypatch.setattr(kube, "review_token", review)
    http.portal.call(one_thread)
    with ThreadPoolExecutor() as pool:
        held = pool.submit(http.get, "/whoami", headers=AUTH)
        try:
            assert waiting.wait(5)
            asked = pool.submit(
                lambda: [http.get(path).status_code for path in ("/healthz", "/readyz")])
            assert asked.result(5) == [200, 200]
        finally:
            answered.set()
        assert held.result(5).status_code == 403


def test_a_pod_is_told_the_turn_the_broker_takes_it_for(cluster, http):
    cluster.turn(turn=3, step=1, role="security", scm="read")
    answer = http.get("/whoami", headers=AUTH)
    assert answer.status_code == 200
    assert answer.json() == {"conversation": CONVERSATION, "turn": 3, "step": 1,
                             "role": "security", "scm": "read", "branch": "agentic/issue-7"}


@pytest.mark.parametrize("header", [{}, {"Authorization": "Basic eDp5"},
                                    {"Authorization": "Bearer "}],
                         ids=["none", "basic", "empty"])
def test_a_request_without_a_pods_token_is_refused_before_anything_is_read(cluster, http,
                                                                           header):
    cluster.turn()
    answer = http.get("/whoami", headers=header)
    assert (answer.status_code, answer.json()) == (403, {"reason": "no-token"})


def test_a_refusal_says_one_word_and_keeps_what_the_cluster_said(cluster, http, caplog):
    """The caller learns why in a word; the pod names and uids stay in the broker's log."""
    cluster.turn()
    cluster.pod.metadata.uid = "another"
    answer = http.get("/whoami", headers=AUTH)
    assert answer.json() == {"reason": "not-a-runner"}
    assert any("is not the one the token names" in str(r.__dict__) for r in caplog.records)


def test_a_turns_report_is_written_as_its_last_turn_and_nothing_else(cluster, http):
    """Everything else on the conversation is the operator's, written from the policy's answer:
    its state, its plan, who approved it."""
    cluster.turn(turn=3)
    before = json.loads(json.dumps(cluster.conversation["status"]))
    answer = http.post("/report", headers=AUTH, content=json.dumps(report()))
    assert answer.status_code == 204
    [patch] = cluster.patched
    assert set(patch) == {"lastTurn"}
    assert last_turn(cluster)["outcome"] == "questions-asked"
    after = cluster.conversation["status"]
    assert {k: v for k, v in after.items() if k != "lastTurn"} == before


def test_a_report_replaces_the_last_one_whole(cluster, http):
    """A merge patch leaves a nested key it does not mention. Written over the last, a report
    kept a crash's detail on a turn that succeeded, and a step on a planner's turn -- whose
    spend and comment were then put on that step."""
    cluster.turn(turn=3)
    cluster.conversation["status"]["lastTurn"] = {
        "turn": 2, "step": 1, "outcome": "turn-errored", "detail": "Exception: boom",
        "reasons": ["no role x"], "spend": {"amount": 0.36, "currency": "USD"}}
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        {"turn": 3, "outcome": "plan-written", "plan": [planned()],
         "spend": {"currency": "USD"}}))
    assert answer.status_code == 204
    last = last_turn(cluster)
    assert last["outcome"] == "plan-written"
    assert last.get("detail") is None and last.get("step") is None
    assert last.get("reasons", []) == []
    assert last["spend"].get("amount") is None, "an unknown cost inherited the last turn's"


@pytest.mark.parametrize("fields, reason", [
    ({"turn": 2}, "wrong-turn"),
    ({"turn": 4}, "wrong-turn"),
    ({"step": 0}, "wrong-step"),
    ({"branch": "main"}, "wrong-branch"),
    ({"commentId": "999"}, "comment-id"),
    ({"outcome": "approved-by-myself"}, "bad-report"),
    ({"planApprovedBy": "4242"}, "bad-report"),
    ({"spend": {"inputTokens": 1, "currency": "USD", "refund": 1}}, "bad-report"),
    ({"plan": [planned(approved=True)]}, "bad-report"),
], ids=["an-earlier-turn", "a-later-turn", "another-step", "another-branch", "a-comment-id",
        "an-outcome-not-in-the-catalog", "a-field-of-the-status", "a-nested-field",
        "a-field-of-a-plan-step"])
def test_a_report_that_is_not_this_turns_is_refused_and_nothing_written(cluster, http, fields,
                                                                         reason):
    """What a report says it is must be what the broker found the pod to be. A report naming
    another branch would have moved the branch the next turn may push; a comment id would read
    as already posted, and the comment would never be; a field the schema lacks would be
    carried into the status."""
    cluster.turn(turn=3, step=None)
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(**fields)))
    assert (answer.status_code, answer.json()) == (400, {"reason": reason})
    assert cluster.patched == []


@pytest.mark.parametrize("outcome", ["runner-lost", "approved", ""])
def test_a_report_with_an_outcome_no_turn_reports_is_refused(cluster, http, outcome):
    cluster.turn()
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(outcome=outcome)))
    assert (answer.status_code, answer.json()) == (400, {"reason": "bad-report"})
    assert cluster.patched == []


STEP = ["reported-done", "reported-blocked", "reported-nothing"]
PLANNING = ["plan-written", "questions-asked", "plan-rejected"]
EITHER = ["turn-cap-reached", "budget-exhausted", "turn-errored"]


@pytest.mark.parametrize("step, outcome, taken", [
    *((1, o, True) for o in STEP + EITHER), *((1, o, False) for o in PLANNING),
    *((None, o, True) for o in PLANNING + EITHER), *((None, o, False) for o in STEP),
])
def test_a_turn_reports_an_outcome_of_its_own_kind_only(cluster, http, step, outcome, taken):
    """No rule of a flow answers a step's outcome while the plan is being made, nor a planner's
    while a step runs: the operator would decide nothing, and the conversation would say it is
    running for good."""
    cluster.turn(turn=3, step=step)
    sent = report(step=step, outcome=outcome)
    if outcome == "plan-written":
        sent["plan"] = [planned()]
    answer = http.post("/report", headers=AUTH, content=json.dumps(sent))
    if taken:
        assert answer.status_code == 204, answer.json()
        assert last_turn(cluster)["outcome"] == outcome
    else:
        assert (answer.status_code, answer.json()) == (400, {"reason": "bad-report"})
        assert cluster.patched == []


@pytest.mark.parametrize("spend", [
    {"webSearches": -500}, {"inputTokens": -1}, {"outputTokens": -1},
    {"webSearches": 2**53}, {"inputTokens": 10**30}, {"outputTokens": 1e300},
    {"amount": -4.0}, {"amount": 0.12}, {"amount": float("nan")}, {"amount": float("inf")},
], ids=str)
def test_what_a_turn_says_it_spent_cannot_lower_or_break_the_issues_spend(cluster, http, spend):
    """The agent can write its turn's report. The operator adds the searches to the issue's
    spend, which the cap is held against: a negative count would lower it, and the cap would
    never be reached. One past what the cluster stores as a whole number would make its every
    write of the status refused. The amount is the model gateway's count, never the turn's."""
    cluster.turn(turn=3, step=1)
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        report(step=1, spend={"currency": "USD", **spend})))
    assert (answer.status_code, answer.json()) == (400, {"reason": "bad-report"})
    assert cluster.patched == []


def test_a_turn_that_never_ran_says_it_was_free(cluster, http):
    """The gateway did not know its key, or a skill could not be fetched: its runner knows the
    agent never started, and that is the one amount it may say."""
    cluster.turn(turn=3, step=1)
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        report(step=1, outcome="turn-errored", spend={"amount": 0.0})))
    assert answer.status_code == 204, answer.json()
    assert last_turn(cluster)["spend"]["amount"] == 0.0


@pytest.mark.parametrize("spend", [{"spend": {"currency": "USD"}}, {}], ids=["said", "unsaid"])
def test_the_currency_of_a_turns_spend_is_the_workspaces(cluster, http, spend):
    """A runner that crashed reports no currency, which reads as USD: the issue's total, in the
    workspace's own, would then be said in USD."""
    cluster.turn(turn=3, step=1, spec=workspace_spec(budget={"currency": "EUR", "fxRate": 0.9}))
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        {"turn": 3, "step": 1, "outcome": "turn-errored", "detail": "OSError: gone", **spend}))
    assert answer.status_code == 204, answer.json()
    assert last_turn(cluster)["spend"]["currency"] == "EUR"


@pytest.mark.parametrize("fields", [
    {"complexity": 0}, {"complexity": 4},
    {"plan": [planned(level=0)]}, {"plan": [planned(level=2**53)]},
    {"plan": [planned(objective=None)]}, {"plan": [planned(objective="x" * 2001)]},
    {"plan": [planned(role="r" * 254)]},
    {"plan": [planned(order=i + 1) for i in range(11)]},
    {"plan": [planned(order=2)]}, {"plan": [planned(state="done")]},
    {"plan": [planned(jobName="ws-issue-7-engineer-l1-t9")]}, {"plan": [planned(commentId="9")]},
    {"plan": [planned(spend={"webSearches": -500})]},
    {"plan": []}, {"plan": None},
], ids=["complexity-0", "complexity-4", "level-0", "level-past-a-whole-number", "no-objective",
        "a-long-objective", "a-long-role", "eleven-steps", "another-order", "a-step-done",
        "a-steps-job", "a-steps-comment", "a-steps-spend", "an-empty-plan", "no-plan"])
def test_a_plan_no_planner_may_write_is_refused(cluster, http, fields):
    """The operator copies a report's plan and complexity onto the conversation, whose schema
    bounds them: one past those bounds has every write of its status refused, and it says it is
    running for good. A step's state, Job, comment and spend are the operator's to write."""
    cluster.turn(turn=3)
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        report(outcome="plan-written", **{"complexity": 2, "plan": [planned()], **fields})))
    assert (answer.status_code, answer.json()) == (400, {"reason": "bad-report"})
    assert cluster.patched == []


def test_the_longest_plan_a_planner_may_write_is_taken_whole(cluster, http):
    cluster.turn(turn=3)
    plan = [planned(order=i + 1, role="r" * 253, objective="o" * 2000) for i in range(10)]
    answer = http.post("/report", headers=AUTH, content=json.dumps(
        report(outcome="plan-written", plan=plan, complexity=3)))
    assert answer.status_code == 204, answer.json()
    kept = last_turn(cluster)["plan"]
    assert [(s["role"], s["order"], s["objective"]) for s in kept] == [
        (s["role"], s["order"], s["objective"]) for s in plan]


def test_a_report_is_written_no_longer_than_its_conversation_can_hold(cluster, http):
    """Whatever the pod sends: the operator keeps the detail three times over in the status,
    whose size the cluster bounds. Cut, not refused: the rest is the turn's to give."""
    cluster.turn(turn=3, step=1)
    cluster.conversation["status"]["lastPush"] = {"turn": 3, "commit": "a" * 40}
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(
        step=1, comment="c" * 50_000, detail="d" * 50_000, reasons=["r" * 50_000],
        commits=[f"feat: {i}" for i in range(500)])))
    assert answer.status_code == 204, answer.json()
    last = last_turn(cluster)
    assert len(last["comment"]) < 6100 and len(last["detail"]) == 4000
    assert [len(r) for r in last["reasons"]] == [1000]
    assert last["commits"] == [f"feat: {i}" for i in range(450, 500)]


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"outcome": "reported-done"}'],
                         ids=["not-json", "not-an-object", "no-turn"])
def test_a_report_that_cannot_be_read_is_refused(cluster, http, body):
    cluster.turn()
    answer = http.post("/report", headers=AUTH, content=body)
    assert (answer.status_code, answer.json()) == (400, {"reason": "bad-report"})
    assert cluster.patched == []


def test_a_report_past_the_limit_is_refused_unread(cluster, http):
    cluster.turn()
    huge = json.dumps(report(comment="x" * broker_report.LIMIT))
    answer = http.post("/report", headers=AUTH, content=huge)
    assert (answer.status_code, answer.json()) == (413, {"reason": "too-large"})
    assert cluster.patched == []


def test_a_report_from_a_pod_that_is_no_turn_now_is_refused(cluster, http):
    cluster.turn(turn=3, status_turn=4)
    answer = http.post("/report", headers=AUTH, content=json.dumps(report()))
    assert (answer.status_code, answer.json()) == (403, {"reason": "turn-over"})
    assert cluster.patched == []


def test_a_turn_decided_between_the_check_and_the_write_is_not_written(cluster, http,
                                                                       monkeypatch):
    """The write re-checks the turn against the status it writes over: a report must not land
    on a conversation that has moved on since the broker looked."""
    cluster.turn(turn=3)
    real = kube.get_cr

    def decided_meanwhile(plural, namespace, name):
        found = real(plural, namespace, name)
        if plural == kube.CONVERSATIONS and decided_meanwhile.reads > 0:
            found["status"]["phase"] = "Failed"
        decided_meanwhile.reads += 1
        return found

    decided_meanwhile.reads = 0
    monkeypatch.setattr(kube, "get_cr", decided_meanwhile)
    answer = http.post("/report", headers=AUTH, content=json.dumps(report()))
    assert (answer.status_code, answer.json()) == (403, {"reason": "turn-over"})
    assert cluster.patched == []


PUSH = {"turn": 3, "commit": "a" * 40}


def test_a_turn_whose_push_the_broker_relayed_pushed_and_names_its_commits(cluster, http):
    cluster.turn(turn=3)
    cluster.conversation["status"]["lastPush"] = dict(PUSH)
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(
        pushed=False, commits=["feat: x", "test: y"])))
    assert answer.status_code == 204
    last = last_turn(cluster)
    assert (last["pushed"], last["commits"]) == (True, ["feat: x", "test: y"])
    assert cluster.conversation["status"]["lastPush"] == PUSH, "the report wrote the push"


@pytest.mark.parametrize("scm", ["write", "read", "none"])
def test_a_turn_cannot_say_it_pushed_when_the_broker_relayed_no_push(cluster, http, caplog, scm):
    """Not refused: the rest of the report is the turn's to give. Its claim of a push is left
    out, and the broker's log says so."""
    cluster.turn(turn=3, scm=scm)
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(
        pushed=True, commits=["feat: an earlier turn"])))
    assert answer.status_code == 204
    last = last_turn(cluster)
    assert (last["pushed"], last["commits"]) == (False, [])
    assert last["outcome"] == "questions-asked"
    assert any("relayed no push for its turn" in r.getMessage() for r in caplog.records)


def test_an_earlier_turns_push_is_not_this_turns(cluster, http):
    """The branch an earlier turn pushed is where this one found it: this one pushed nothing."""
    cluster.turn(turn=3, scm="read")
    cluster.conversation["status"]["lastPush"] = {**PUSH, "turn": 2}
    cluster.conversation["status"]["lastTurn"] = {
        "turn": 2, "outcome": "reported-done", "pushed": True, "commits": ["feat: x"]}
    answer = http.post("/report", headers=AUTH, content=json.dumps(report(
        pushed=False, commits=[])))
    assert answer.status_code == 204
    assert (last_turn(cluster)["pushed"], last_turn(cluster)["commits"]) == (False, [])


def _older(version: str | None) -> dict[str, str]:
    header = {"Authorization": f"Bearer {TOKEN}"}
    return header if version is None else {**header, RUNNER_VERSION_HEADER: version}


def test_a_runner_of_another_release_is_refused_and_the_issue_told_why(cluster, http):
    """An image an admin built FROM an older runner and did not rebuild runs an old runner under
    a new operator: a report the broker may not read, at best. Refused at its first call,
    before anything is spent -- and the issue says what to rebuild, which a pod log deleted an
    hour later never would."""
    cluster.turn(turn=3, step=1)
    answer = http.get("/whoami", headers=_older("0.0.1-older"))
    assert (answer.status_code, answer.json()) == (403, {"reason": "runner-version"})

    told = last_turn(cluster)
    assert told is not None
    assert (told["turn"], told["step"], told["outcome"]) == (3, 1, "turn-errored")
    assert told["spend"]["amount"] == 0.0
    comment = told["comment"]
    for named in ("0.0.1-older", __version__, RUNNER_IMAGE,
                  f"`{RUNTIME}`", f"FROM `{RELEASE_RUNNER}`"):
        assert named in comment, (named, comment)


def test_a_runner_that_names_no_version_is_refused(cluster, http):
    """A runner image from before this release sends no version at all."""
    cluster.turn(turn=3, step=1)
    answer = http.get("/whoami", headers=_older(None))
    assert answer.status_code == 403
    told = last_turn(cluster)
    assert told is not None and "an earlier release" in told["comment"], told


def test_a_mismatched_runners_report_is_refused_and_does_not_replace_the_brokers(cluster, http):
    """The refused runner reports its crash next: it would replace what the issue must read."""
    cluster.turn(turn=3, step=1)
    http.get("/whoami", headers=_older("0.0.1-older"))
    told = last_turn(cluster)

    answer = http.post("/report", headers=_older("0.0.1-older"),
                       json=report(step=1, outcome="turn-errored", detail="BrokerRefused: 409"))
    assert (answer.status_code, answer.json()) == (403, {"reason": "runner-version"})
    assert last_turn(cluster) == told


def test_a_runner_that_passed_the_old_broker_reports_through_the_new_one(cluster, http):
    """An upgrade replaces the broker while a turn runs: its runner, of the old release, asked
    the old broker who it is and now reports to the new one. Read, as before this check: a turn
    in flight keeps its work and its spend across an upgrade. Only a runner already refused --
    its turn holds the refusal's report -- is refused again."""
    cluster.turn(turn=3, step=1)
    answer = http.post("/report", headers=_older("0.0.1-older"), json=report(step=1))
    assert answer.status_code == 204, answer.json()
    told = last_turn(cluster)
    assert told is not None and told["outcome"] == "reported-done"


def test_the_charts_runtime_is_mended_through_runner_image(cluster, http, monkeypatch):
    """The chart owns its runtime: an edit to it is undone at the next sync or upgrade. So the
    issue names the chart's runner.image instead."""
    monkeypatch.setattr(broker.settings, "default_runtime", RUNTIME)
    cluster.turn(turn=3, step=1)
    http.get("/whoami", headers=_older("0.0.1-older"))
    told = last_turn(cluster)
    assert told is not None
    assert "`runner.image`" in told["comment"] and "point the AgentRuntime" not in told["comment"]


def test_without_the_release_runner_image_the_comment_still_names_the_release(cluster, http,
                                                                              monkeypatch):
    """A broker the chart did not tell its runner image still says what to build FROM."""
    monkeypatch.setattr(broker.settings, "runner_base_image", "")
    cluster.turn(turn=3, step=1)
    http.get("/whoami", headers=_older("0.0.1-older"))
    told = last_turn(cluster)
    assert told is not None
    assert f"the runner image of version {__version__}" in told["comment"]
    assert "FROM `" not in told["comment"] and "FROM ." not in told["comment"]


def test_a_turn_decided_while_its_runner_is_refused_still_refuses_the_runner(cluster, http,
                                                                              monkeypatch):
    """Decided between the pod's identity and the refusal's report: nothing to write, and the
    runner is still told why it may not run."""
    cluster.turn(turn=3, step=1)

    def decided(me, told):
        raise Refused(403, "turn-over", "decided meanwhile")

    monkeypatch.setattr(broker_report, "write", decided)
    answer = http.get("/whoami", headers=_older("0.0.1-older"))
    assert (answer.status_code, answer.json()) == (403, {"reason": "runner-version"})
