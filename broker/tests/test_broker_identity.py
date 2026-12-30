"""The broker takes a pod for the turn the cluster says it is, and for nothing it claims.

What this file exists to prevent: a pod that is not its conversation's current turn -- or not a
runner's at all -- being served as one. Each test starts from a consistent world
(``broker_world.Cluster.turn``) and breaks one link in it: the token, the pod, its Job, the
conversation, the turn, the role. Through ``identity.resolve``, the one function every request
goes through.
"""

from __future__ import annotations

import pytest
from kubernetes import client

from agentic_operator import kube
from agentic_operator.broker import identity
from agentic_operator.broker.identity import Refused
from agentic_operator.common import jobs
from broker_world import CONVERSATION, NAMESPACE, PLANNER, TOKEN, Cluster, install, workspace_spec


@pytest.fixture
def cluster(monkeypatch) -> Cluster:
    return install(monkeypatch, Cluster())


def _refused(token: str = TOKEN, namespace: str = NAMESPACE) -> Refused:
    with pytest.raises(Refused) as caught:
        identity.resolve(token, namespace)
    return caught.value


# --- who it is ------------------------------------------------------------------------------------


def test_a_planning_turn_is_its_workspaces_planner_on_no_step(cluster):
    cluster.turn(turn=3, step=None)
    me = identity.resolve(TOKEN, NAMESPACE)
    assert (me.conversation, me.turn, me.step, me.role, me.scm) == (
        CONVERSATION, 3, None, PLANNER, "write")


def test_a_steps_turn_is_the_step_its_job_was_recorded_on(cluster):
    cluster.turn(turn=5, step=1, role="security", scm="read")
    me = identity.resolve(TOKEN, NAMESPACE)
    assert (me.turn, me.step, me.role, me.scm) == (5, 1, "security", "read")


def test_the_branch_is_worked_out_from_the_workspace_not_taken_from_the_status(cluster):
    """The broker lets a turn push this branch and no other. A status that names another --
    written from a report an injected agent sent -- must not move it: the next turn could push
    to main."""
    cluster.turn()
    cluster.conversation["status"]["branch"] = "main"
    assert identity.resolve(TOKEN, NAMESPACE).branch == "agentic/issue-7"


def test_what_a_role_may_do_is_read_from_its_agentrole_now(cluster):
    """Not from anything the pod carries: an AgentRole narrowed while a turn runs narrows it."""
    cluster.turn(step=0, role="engineer", scm="write")
    assert identity.resolve(TOKEN, NAMESPACE).scm == "write"
    cluster.crs[(kube.ROLES, "engineer")]["spec"]["capabilities"]["scm"] = "none"
    assert identity.resolve(TOKEN, NAMESPACE).scm == "none"


@pytest.mark.parametrize("scm", ["admin", "", "WRITE"])
def test_a_capability_the_broker_does_not_know_gives_no_access(cluster, scm):
    """Unread, it must not mean the most."""
    cluster.turn(step=0, scm=scm)
    assert identity.resolve(TOKEN, NAMESPACE).scm == "none"


def test_a_role_without_capabilities_may_write_as_the_crd_defaults(cluster):
    cluster.turn(step=0)
    del cluster.crs[(kube.ROLES, "engineer")]["spec"]["capabilities"]
    assert identity.resolve(TOKEN, NAMESPACE).scm == "write"


# --- the token ------------------------------------------------------------------------------------


def test_a_token_the_api_server_does_not_know_is_refused(cluster):
    cluster.turn()
    assert _refused(token="forged").reason == "token-refused"


def test_a_token_the_review_does_not_authenticate_is_refused_whatever_else_it_says(cluster,
                                                                                    monkeypatch):
    """An expired or revoked token: the review may still name the pod and the audience."""
    cluster.turn()
    review = cluster.reviews[TOKEN]
    review.authenticated, review.audiences = False, [jobs.BROKER_AUDIENCE]
    monkeypatch.setattr(kube, "review_token", lambda token, audience: review)
    assert _refused().reason == "token-refused"


def test_a_token_issued_for_another_audience_is_refused(cluster):
    """The pod's own ServiceAccount token, were it mounted: the API server's audience."""
    cluster.turn()
    cluster.reviews[TOKEN].issued_for = ["https://kubernetes.default.svc"]
    assert _refused().reason == "token-refused"


def test_a_review_that_ignores_the_audience_is_not_trusted(cluster, monkeypatch):
    """An authenticator that is not audience-aware authenticates a token for any audience and
    names none back; the broker checks the audience itself."""
    cluster.turn()
    review = cluster.reviews[TOKEN]
    monkeypatch.setattr(kube, "review_token", lambda token, audience: review)
    review.audiences = []
    assert _refused().reason == "token-refused"


def test_a_token_from_another_namespace_is_refused(cluster):
    cluster.turn()
    cluster.reviews[TOKEN].user.username = "system:serviceaccount:elsewhere:role-engineer"
    assert _refused().reason == "wrong-namespace"


@pytest.mark.parametrize("extra", [
    {}, {identity.POD_NAME: ["p"]}, {identity.POD_NAME: ["a", "b"], identity.POD_UID: ["u"]},
], ids=["none", "no-uid", "two-pods"])
def test_a_token_not_bound_to_exactly_one_pod_is_refused(cluster, extra):
    cluster.turn()
    cluster.reviews[TOKEN].user.extra = extra
    assert _refused().reason == "not-a-pod"


