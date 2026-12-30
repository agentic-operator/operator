"""The monorepo's isolation (docs/DESIGN.md#build-and-release): four apps, each built and tested
from its own directory, three shared parts, and no code of one app in another's image. Each test
here exists to fail on a leak.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import tomllib

from isolation import (
    NOTICES,
    POLICY,
    context_violations,
    dists,
    fake_repo,
    import_violations,
    pin_violations,
)

ROOT = Path(__file__).resolve().parents[1]
# The only imports mypy has no types for (measured 2026-12-18); anything else missing is an error.
UNTYPED = {"kubernetes.*", "yaml"}


def test_the_layout_is_four_apps_and_three_parts():
    """An app or a part added or lost here is a decision of its own, and
    docs/DESIGN.md#build-and-release says why."""
    found = dists(ROOT)
    assert set(found) == {"operator", "receiver", "broker", "runner-claude-agent",
                          "common", "kube", "providers"}
    assert {name for name, dist in found.items() if dist.kind == "part"} == {
        "common", "kube", "providers"}


def test_every_subpackage_ships_its_type_marker():
    """Without its marker, mypy in another distribution cannot type the subpackage. With the
    imports below not ignored, that fails mypy instead of quietly making every use of it Any."""
    missing = [str(sub.relative_to(ROOT)) for dist in dists(ROOT).values()
               for sub in sorted(dist.package.iterdir())
               if sub.is_dir() and sub.name != "__pycache__" and not (sub / "py.typed").is_file()]
    assert missing == []


def test_the_namespace_holds_no_code():
    """``agentic_operator`` is a namespace every distribution shares (PEP 420). An
    ``__init__.py`` in one would make it a package of that one, and hide the others'."""
    found = [str(dist.path.relative_to(ROOT)) for dist in dists(ROOT).values()
             if (dist.package / "__init__.py").exists()]
    assert found == []


def test_no_distribution_hides_a_missing_marker():
    """Measured 2026-12-18: with ``ignore_missing_imports`` on, a part that has lost its marker
    leaves mypy passing in the apps that take it, having checked nothing across the seam."""
    configs = {name: dist.path / "pyproject.toml" for name, dist in dists(ROOT).items()}
    configs["(root)"] = ROOT / "pyproject.toml"
    for name, path in configs.items():
        mypy = tomllib.loads(path.read_text()).get("tool", {}).get("mypy", {})
        assert mypy, f"{name}: no [tool.mypy]"
        assert not mypy.get("ignore_missing_imports", False), name
        for override in mypy.get("overrides", []):
            modules = override["module"]
            modules = {modules} if isinstance(modules, str) else set(modules)
            assert modules <= UNTYPED, (name, modules - UNTYPED)


# --- check 3: the imports (each leak shown on a small repository of its own) ---------------------


def _pyproject(name: str, parts: tuple[str, ...] = (), deps: tuple[str, ...] = ()) -> str:
    listed = ", ".join(f'"{part}"' for part in parts)
    required = ", ".join(f'"{dep}"' for dep in deps)
    return (f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = [{required}]\n\n'
            f'[tool.agentic]\nparts = [{listed}]\n')


def _clean(tmp_path: Path, **changed: str) -> Path:
    """Three apps and two parts that keep every rule: common is everyone's, kube the operator's
    and the receiver's. ``changed`` replaces or adds files, by path with ``/`` as ``__``."""
    files = {
        "operator/pyproject.toml": _pyproject("agentic-operator", ("common", "kube")),
        "operator/src/agentic_operator/operator/__init__.py": "",
        "operator/src/agentic_operator/operator/main.py":
            "from agentic_operator.common import logging\nfrom agentic_operator.kube import api\n",
        "operator/tests/test_main.py":
            "from agentic_operator.common import logging\n"
            "from agentic_operator.operator import main\n",
        "receiver/pyproject.toml": _pyproject("agentic-receiver", ("common", "kube")),
        "receiver/src/agentic_operator/receiver/__init__.py": "",
        "receiver/src/agentic_operator/receiver/main.py":
            "import agentic_operator.common.logging\nimport agentic_operator.kube.api\n",
        "runner/pyproject.toml": _pyproject("agentic-runner", ("common",)),
        "runner/src/agentic_operator/runner/__init__.py": "",
        "runner/src/agentic_operator/runner/main.py":
            "from agentic_operator.common import logging\n",
        "shared/common/pyproject.toml": _pyproject("agentic-common"),
        "shared/common/src/agentic_operator/common/__init__.py": "",
        "shared/common/src/agentic_operator/common/logging.py": "",
        "shared/kube/pyproject.toml": _pyproject("agentic-kube", ("common",)),
        "shared/kube/src/agentic_operator/kube/__init__.py": "",
        "shared/kube/src/agentic_operator/kube/api.py":
            "from agentic_operator.common import logging\n",
    }
    files.update({path.replace("__", "/"): text for path, text in changed.items()})
    return fake_repo(tmp_path, files)


