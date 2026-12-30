"""The chart's runtime: the image a workspace that names none runs in (README.md#runtimes).

What breaks here is a seam: the operator told one name for the chart's runtime while the chart
installs another, so no workspace that names none ever starts a turn; or the broker telling an
admin to rebuild FROM their own custom image instead of this release's runner image.
"""

from __future__ import annotations

from typing import Any

import yaml

from test_chart_policy import CHART, one, render

APP_VERSION = yaml.safe_load((CHART / "Chart.yaml").read_text())["appVersion"]
RELEASE_RUNNER = f"ghcr.io/agentic-operator/runner-claude-agent:{APP_VERSION}"
KOTLIN = "registry.example/agents/runner-kotlin:1"


def _runtimes(docs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [d for d in docs if d["kind"] == "AgentRuntime"]


def _env(docs: list[dict[str, Any]], container: str) -> dict[str, Any]:
    [found] = [c for d in docs if d["kind"] == "Deployment"
               for c in d["spec"]["template"]["spec"]["containers"] if c["name"] == container]
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in found.get("env", [])}


def test_the_chart_offers_its_runtime_to_every_workspace(tmp_path):
    """Cluster-scoped, as the CRD is: an AgentRuntime in a namespace would be refused."""
    [runtime] = _runtimes(render(tmp_path))
    assert runtime["metadata"]["name"] == "claude-agent"
    assert "namespace" not in runtime["metadata"]
    assert runtime["spec"] == {"agent": "claude-agent", "image": RELEASE_RUNNER}


def test_runner_image_sets_the_charts_runtime_image(tmp_path):
    """What runner.image always meant -- the image of every turn that names no other -- now
    through the chart's runtime."""
    [runtime] = _runtimes(render(tmp_path, {"runner": {"image": KOTLIN}}))
    assert runtime["spec"]["image"] == KOTLIN


def test_the_operator_is_told_the_name_the_chart_gives_its_runtime(tmp_path):
    docs = render(tmp_path)
    [runtime] = _runtimes(docs)
    operator = _env(docs, "operator")
    assert operator["DEFAULT_RUNTIME"] == runtime["metadata"]["name"]
    assert "RUNNER_IMAGE" not in operator  # the image comes from the runtime


def test_the_broker_names_the_release_runner_image_even_with_runner_image_set(tmp_path):
    """The image a mismatched runner's admin rebuilds FROM is this release's, whatever image the
    chart's runtime runs."""
    docs = render(tmp_path, {"runner": {"image": KOTLIN}})
    assert _env(docs, "broker")["RUNNER_BASE_IMAGE"] == RELEASE_RUNNER


def test_the_operator_may_read_runtimes_and_change_none(tmp_path):
    """Runtimes are the cluster admins': the operator reads the one a turn names, nothing more."""
    role = one(render(tmp_path), "ClusterRole", "agentic-operator-operator")
    verbs = {verb for rule in role["rules"] if "agentruntimes" in rule["resources"]
             for verb in rule["verbs"]}
    assert verbs == {"get"}


def test_the_broker_is_told_the_name_the_chart_gives_its_runtime(tmp_path):
    """So its refusal tells an admin to mend the chart's runtime through runner.image."""
    docs = render(tmp_path)
    [runtime] = _runtimes(docs)
    assert _env(docs, "broker")["DEFAULT_RUNTIME"] == runtime["metadata"]["name"]
