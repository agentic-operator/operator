"""Whose work this is and under which license, wherever it goes: LICENSE, NOTICE and
THIRD_PARTY_NOTICES (docs/DESIGN.md#license-and-notices).

What only an image can show -- that it holds the three files, and that THIRD_PARTY_NOTICES is true
of it -- is check 4 (docker/check-image.sh).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import tomllib
import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "deploy" / "chart" / "agentic-operator"
APPS = ("operator", "receiver", "broker", "runner-claude-agent")


def test_every_place_names_the_same_holder():
    """Whoever passes this on keeps the names in LICENSE and NOTICE; package tools and
    ``helm show chart`` read theirs from metadata. One left behind names another owner. No
    address goes with the name: metadata is copied to where nobody can take it back from."""
    [holder] = re.findall(r"^ +Copyright (\d{4} .+)$", (ROOT / "LICENSE").read_text(), re.M)
    name = holder.partition(" ")[2]
    assert f"\nCopyright {holder}\n" in (ROOT / "NOTICE").read_text()
    dists = [*ROOT.glob("*/pyproject.toml"), *ROOT.glob("shared/*/pyproject.toml")]
    assert len(dists) == 7
    for path in dists:
        assert tomllib.loads(path.read_text())["project"]["authors"] == [{"name": name}], path
    [maintainer] = yaml.safe_load((CHART / "Chart.yaml").read_text())["maintainers"]
    assert maintainer["name"] == name and "email" not in maintainer
    license_section = (ROOT / "README.md").read_text().partition("\n## License\n")[2]
    assert f"Copyright {holder.partition(' ')[0]} [{name}]({maintainer['url']})" in license_section


def test_the_chart_carries_the_license():
    """``helm package`` packs the chart's directory: whoever pulls the chart has no repository
    around it. Helm and Artifact Hub read the license from this file."""
    for name in ("LICENSE", "NOTICE"):
        assert (CHART / name).read_text() == (ROOT / name).read_text(), name


def test_the_notices_sections_are_for_images_there_are():
    """Check 4 takes the sections whose heading names its image: a heading that names none, after
    a renamed app or a typo, would drop its whole section from the check."""
    headings = re.findall(r"^In (.+):$", (ROOT / "THIRD_PARTY_NOTICES").read_text(), re.M)
    assert headings[0] == "every image"
    named = [app for heading in headings[1:] for app in re.split(r", | and ", heading)]
    assert sorted(named) == sorted(APPS)


def test_the_markdown_purge_keeps_every_license(tmp_path):
    """No image holds Markdown but what a license requires, and a dependency may call that
    anything: LICENCE.md, THIRD-PARTY-NOTICES.md. Each Dockerfile's own purge, run on a package
    that has them all: deleting one would ship the package against its license, in silence."""
    kept = {"LICENSE.md", "LICENCE.md", "COPYING.md", "COPYRIGHT.md", "NOTICE.md", "AUTHORS.md",
            "THIRD-PARTY-NOTICES.md", "bundled_licenses.md"}
    for app in APPS:
        text = (ROOT / app / "Dockerfile").read_text().replace("\\\n", " ")
        [purge] = re.findall(r"find /usr/local/lib/python3\.\d+/site-packages (.+? -delete)", text)
        site = tmp_path / app
        for name in (*(f"package/{name}" for name in kept), "package/README.md",
                     "package/skills/SKILL.md", "package.dist-info/licenses/vendored.md"):
            (site / name).parent.mkdir(parents=True, exist_ok=True)
            (site / name).write_text("text")
        subprocess.run(["sh", "-c", f"find '{site}' {purge}"], check=True)
        assert {path.name for path in site.rglob("*.md")} == kept | {"vendored.md"}, app
