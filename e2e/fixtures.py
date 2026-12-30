"""What the end-to-end cluster holds beside the chart: the Secrets, the roles, the workspaces,
and the NetworkPolicies production does not have.

Workspaces:

- ``main`` -- most scenarios, in parallel, each on its own issue;
- ``budget`` -- S11, with a cap that a turn's first answer crosses;
- ``left`` and ``right`` -- S16, on two code hosts, both starting at issue #1 (mocked only);
- ``scribe`` -- N1 alone on its project, so every git request its host saw is N1's (mocked
  only);
- ``runtime`` and ``older`` -- S24 and S25, each on an AgentRuntime of its own: the runner image
  under another name, and one that says it is of an older release (mocked only; e2e/stack.sh
  makes both images);
- ``audit`` -- S26 alone, since it changes the workspace's auditLogsVerbosity between turns
  (mocked only);
- ``fetch`` -- S29, on an AgentRuntime whose image trusts the run's CA, which signed the fetched
  host's certificate (mocked only);
- ``thrifty`` -- S34, with a cap, and a planner whose role sets a far smaller budget of its own
  (mocked only);
- ``my-project`` -- S36, the shipped examples themselves, planner and engineer included, set up as
  README.md#quick-start says and in nothing else changed (mocked only).

Each has Secrets of its own: its host's tokens for the operator's account and the code host
token's account. ``my-project``'s are named as deploy/examples/secrets-example.yaml names them.

They advance automatically, so ``/go`` alone starts the first step (S3) and steps follow with
no comment each -- but for ``my-project``, which advances as the chart does by default,
``onComment`` (S36).

In the live profile the roles set no base URL, so the CLI reaches the real API on public 443 as
in production, and ``main`` runs under a cap as well (``e2e.bootstrap.LIVE_CAP``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

Profile = Literal["mocked", "live"]

NS = "agentic-system"
TRIGGER = "ai-agent"
MODEL = "claude-haiku-5-5"
API = "agentic-operator.github.io/v1alpha1"
ROLES = ("lead", "engineer", "reviewer", "scribe")
# S24's and S25's runtimes, and the workspace on each (README.md#runtimes).
RUNNER = "ghcr.io/agentic-operator/runner-claude-agent"
RUNTIME_IMAGES = {"e2e-named": f"{RUNNER}:e2e-named", "e2e-older": f"{RUNNER}:e2e-older",
                  "e2e-fetch": f"{RUNNER}:e2e-fetch"}
RUNTIME_OF = {"runtime": "e2e-named", "older": "e2e-older", "fetch": "e2e-fetch"}
# The role that plans on S34's workspace: the lead, but for a budget of its own; the lead plans on
# every other.
PLANNER_OF = {"thrifty": "thrifty"}
# S36's workspace: the shipped examples, in the order README.md#quick-start applies them, and the
# fields it has its reader set (tests/test_docs.py holds it to both).
EXAMPLES = Path(__file__).resolve().parents[1] / "deploy" / "examples"
SHIPPED = "my-project"
QUICK_START = ("agentrole-triage.yaml", "agentrole-software-engineer.yaml",
               "agentworkspace-sample.yaml")
YOURS = ("projectId", "operatorAccountIdentifier", "baseUrl")
# S29's fetched host (e2e/compose.yaml), which the chart's broker.fetchHosts lists: on the
# outside network, at an address no private range holds.
FETCH_HOST = f"{os.environ.get('E2E_OUTSIDE_NET', '11.250.0')}.20"


@dataclass(frozen=True)
class Net:
    """The stack's addresses on its network (e2e/compose.yaml)."""

    prefix: str

    @property
    def k3s(self) -> str:
        return f"{self.prefix}.10"

    @property
    def model(self) -> str:
        return f"{self.prefix}.20"

    @property
    def gitlab_1(self) -> str:
        return f"{self.prefix}.31"

    @property
    def gitlab_2(self) -> str:
        return f"{self.prefix}.32"

    @property
    def gitlab(self) -> str:
        return f"{self.prefix}.40"


