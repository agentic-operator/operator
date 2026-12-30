"""Builders for the per-conversation PVC, the per-turn runner Job and the turn's input.

A turn's runner learns everything about its turn from its input (``models.turn.TurnInput``), a
Secret the operator writes before it creates the Job and the Job mounts read-only. A Secret,
not a ConfigMap: it holds the issue's text and the role's agentOptions, which a ConfigMap would
show to anyone who may ``view`` the namespace.

Everything else a turn does beyond its own pod goes through the broker (docs/DESIGN.md#the-broker):
git, the workspace's skills, the turn's report and web fetch. The pod reaches it with a token
only the broker accepts, mounted where the runner reads it; it gets no other ServiceAccount
token, so it cannot call the API server. Its model calls go to the model gateway
(docs/DESIGN.md#the-model-gateway), with its issue's key: good at the gateway only, for the
issue's models and budget. Its env holds where its input, the broker and the gateway are, and
that key by ``valueFrom.secretKeyRef``, so it is never rendered into the Job's manifest. The
Anthropic key stays with the gateway; the tracker's and the code host's tokens and the
comment-signing key with the operator and the broker.
"""

from __future__ import annotations

import base64
from typing import Any

from agentic_operator.common import gateway

# Where the runner reads its input: the Secret's one key, mounted as a file.
ENV_INPUT = "AGENTIC_INPUT"
INPUT_DIR = "/etc/agentic"
INPUT_KEY = "turn.json"
INPUT_PATH = f"{INPUT_DIR}/{INPUT_KEY}"
# What the API server accepts in one Secret, in bytes: its data, as decoded.
INPUT_LIMIT = 1024 * 1024

# The issue's model key, from its Secret (operator/keys.py): the CLI sends it to the model
# gateway as a bearer token, and the gateway, which holds the Anthropic key, accepts it for the
# issue's models and budget only (docs/DESIGN.md#the-model-gateway).
ENV_MODEL_KEY = "ANTHROPIC_AUTH_TOKEN"
# What the CLI would send instead, from a role's agentOptions.env: the runner removes it.
ENV_ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY"

# --- the model gateway --------------------------------------------------------------------------
# Where the runner finds the gateway: the address and the named port Kubernetes sets for its
# Service, as references the kubelet fills in, as for the broker.
ENV_GATEWAY_HOST = "AGENTIC_GATEWAY_HOST"
ENV_GATEWAY_PORT = "AGENTIC_GATEWAY_PORT"
# The broker's fetch proxy, which the CLI's web fetch goes through: its Service port, by name.
ENV_BROKER_FETCH_PORT = "AGENTIC_BROKER_FETCH_PORT"
BROKER_FETCH_PORT_NAME = "fetch"

# --- the broker -----------------------------------------------------------------------------
# The audience of the one ServiceAccount token a runner's pod holds. The API server refuses a
# token for any other audience, so this one is good at the broker and nowhere else; the broker
# asks the API server to review it for exactly this audience. One definition for both sides.
BROKER_AUDIENCE = "agentic-broker"
BROKER_TOKEN_DIR = "/var/run/secrets/agentic-operator.github.io/broker"
BROKER_TOKEN_KEY = "token"
BROKER_TOKEN_PATH = f"{BROKER_TOKEN_DIR}/{BROKER_TOKEN_KEY}"
# How long the token lives. The kubelet replaces the file before it expires, and the runner reads
# it for every request, so a turn longer than this keeps working.
BROKER_TOKEN_SECONDS = 3600
# The broker's Service port, by name: Kubernetes sets <SERVICE>_SERVICE_PORT_<NAME> for it.
BROKER_PORT_NAME = "http"
# Where the runner finds the broker: the address and port Kubernetes sets for the broker's
# Service in every pod of its namespace, referenced so the kubelet fills them in. No DNS.
ENV_BROKER_HOST = "AGENTIC_BROKER_HOST"
ENV_BROKER_PORT = "AGENTIC_BROKER_PORT"
# The turn a pod is, as the broker reads it from the pod. The pod cannot change its labels: it
# has no API access. Which conversation it belongs to the broker reads from the pod's owners,
# which Kubernetes keeps: a label naming it would be one more thing to keep in step, and a
# conversation's name can be longer than a label's value may be.
LABEL_TURN = "agentic-operator.github.io/turn"
# The AgentRuntime the turn runs in: the broker names it when it refuses a runner of another
# release, so the issue says which runtime's image to rebuild (README.md#runtimes).
LABEL_RUNTIME = "agentic-operator.github.io/runtime"

