"""A workspace's turns run in its AgentRuntime's image (README.md#runtimes).

The failures this file exists to prevent: a workspace that names a runtime and still runs the
chart's image -- without the toolchain it was given a runtime for -- and a turn that starts, and
spends, in an image nobody offered. Through the operator's real handlers (tests/world.py).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import kopf
import pytest
import yaml
from kubernetes.client.exceptions import ApiException

from agentic_operator.common import jobs
from agentic_operator.common.config import Settings
from agentic_operator.operator import main as op
from world import DEFAULT_IMAGE, DEFAULT_RUNTIME, build, plan, workspace

ROOT = Path(__file__).resolve().parents[1]
CRDS = ROOT / "deploy/chart/agentic-operator/crds"
KOTLIN = "registry.example/agents/runner-kotlin:1"


def _image(job: dict[str, Any]) -> str:
    [container] = job["spec"]["template"]["spec"]["containers"]
    return str(container["image"])


def _runtime_labels(job: dict[str, Any]) -> tuple[str, str]:
    return (job["metadata"]["labels"][jobs.LABEL_RUNTIME],
            job["spec"]["template"]["metadata"]["labels"][jobs.LABEL_RUNTIME])


# --- the image a turn runs in ------------------------------------------------------------------


def test_a_turn_runs_in_its_workspaces_runtime_image(monkeypatch, engine):
    """The runtime's image, not the chart's: a Kotlin repository's runtime has the JDK."""
    w = build(monkeypatch, engine, ws=workspace(runtimeName="kotlin"))
    w.put("agentruntimes", "kotlin", {"spec": {"agent": "claude-agent", "image": KOTLIN}})
    w.created()
    [job] = w.jobs
    assert _image(job) == KOTLIN
    # The broker names the runtime when it refuses a runner of another release.
    assert _runtime_labels(job) == ("kotlin", "kotlin")


def test_a_workspace_that_names_no_runtime_runs_the_charts(monkeypatch, engine):
    w = build(monkeypatch, engine)
    w.created()
    [job] = w.jobs
    assert _image(job) == DEFAULT_IMAGE
    assert _runtime_labels(job) == (DEFAULT_RUNTIME, DEFAULT_RUNTIME)


@pytest.mark.parametrize("named", [True, False])
def test_a_missing_runtime_starts_no_turn_and_says_why(monkeypatch, engine, named):
    """No image to run, so no turn -- and the issue says which runtime and who fixes it, where a
    Job pulling nothing would leave a lost runner and a pod event nobody reads."""
    w = build(monkeypatch, engine, ws=workspace(runtimeName="kotlin") if named else workspace())
    if not named:
        del w.crs[("agentruntimes", DEFAULT_RUNTIME)]
    w.created()
    assert w.jobs == []
    said = "\n".join(w.said)
    if named:
        assert "`runtimeName` is `kotlin`, and no AgentRuntime has that name" in said, said
    else:
        assert f"the chart's default AgentRuntime, `{DEFAULT_RUNTIME}`, is missing" in said, said


def test_a_runtime_deleted_mid_conversation_stops_the_next_turn(monkeypatch, engine):
    """Read at every turn, not when the conversation began: the world changes between turns."""
    w = build(monkeypatch, engine, ws=workspace(runtimeName="kotlin"), status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("done", "pending")})
    w.says("next step please")
    assert w.jobs == []
    assert any("no AgentRuntime has that name" in s for s in w.said), w.said

    w.put("agentruntimes", "kotlin", {"spec": {"agent": "claude-agent", "image": KOTLIN}})
    w.says("next step please")
    [job] = w.jobs
    assert _image(job) == KOTLIN


# --- the CRDs this needs ------------------------------------------------------------------------


def _installed(drop_runtime_name: bool = False, without_runtimes: bool = False) -> Any:
    """``kube.crd`` as the cluster answers: this release's CRDs, or older ones."""
    files = {f"{yaml.safe_load(p.read_text())['metadata']['name']}": p for p in CRDS.glob("*.yaml")}

    def crd(name: str) -> dict[str, Any]:
        if without_runtimes and name == f"agentruntimes.{op.kube.GROUP}":
            raise ApiException(status=404)
        found: dict[str, Any] = yaml.safe_load(files[name].read_text())
        if drop_runtime_name and name == f"agentworkspaces.{op.kube.GROUP}":
            spec = found["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
            del spec["properties"]["runtimeName"]
        return found
    return crd


def _startup(monkeypatch: Any) -> None:
    monkeypatch.setattr(op, "ENGINE", op.ENGINE)  # startup sets it; put it back after
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "load_policy", lambda url: None)
    monkeypatch.setattr(op.settings, "broker_service", "agentic-operator-broker")
    monkeypatch.setattr(op.settings, "gateway_service", "agentic-operator-gateway")
    monkeypatch.setattr(op.settings, "gateway_config_secret", "agentic-operator-gateway-config")
    monkeypatch.setattr(op.gateway, "sync", lambda namespace: True)


@pytest.mark.parametrize("older, says", [
    ({"without_runtimes": True}, "agentruntimes"),
    ({"drop_runtime_name": True}, "runtimeName"),
])
def test_the_operator_does_not_start_without_the_runtime_crds(monkeypatch, caplog, older, says):
    """Helm never upgrades CRDs. Without the AgentRuntime CRD no turn could start; with an
    AgentWorkspace CRD that lacks runtimeName, the API server prunes it on apply, and the
    workspace silently runs on the default runtime -- without the toolchain it named one for.
    Through the startup handler, which is what runs it."""
    _startup(monkeypatch)
    monkeypatch.setattr(op.kube, "crd", _installed(**older))
    with pytest.raises(kopf.PermanentError, match=says):
        op.startup()
    assert any("apply the chart's CRDs" in r.getMessage() for r in caplog.records)

    monkeypatch.setattr(op.kube, "crd", _installed())
    op.startup()  # this release's CRDs: it starts


# --- the runtime the chart names ------------------------------------------------------------


def test_the_operator_reads_the_charts_runtime_name(monkeypatch):
    monkeypatch.setenv("DEFAULT_RUNTIME", "house")
    assert Settings.from_env().default_runtime == "house"


def test_a_workspace_that_names_no_runtime_runs_the_one_the_chart_names(monkeypatch, engine):
    """Whatever the chart calls its runtime, not a name written into the operator."""
    monkeypatch.setattr(op.settings, "default_runtime", "house")
    w = build(monkeypatch, engine)
    w.put("agentruntimes", "house", {"spec": {"agent": "claude-agent", "image": KOTLIN}})
    w.created()
    [job] = w.jobs
    assert _image(job) == KOTLIN
    assert _runtime_labels(job) == ("house", "house")
