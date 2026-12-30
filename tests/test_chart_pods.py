"""Every pod of the operator's meets Kubernetes' restricted Pod Security Standard.

The operator's and the receiver's containers lacked two settings the others had. A namespace that
enforces the standard, as a hardened cluster's do, refused both pods; anywhere else, whoever broke
into the receiver, the one part the internet reaches, was left a way to more privileges: the base
image's setuid programs.

The rules are the standard's own (kubernetes.io/docs/concepts/security/pod-security-standards).
The end-to-end suite has the API server hold every pod to them, a turn's included
(e2e/bootstrap.py).
"""

from __future__ import annotations

from typing import Any

import pytest

from agentic_operator.common import jobs
from test_chart_policy import render

VOLUMES = {"configMap", "csi", "downwardAPI", "emptyDir", "ephemeral", "persistentVolumeClaim",
           "projected", "secret"}


def _turn(scm: str) -> dict[str, Any]:
    job = jobs.build_job(name="j", namespace="ns", image="img", service_account="role-engineer",
                         workdir="/workspace", pvc_name="c", input_secret="i", env=[], turn=1,
                         runtime="claude-agent", scm=scm)
    return dict(job["spec"]["template"]["spec"])


def _refused(pod: dict[str, Any]) -> list[str]:
    """What the restricted level refuses in a pod's spec."""
    shared = pod.get("securityContext") or {}
    why = [f"pod: {field}" for field in ("hostNetwork", "hostPID", "hostIPC") if pod.get(field)]
    why += [f"volume {v['name']}" for v in pod.get("volumes", []) if set(v) - {"name"} - VOLUMES]
    for container in [*pod.get("initContainers", []), *pod["containers"]]:
        own = container.get("securityContext") or {}
        either = {**shared, **own}
        capabilities = own.get("capabilities") or {}
        why += [f"{container['name']}: {rule}" for rule, held in {
            "allowPrivilegeEscalation": own.get("allowPrivilegeEscalation") is False,
            "capabilities.drop": "ALL" in capabilities.get("drop", []),
            "capabilities.add": set(capabilities.get("add", [])) <= {"NET_BIND_SERVICE"},
            "privileged": not own.get("privileged"),
            "runAsNonRoot": either.get("runAsNonRoot") is True,
            "runAsUser": either.get("runAsUser") != 0,
            "seccompProfile": (either.get("seccompProfile") or {}).get("type") in (
                "RuntimeDefault", "Localhost"),
            "hostPort": not any(p.get("hostPort") for p in container.get("ports", [])),
        }.items() if not held]
    return why


def test_every_pod_of_the_chart_meets_the_restricted_standard(tmp_path):
    pods = {doc["metadata"]["name"]: doc["spec"]["template"]["spec"]
            for doc in render(tmp_path) if doc["kind"] in ("Deployment", "Job")}
    assert set(pods) == {"agentic-operator", "agentic-operator-receiver",
                         "agentic-operator-broker", "agentic-operator-gateway",
                         "agentic-operator-policy-check"}
    assert {name: _refused(pod) for name, pod in pods.items() if _refused(pod)} == {}


@pytest.mark.parametrize("scm", ["write", "none"])
def test_a_turns_pod_meets_the_restricted_standard(scm):
    assert _refused(_turn(scm)) == []
