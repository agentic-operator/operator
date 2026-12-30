"""The repository's isolation, read from its files: which distributions there are and what each
declares (docs/DESIGN.md#build-and-release).

Pure functions over a repository root, so that each leak the checks exist to catch can be shown
on a small repository of its own (tests/test_isolation.py), as well as checked on this one.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import tomllib

NAMESPACE = "agentic_operator"


@dataclass(frozen=True)
class Dist:
    """One distribution of ours: an app (a top-level directory) or a shared part (``shared/*``).

    ``parts`` is what it declares it takes, ``[tool.agentic] parts``; ``requirements`` its
    third-party dependencies; ``groups`` its dependency groups (``test``)."""

    name: str
    kind: Literal["app", "part"]
    path: Path
    distribution: str
    parts: tuple[str, ...]
    requirements: tuple[str, ...]
    groups: dict[str, tuple[str, ...]] = field(hash=False)

    @property
    def package(self) -> Path:
        """Where its share of the namespace lives."""
        return self.path / "src" / NAMESPACE


def dists(root: Path) -> dict[str, Dist]:
    """Every distribution under ``root``, by directory name: an app is a top-level directory
    holding a ``pyproject.toml`` and ``src/agentic_operator``; a part is the same under
    ``shared/``."""
    candidates: list[tuple[Path, Literal["app", "part"]]] = [
        (path, "app") for path in sorted(root.iterdir())
        if path.is_dir() and path.name != "shared"]
    if (root / "shared").is_dir():
        candidates += [(path, "part") for path in sorted((root / "shared").iterdir())
                       if path.is_dir()]
    found = {}
    for path, kind in candidates:
        pyproject = path / "pyproject.toml"
        if not (pyproject.is_file() and (path / "src" / NAMESPACE).is_dir()):
            continue
        data = tomllib.loads(pyproject.read_text())
        project = data.get("project", {})
        found[path.name] = Dist(
            name=path.name, kind=kind, path=path, distribution=project.get("name", ""),
            parts=tuple(data.get("tool", {}).get("agentic", {}).get("parts", [])),
            requirements=tuple(project.get("dependencies", [])),
            groups={name: tuple(entries)
                    for name, entries in data.get("dependency-groups", {}).items()})
    return found


def fake_repo(root: Path, files: dict[str, str]) -> Path:
    """A repository at ``root`` holding ``files``, by path relative to it."""
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# --- check 3: the imports ---------------------------------------------------------------------


def _modules(dist: Dist) -> dict[str, Path]:
    """Every module of ``dist`` by its dotted name, a package by its ``__init__``."""
    found = {}
    for path in sorted(dist.package.rglob("*.py")):
        parts = list(path.relative_to(dist.path / "src").with_suffix("").parts)
        if parts[-1] == "__init__":
            parts = parts[:-1]
        found[".".join(parts)] = path
    return found


def _imports(path: Path, module: str | None) -> list[tuple[int, str]]:
    """Every name of ours ``path`` imports, nested imports included, as ``(line, dotted)``.
    ``from a import b`` gives ``a.b``: resolving it takes the longest name that is a module."""
    is_package = path.name == "__init__.py"
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                if module is None:
                    continue
                anchor = module.split(".")
                anchor = anchor[: len(anchor) - node.level + (1 if is_package else 0)]
                base = ".".join([*anchor, *([base] if base else [])])
            found += [(node.lineno, f"{base}.{alias.name}") for alias in node.names]
    return [(line, name) for line, name in found
            if name == NAMESPACE or name.startswith(NAMESPACE + ".")]


def _resolve(name: str, owners: dict[str, str]) -> str | None:
    """The longest prefix of ``name`` that is a module of ours, or None."""
    parts = name.split(".")
    while len(parts) > 1:
        candidate = ".".join(parts)
        if candidate in owners:
            return candidate
        parts.pop()
    return None


def _declared(name: str, found: dict[str, Dist], seen: frozenset[str] = frozenset()) -> set[str]:
    """The parts ``name`` declares, and theirs."""
    if name in seen or name not in found:
        return set()
    parts = set(found[name].parts)
    for part in found[name].parts:
        parts |= _declared(part, found, seen | {name})
    return parts


def import_violations(root: Path) -> list[str]:
    """Every import that breaks the isolation (docs/DESIGN.md#build-and-release), one line each,
    naming the file, what it imports and the rule in brackets:

    - ``cross-app``: an app imports another app;
    - ``part-imports-app``: a shared part imports an app;
    - ``undeclared-part``: a distribution takes a part, directly or through one of its parts,
      that its ``[tool.agentic] parts`` does not list;
    - ``unneeded-part``: it lists a part nothing of it needs;
    - ``one-app-module``: a shared module that fewer than two apps reach, directly or through
      other shared modules;
    - ``foreign-requirement``: it requires a part's third-party library without taking the part;
    - ``runner-common-only``: the runner takes a part other than ``common``;
    - ``test-import``: an app's or a part's tests import what its image does not hold;
    - ``unknown-module``, ``unknown-part``: a name no distribution holds.
    """
    found = dists(root)
    modules = {name: _modules(dist) for name, dist in found.items()}
    owners = {module: name for name, mods in modules.items() for module in mods}
    graph: dict[str, set[str]] = {}
    violations = []

    def where(path: Path, line: int) -> str:
        return f"{path.relative_to(root)}:{line}"

    for name, dist in found.items():
        violations += [f"{dist.path.relative_to(root)}/pyproject.toml: declares {part!r}, which "
                       "is no part of ours [unknown-part]"
                       for part in dist.parts if found.get(part, None) is None
                       or found[part].kind != "part"]
        taken: set[str] = set()
        for module, path in modules[name].items():
            graph[module] = set()
            for line, imported in _imports(path, module):
                target = _resolve(imported, owners)
                if target is None:
                    if imported != NAMESPACE:
                        violations.append(f"{where(path, line)}: imports {imported}, which no "
                                          "distribution of ours holds [unknown-module]")
                    continue
                graph[module].add(target)
                owner = found[owners[target]]
                if owner.name == name:
                    continue
                if owner.kind == "app":
                    rule = "cross-app" if dist.kind == "app" else "part-imports-app"
                    violations.append(f"{where(path, line)}: imports {target}, of the "
                                      f"{owner.name} app [{rule}]")
                    continue
                taken.add(owner.name)
                if owner.name not in dist.parts:
                    violations.append(f"{where(path, line)}: imports {target}, of the "
                                      f"{owner.name} part, which {name} does not declare "
                                      "[undeclared-part]")
        needed = (taken | {part for direct in taken for part in _declared(direct, found)}) - {name}
        for part in sorted(needed - taken - set(dist.parts)):
            violations.append(f"{dist.path.relative_to(root)}/pyproject.toml: takes {part!r} "
                              f"through its parts without declaring it [undeclared-part]")
        for part in sorted(set(dist.parts) - needed):
            if part in found and found[part].kind == "part":
                violations.append(f"{dist.path.relative_to(root)}/pyproject.toml: declares "
                                  f"{part!r}, and nothing of {name} needs it [unneeded-part]")

    reached: dict[str, set[str]] = {}
    for name, dist in found.items():
        if dist.kind != "app":
            continue
        queue = [target for module in modules[name] for target in graph[module]]
        seen: set[str] = set()
        while queue:
            module = queue.pop()
            if module in seen or found[owners[module]].kind != "part":
                continue
            seen.add(module)
            reached.setdefault(module, set()).add(name)
            parents = module.split(".")
            queue += [".".join(parents[:i]) for i in range(2, len(parents))
                      if ".".join(parents[:i]) in owners]
            queue += graph[module]
    for name, dist in found.items():
        if dist.kind != "part":
            continue
        for module, path in modules[name].items():
            apps = sorted(reached.get(module, set()))
            if len(apps) < 2:
                violations.append(f"{path.relative_to(root)}: reached by {len(apps)} app(s) "
                                  f"{apps}; a module one app uses lives in that app "
                                  "[one-app-module]")

    # A part's third-party libraries come with the part: a distribution that requires one without
    # taking the part holds what the part was kept apart for -- the runner, a Kubernetes client.
    libraries = {name: {_normal(_requirement_name(req)) for req in dist.requirements}
                 for name, dist in found.items() if dist.kind == "part"}
    for name, dist in found.items():
        taken = {name, *dist.parts, *_declared(name, found)}
        for requirement in dist.requirements:
            for part, held in sorted(libraries.items()):
                if part not in taken and _normal(_requirement_name(requirement)) in held:
                    violations.append(f"{dist.path.relative_to(root)}/pyproject.toml: requires "
                                      f"{requirement!r}, the {part} part's library, without "
                                      f"taking {part} [foreign-requirement]")

    # Every runner, one per agent (runner-claude-agent, ...): its image runs model-written code.
    for name, dist in found.items():
        if dist.kind == "app" and (name == "runner" or name.startswith("runner-")) \
                and set(dist.parts) - {"common"}:
            violations.append(f"{name}/pyproject.toml: declares {sorted(dist.parts)}; a runner "
                              "takes common alone [runner-common-only]")

    for name, dist in found.items():
        allowed = {name, *dist.parts}
        for path in sorted((dist.path / "tests").rglob("*.py")):
            for line, imported in _imports(path, None):
                target = _resolve(imported, owners)
                if target is None:
                    if imported != NAMESPACE:
                        violations.append(f"{where(path, line)}: imports {imported}, which no "
                                          "distribution of ours holds [unknown-module]")
                    continue
                if owners[target] not in allowed:
                    violations.append(f"{where(path, line)}: a test of {name} imports {target}, "
                                      f"of {owners[target]}, which its image does not hold "
                                      "[test-import]")
    return violations


# --- the pins ---------------------------------------------------------------------------------

_EXACT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(\[[A-Za-z0-9,._-]+\])?==([A-Za-z0-9.+!-]+)$")


def _normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requirement_name(requirement: str) -> str:
    return re.split(r"[\[=<>!~;\s]", requirement.strip(), maxsplit=1)[0]


def pin_violations(root: Path) -> list[str]:
    """Every requirement that is not pinned to one exact version, in every ``pyproject.toml`` of
    ours and the root's: ``loose-pin`` (anything but ``name==version``), ``two-versions`` (one
    package, two versions), ``ours-as-dependency`` (a distribution of ours named as a
    requirement, which pip would look up on an index)."""
    found = dists(root)
    ours = {_normal(dist.distribution) for dist in found.values()}
    files = [dist.path / "pyproject.toml" for dist in found.values()]
    files += [root / "pyproject.toml"] if (root / "pyproject.toml").is_file() else []
    versions: dict[str, dict[str, list[str]]] = {}
    violations = []
    for path in files:
        data = tomllib.loads(path.read_text())
        listed = [*data.get("build-system", {}).get("requires", []),
                  *data.get("project", {}).get("dependencies", []),
                  *[entry for group in data.get("dependency-groups", {}).values()
                    for entry in group if isinstance(entry, str)]]
        where = path.relative_to(root)
        for requirement in listed:
            match = _EXACT.match(requirement.strip())
            if not match:
                violations.append(f"{where}: {requirement!r} is not name==version [loose-pin]")
                continue
            name = _normal(match.group(1))
            if name in ours:
                violations.append(f"{where}: {requirement!r} names a distribution of ours "
                                  "[ours-as-dependency]")
                continue
            versions.setdefault(name, {}).setdefault(match.group(3), []).append(str(where))
    for name, seen in sorted(versions.items()):
        if len(seen) > 1:
            violations.append(f"{name}: pinned to {sorted(seen)} in {sorted(seen.values())} "
                              "[two-versions]")
    return violations


# --- check 1: what each build may see ---------------------------------------------------------

# The chart's decision policy: the data the operator's decisions run on, which its test stage
# alone takes besides its parts.
POLICY = "deploy/chart/agentic-operator/files/policy"
# The license notices every image of ours ships: the bake target that holds them alone.
NOTICES = "target:notices"


def _path(value: Any) -> str:
    return str(value).removeprefix("./").rstrip("/")


def context_violations(bake: dict[str, Any], root: Path) -> list[str]:
    """Every build in ``bake`` (``docker buildx bake --print``'s JSON) that sees more or less
    than it may: an app's runtime and test targets, and a part's test target, are built from
    their own directory with exactly the parts they declare as named contexts; an app's also
    take the license notices its image ships, and the operator's tests the policy. Rules:
    ``missing-target``, ``wrong-context``, ``undeclared-context``, ``missing-context``."""
    expected: dict[str, tuple[str, dict[str, str]]] = {}
    for name, dist in dists(root).items():
        parts = {part: f"shared/{part}" for part in dist.parts}
        for target in [f"{name}-test", *([name] if dist.kind == "app" else [])]:
            extra = {"notices": NOTICES} if dist.kind == "app" else {}
            if target == "operator-test":
                extra["policy"] = POLICY
            expected[target] = (str(dist.path.relative_to(root)), {**parts, **extra})
    violations = []
    for target, (directory, contexts) in sorted(expected.items()):
        built = bake.get("target", {}).get(target)
        if built is None:
            violations.append(f"{target}: no such target in the bake file [missing-target]")
            continue
        if _path(built.get("context", "")) != directory:
            violations.append(f"{target}: built from {built.get('context')!r}, not its "
                              f"directory {directory!r} [wrong-context]")
        seen = {key: _path(value) for key, value in (built.get("contexts") or {}).items()}
        violations += [f"{target}: sees {key!r} ({seen[key]}), which it does not declare "
                       "[undeclared-context]" for key in sorted(set(seen) - set(contexts))]
        violations += [f"{target}: lacks {key!r} [missing-context]"
                       for key in sorted(set(contexts) - set(seen))]
        violations += [f"{target}: {key!r} is {seen[key]!r}, not {contexts[key]!r} "
                       "[wrong-context]" for key in sorted(set(contexts) & set(seen))
                       if seen[key] != contexts[key]]
    return violations
