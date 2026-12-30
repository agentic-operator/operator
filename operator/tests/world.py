"""A small world to watch the operator decide in.

A cluster in memory -- conversations, workspaces, roles, Jobs and each turn's input Secret,
with real resourceVersion conflicts -- a tracker with a thread and people in it, and the real
OPA from conftest holding the
real policy. Tests drive the real kopf handlers, the way the cluster would wake them, and read
back what the operator wrote, created and said.

Through the handlers rather than ``decide.handle``, on purpose: a handler that is not
registered, or that names its event wrongly, is exactly the kind of bug a test of the function
behind it cannot see.
"""

from __future__ import annotations

import copy
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import kopf
from kubernetes.client.exceptions import ApiException

import gitlab_quick_actions as quick_actions
from agentic_operator.common.jobs import RUNNER_LABELS, read_input
from agentic_operator.models.crd import AgentConversationStatus
from agentic_operator.models.events import Comment, WorkItem
from agentic_operator.models.turn import TurnInput
from agentic_operator.operator import decide
from agentic_operator.operator import main as op
from agentic_operator.providers import gitlab as gitlab_driver
from agentic_operator.providers.base import MergeRequest

NS = "ns"
NAME = "conv"
UID = "conv-uid"
# The broker's Service, as the chart names it in a release called "agentic".
BROKER_SERVICE = "agentic-operator-broker"
GATEWAY_SERVICE = "agentic-operator-gateway"
# The chart's runtime, which a workspace that names none runs in (README.md#runtimes).
DEFAULT_RUNTIME = "claude-agent"
DEFAULT_IMAGE = "ghcr.io/agentic-operator/runner-claude-agent:test"
OPERATOR_ID = "4471"
APPROVER = "9"      # a maintainer: approver under GitLab's default map
MEMBER = "4242"     # a developer: member
REPORTER = "77"     # a reporter: none
STRANGER = "66"     # no member of the project: none


# What a turn's agent says on the issue, where a test does not say otherwise.
TURN_SAID = "What this turn did."


def moment(seconds: float = 0) -> str:
    """Now, or ``seconds`` from now, as GitLab writes it."""
    at = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def workspace(**spec: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tracker": {"gitlab": {
            "projectId": "1", "operatorAccountIdentifier": OPERATOR_ID,
            "tokenSecretRef": {"name": "t", "key": "k"},
            "webhookSecretRef": {"name": "w", "key": "k"},
        }},
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "k"}}},
        "secrets": {},
        "triage": {"roleName": "lead", "approvalCommand": "/go"},
        "seniorityModels": {"1": {"model": "claude-haiku-4-5"}},
    }
    for key, value in spec.items():
        base[key] = value
    return base