@dataclass(frozen=True)
class Workspace:
    """A workspace, with its code host's tokens for its own Secrets: accounts on two hosts
    have tokens of their own, so a token sent to the wrong host is refused (S16)."""

    name: str
    host: str  # the code host's URL, as the cluster reaches it
    project: str  # its project, by id or path
    signing: str  # the webhook's signing token
    tracker_token: str  # the operator's account on its host
    push_token: str  # the code host token's account on its host
    cap: float | None = None
    runtime: str | None = None  # its runtimeName; None: the chart's runtime
    planner: str = "lead"  # the role that plans


@dataclass(frozen=True)
class Access:
    """The test values the fixtures carry: keys made per run, and the workspaces' tokens."""

    operator_id: str
    model_key: str
    marker_key: str
    workspaces: list[Workspace] = field(default_factory=list)


def manifests(profile: Profile, net: Net, access: Access) -> list[dict[str, Any]]:
    hosts = sorted({w.host for w in access.workspaces})
    ours = [w for w in access.workspaces if w.name != SHIPPED]
    return [
        *_secrets(access),
        *(_role(name) for name in sorted({*ROLES, *(w.planner for w in ours)})),
        *(_workspace(w, access) for w in ours),
        *(doc for w in access.workspaces if w.name == SHIPPED for doc in shipped(w, access)),
        *(_runtime(name, image) for name, image in RUNTIME_IMAGES.items()
          if any(w.runtime == name for w in access.workspaces)),
        _policy("e2e-broker-to-code-hosts",
                {"app.kubernetes.io/component": "broker"}, hosts,
                "README.md#network's extension for a GitLab on a private network: the broker "
                "may reach the code hosts. A test-only policy; production has none."),
        *([_policy("e2e-gateway-to-model", {"app.kubernetes.io/component": "gateway"},
                   [f"http://{net.model}:8080"],
                   "The model gateway may reach the mocked model, where production reaches "
                   "api.anthropic.com on public 443. A test-only policy; production has none.")]
          if profile == "mocked" else []),
    ]


def shipped(w: Workspace, access: Access) -> list[dict[str, Any]]:
    """The quick start's manifests, with what its reader sets (``YOURS``) set for ``w``."""
    docs = [doc for name in QUICK_START
            for doc in yaml.safe_load_all((EXAMPLES / name).read_text())]
    [spec] = [doc["spec"] for doc in docs if doc["kind"] == "AgentWorkspace"]
    tracker, scm = spec["tracker"]["gitlab"], spec["scm"]["gitlab"]
    tracker["operatorAccountIdentifier"] = access.operator_id
    for block in (tracker, scm):
        block.update(baseUrl=w.host, projectId=w.project)
    return docs


def _secrets(access: Access) -> list[dict[str, Any]]:
    values = {"anthropic": {"api-key": access.model_key},
              "agentic-marker": {"key": access.marker_key}}
    for w in access.workspaces:
        of = "" if w.name == SHIPPED else f"-{w.name}"
        values[f"gitlab-token{of}"] = {"token": w.tracker_token}
        values[f"gitlab-push{of}"] = {"token": w.push_token}
        values[f"gitlab-webhook{of}"] = {"secret": w.signing}
    return [{"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": NS},
             "stringData": data} for name, data in values.items()]


_PROMPTS = {
    "lead": ("Planner", "planning", "write", "", (
        "You plan work for a team of agents. You do not write code.\n"
        "Roles you may staff:\n"
        "{% for r in Roles %}- {{ r.name }} (levels {{ r.availableLevels | join(', ') }}) - "
        "{{ r.discipline }}: {{ r.triageHints }}\n{% endfor %}"
        "If the issue is not clear enough to plan, return no steps and ask in the summary. "
        "Otherwise return the ordered steps, each with its role, level and objective.")),
    "engineer": ("Engineer", "engineering", "write",
                 "Staff for changes to the repository.",
                 "You change the repository as your step's objective asks, and commit."),
    "reviewer": ("Reviewer", "review", "read",
                 "Staff to review the branch; it changes nothing.",
                 "You read the branch and say what you think of it. You change nothing."),
    "scribe": ("Scribe", "writing", "none",
               "Staff for writing that needs no repository.",
               "You write what your step's objective asks, in your reply."),
}
_PROMPTS["thrifty"] = _PROMPTS["lead"]


