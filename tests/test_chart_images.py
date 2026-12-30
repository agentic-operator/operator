"""The images the chart runs: each of ours is its app's, built from the app's directory
(docs/DESIGN.md#build-and-release), named ``{registry}/<app>:{tag}``; every other is its maker's
own, public, at the build the chart pins."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from test_chart_policy import CHART, REQUIRED, render

APP_VERSION = yaml.safe_load((CHART / "Chart.yaml").read_text())["appVersion"]
REGISTRY = "ghcr.io/agentic-operator"
APPS = ("operator", "receiver", "broker", "runner-claude-agent")


def _images(docs: list[dict[str, Any]]) -> set[str]:
    found = set()
    for doc in docs:
        spec = doc.get("spec", {})
        if doc["kind"] == "AgentRuntime":
            found.add(spec["image"])
        pod = spec.get("template", {}).get("spec", {}) or spec.get("jobTemplate", {}).get(
            "spec", {}).get("template", {}).get("spec", {})
        for container in [*pod.get("containers", []), *pod.get("initContainers", [])]:
            found.add(container["image"])
    return found


def test_every_image_is_an_apps_or_its_makers(tmp_path: Path):
    """An app's under a name the release does not publish is a pod that cannot pull; anyone
    else's under our registry is one we would have to publish again (the maintainer's call,
    2026-12-21: the model gateway comes straight from its maker, as OPA does)."""
    images = _images(render(tmp_path))
    ours = {image for image in images if image.startswith(f"{REGISTRY}/")}
    assert ours == {f"{REGISTRY}/{app}:{APP_VERSION}" for app in APPS}
    assert {image.split(":")[0] for image in images - ours} == {
        "openpolicyagent/opa", "cr.agentgateway.dev/agentgateway"}


def test_an_upgrade_that_kept_the_old_values_fails_at_render():
    """`helm upgrade --reuse-values` keeps the old chart's values. From before v0.28.0-dev they
    name no broker image: the chart refuses to render, instead of installing an image name no
    registry holds. From a later one they name a gateway image, which is refused too
    (tests/test_chart_gateway.py)."""
    args = ["helm", "template", "t", str(CHART), *REQUIRED, "--set", "image.broker=null"]
    done = subprocess.run(args, capture_output=True, text=True)
    assert done.returncode != 0 and "image.broker" in done.stderr