DEFAULT_WORKDIR = "/workspace"


def env_value(name: str, value: Any) -> dict[str, Any]:
    return {"name": name, "value": str(value)}


def env_secret(name: str, secret_name: str, key: str) -> dict[str, Any]:
    return {"name": name, "valueFrom": {"secretKeyRef": {"name": secret_name, "key": key}}}


def broker_env(service: str) -> list[dict[str, Any]]:
    """Where a runner finds the broker: the address and the named port Kubernetes sets for the
    broker's Service in every pod of its namespace, as references the kubelet fills in when the
    pod starts. Never resolved here, so a Service recreated at another address is the one the
    next turn reaches. A reference to a Service that does not exist is left as written, which
    the runner refuses (``runner.broker``)."""
    prefix = service.upper().replace("-", "_")
    port = BROKER_PORT_NAME.upper().replace("-", "_")
    fetch = BROKER_FETCH_PORT_NAME.upper().replace("-", "_")
    return [
        {"name": ENV_BROKER_HOST, "value": f"$({prefix}_SERVICE_HOST)"},
        {"name": ENV_BROKER_PORT, "value": f"$({prefix}_SERVICE_PORT_{port})"},
        {"name": ENV_BROKER_FETCH_PORT, "value": f"$({prefix}_SERVICE_PORT_{fetch})"},
    ]


def gateway_env(service: str) -> list[dict[str, Any]]:
    """Where a runner finds the model gateway: as ``broker_env``, from its Service's variables."""
    prefix = service.upper().replace("-", "_")
    port = gateway.PORT_NAME.upper().replace("-", "_")
    return [
        {"name": ENV_GATEWAY_HOST, "value": f"$({prefix}_SERVICE_HOST)"},
        {"name": ENV_GATEWAY_PORT, "value": f"$({prefix}_SERVICE_PORT_{port})"},
    ]


def input_name(conversation: str, turn: int) -> str:
    """The Secret holding one turn's input. Named by turn, so a turn's pod can never mount the
    turn before it, and the operator finds it again from the conversation alone."""
    return f"{conversation}-t{turn}-input"


def build_input(name: str, namespace: str, document: str) -> dict[str, Any]:
    """The Secret a turn's runner reads its input from. ``document`` is the input's JSON, sent
    base64-encoded as a Secret's data is: plain ASCII on the wire, whatever the issue's script,
    so the request stays near the size of the input itself."""
    return {
        "apiVersion": "v1",
        "kind": "Secret",
        "type": "Opaque",
        "metadata": {"name": name, "namespace": namespace},
        "data": {INPUT_KEY: base64.b64encode(document.encode()).decode()},
    }


def read_input(data: dict[str, str] | None) -> str | None:
    """The input's JSON from a Secret's data as the API serves it, or None if it holds none."""
    encoded = (data or {}).get(INPUT_KEY)
    return base64.b64decode(encoded).decode() if encoded is not None else None


def build_pvc(name: str, namespace: str, storage_class: str | None, size: str) -> dict[str, Any]:
    spec: dict[str, Any] = {
        "accessModes": ["ReadWriteOnce"],
        "resources": {"requests": {"storage": size}},
    }
    if storage_class:
        spec["storageClassName"] = storage_class
    return {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": name, "namespace": namespace},
        "spec": spec,
    }


