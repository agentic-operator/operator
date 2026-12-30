"""A release is built only from a commit that passes the tests.

The failure this exists to prevent: the release workflow built and published the images and the
chart from a tag while CI ran separately on the branch, and nothing waited for it -- a tag on a
commit with failing tests would have published anyway.

Structural on purpose: the guard is the wiring between two workflows, which no run of the
suite can observe.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from conftest import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text())
    return doc


def _triggers(doc: dict[str, Any]) -> dict[str, Any]:
    # YAML 1.1 -- PyYAML -- reads the key "on" as the boolean true.
    found: dict[str, Any] = doc.get("on", doc.get(True)) or {}
    return found


def _waits_for(jobs: dict[str, Any], job: str) -> set[str]:
    needs = jobs[job].get("needs") or []
    direct = {needs} if isinstance(needs, str) else set(needs)
    return direct.union(*(_waits_for(jobs, n) for n in direct)) if direct else set()


def _run_as_github_does(step: dict[str, Any], expressions: dict[str, str], cwd: Path,
                        **env: str) -> None:
    """A step's script, each expression's value put in its place before any shell reads it."""
    def filled(text: str) -> str:
        return re.sub(r"\$\{\{ *([\w.]+) *\}\}", lambda found: expressions[found[1]], text)

    given = {name: filled(value) for name, value in step.get("env", {}).items()}
    subprocess.run(["bash", "-e", "-c", filled(step["run"])], cwd=cwd, check=True,
                   env={"PATH": os.environ["PATH"], **env, **given})


def test_every_release_job_waits_for_the_tests():
    jobs = _workflow("release.yml")["jobs"]
    assert jobs["test"].get("uses") == "./.github/workflows/ci.yml"
    unguarded = sorted(j for j in jobs if j != "test" and "test" not in _waits_for(jobs, j))
    assert not unguarded, f"these release jobs run whether or not the tests pass: {unguarded}"


def test_the_release_runs_the_same_gate_as_ci_not_a_copy():
    """A copy would drift from what CI checks; the release calls CI itself."""
    ci = _workflow("ci.yml")
    assert "workflow_call" in _triggers(ci)
    runs = " ".join(step.get("run", "") for job in ci["jobs"].values() for step in job["steps"])
    for check in ("pytest", "mypy", "ruff check", "opa test", "helm lint"):
        assert check in runs, f"the gate no longer runs {check}"


@pytest.mark.parametrize(("event", "typed", "ref", "version"), [
    ("push", "", "v0.30.0", "0.30.0"),
    ("workflow_dispatch", "0.31.0-dev", "main", "0.31.0-dev"),
    ("workflow_dispatch", "$(touch ran)", "main", "$(touch ran)"),
])
def test_the_version_typed_into_a_release_is_never_run(event, typed, ref, version, tmp_path):
    """GitHub writes an expression's value into the script itself, so what someone types into the
    release's form would run as part of it. From the environment it is only ever a value."""
    [step] = _workflow("release.yml")["jobs"]["prepare"]["steps"]
    output = tmp_path / "output"
    _run_as_github_does(step, {"github.event_name": event, "inputs.version": typed}, tmp_path,
                        GITHUB_EVENT_NAME=event, GITHUB_REF_NAME=ref, GITHUB_OUTPUT=str(output))
    assert output.read_text() == f"version={version}\n"
    assert [path.name for path in tmp_path.iterdir()] == ["output"]


@pytest.mark.parametrize(("version", "prerelease"), [("0.30.0", False), ("0.31.0-dev", True)])
def test_only_a_dev_version_is_a_prerelease(version, prerelease, tmp_path):
    """GitHub shows a prerelease as unfinished and never as the latest. Every release was marked
    as one: true of each -dev tag, and not of v0.30.0, the first the public installs."""
    steps = _workflow("release.yml")["jobs"]["notes"]["steps"]
    [publish] = [step for step in steps if "gh release create" in step.get("run", "")]
    gh = tmp_path / "gh"
    gh.write_text('#!/bin/sh\necho "$@" > "$(dirname "$0")/asked"\n')
    gh.chmod(0o755)
    _run_as_github_does(publish, {"needs.prepare.outputs.version": version,
                                  "secrets.GITHUB_TOKEN": "", "github.repository_owner": "owner"},
                        ROOT, PATH=f"{tmp_path}:{os.environ['PATH']}")
    asked = (tmp_path / "asked").read_text().split()
    assert asked[:3] == ["release", "create", f"v{version}"]
    assert bool({"--prerelease", "--prerelease=true"} & set(asked)) is prerelease