def _one(found: list[str], rule: str) -> None:
    assert len(found) == 1 and f"[{rule}]" in found[0], found


def test_the_clean_repository_keeps_every_rule(tmp_path):
    """The fixture the leaks below are added to: without them, nothing is found."""
    assert import_violations(_clean(tmp_path)) == []
    assert pin_violations(_clean(tmp_path)) == []


RUNNER_MAIN = "runner__src__agentic_operator__runner__main.py"
OPERATOR_MAIN = "operator__src__agentic_operator__operator__main.py"
COMMON_LOGGING = "shared__common__src__agentic_operator__common__logging.py"
KUBE_API = "shared__kube__src__agentic_operator__kube__api.py"


def test_a_cross_app_import_is_found(tmp_path):
    repo = _clean(tmp_path, **{OPERATOR_MAIN: "from agentic_operator.common import logging\n"
                               "from agentic_operator.kube import api\n"
                               "from agentic_operator.runner import main\n"})
    _one(import_violations(repo), "cross-app")


def test_a_lazy_import_counts(tmp_path):
    """Imported inside a function, it is still in the image only if the app's own code is."""
    repo = _clean(tmp_path, **{OPERATOR_MAIN: "from agentic_operator.common import logging\n"
                               "from agentic_operator.kube import api\n\n\ndef later():\n"
                               "    import agentic_operator.runner.main\n"})
    _one(import_violations(repo), "cross-app")


def test_a_part_importing_an_app_is_found(tmp_path):
    repo = _clean(tmp_path, **{COMMON_LOGGING: "import agentic_operator.operator.main\n"})
    _one(import_violations(repo), "part-imports-app")


def test_a_part_importing_an_undeclared_part_is_found(tmp_path):
    repo = _clean(tmp_path, **{COMMON_LOGGING: "from agentic_operator.kube import api\n"})
    _one(import_violations(repo), "undeclared-part")


def test_a_declared_part_nothing_needs_is_found(tmp_path):
    repo = _clean(tmp_path, **{KUBE_API: ""})
    _one(import_violations(repo), "unneeded-part")


def test_a_shared_module_one_app_reaches_is_found(tmp_path):
    """Shared is what two apps use: a module only one reaches belongs in that app."""
    repo = _clean(tmp_path, **{
        "shared__common__src__agentic_operator__common__lonely.py": "",
        RUNNER_MAIN: "from agentic_operator.common import logging, lonely\n"})
    _one(import_violations(repo), "one-app-module")


def test_the_runner_takes_common_alone(tmp_path):
    """The runner's image runs model-written code: no tracker driver, no API server client."""
    repo = _clean(tmp_path, **{
        "runner__pyproject.toml": _pyproject("agentic-runner", ("common", "kube")),
        RUNNER_MAIN: "from agentic_operator.common import logging\n"
                     "from agentic_operator.kube import api\n"})
    _one(import_violations(repo), "runner-common-only")


def test_a_test_importing_another_app_is_found(tmp_path):
    """An app's tests run in its own image: another app's code is not there to import."""
    repo = _clean(tmp_path, **{"operator__tests__test_main.py":
                               "from agentic_operator.runner import main\n"})
    _one(import_violations(repo), "test-import")