# Every runner Job and its pod carry this label, and the operator's Job watch and its current-Job
# lookup both select on it. One definition, because a spelling that drifted in any one place
# would leave the watch looking at nothing -- silently, with every runner still running.
RUNNER_LABELS: dict[str, str] = {"app": "agentic-runner"}
RUNNER_SELECTOR = ",".join(f"{k}={v}" for k, v in RUNNER_LABELS.items())


def build_job(
    *,
    name: str,
    namespace: str,
    image: str,
    service_account: str | None,
    workdir: str,
    pvc_name: str,
    input_secret: str,
    env: list[dict[str, Any]],
    turn: int,
    runtime: str,
    # The role's capabilities.scm. A role that may not reach the repository gets a scratch
    # volume of its own instead of the conversation's: the checkout earlier turns left there is
    # the repository, and the broker refusing its fetch would protect nothing if the pod could
    # read the volume.
    scm: str = "write",
    resources: dict[str, Any] | None = None,
    active_deadline_seconds: int = 3600,
    # An hour after a turn finishes, Kubernetes deletes the Job and its Pod with it. Every
    # turn of every conversation creates one, and ownerReference cleanup only fires when the
    # CONVERSATION goes -- which can be days and many turns later -- so without a TTL the
    # namespace fills with completed Jobs.
    #
    # The cost is that `kubectl logs` has nothing after that hour: a turn that failed earlier
    # is diagnosed from status.conditions, status.message and the issue thread instead. That
    # is survivable because the agent's account of its turn goes to the thread rather than only
    # the log, but it is the reason raw runner output has a one-hour half-life.
    ttl_seconds: int = 3600,
) -> dict[str, Any]:
    container: dict[str, Any] = {
        "name": "runner",
        "image": image,
        "command": ["agentic-runner"],
        "env": [env_value(ENV_INPUT, INPUT_PATH), *env],
        "volumeMounts": [
            {"name": "work", "mountPath": workdir},
            {"name": "input", "mountPath": INPUT_DIR, "readOnly": True},
            {"name": "broker-token", "mountPath": BROKER_TOKEN_DIR, "readOnly": True},
        ],
        # The runner executes an LLM agent over untrusted issue text, so harden the container:
        # no privilege escalation and drop all Linux capabilities.
        "securityContext": {
            "allowPrivilegeEscalation": False,
            "capabilities": {"drop": ["ALL"]},
        },
    }
    if resources:
        container["resources"] = resources
    work: dict[str, Any] = (
        {"emptyDir": {}} if scm == "none" else {"persistentVolumeClaim": {"claimName": pvc_name}}
    )
    pod_spec: dict[str, Any] = {
        "restartPolicy": "Never",
        # No token the API server accepts: the pod's only one is the broker's, below. What the
        # runner Role used to let a pod write -- any field of any conversation's status --
        # it now asks the broker for, about its own turn only.
        "automountServiceAccountToken": False,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": 1000,
            "fsGroup": 1000,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [container],
        "volumes": [
            {"name": "work", **work},
            {"name": "input", "secret": {"secretName": input_secret}},
            {"name": "broker-token", "projected": {"sources": [{"serviceAccountToken": {
                "audience": BROKER_AUDIENCE,
                "expirationSeconds": BROKER_TOKEN_SECONDS,
                "path": BROKER_TOKEN_KEY,
            }}]}},
        ],
    }
    if service_account:
        pod_spec["serviceAccountName"] = service_account
    labels = {**RUNNER_LABELS, LABEL_TURN: str(turn), LABEL_RUNTIME: runtime}
    return {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {"name": name, "namespace": namespace, "labels": dict(labels)},
        "spec": {
            # Never retried. A turn spends money and posts comments; a second pod ran the same
            # turn again on the same allowance -- past the per-issue cap, with the first pod's
            # spend never recorded. A turn that fails is the policy's to answer
            # (turn-errored, runner-lost), not Kubernetes' to repeat.
            "backoffLimit": 0,
            "activeDeadlineSeconds": active_deadline_seconds,
            "ttlSecondsAfterFinished": ttl_seconds,
            "template": {
                "metadata": {"labels": dict(labels)},
                "spec": pod_spec,
            },
        },
    }