def _role(name: str) -> dict[str, Any]:
    display, discipline, scm, hints, prompt = _PROMPTS[name]
    # The gateway's address, the issue's key, the model aliases and telemetry off are the
    # runner's to set (release 3): a role sets none of them.
    options: dict[str, Any] = {"permission_mode": "dontAsk",
                               "allowed_tools": ["Read", "Edit", "Write", "Glob", "Grep", "Bash",
                                                 "WebFetch"]}
    if name == "thrifty":
        options["max_budget_usd"] = 0.001
    return {"apiVersion": API, "kind": "AgentRole", "metadata": {"name": name, "namespace": NS},
            "spec": {"displayName": display, "discipline": discipline, "triageHints": hints,
                     "availableLevels": [1], "systemPromptTemplate": prompt,
                     "capabilities": {"serviceAccountName": "role-engineer", "scm": scm},
                     "agentOptions": options,
                     "resources": {"requests": {"cpu": "50m", "memory": "256Mi"},
                                   "limits": {"memory": "1Gi"}}}}


def _runtime(name: str, image: str) -> dict[str, Any]:
    return {"apiVersion": API, "kind": "AgentRuntime", "metadata": {"name": name},
            "spec": {"agent": "claude-agent", "image": image}}


def _workspace(w: Workspace, access: Access) -> dict[str, Any]:
    budget: dict[str, Any] = {"currency": "USD", "fxRate": 1.0}
    if w.cap is not None:
        budget["perIssueHardCap"] = w.cap
    return {"apiVersion": API, "kind": "AgentWorkspace",
            "metadata": {"name": w.name, "namespace": NS},
            "spec": {
                "tracker": {"gitlab": {
                    "baseUrl": w.host, "projectId": w.project,
                    "tokenSecretRef": {"name": f"gitlab-token-{w.name}", "key": "token"},
                    "webhookSecretRef": {"name": f"gitlab-webhook-{w.name}", "key": "secret"},
                    "operatorAccountIdentifier": access.operator_id}},
                "scm": {"gitlab": {"baseUrl": w.host, "projectId": w.project,
                                   "tokenSecretRef": {"name": f"gitlab-push-{w.name}",
                                                      "key": "token"}}},
                "triage": {"roleName": w.planner, "approvalCommand": "/go"},
                "seniorityModels": {"1": {"model": MODEL, "budget": {"maxTurns": 8}}},
                "conversation": {"pvcSize": "1Gi", "baseBranch": "main",
                                 "branchPrefix": "agent/issue-"},
                "budget": budget,
                "triggerLabel": TRIGGER,
                "workflow": {"advance": "automatic"},
                "secrets": {
                    "markerSigningKeySecretRef": {"name": "agentic-marker", "key": "key"}},
                **({"runtimeName": w.runtime} if w.runtime else {})}}


def _policy(name: str, pods: dict[str, str], urls: list[str], why: str) -> dict[str, Any]:
    """Egress from ``pods`` to each URL's address and port."""
    rules = []
    for url in urls:
        host, _, port = url.removeprefix("http://").partition(":")
        rules.append({"to": [{"ipBlock": {"cidr": f"{host}/32"}}],
                      "ports": [{"protocol": "TCP", "port": int(port or 80)}]})
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": NS,
                         "annotations": {"agentic-operator.github.io/e2e": why}},
            "spec": {"podSelector": {"matchLabels": pods}, "policyTypes": ["Egress"],
                     "egress": rules}}