def test_a_loose_pin_is_found(tmp_path):
    repo = _clean(tmp_path, **{"operator__pyproject.toml": _pyproject(
        "agentic-operator", ("common", "kube"), ("pydantic>=2",))})
    _one(pin_violations(repo), "loose-pin")


def test_two_versions_of_one_package_are_found(tmp_path):
    repo = _clean(tmp_path, **{
        "operator__pyproject.toml": _pyproject(
            "agentic-operator", ("common", "kube"), ("pydantic==2.13.4",)),
        "runner__pyproject.toml": _pyproject("agentic-runner", ("common",), ("Pydantic==2.13.3",))})
    _one(pin_violations(repo), "two-versions")


def test_no_distribution_of_ours_names_another(tmp_path):
    """Named as a dependency, a part of ours would be looked up on an index, where a package of
    the same name can stand in for it."""
    repo = _clean(tmp_path, **{"operator__pyproject.toml": _pyproject(
        "agentic-operator", ("common", "kube"), ("agentic_common==0.1.0",))})
    _one(pin_violations(repo), "ours-as-dependency")


def test_the_tree_keeps_every_rule():
    assert import_violations(ROOT) == []
    assert pin_violations(ROOT) == []


# --- check 1: what each build may see ------------------------------------------------------------

BAKE = ROOT / "out" / "bake.json"


def _bake() -> dict[str, Any]:
    """Bake's own resolution of docker-bake.hcl, inheritance and variables applied."""
    assert BAKE.is_file(), (
        "out/bake.json is missing: `task test` writes it first, with "
        "`CACHE=gha docker buildx bake --print apps tests e2e > out/bake.json`")
    return json.loads(BAKE.read_text())


def test_each_build_sees_its_directory_and_declared_parts_only():
    """An app's build context is its directory; each part it declares is a named context, as are
    the license notices, and nothing else is: no build can copy another app's code. The
    operator's tests alone also take the chart's decision policy, the data its decisions run
    on."""
    assert context_violations(_bake(), ROOT) == []


def _clean_bake() -> dict[str, Any]:
    """The bake file the clean repository above would have."""
    common = {"common": "shared/common"}
    both = {**common, "kube": "shared/kube", "notices": NOTICES}
    runner = {**common, "notices": NOTICES}
    target = {
        "operator": ("operator", both), "operator-test": ("operator", {**both, "policy": POLICY}),
        "receiver": ("receiver", both), "receiver-test": ("receiver", both),
        "runner": ("runner", runner), "runner-test": ("runner", runner),
        "common-test": ("shared/common", {}), "kube-test": ("shared/kube", common)}
    return {"target": {name: {"context": context, "contexts": dict(contexts)}
                       for name, (context, contexts) in target.items()}}


def test_the_clean_bake_file_keeps_every_rule(tmp_path):
    assert context_violations(_clean_bake(), _clean(tmp_path)) == []


def test_an_undeclared_context_is_found(tmp_path):
    bake = _clean_bake()
    bake["target"]["runner"]["contexts"]["kube"] = "shared/kube"
    _one(context_violations(bake, _clean(tmp_path)), "undeclared-context")


def test_an_image_built_without_the_notices_is_found(tmp_path):
    bake = _clean_bake()
    del bake["target"]["runner"]["contexts"]["notices"]
    _one(context_violations(bake, _clean(tmp_path)), "missing-context")


def test_the_notices_are_three_files_and_nothing_else():
    """Their target alone is built from the whole repository, the license being at its root: what
    it copies is what every image could be handed. And every image takes them, where check 4
    looks for them."""
    assert _bake()["target"]["notices"] == {
        "context": ".", "dockerfile": "Dockerfile",
        "dockerfile-inline": "FROM scratch\nCOPY LICENSE NOTICE THIRD_PARTY_NOTICES /\n",
        "output": [{"type": "cacheonly"}]}
    for app in ("operator", "receiver", "broker", "runner-claude-agent"):
        text = (ROOT / app / "Dockerfile").read_text()
        assert "COPY --from=notices / /licenses/\n" in text[
            text.index("AS runtime"):text.index("AS test")], app


def test_only_the_operators_tests_take_the_policy(tmp_path):
    bake = _clean_bake()
    bake["target"]["runner-test"]["contexts"]["policy"] = POLICY
    _one(context_violations(bake, _clean(tmp_path)), "undeclared-context")


