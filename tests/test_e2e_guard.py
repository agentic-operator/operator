"""Nothing the release ships holds the end-to-end suite's code.

The suite's mocks stand in for GitLab and for the model; in a shipped image they would be a
stand-in waiting to be pointed at. So no product code imports them, no production Dockerfile
copies them, and the release builds only the production Dockerfiles -- the e2e images carry
local tags and are never pushed.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).parent.parent


def test_no_product_code_refers_to_the_e2e_suite():
    sources = [*ROOT.glob("*/src/**/*.py"), *ROOT.glob("shared/*/src/**/*.py")]
    found = [str(path.relative_to(ROOT)) for path in sources
             if re.search(r"^\s*(import|from)\s+e2e\b|\be2e/", path.read_text(), re.MULTILINE)]
    assert found == []


def test_no_production_image_copies_the_e2e_suite():
    found = [str(path.relative_to(ROOT))
             for path in [*ROOT.glob("*/Dockerfile"), *ROOT.glob("shared/*/Dockerfile")]
             if "e2e" in path.read_text()]
    assert found == []


def test_the_release_builds_only_the_four_apps():
    """The e2e suite's driver and mocks are bake targets too: the release names the apps, one
    at a time, and nothing else."""
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    images = release["jobs"]["images"]
    assert images["strategy"]["matrix"]["app"] == [
        "operator", "receiver", "broker", "runner-claude-agent"]
    [bake] = [step for step in images["steps"]
              if str(step.get("uses", "")).startswith("docker/bake-action")]
    assert bake["with"]["targets"] == "${{ matrix.app }}"
