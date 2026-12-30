"""Which build produced this, and is what I am looking at current?

Neither question was answerable from a cluster. `__version__` was a hardcoded "0.1.0" that
nothing ever updated -- v0.2.0-dev still said so -- and no status carried a generation, so a
spec the operator had not reconciled looked identical to one it had.
"""


import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_the_version_is_not_a_hardcoded_string():
    """A literal here is invisible drift: it is never wrong at review time, only in production."""
    source = (ROOT / "shared/common/src/agentic_operator/common/version.py").read_text()
    literals = re.findall(r'__version__\s*=\s*"([^"]+)"', source)
    assert literals == [], f"__version__ must be resolved, not written as a literal: {literals}"
    assert "importlib.metadata" in source


def test_every_image_bakes_the_release_string():
    """Miss one Dockerfile and that app reports a different version from its siblings."""
    for app in ("operator", "receiver", "broker", "runner-claude-agent"):
        text = (ROOT / app / "Dockerfile").read_text()
        assert "ARG VERSION" in text, f"{app} image does not accept the release version"
        assert "ENV AGENTIC_OPERATOR_VERSION=$VERSION" in text, f"{app} does not carry it"


def test_the_release_workflow_passes_the_version_to_the_build():
    """docker-bake.hcl hands its VERSION variable to every app's build as the build-arg."""
    wf = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    [bake] = [step for step in wf["jobs"]["images"]["steps"]
              if str(step.get("uses", "")).startswith("docker/bake-action@")]
    assert bake["env"]["VERSION"] == "${{ needs.prepare.outputs.version }}"
    assert "args       = { VERSION = VERSION }" in (ROOT / "docker-bake.hcl").read_text()


def test_the_chart_and_every_distribution_declare_the_same_placeholder():
    """All are overwritten at release. If they drift, the development build lies twice."""
    chart = yaml.safe_load((ROOT / "deploy/chart/agentic-operator/Chart.yaml").read_text())
    pyprojects = [*ROOT.glob("*/pyproject.toml"), *ROOT.glob("shared/*/pyproject.toml")]
    assert len(pyprojects) == 7, pyprojects
    for path in pyprojects:
        declared = re.search(r'^version\s*=\s*"([^"]+)"', path.read_text(), re.M)
        assert declared, f"{path} has no version"
        assert str(chart["version"]) == declared.group(1) == str(chart["appVersion"]), path


def test_the_release_workflow_stamps_every_version_it_ships():
    """Miss one and the artifacts disagree about what they are."""
    wf = (ROOT / ".github/workflows/release.yml").read_text()
    assert "pyproject.toml" in wf, "the package version is never stamped, so images lie"
    assert "Chart.yaml" in wf, "the chart version is never stamped"
