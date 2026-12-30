"""CI and the release, as the monorepo builds them (docs/DESIGN.md#build-and-release): each app
in a job of its own, the four starting together with the parts and the gate, e2e after them on
the images they built, every build through the bake file from the checked-out tree.

Structural on purpose: the wiring between jobs and workflows is what no run of the suite sees.
"""

from __future__ import annotations

import json
import re
from typing import Any

import yaml

from conftest import ROOT

WORKFLOWS = ROOT / ".github" / "workflows"
APPS = ["operator", "receiver", "broker", "runner-claude-agent"]
STAMP = """
for file in $(git ls-files '*pyproject.toml'); do
  if grep -q '^version = ' "$file"; then
    sed -i "0,/^version = /s|^version = .*|version = \\"${VERSION}\\"|" "$file"
  fi
done
"""


def _jobs(name: str) -> dict[str, Any]:
    jobs: dict[str, Any] = yaml.safe_load((WORKFLOWS / name).read_text())["jobs"]
    return jobs


def _bake_steps(name: str) -> list[dict[str, Any]]:
    return [step for job in _jobs(name).values() for step in job.get("steps", [])
            if str(step.get("uses", "")).startswith("docker/bake-action@")]


def test_the_app_jobs_start_together():
    """Built one after another, a push waits for every build in a row (the maintainer's call,
    2026-12-18). Nothing makes the apps, the parts or the gate wait for each other."""
    jobs = _jobs("ci.yml")
    assert [entry["app"] for entry in jobs["app"]["strategy"]["matrix"]["include"]] == APPS
    assert jobs["part"]["strategy"]["matrix"]["part"] == ["common", "kube", "providers"]
    assert jobs["app"]["strategy"]["fail-fast"] is False
    assert [job for job in ("app", "part", "gate") if jobs[job].get("needs")] == []


def test_e2e_waits_for_the_gate_and_the_apps():
    """It runs the images the app jobs built and checked, read from their cache."""
    needs = _jobs("ci.yml")["e2e"]["needs"]
    assert set(needs) == {"gate", "app"}


def test_every_bake_step_builds_the_checked_out_tree():
    """bake-action's default is the Git context: the release would build the commit, not the
    tree it stamped the version into. And each target caches in a scope of its own."""
    for name in ("ci.yml", "release.yml", "e2e-live.yml"):
        steps = _bake_steps(name)
        assert steps, name
        for step in steps:
            assert step["with"]["source"] == "." and step["with"]["files"] == "docker-bake.hcl"
            assert step["env"]["CACHE"] == "gha", (name, step["name"])


def test_ci_checks_every_apps_image():
    runs = " ".join(step.get("run", "") for step in _jobs("ci.yml")["app"]["steps"])
    assert 'sh docker/check-image.sh "${{ matrix.app }}"' in runs


def test_the_release_stamps_every_distribution():
    """Miss one and its part of every image reports the placeholder (tests/test_version.py)."""
    images = _jobs("release.yml")["images"]
    [stamp] = [step for step in images["steps"] if "Stamp" in step.get("name", "")]
    # Every tracked pyproject.toml with a version line, and no filter that could skip one.
    assert stamp["run"].split() == STAMP.split()
    stamped = [path for path in ROOT.rglob("pyproject.toml")
               if not {".git", "out", ".superpowers", "node_modules"} & set(path.parts)
               and re.search(r'^version = "', path.read_text(), re.M)]
    assert len(stamped) == 7, stamped


def test_the_release_proves_and_checks_what_it_published():
    images = _jobs("release.yml")["images"]
    assert images["strategy"]["matrix"]["app"] == APPS
    # The bake file's tag for each app (test_the_apps_group_is_what_the_release_publishes): under
    # another name, the release fails with its images already public and no chart.
    assert images["env"]["IMAGE"] == ("ghcr.io/${{ github.repository_owner }}/${{ matrix.app }}"
                                      ":${{ needs.prepare.outputs.version }}")
    runs = " ".join(step.get("run", "") for step in images["steps"])
    assert "from agentic_operator.common.version import __version__" in runs
    assert 'sh docker/check-image.sh "${{ matrix.app }}" "$IMAGE"' in runs


def test_each_python_apps_job_runs_its_tests():
    """Check 2 runs in CI only because each Python app's job bakes its -test target with its
    image: an entry that lost it would leave that app's tests and mypy unrun, and CI green."""
    job = _jobs("ci.yml")["app"]
    targets = {entry["app"]: entry["targets"] for entry in job["strategy"]["matrix"]["include"]}
    assert targets == {app: f"{app},{app}-test" for app in APPS}
    [bake] = [step for step in job["steps"]
              if str(step.get("uses", "")).startswith("docker/bake-action@")]
    assert bake["with"]["targets"] == "${{ matrix.targets }}"


def test_the_tests_group_is_every_apps_and_parts_tests():
    """`task test-apps` and the release's gate run the `tests` group: one left out is a part
    whose tests nothing runs."""
    bake = json.loads((ROOT / "out" / "bake.json").read_text())
    assert sorted(bake["group"]["tests"]["targets"]) == sorted(
        f"{name}-test" for name in (*APPS, "common", "kube", "providers"))


def test_the_apps_group_is_what_the_release_publishes():
    """`task build` and the end-to-end suite build the `apps` group, and the release its matrix:
    an image in one and not the other is one nobody tried, or one nobody can pull."""
    bake = json.loads((ROOT / "out" / "bake.json").read_text())
    assert bake["group"]["apps"]["targets"] == APPS
    for app in APPS:
        assert bake["target"][app]["tags"] == [f"ghcr.io/agentic-operator/{app}:dev"]


def test_every_list_of_apps_in_a_shell_loop_is_the_apps():
    """`task check-images` and the release's notes name the apps in a loop of their own: one left
    out is an image nobody checked, or one the notes do not name."""
    for name in ("Taskfile.yml", ".github/workflows/release.yml"):
        assert re.findall(r"for app in ([^;]+);", (ROOT / name).read_text()) == [" ".join(APPS)]


def test_the_release_publishes_no_build_record():
    """A published image carries its attestations with it, and the build record buildx attaches
    on GitHub Actions embeds the push event: the pusher's email, the commit message, the
    repository's URLs. A public image would publish them all (found 2026-12-20 on the runner's,
    before it went public). No record, and the release proves none is attached."""
    images = _jobs("release.yml")["images"]
    [bake] = [step for step in images["steps"]
              if str(step.get("uses", "")).startswith("docker/bake-action@")]
    assert bake["with"]["provenance"] is False
    runs = " ".join(step.get("run", "") for step in images["steps"])
    assert "imagetools inspect --raw" in runs and "attestation-manifest" in runs


def test_no_run_publishes_the_event_that_started_it():
    """buildx notes the push event in every build: the pusher's address, each commit's author and
    message. bake-action prints that in the job's log and uploads it with the build's record, and
    on a public repository anyone reads both (found 2026-12-21, in every run since October). The
    release's `provenance: false` keeps it out of the image alone (measured 2026-12-28)."""
    for path in WORKFLOWS.glob("*.yml"):
        workflow = yaml.safe_load(path.read_text())
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("docker/bake-action@"):
                    env = {**workflow.get("env", {}), **job.get("env", {}), **step.get("env", {})}
                    where = (path.name, step["name"])
                    assert env.get("BUILDX_METADATA_PROVENANCE") == "disabled", where
                    assert env.get("DOCKER_BUILD_RECORD_UPLOAD") is False, where