def plan(*states: str, roles: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    return [
        {"role": roles[i] if i < len(roles) else "engineer", "level": 1, "order": i + 1,
         "state": state, "objective": f"step {i + 1}"}
        for i, state in enumerate(states)
    ]


@dataclass
class Tracker:
    world: World

    def list_comments(self, work_item_id: str) -> list[Comment]:
        return list(self.world.comments)

    def account_role(self, account: str) -> str:
        self.world.looked_up.append(account)
        if account in self.world.lookup_fails:
            raise ConnectionError("tracker did not answer")
        return self.world.tracker_roles.get(account, "none")

    def self_identity(self) -> str:
        return OPERATOR_ID

    def get_work_item(self, work_item_id: str) -> WorkItem:
        return WorkItem(provider="gitlab", id=work_item_id, project_id="1",
                        title=self.world.title, description=self.world.description)

    def inert(self, text: str) -> str:
        return gitlab_driver.inert(text)

    def visible(self, text: str) -> str:
        return gitlab_driver.visible(text)

    def post_comment(self, work_item_id: str, body: str) -> str:
        """``said`` is what the operator asked to post; the thread holds what GitLab keeps of
        it, sent as the GitLab driver sends it, and ``ran`` what GitLab ran of it."""
        if self.world.comments_fail:
            raise ConnectionError("tracker refused the comment")
        self.world.said.append(body)
        sent = gitlab_driver.inert(body)
        self.world.ran.extend(quick_actions.ran(sent))
        self.world.comments.append(
            Comment(id=str(len(self.world.comments) + 1), author="agentic",
                    author_id=OPERATOR_ID, body=quick_actions.kept(sent), created_at=moment()))
        return str(len(self.world.comments))


MR_URL = "https://gitlab.example/g/p/-/merge_requests/1"


@dataclass
class CodeHost:
    """The workspace's code host, as the operator opens merge requests on it."""

    world: World
    token: str

    def branch_commits(self, branch: str, base: str) -> list[str]:
        self.world.asked_for_commits.append((branch, base, self.token))
        return list(self.world.branch_commits)

    def open_or_update_merge_request(self, source: str, target: str, title: str, body: str,
                                     close_work_item_id: str | None = None) -> MergeRequest:
        if self.world.merge_requests_fail:
            raise ConnectionError("the code host refused the merge request")
        self.world.merge_requests.append({
            "source": source, "target": target, "title": title, "body": body,
            "closes": close_work_item_id, "token": self.token})
        created = not self.world.merge_request_open
        self.world.merge_request_open = True
        return MergeRequest(url=self.world.merge_request_url, created=created)


@dataclass
class World:
    """One conversation and everything around it. ``status`` is what the operator wrote."""

    crs: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    jobs: list[dict[str, Any]] = field(default_factory=list)
    pvcs: list[dict[str, Any]] = field(default_factory=list)
    comments: list[Comment] = field(default_factory=list)
    said: list[str] = field(default_factory=list)
    ran: list[tuple[str, str]] = field(default_factory=list)  # GitLab's quick actions
    events: list[tuple[str, str]] = field(default_factory=list)
    tracker_roles: dict[str, str] = field(default_factory=lambda: {
        APPROVER: "maintainer", MEMBER: "developer", REPORTER: "reporter"})
    lookup_fails: set[str] = field(default_factory=set)
    looked_up: list[str] = field(default_factory=list)  # whose role was asked, in order
    comments_fail: bool = False
    merge_requests: list[dict[str, Any]] = field(default_factory=list)
    merge_requests_fail: bool = False
    # What the code host's branch holds beyond the base, and its merge request.
    branch_commits: list[str] = field(default_factory=list)
    asked_for_commits: list[tuple[str, str, str]] = field(default_factory=list)
    merge_request_open: bool = False
    merge_request_url: str = MR_URL
    # The pods Kubernetes still keeps, as the client lists them.
    pods: list[dict[str, Any]] = field(default_factory=list)
    secrets: dict[tuple[str, str], str] = field(default_factory=dict)
    # Each turn's input, as the operator wrote it: a Secret, by name.
    inputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    title: str = "Expose Prometheus metrics"
    description: str = ""
    # The conversations whose issue's key a launch made sure of, and the namespaces whose model
    # gateway file it wrote (operator/keys.py, operator/gateway.py).
    keys_ensured: list[str] = field(default_factory=list)
    gateway_synced: list[str] = field(default_factory=list)
    # What the gateway last counted, in USD, as the operator keeps it on each issue's key, by
    # conversation (operator/keys.py: record, recorded).
    keys_recorded: dict[str, float] = field(default_factory=dict)
    # The issue's web searches as the operator keeps them on its key (operator/keys.py: searched).
    keys_searched: dict[str, int] = field(default_factory=dict)
    _rv: Any = field(default_factory=lambda: itertools.count(1))

    # --- the cluster -----------------------------------------------------------------------

    def put(self, plural: str, name: str, body: dict[str, Any]) -> None:
        body.setdefault("metadata", {}).update({"name": name, "namespace": NS})
        body["metadata"]["resourceVersion"] = str(next(self._rv))
        self.crs[(plural, name)] = body

    def get_cr(self, plural: str, namespace: str, name: str) -> dict[str, Any]:
        try:
            return copy.deepcopy(self.crs[(plural, name)])
        except KeyError:
            raise ApiException(status=404) from None

    def list_cr(self, plural: str, namespace: str) -> list[dict[str, Any]]:
        return [copy.deepcopy(body) for (kind, _), body in sorted(self.crs.items())
                if kind == plural]

    def patch_cr_status(self, plural: str, namespace: str, name: str, body: dict[str, Any],
                        resource_version: str | None = None) -> dict[str, Any]:
        cr = self.crs[(plural, name)]
        if resource_version is not None and resource_version != cr["metadata"]["resourceVersion"]:
            raise ApiException(status=409)
        _merge(cr.setdefault("status", {}), body)
        cr["metadata"]["resourceVersion"] = str(next(self._rv))
        return copy.deepcopy(cr)

    @property
    def conversation(self) -> dict[str, Any]:
        return self.crs[("agentconversations", NAME)]

    @property
    def status(self) -> AgentConversationStatus:
        return AgentConversationStatus.model_validate(self.conversation.get("status") or {})

    # --- what a runner does ------------------------------------------------------------------

    def reports(self, outcome: str, **report: Any) -> None:
        """The turn's runner reports, as it would: its turn, the outcome, and what its agent has
        to say on the issue, which only a runner that crashed leaves out -- and no amount: what a
        turn spent is the model gateway's count, which the operator reads."""
        status = self.status
        last = {"turn": status.turn, "outcome": outcome,
                "spend": {"inputTokens": 10, "outputTokens": 5, "currency": "USD"},
                **({} if outcome == "turn-errored" else {"comment": TURN_SAID}), **report}
        running = [i for i, s in enumerate(status.plan) if s.state == "running"]
        if running and "step" not in report:
            last["step"] = running[0]
        self.patch_cr_status("agentconversations", NS, NAME, {"lastTurn": last})

    def pushes(self, commit: str, *, turn: int | None = None) -> None:
        """The turn's pod pushes and the code host takes it: the broker records it, as it
        does (tests/test_broker_git.py)."""
        self.patch_cr_status("agentconversations", NS, NAME, {"lastPush": {
            "turn": self.status.turn if turn is None else turn, "commit": commit}})

    def running(self, job_name: str) -> None:
        """A Job the operator started for the turn in progress, labelled and owned as it
        labels and owns them."""
        self.jobs.append({"metadata": {
            "name": job_name, "labels": dict(RUNNER_LABELS), "ownerReferences": [
                {"apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentConversation",
                 "name": NAME, "uid": UID}]}, "status": {}})

    def job(self) -> dict[str, Any] | None:
        turn = self.status.turn
        found = [j for j in self.jobs if j["metadata"]["name"].endswith(f"-t{turn}")]
        return found[-1] if found else None

    def job_ends(self, *, failed: bool = False, reason: str = "BackoffLimitExceeded",
                 message: str | None = None) -> None:
        """The turn's Job ends, and the cluster says so to the operator's Job watch."""
        job = self.job()
        assert job is not None, "no Job for this turn"
        job.setdefault("status", {})["conditions"] = [
            {"type": "Failed" if failed else "Complete", "status": "True",
             "reason": reason if failed else None, "message": message if failed else None}]
        op.on_runner_job(body=kopf.Body(job), namespace=NS)

    def pod_ended(self, *, terminated: str | None = None, memory: str | None = None,
                  reason: str | None = None, disrupted: str | None = None) -> None:
        """The pod the turn's Job ran, as Kubernetes keeps it once it ended: how its container
        terminated, its memory limit, the pod's reason and a disruption, as the client lists
        them."""
        job = self.job()
        assert job is not None, "no Job for this turn"
        self.pods.append({
            "metadata": {"name": f"{job['metadata']['name']}-x7k2p", "labels": {
                **RUNNER_LABELS, "batch.kubernetes.io/job-name": job["metadata"]["name"]}},
            "spec": {"containers": [{"name": "runner", "resources": {
                "limits": {"memory": memory} if memory else None}}]},
            "status": {
                "phase": "Failed", "reason": reason,
                "conditions": [{"type": "DisruptionTarget", "status": "True",
                                "reason": disrupted}] if disrupted else None,
                "container_statuses": [{"name": "runner", "state": {"terminated": {
                    "reason": terminated, "exit_code": 137}}}] if terminated else None,
            },
        })

    def turn_ends(self, outcome: str, **report: Any) -> None:
        self.reports(outcome, **report)
        self.job_ends()

    # --- what people do ------------------------------------------------------------------------

    def created(self, *, by: str | None = MEMBER) -> None:
        self.conversation["spec"]["triggeredBy"] = by
        op.on_conversation_create(name=NAME, namespace=NS)

    def writes(self, body: str, *, by: str = MEMBER) -> None:
        """A comment, whose webhook has not come yet."""
        self.comments.append(Comment(id=str(len(self.comments) + 1), author=f"u{by}",
                                     author_id=by, body=body, created_at=moment()))

    def woken(self) -> None:
        """A comment's webhook came: of one that stands, was edited, or is gone by now."""
        op.on_conversation_poke(name=NAME, namespace=NS,
                                annotations={"agentic-operator.github.io/poke": "comment:x"})

    def says(self, body: str, *, by: str = MEMBER) -> None:
        self.writes(body, by=by)
        self.woken()

    def relabels(self, *, by: str | None = MEMBER) -> None:
        self.conversation["spec"]["triggeredBy"] = by
        op.on_conversation_poke(name=NAME, namespace=NS,
                                annotations={"agentic-operator.github.io/poke": "label:x"})

    # --- reading ---------------------------------------------------------------------------------

    def env(self, job: dict[str, Any] | None = None) -> dict[str, str]:
        job = job or self.job()
        assert job is not None
        [container] = job["spec"]["template"]["spec"]["containers"]
        return {e["name"]: e.get("value") for e in container["env"] if "value" in e}

    def document(self, job: dict[str, Any] | None = None) -> str:
        """What the Job's runner reads: the file its pod mounts, as the operator wrote it."""
        job = job or self.job()
        assert job is not None
        volumes = job["spec"]["template"]["spec"]["volumes"]
        [name] = [v["secret"]["secretName"] for v in volumes if "secret" in v]
        assert name in self.inputs, f"the Job mounts {name}, which nobody wrote"
        document = read_input(self.inputs[name].get("data"))
        assert document is not None, f"{name} holds no input"
        return document

    def input(self, job: dict[str, Any] | None = None) -> TurnInput:
        return TurnInput.model_validate_json(self.document(job))

    @property
    def state(self) -> str | None:
        return self.status.state

    @property
    def announced(self) -> list[str]:
        """What the operator said for itself: all but the comments of the turns' agents."""
        return [s for s in self.said if TURN_SAID not in s]


def _merge(target: dict[str, Any], patch: dict[str, Any]) -> None:
    """A merge patch, as the API server applies one (RFC 7386): objects merge key by key, at
    every depth; null removes; anything else, lists included, replaces. A world that replaced
    whole top-level keys could never show a field surviving a write that did not mention it."""
    for key, value in patch.items():
        if value is None:
            target.pop(key, None)
        elif isinstance(value, dict):
            if not isinstance(target.get(key), dict):
                target[key] = {}
            _merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def plan_posted(world: World) -> None:
    """The planner's turn ended with its plan in the thread, as the operator's comment."""
    world.comments.append(Comment(id="1", author="agentic", author_id=OPERATOR_ID,
                                  body="**Plan**\n1. engineer"))


def build(monkeypatch: Any, engine: decide.Engine, *, ws: dict[str, Any] | None = None,
          status: dict[str, Any] | None = None, triggered_by: str | None = MEMBER,
          advance: str = "", role_levels: tuple[int, ...] = (1,)) -> World:
    """A world with one conversation in ``status``, its workspace and roles."""
    world = World()
    world.put("agentworkspaces", "ws", {"spec": ws or workspace()})
    world.put("agentruntimes", DEFAULT_RUNTIME,
              {"spec": {"agent": "claude-agent", "image": DEFAULT_IMAGE}})
    for role in ("lead", "triage", "engineer", "reviewer"):
        world.put("agentroles", role, {"spec": {
            "displayName": role, "discipline": role, "systemPromptTemplate": "x",
            "availableLevels": list(role_levels)}})
    world.put("agentconversations", NAME, {
        "apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentConversation",
        # As Kubernetes writes it: whole seconds.
        "metadata": {"uid": UID, "creationTimestamp": moment()[:19] + "Z"},
        "spec": {"workspaceRef": "ws", "workItem": {"id": "7"}, "triggeredBy": triggered_by},
        "status": status or {},
    })

    class _Batch:
        @staticmethod
        def create_namespaced_job(namespace: str, body: dict[str, Any]) -> None:
            if any(j["metadata"]["name"] == body["metadata"]["name"] for j in world.jobs):
                raise ApiException(status=409)
            world.jobs.append(body)

        @staticmethod
        def list_namespaced_job(namespace: str, label_selector: str) -> Any:
            # The selector applied as the API applies it: a drifted one finds nothing here
            # too, which reads as every running turn's Job being gone.
            wanted = dict(p.split("=", 1) for p in label_selector.split(",") if p)
            items = []
            for job in world.jobs:
                meta = job["metadata"]
                labels = meta.get("labels") or {}
                if any(labels.get(k) != v for k, v in wanted.items()):
                    continue
                items.append({
                    "metadata": {"name": meta["name"], "owner_references": [
                        {"uid": o["uid"]} for o in meta.get("ownerReferences", [])]},
                    # The client's spelling: snake_case.
                    "spec": {"active_deadline_seconds":
                             (job.get("spec") or {}).get("activeDeadlineSeconds")},
                    "status": job.get("status") or {},
                })
            return type("L", (), {"to_dict": lambda self: {"items": items}})()

    class _Core:
        @staticmethod
        def create_namespaced_persistent_volume_claim(namespace: str, body: Any) -> None:
            world.pvcs.append(body)

        # Secrets as the API serves them: a name taken is a 409, a name missing a 404.
        @staticmethod
        def create_namespaced_secret(namespace: str, body: dict[str, Any]) -> None:
            if body["metadata"]["name"] in world.inputs:
                raise ApiException(status=409)
            world.inputs[body["metadata"]["name"]] = copy.deepcopy(body)

        @staticmethod
        def replace_namespaced_secret(name: str, namespace: str,
                                          body: dict[str, Any]) -> None:
            if name not in world.inputs:
                raise ApiException(status=404)
            world.inputs[name] = copy.deepcopy(body)

        @staticmethod
        def read_namespaced_secret(name: str, namespace: str) -> Any:
            if name not in world.inputs:
                raise ApiException(status=404)
            return type("Secret", (), {"data": dict(world.inputs[name].get("data") or {})})()

        @staticmethod
        def delete_namespaced_secret(name: str, namespace: str) -> None:
            if world.inputs.pop(name, None) is None:
                raise ApiException(status=404)

        @staticmethod
        def list_namespaced_pod(namespace: str, label_selector: str) -> Any:
            # The selector applied as the API applies it, as for Jobs.
            wanted = dict(p.split("=", 1) for p in label_selector.split(",") if p)
            items = [copy.deepcopy(p) for p in world.pods
                     if all(((p.get("metadata") or {}).get("labels") or {}).get(k) == v
                            for k, v in wanted.items())]
            return type("L", (), {"to_dict": lambda self: {"items": items}})()

    monkeypatch.setattr(op.kube, "get_cr", world.get_cr)
    monkeypatch.setattr(op.kube, "list_cr", world.list_cr)
    monkeypatch.setattr(op.kube, "get_cluster_cr",
                        lambda plural, name: world.get_cr(plural, "", name))
    monkeypatch.setattr(op.kube, "patch_cr_status", world.patch_cr_status)
    monkeypatch.setattr(op.kube, "secret_value",
                        lambda ns, name, key: world.secrets.get((name, key), "token"))
    monkeypatch.setattr(op.kube, "batch", lambda: _Batch())
    monkeypatch.setattr(op.kube, "core", lambda: _Core())
    monkeypatch.setattr(decide, "tracker_provider", lambda ws, token: Tracker(world))
    monkeypatch.setattr(decide, "scm_provider", lambda ws, token: CodeHost(world, token))
    monkeypatch.setattr(op.kopf, "event",
                        lambda body, type, reason, message: world.events.append((type, reason)))
    monkeypatch.setattr(op, "ENGINE", engine)
    monkeypatch.setattr(op.settings, "workflow_advance", advance)
    monkeypatch.setattr(op.settings, "broker_service", BROKER_SERVICE)
    monkeypatch.setattr(op.settings, "gateway_service", GATEWAY_SERVICE)
    # The issue's key and the gateway's file are tests/test_gateway_config.py's and
    # tests/test_keys.py's to watch; here each launch only records that it asked for both.
    world.keys_ensured = []
    world.gateway_synced = []
    monkeypatch.setattr(op.keys, "ensure",
                        lambda ns, conv, ws: world.keys_ensured.append(conv) or "world-key")
    monkeypatch.setattr(op.gateway, "sync", lambda ns: world.gateway_synced.append(ns) or True)
    world.keys_recorded, world.keys_searched = {}, {}

    def record(ns: str, conv: str, usd: float, searches: int) -> None:
        world.keys_recorded[conv], world.keys_searched[conv] = usd, searches

    monkeypatch.setattr(op.keys, "record", record)
    monkeypatch.setattr(op.keys, "recorded", lambda ns, conv: world.keys_recorded.get(conv))
    monkeypatch.setattr(op.keys, "searched", lambda ns, conv: world.keys_searched.get(conv, 0))
    # The gateway's count of the issue's spend: unreadable here unless a test reads it
    # (tests/test_metered_spend.py). The runner reports no amount, so a turn the gateway could
    # not be read for has spent an unknown amount.
    monkeypatch.setattr(op.gateway, "spent_usd", lambda ns, conv: None)
    return world