def test_a_review_that_fails_is_a_cluster_the_runner_may_wait_for(cluster):
    cluster.turn()
    cluster.unavailable.add("review")
    refused = _refused()
    assert (refused.status, refused.reason) == (503, "cluster-unavailable")


# --- the pod and what owns it ---------------------------------------------------------------------


def test_a_pod_that_is_gone_is_refused(cluster):
    cluster.turn()
    cluster.pods.clear()
    assert _refused().reason == "no-pod"


def test_a_pod_of_the_same_name_that_is_not_the_one_the_token_names_is_refused(cluster):
    """Tokens are bound to a pod's uid; a pod recreated under the same name is another pod."""
    cluster.turn()
    cluster.pod.metadata.uid = "another-uid"
    assert _refused().reason == "not-a-runner"


@pytest.mark.parametrize("labels", [
    {jobs.LABEL_TURN: "3"},
    {**jobs.RUNNER_LABELS},
    {**jobs.RUNNER_LABELS, jobs.LABEL_TURN: "three"},
    {"app": "something-else", jobs.LABEL_TURN: "3"},
], ids=["not-a-runner", "no-turn", "turn-not-a-number", "other-app"])
def test_a_pod_not_labelled_as_a_runners_turn_is_refused(cluster, labels):
    cluster.turn()
    [name] = cluster.pods
    cluster.pods[name].metadata.labels = labels
    assert _refused().reason == "not-a-runner"


def _owner(kind: str, name: str, uid: str, api_version: str,
           controller: bool = True) -> client.V1OwnerReference:
    return client.V1OwnerReference(api_version=api_version, kind=kind, name=name, uid=uid,
                                   controller=controller)


@pytest.mark.parametrize("owners", [
    [],
    [_owner("Job", "x", "job-uid", "batch/v1", controller=False)],
    [_owner("ReplicaSet", "x", "job-uid", "apps/v1")],
], ids=["none", "not-its-controller", "not-a-job"])
def test_a_pod_no_job_controls_is_refused(cluster, owners):
    cluster.turn()
    [name] = cluster.pods
    cluster.pods[name].metadata.owner_references = owners
    assert _refused().reason == "not-a-runner"


def test_a_pod_whose_job_is_gone_is_refused(cluster):
    cluster.turn()
    cluster.jobs_.clear()
    assert _refused().reason == "no-job"


def test_a_job_of_the_same_name_that_is_not_the_pods_is_refused(cluster):
    cluster.turn()
    [name] = cluster.jobs_
    cluster.jobs_[name].metadata.uid = "another-job"
    assert _refused().reason == "not-a-runner"


def test_a_job_no_conversation_controls_is_refused(cluster):
    """A Job of the same shape someone else created: the turn is the conversation's, and only
    a Job it owns is one of its turns."""
    cluster.turn()
    [name] = cluster.jobs_
    cluster.jobs_[name].metadata.owner_references = [
        _owner("CronJob", "x", "conv-uid", "batch/v1")]
    assert _refused().reason == "not-a-runner"


def test_a_pod_left_from_a_deleted_conversation_of_the_same_name_is_refused(cluster):
    """Closed and reopened, an issue's conversation is a new one by the same name, from turn 1:
    a pod of the old one, still running, is not its turn even when the numbers match."""
    cluster.turn(turn=1)
    cluster.conversation["metadata"]["uid"] = "the-new-conversation"
    assert _refused().reason == "not-a-runner"


def test_a_pod_whose_conversation_is_gone_is_refused(cluster):
    cluster.turn()
    del cluster.crs[(kube.CONVERSATIONS, CONVERSATION)]
    assert _refused().reason == "no-conversation"


# --- the turn -------------------------------------------------------------------------------------


def test_a_turn_the_operator_has_not_recorded_yet_is_asked_to_wait(cluster):
    """The operator records a turn just after it creates the turn's Job; a fast pod asks first.
    A distinct answer, so the runner asks again rather than giving up."""
    cluster.turn(turn=4, status_turn=3)
    refused = _refused()
    assert (refused.status, refused.reason) == (identity.NOT_STARTED, "turn-not-started")


@pytest.mark.parametrize("status_turn, phase", [(5, "Running"), (4, "Failed"), (4, "Waiting")],
                         ids=["a-later-turn-started", "stopped", "decided"])
def test_a_turn_already_decided_is_over(cluster, status_turn, phase):
    """Its report would be written over the conversation's next decision."""
    cluster.turn(turn=4, status_turn=status_turn, phase=phase)
    refused = _refused()
    assert (refused.status, refused.reason) == (403, "turn-over")


def test_a_planning_turn_with_no_planner_named_has_no_role(cluster):
    cluster.turn(spec=workspace_spec(triage={}))
    assert _refused().reason == "no-role"


def test_a_turn_whose_agentrole_is_gone_is_refused(cluster):
    cluster.turn(step=0, role="engineer")
    del cluster.crs[(kube.ROLES, "engineer")]
    assert _refused().reason == "no-role"


def test_a_conversation_whose_workspace_is_gone_is_refused(cluster):
    cluster.turn()
    del cluster.crs[(kube.WORKSPACES, "ws")]
    assert _refused().reason == "no-workspace"


@pytest.mark.parametrize("what", ["pod", "job", kube.CONVERSATIONS])
def test_a_cluster_that_does_not_answer_is_not_a_refusal_of_the_pod(cluster, what):
    """A 500 from the API server is no answer about the pod: the runner may ask again."""
    cluster.turn()
    cluster.unavailable.add(what)
    assert _refused().status == 503
