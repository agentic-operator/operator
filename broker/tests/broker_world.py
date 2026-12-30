"""A cluster as the broker reads it: the API server's token reviews, pods, Jobs, conversations,
workspaces, roles, skills and Secrets -- with the client's own object types for pods and Jobs,
so what the broker reads is shaped as the API serves it.

``Cluster.turn`` makes one runner pod and everything it hangs off, consistently: the token is
bound to the pod, the pod is the Job's, the Job is the conversation's, and the conversation is
at that turn. A test then breaks one link and says what the broker must do.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.broker import fetch
from agentic_operator.common import jobs

NAMESPACE = "agentic"
TOKEN = "pod-token"
WORKSPACE = "ws"
CONVERSATION = "ws-issue-7"
PLANNER = "lead"
# The runtime the pod runs in, and its image, as the operator labels and builds it.
RUNTIME = "kotlin"
RUNNER_IMAGE = "registry.example/agents/runner-kotlin:1"


def workspace_spec(**overrides: Any) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "tracker": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "gl", "key": "t"}}},
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "push", "key": "t"}}},
        "secrets": {},
        "triage": {"roleName": PLANNER},
        "conversation": {"branchPrefix": "agentic/issue-"},
        "skills": ["superpowers"],
    }
    spec.update(overrides)
    return spec


@dataclass
class Cluster:
    reviews: dict[str, Any] = field(default_factory=dict)
    pods: dict[str, client.V1Pod] = field(default_factory=dict)
    jobs_: dict[str, client.V1Job] = field(default_factory=dict)
    crs: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    secrets: dict[tuple[str, str], str] = field(default_factory=dict)
    patched: list[dict[str, Any]] = field(default_factory=list)
    unavailable: set[str] = field(default_factory=set)
    reviewed: list[str] = field(default_factory=list)

    # --- what the broker calls -----------------------------------------------------------------

    def review_token(self, token: str, audience: str) -> Any:
        self.reviewed.append(token)
        if "review" in self.unavailable:
            raise ApiException(status=500, reason="Internal Server Error")
        found = self.reviews.get(token)
        if found is None:
            return SimpleNamespace(authenticated=False, audiences=[], user=None,
                                   error="invalid bearer token")
        review = copy.deepcopy(found)
        # The API server reviews for the audience it is asked about, and names it back when
        # the token was issued for it.
        review.audiences = [a for a in review.issued_for if a == audience]
        if not review.audiences:
            review.authenticated = False
        return review

    def read_namespaced_pod(self, name: str, namespace: str) -> client.V1Pod:
        return self._one(self.pods, name, namespace, "pod")

    def read_namespaced_job(self, name: str, namespace: str) -> client.V1Job:
        return self._one(self.jobs_, name, namespace, "job")

    def get_cr(self, plural: str, namespace: str, name: str) -> dict[str, Any]:
        if plural in self.unavailable:
            raise ApiException(status=500, reason="Internal Server Error")
        if namespace != NAMESPACE or (plural, name) not in self.crs:
            raise ApiException(status=404, reason="Not Found")
        return copy.deepcopy(self.crs[(plural, name)])

    def patch_cr_status(self, plural: str, namespace: str, name: str, status: dict[str, Any],
                        resource_version: str | None = None) -> dict[str, Any]:
        """As ``kube.patch_cr_status``: a JSON merge patch of the status (RFC 7386), as the API
        server applies one -- at every depth, a key the patch leaves out is kept and a null
        deletes it. Only so can a test see a report that left an old one's keys behind."""
        self.patched.append(copy.deepcopy(status))
        obj = self.crs[(plural, name)]
        obj["status"] = _merge(obj.get("status") or {}, copy.deepcopy(status))
        return obj

    def secret_value(self, namespace: str, name: str, key: str) -> str:
        if (name, key) not in self.secrets:
            raise KeyError(f"key {key!r} not in secret {namespace}/{name}")
        return self.secrets[(name, key)]

    def _one(self, store: dict[str, Any], name: str, namespace: str, what: str) -> Any:
        if what in self.unavailable:
            raise ApiException(status=500, reason="Internal Server Error")
        if namespace != NAMESPACE or name not in store:
            raise ApiException(status=404, reason="Not Found")
        return copy.deepcopy(store[name])

    # --- the world ------------------------------------------------------------------------------

    def turn(self, *, turn: int = 3, step: int | None = None, role: str = "engineer",
             scm: str = "write", phase: str = "Running", status_turn: int | None = None,
             spec: dict[str, Any] | None = None, token: str = TOKEN) -> str:
        """A runner pod for ``turn`` of the conversation, on plan step ``step`` (the planner's
        turn when None), whose role may ``scm``. Returns the pod's token."""
        conv_uid, job_uid, pod_uid = "conv-uid", "job-uid", "pod-uid"
        job = f"{CONVERSATION}-{role if step is not None else PLANNER}-l1-t{turn}"
        plan = [{"role": "engineer", "level": 1, "order": i + 1, "state": "pending"}
                for i in range(3)]
        if step is not None:
            plan[step].update(role=role, state="running", jobName=job)
        self.crs[(kube.CONVERSATIONS, CONVERSATION)] = {
            "metadata": {"name": CONVERSATION, "uid": conv_uid, "resourceVersion": "1"},
            "spec": {"workspaceRef": WORKSPACE, "workItem": {"id": "7"}},
            "status": {"turn": turn if status_turn is None else status_turn, "phase": phase,
                       "plan": plan, "branch": "agentic/issue-7"},
        }
        self.crs[(kube.WORKSPACES, WORKSPACE)] = {"spec": spec or workspace_spec()}
        for name in {role, PLANNER}:
            self.crs[(kube.ROLES, name)] = {"spec": {
                "displayName": name, "discipline": name, "systemPromptTemplate": "x",
                "capabilities": {"scm": scm}}}
        self.jobs_[job] = client.V1Job(metadata=client.V1ObjectMeta(
            name=job, namespace=NAMESPACE, uid=job_uid, owner_references=[
                client.V1OwnerReference(api_version=f"{kube.GROUP}/{kube.VERSION}",
                                        kind="AgentConversation", name=CONVERSATION,
                                        uid=conv_uid, controller=True)]))
        pod = f"{job}-abcde"
        self.pods[pod] = client.V1Pod(metadata=client.V1ObjectMeta(
            name=pod, namespace=NAMESPACE, uid=pod_uid,
            labels={**jobs.RUNNER_LABELS, jobs.LABEL_TURN: str(turn),
                    jobs.LABEL_RUNTIME: RUNTIME, "batch.kubernetes.io/job-name": job},
            owner_references=[client.V1OwnerReference(
                api_version="batch/v1", kind="Job", name=job, uid=job_uid, controller=True)]),
            spec=client.V1PodSpec(containers=[client.V1Container(name="runner",
                                                                 image=RUNNER_IMAGE)]))
        self.reviews[token] = SimpleNamespace(
            authenticated=True, issued_for=[jobs.BROKER_AUDIENCE], audiences=[], error=None,
            user=SimpleNamespace(
                username=f"system:serviceaccount:{NAMESPACE}:role-engineer",
                extra={"authentication.kubernetes.io/pod-name": [pod],
                       "authentication.kubernetes.io/pod-uid": [pod_uid]}))
        return token

    @property
    def pod(self) -> client.V1Pod:
        [only] = self.pods.values()
        return only

    @property
    def job(self) -> client.V1Job:
        [only] = self.jobs_.values()
        return only

    @property
    def conversation(self) -> dict[str, Any]:
        return self.crs[(kube.CONVERSATIONS, CONVERSATION)]


def _merge(target: Any, patch: Any) -> Any:
    if not isinstance(patch, dict):
        return patch
    merged = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        else:
            merged[key] = _merge(merged.get(key), value)
    return merged


def install(monkeypatch: Any, cluster: Cluster) -> Cluster:
    """Point every cluster call the broker makes at ``cluster``."""
    monkeypatch.setattr(kube, "load_config", lambda: None)
    # The broker's fetch proxy on a port of its own: tests run side by side.
    monkeypatch.setattr(fetch, "PORT", 0)
    monkeypatch.setattr(kube, "review_token", cluster.review_token)
    monkeypatch.setattr(kube, "core", lambda: cluster)
    monkeypatch.setattr(kube, "batch", lambda: cluster)
    monkeypatch.setattr(kube, "get_cr", cluster.get_cr)
    monkeypatch.setattr(kube, "patch_cr_status", cluster.patch_cr_status)
    monkeypatch.setattr(kube, "secret_value", cluster.secret_value)
    return cluster