def _dockerfiles() -> list[Path]:
    return sorted([*ROOT.glob("*/Dockerfile"), *ROOT.glob("shared/*/Dockerfile"),
                   *ROOT.glob("docker/*.Dockerfile"), ROOT / "e2e/mock/Dockerfile"])


def test_every_from_names_a_stage_of_its_dockerfile():
    """A build without the bake file must fail, not fetch an image that happens to be called
    ``common``: every part a Dockerfile copies from is a stage of its own (``FROM scratch AS
    common``) that the bake file's named context replaces."""
    stray = []
    for path in _dockerfiles():
        text = path.read_text()
        stages = set(re.findall(r"^FROM\s+\S+\s+AS\s+(\S+)", text, re.M | re.I))
        for ref in re.findall(r"(?:--from=|[\s,]from=)([^\s,]+)", text):
            if ref not in stages and not ("/" in ref and ":" in ref):
                stray.append(f"{path.relative_to(ROOT)}: {ref}")
    assert stray == []


def _cache(entries: Any) -> list[dict[str, str]]:
    found = []
    for entry in entries or []:
        found.append(dict(pair.split("=", 1) for pair in entry.split(","))
                     if isinstance(entry, str) else {k: str(v) for k, v in entry.items()})
    return found


def test_each_target_caches_under_its_own_scope():
    """The app jobs build at the same time: sharing a scope, each would overwrite the others'
    cache, and the e2e job, which builds from theirs, would build everything again. The notices
    have none: every app job builds them, and three small files copied are nothing to cache."""
    targets = _bake()["target"]
    assert not {"cache-from", "cache-to"} & set(targets.pop("notices"))
    for name, target in targets.items():
        assert _cache(target.get("cache-from")) == [{"type": "gha", "scope": name}], name
        assert _cache(target.get("cache-to")) == [
            {"type": "gha", "mode": "max", "scope": name}], name


def test_an_app_requiring_a_parts_library_without_the_part_is_found(tmp_path):
    """The runner's image holds no API server client and no tracker driver: a requirement on
    kube's library, without taking kube, would put one there that no import check sees."""
    repo = _clean(tmp_path, **{
        "shared__kube__pyproject.toml": _pyproject(
            "agentic-kube", ("common",), ("kubernetes==36.0.2",)),
        "runner__pyproject.toml": _pyproject(
            "agentic-runner", ("common",), ("kubernetes==36.0.2",))})
    _one(import_violations(repo), "foreign-requirement")


def test_an_image_build_sees_only_pyproject_and_src():
    """Each install binds a distribution's pyproject.toml and src alone: a whole directory would
    rebuild every image that takes it whenever a test changed, and hand the build more than it
    installs. A test stage installs its tools before it copies the tests, for the same reason."""
    for path in [*ROOT.glob("*/Dockerfile"), *ROOT.glob("shared/*/Dockerfile")]:
        text = path.read_text()
        for mount in re.findall(r"--mount=type=bind,[^\s\\]+", text):
            assert re.search(r",source=(pyproject\.toml|src),", mount), (path, mount)
        if "AS test" in text:
            assert text.index("--group test") < text.index("COPY tests"), path


def test_no_image_keeps_pip_its_cache_or_markdown():
    """What an image ships is what it runs: pip's download cache (left by the build isolation's
    own pip, which --no-cache-dir does not reach) and the Markdown packages carry -- fastapi's
    agent skills among them -- are size, and something to read that is not the code. License
    notices stay: their licenses require them. pip itself, which nothing runs, brings libraries
    of its own whose advisories a scanner reports of every image that holds it. Check 4 holds
    the built images to the same."""
    for app in ("operator", "receiver", "broker", "runner-claude-agent"):
        text = (ROOT / app / "Dockerfile").read_text()
        install = text[text.index("AS runtime"):text.index("AS test")]
        assert "PIP_NO_CACHE_DIR=1 pip install" in install, app
        assert "-name '*.md'" in install and "-delete" in install, app
        assert install.index("pip uninstall --yes pip") > install.index("pip install"), app
