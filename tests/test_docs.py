"""The documentation says what the code does: README.md, docs/ and what GitHub shows people
who come to report or to help (SECURITY.md, CONTRIBUTING.md, CODE_OF_CONDUCT.md).

Docs drift in silence -- a field renamed under an example nobody re-ran, a pointer to a section
that moved, a table of names the catalog outgrew -- and each drift costs a reader an afternoon.
These tests turn each kind into a failed build.

Every fenced ``yaml`` block says what it is on its first line, and is checked accordingly:

- ``# deploy/examples/<file>``: the shipped example file, byte for byte;
- a whole manifest of ours (it has a ``kind``): valid against its CRD, unknown fields refused --
  what ``kubectl apply`` does under strict validation, ArgoCD's default;
- ``# on an AgentWorkspace`` (or any of our kinds): a fragment of one, checked the same way;
- ``# values.yaml``: chart values, every key one the chart defines;
- ``# a NetworkPolicy of your own``: one beside the chart's (tests/test_chart_broker.py);
- ``# in a flow``: part of a decision flow, every name one the policy's catalog defines.
"""

from __future__ import annotations

import fnmatch
import json
import re
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
DESIGN = ROOT / "docs" / "DESIGN.md"
UPGRADING = ROOT / "docs" / "UPGRADING.md"
SECURITY = ROOT / "SECURITY.md"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"
DOCS = [README, DESIGN, UPGRADING, SECURITY, CONTRIBUTING, ROOT / "CODE_OF_CONDUCT.md"]
CHART = ROOT / "deploy" / "chart" / "agentic-operator"
CRDS = CHART / "crds"
EXAMPLES = ROOT / "deploy" / "examples"
POLICY = CHART / "files" / "policy"
CATALOG: dict[str, Any] = yaml.safe_load((POLICY / "catalog.yaml").read_text())
VALUES: dict[str, Any] = yaml.safe_load((CHART / "values.yaml").read_text())

_FENCE = re.compile(r"^(?P<i> *)```(?P<lang>\w*)\n(?P<body>.*?)^(?P=i)```", re.S | re.M)


def _blocks(path: Path, lang: str) -> list[tuple[str, str]]:
    """``(where, body)`` for every fenced block of ``lang`` in ``path``, indentation removed."""
    text = path.read_text()
    out = []
    for m in _FENCE.finditer(text):
        if m.group("lang") != lang:
            continue
        indent = len(m.group("i"))
        body = "".join(line[indent:] for line in m.group("body").splitlines(keepends=True))
        out.append((f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, m.start()) + 1}", body))
    return out


def _yaml_blocks() -> list[tuple[str, str]]:
    return [block for doc in DOCS for block in _blocks(doc, "yaml")]


# --- every yaml block is checked against what it claims to be -------------------------------


def _closed(node: Any, partial: bool = False) -> Any:
    """The schema with unknown fields refused wherever it names its fields; with ``partial``,
    nothing required either, for a fragment."""
    if isinstance(node, list):
        return [_closed(v, partial) for v in node]
    if not isinstance(node, dict):
        return node
    out = {k: _closed(v, partial) for k, v in node.items() if not (partial and k == "required")}
    if ("properties" in out and "additionalProperties" not in out
            and not out.get("x-kubernetes-preserve-unknown-fields")):
        out["additionalProperties"] = False
    return out


def _schemas(partial: bool = False) -> dict[str, dict[str, Any]]:
    out = {}
    for path in sorted(CRDS.glob("*.yaml")):
        crd = yaml.safe_load(path.read_text())
        root = _closed(crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"], partial)
        served = f"{crd['spec']['group']}/{crd['spec']['versions'][0]['name']}"
        root["properties"] = {"apiVersion": {"const": served}, "kind": {"type": "string"},
                              "metadata": {"type": "object"}, **root["properties"]}
        out[crd["spec"]["names"]["kind"]] = root
    return out


def _undeclared_values(given: Any, defaults: Any, path: str = "") -> list[str]:
    """Keys of ``given`` the chart's values.yaml does not define. An empty map there is one
    whose keys are the user's."""
    if not isinstance(given, dict) or not isinstance(defaults, dict) or defaults == {}:
        return []
    out = []
    for key, value in given.items():
        here = f"{path}.{key}" if path else key
        if key not in defaults:
            out.append(here)
        else:
            out += _undeclared_values(value, defaults[key], here)
    return out


_FLOW_KEYS = {"name", "description", "from", "in", "event", "when", "requires", "as", "to", "run",
              "approves"}


def _flow_problems(entries: Any) -> list[str]:
    """Names in a piece of a flow that the catalog does not define."""
    states, events = set(CATALOG["states"]), set(CATALOG["events"])
    roles = {r["name"] for r in CATALOG["roles"]}
    if isinstance(entries, dict):
        entries = [*entries.get("transitions", []), *entries.get("ignore", [])] or [entries]
    out = []
    for entry in entries:
        out += [f"unknown field {k!r}" for k in entry if k not in _FLOW_KEYS]
        for key in ("from", "in", "to"):
            values = entry.get(key, [])
            for value in values if isinstance(values, list) else [values]:
                if value not in states and value != "any":
                    out.append(f"unknown state {value!r}")
        events_named = entry.get("event", [])
        for value in events_named if isinstance(events_named, list) else [events_named]:
            if value not in events:
                out.append(f"unknown event {value!r}")
        for fact, value in (entry.get("when") or {}).items():
            allowed = CATALOG["facts"].get(fact, {}).get("values")
            if allowed is None:
                out.append(f"unknown fact {fact!r}")
            elif value not in allowed:
                out.append(f"{fact} has no value {value!r}")
        if "run" in entry and entry["run"] not in CATALOG["runs"]:
            out.append(f"unknown run {entry['run']!r}")
        if "as" in entry and entry["as"] not in CATALOG["as"]:
            out.append(f"unknown as {entry['as']!r}")
        if "requires" in entry and entry["requires"] not in roles:
            out.append(f"unknown role {entry['requires']!r}")
    return out


def test_every_yaml_example_is_what_it_says_it_is():
    """An example nobody can apply is worse than none: it is followed, and it fails."""
    strict, partial = _schemas(), _schemas(partial=True)
    values_schema = json.loads((CHART / "values.schema.json").read_text())
    problems = []
    for where, body in _yaml_blocks():
        first = body.splitlines()[0] if body.strip() else ""
        try:
            docs = [d for d in yaml.safe_load_all(body) if d is not None]
        except yaml.YAMLError as exc:
            problems.append(f"{where}: not YAML ({exc})")
            continue
        if m := re.fullmatch(r"# (deploy/examples/[\w.-]+\.yaml)", first):
            if body != (ROOT / m.group(1)).read_text():
                problems.append(f"{where}: differs from {m.group(1)}")
        if m := re.fullmatch(r"# on (?:an?|the) (Agent\w+)", first):
            for doc in docs:
                problems += [f"{where}: {e.message}"
                             for e in jsonschema.Draft7Validator(partial[m.group(1)])
                             .iter_errors({"kind": m.group(1), **doc})]
        elif first == "# values.yaml":
            for doc in docs:
                problems += [f"{where}: values.yaml defines no {k}"
                             for k in _undeclared_values(doc, VALUES)]
                problems += [f"{where}: {e.message}"
                             for e in jsonschema.Draft7Validator(values_schema).iter_errors(doc)]
        elif first == "# a NetworkPolicy of your own":
            problems += [f"{where}: a {d['kind']}" for d in docs if d["kind"] != "NetworkPolicy"]
        elif first == "# in a flow":
            for doc in docs:
                problems += [f"{where}: {p}" for p in _flow_problems(doc)]
        else:
            ours = [d for d in docs if isinstance(d, dict) and d.get("kind") in strict]
            if not ours and not first.startswith("# deploy/examples/"):
                problems.append(f"{where}: says neither what it is nor holds a manifest of ours")
            for doc in ours:
                problems += [f"{where}: {doc['kind']}: {e.message}"
                             for e in jsonschema.Draft7Validator(strict[doc["kind"]])
                             .iter_errors(doc)]
    assert not problems, "\n".join(problems)


def test_every_shipped_example_is_in_the_manual():
    """deploy/examples is what people apply; the manual is what they read. One set, not two."""
    shown = {re.fullmatch(r"# (deploy/examples/[\w.-]+\.yaml)", body.splitlines()[0]).group(1)
             for _, body in _blocks(README, "yaml")
             if re.fullmatch(r"# deploy/examples/[\w.-]+\.yaml", body.splitlines()[0])}
    shipped = {f"deploy/examples/{p.name}" for p in EXAMPLES.glob("*.yaml")}
    assert shown == shipped


def _manifests() -> list[dict[str, Any]]:
    out = []
    for path in sorted(EXAMPLES.glob("*.yaml")):
        out += [d for d in yaml.safe_load_all(path.read_text()) if isinstance(d, dict)]
    return out


def test_the_shipped_examples_work_together():
    """Applied as a set, they make a workspace that can run: its planner exists, every level
    has a model, every role's ServiceAccount is one the chart creates, every Secret it names
    is in the secrets example."""
    from agentic_operator.models.crd import AgentRoleSpec, AgentWorkspaceSpec

    docs = _manifests()
    [ws] = [AgentWorkspaceSpec.model_validate(d["spec"]) for d in docs
            if d["kind"] == "AgentWorkspace"]
    roles = {d["metadata"]["name"]: AgentRoleSpec.model_validate(d["spec"])
             for d in docs if d["kind"] == "AgentRole"}
    secrets = {(d["metadata"]["name"], key) for d in docs if d["kind"] == "Secret"
               for key in (d.get("stringData") or d.get("data") or {})}

    assert ws.triage.role_name in roles, "the workspace plans with a role the examples lack"
    for name, role in roles.items():
        for level in role.available_levels:
            has_model = (str(level) in role.model_override_by_level
                         or str(level) in ws.seniority_models)
            assert has_model, f"{name} level {level} has no model"
        assert role.capabilities.service_account_name in VALUES["serviceAccounts"]["roles"], (
            f"{name} runs as a ServiceAccount the chart does not create")
    # The Anthropic key's Secret is the chart's to name (gateway.anthropicApiKeySecretRef).
    refs = [r for r in (ws.secrets.marker_signing_key_secret_ref,) if r is not None]
    for block in (ws.tracker.gitlab, ws.scm.gitlab):
        refs += [r for r in (block.token_secret_ref, getattr(block, "webhook_secret_ref", None))
                 if r is not None]
    missing = [(r.name, r.key) for r in refs if (r.name, r.key) not in secrets]
    assert not missing, f"secrets the example workspace names but the example lacks: {missing}"


def test_the_planner_example_is_given_the_roles_it_staffs_from():
    """The planner has no cluster access: a role its prompt is not told about cannot be staffed,
    and a planner prompt copied from the example would plan blind."""
    [triage] = [d for d in _manifests()
                if d["kind"] == "AgentRole" and d["metadata"]["name"] == "triage"]
    template = triage["spec"]["systemPromptTemplate"]
    assert "{% for r in Roles %}" in template and "r.triageHints" in template


def test_every_model_the_docs_and_examples_name_has_a_price():
    """No turn starts on a model the operator has no price for (``model-unpriced``): one named
    here is one somebody copies."""
    from agentic_operator.operator.cost import PRICES

    named = {match for path in (README, *EXAMPLES.glob("*.yaml"))
             for match in re.findall(r"\bclaude-(?:opus|sonnet|haiku|fable|mythos)-[\d-]*\d",
                                     path.read_text())}
    assert named and named <= set(PRICES), sorted(named - set(PRICES))


def _section(heading: str, path: Path = README) -> str:
    """The text of ``path``'s section under ``heading``, up to the next of its level or above."""
    level = heading.split(" ")[0]
    text = path.read_text().split(f"\n{heading}\n", 1)[1]
    return re.split(rf"^#{{2,{len(level)}}} ", _hidden(text), maxsplit=1, flags=re.M)[0]


def _hidden(text: str) -> str:
    """``text`` with the lines of its fenced blocks that look like headings indented: a comment
    in a shell block starts with ``#`` as well."""
    return _FENCE.sub(lambda m: re.sub(r"^#", " #", m.group(0), flags=re.M), text)


def test_the_quick_start_is_what_the_end_to_end_suite_runs():
    """S36 applies the shipped examples as the quick start says and takes an issue through them.
    That proves the quick start only while both name the same files, in the same order, and the
    suite changes nothing in them the reader is not told to change."""
    from e2e.fixtures import QUICK_START, YOURS, Access, Workspace, shipped

    quick = _section("## Quick start")
    assert re.findall(r"-f deploy/examples/([\w.-]+)", quick) == list(QUICK_START)
    assert [name for name in YOURS if f"`{name}`" not in quick] == []

    def rest(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: rest(v) for k, v in value.items() if k not in YOURS}
        return [rest(v) for v in value] if isinstance(value, list) else value

    files = [doc for name in QUICK_START
             for doc in yaml.safe_load_all((EXAMPLES / name).read_text())]
    run = shipped(Workspace("my-project", "http://host.test", "acme/example", "s", "t", "p"),
                  Access("9999", "key", "marker"))
    assert run != files and rest(run) == rest(files)


def test_the_quick_starts_secrets_file_is_one_git_ignores():
    """The file it has people fill with their tokens lies in their checkout: a name git does not
    ignore is one ``git add -A`` publishes."""
    [copy] = re.findall(r"cp deploy/examples/secrets-example\.yaml ([\w.-]+)",
                        _section("## Quick start"))
    ignored = [line for line in (ROOT / ".gitignore").read_text().splitlines()
               if line and not line.startswith("#")]
    assert any(fnmatch.fnmatch(copy, pattern) for pattern in ignored), copy


def test_no_command_to_paste_holds_a_comment():
    """zsh, the Mac's shell, takes no comment at its prompt: pasted, ``VERSION=1  # the release``
    sets nothing and says ``command not found: #``. The chart's notes after an install count."""
    lines = [(doc.name, line) for doc in DOCS for _, body in _blocks(doc, "bash")
             for line in body.splitlines()]
    notes = (CHART / "templates" / "NOTES.txt").read_text().splitlines()
    commands = [("NOTES.txt", line) for line in notes if line.strip().startswith("kubectl ")]
    assert lines and commands
    held = [f"{name}: {line.strip()}" for name, line in lines + commands
            if re.search(r"(?:^|\s)#", line)]
    assert not held, "\n".join(held)


def test_no_example_puts_the_issue_into_the_system_prompt():
    """The issue's text is the request, untrusted, and the turn's prompt already carries it.
    Rendered into the system prompt it would read as the operator's own instructions."""
    for doc in _manifests():
        if doc["kind"] == "AgentRole":
            assert "WorkItem.description" not in doc["spec"]["systemPromptTemplate"], (
                doc["metadata"]["name"])


# --- the manual's tables are the code's ------------------------------------------------------


def _cell(values: Any) -> str:
    if isinstance(values, list):
        return ", ".join(f"`{v}`" for v in values)
    return f"`{values}`"


def _catalog_tables() -> dict[str, str]:
    """The policy reference, as README.md shows it, rendered from the catalog."""
    def table(head: str, rows: list[str]) -> str:
        cols = head.count("|") - 1
        return "\n".join([head, "|" + "---|" * cols, *rows])

    def occurs(event: dict[str, Any]) -> str:
        where = event.get("occurs-in")
        text = "any" if where == "any" else _cell(where) if where else "--"
        for fact, value in (event.get("needs") or {}).items():
            text += f", when `{fact}` is `{value}`"
        return text

    c = CATALOG
    return {
        "States": table("| State | Kind | Means |", [
            f"| `{n}` | {s['kind']} | {s['description']} |" for n, s in c["states"].items()]),
        "Events": table("| Event | Kind | Occurs in | Means |", [
            f"| `{n}` | {e['kind']} | {occurs(e)} | {e['description']} |"
            for n, e in c["events"].items()]),
        "Facts": table("| Fact | Values | Means |", [
            f"| `{n}` | {_cell(f['values'])} | {f['description']} |"
            for n, f in c["facts"].items()]),
        "People": table("| Role | May |", [
            f"| `{r['name']}` | {r['description']} |" for r in c["roles"]]),
        "What can run": table("| Run | Into | Moves | Means |", [
            f"| `{n}` | `{r['into']}` | {r['moves']} | {r['description']} |"
            for n, r in c["runs"].items()]),
        "On whose authority": table("| As | Person events only | Means |", [
            f"| `{n}` | {'yes' if a['person-events-only'] else 'no'} | {a['description']} |"
            for n, a in c["as"].items()]),
    }


@pytest.mark.parametrize("heading", list(_catalog_tables()))
def test_the_policy_reference_is_the_catalog(heading):
    """A flow is written from these tables; a name or meaning they lack is one an admin can only
    learn from the validator's error. The table to paste is in the failure."""
    expected = _catalog_tables()[heading]
    assert expected in README.read_text(), f"README.md, '### {heading}', should read:\n{expected}"


def test_the_policy_reference_lists_every_validation_code():
    codes = set(re.findall(r'err\("([a-z-]+)"', (POLICY / "validate.rego").read_text()))
    section = README.read_text().split("### Validation", 1)[1].split("\n## ", 1)[0]
    listed = {code for cell in re.findall(r"^\| ([^|]+) \|", section, re.M)
              for code in re.findall(r"`([a-z-]+)`", cell)}
    assert listed == codes, f"missing {sorted(codes - listed)}, unknown {sorted(listed - codes)}"


def test_the_manual_names_every_condition_the_code_reports():
    """A condition a reader meets and cannot look up is a support ticket."""
    src = ROOT / "operator" / "src" / "agentic_operator"
    validate = (src / "operator/validate.py").read_text()
    reported = set(re.findall(r'_condition\(\s*"(\w+)"', validate))
    apply = (src / "policy/apply.py").read_text()
    reported |= set(re.findall(r'kind = "(\w+)" if .* else "(\w+)"', apply)[0])
    reported |= set(re.findall(r'^REFUSED = "(\w+)"', apply, re.M))
    section = README.read_text().split("### Conditions", 1)[1].split("\n### ", 1)[0]
    missing = sorted(c for c in reported if f"`{c}`" not in section)
    assert not missing, f"README.md '### Conditions' does not explain {missing}"


# --- every pointer leads somewhere ------------------------------------------------------------


def _slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _headings(path: Path) -> list[tuple[int, str]]:
    """Each heading's level and anchor, in the file's order."""
    seen: dict[str, int] = {}
    out = []
    text = _FENCE.sub("", path.read_text())
    for marks, heading in re.findall(r"^(#{1,6}) (.+)$", text, re.M):
        slug = _slug(heading)
        n = seen.get(slug, 0)
        out.append((len(marks), slug if n == 0 else f"{slug}-{n}"))
        seen[slug] = n + 1
    return out


def _anchors(path: Path) -> set[str]:
    return {anchor for _, anchor in _headings(path)}


def test_the_contents_name_every_section_in_its_order():
    """The manual is one long page: a section its contents leave out is one only a reader who
    scrolls past it finds, and contents in another order lead them past what they want."""
    listed = re.findall(r"\]\(#([\w-]+)\)", _section("## Contents"))
    there = [anchor for level, anchor in _headings(README) if 2 <= level <= 4]
    assert listed == there[there.index("contents") + 1:]


def test_the_manual_explains_every_kind_and_its_short_name():
    """`kubectl get aconv` in an example says nothing to whoever has not met the kind."""
    words = _section("### Words")
    names = [yaml.safe_load(path.read_text())["spec"]["names"] for path in CRDS.glob("*.yaml")]
    assert names and [n["kind"] for n in names
                      if f"`{n['kind']}` (`{n['shortNames'][0]}`)" not in words] == []


def _sources() -> list[Path]:
    globs = ["*/src/**/*.py", "shared/*/src/**/*.py", "*/tests/**/*.py",
             "shared/*/tests/**/*.py", "tests/**/*.py", "tests/**/*.rego", "deploy/**/*.yaml",
             "deploy/**/*.yml", "deploy/**/*.json", "deploy/**/*.tpl", "deploy/**/*.txt",
             "deploy/**/*.rego", ".github/**/*.yml", ".claude/**/*.md", "docker/*",
             "e2e/**/*.py", "e2e/**/*.yaml", "e2e/**/*.sh"]
    files = {p for g in globs for p in ROOT.glob(g) if p.is_file()}
    files |= {ROOT / "Taskfile.yml", ROOT / "CLAUDE.md", *DOCS}
    return sorted(files - {Path(__file__).resolve()})


_TARGETS = {path.name: path for path in DOCS}
_POINTER = re.compile(rf"(?:\.\./|docs/)?({'|'.join(map(re.escape, _TARGETS))})#([\w-]+)")


def test_every_pointer_to_the_docs_resolves():
    """A pointer to a section that moved sends the reader nowhere -- two did, from user-facing
    messages, before this test. Pointers name a heading's anchor, never a section number."""
    anchors = {name: _anchors(path) for name, path in _TARGETS.items()}
    broken = []
    for path in _sources():
        for m in _POINTER.finditer(path.read_text(errors="replace")):
            if m.group(2) not in anchors[m.group(1)]:
                broken.append(f"{path.relative_to(ROOT)}: {m.group(0)}")
    for doc in DOCS:
        text = _FENCE.sub("", doc.read_text())
        broken += [f"{doc.relative_to(ROOT)}: (#{a})"
                   for a in re.findall(r"\]\(#([\w-]+)\)", text) if a not in _anchors(doc)]
    assert not broken, "\n".join(broken)


def test_every_file_the_docs_link_is_there():
    broken = [f"{doc.relative_to(ROOT)}: {target}" for doc in DOCS
              for target in re.findall(r"\]\((?!\w+:|#)([^)\s#]+)", _FENCE.sub("", doc.read_text()))
              if not (doc.parent / target).exists()]
    assert not broken, "\n".join(broken)


def test_a_releases_notes_link_by_address():
    """A release's section is published as its notes (.github/workflows/release.yml): there, a
    link relative to docs/ leads nowhere, and one to another release's manual says what that
    release does."""
    sections = re.split(r"^## (?=v)", UPGRADING.read_text(), flags=re.M)[1:]
    assert sections
    for section in sections:
        tag = section.split()[0]
        assert re.findall(r"\]\((?!https://)[^)]*\)", section) == [], tag
        linked = re.findall(r"github\.com/agentic-operator/operator/blob/([^/]+)/", section)
        assert set(linked) <= {tag}, tag


_RETIRED = re.compile(
    r"\b(?:POLICY|EXAMPLES)\.md\b|superpowers/(?:specs|plans)/"
    r"|\b(?:DESIGN|EXAMPLES|POLICY)(?:\.md)?`?,? (?:section |§)?\d")


def test_nothing_points_at_a_retired_doc_or_a_section_number():
    stale = [f"{p.relative_to(ROOT)}: {m.group(0)!r}" for p in _sources()
             for m in _RETIRED.finditer(p.read_text(errors="replace"))]
    assert not stale, "\n".join(stale)


def test_every_task_the_docs_name_exists():
    tasks = set(yaml.safe_load((ROOT / "Taskfile.yml").read_text())["tasks"])
    named = set()
    for doc in DOCS:
        text = doc.read_text()
        code = re.findall(r"`([^`\n]+)`", _FENCE.sub("", text))
        code += [body for lang in ("bash", "sh", "") for _, body in _blocks(doc, lang)]
        named |= {m for c in code for m in re.findall(r"(?:^|\s|&&\s*)task ([a-z][\w-]*)", c, re.M)}
    assert named <= tasks, f"no such task: {sorted(named - tasks)}"


_SHORT = {"awspace": "AgentWorkspace", "agentworkspace": "AgentWorkspace",
          "arole": "AgentRole", "agentrole": "AgentRole", "askill": "AgentSkill",
          "agentskill": "AgentSkill", "aconv": "AgentConversation",
          "agentconversation": "AgentConversation"}


def test_every_status_path_the_docs_query_exists():
    """`kubectl get ... -o jsonpath='{.status.x}'` on a field that does not exist prints
    nothing, which reads as "empty", not "wrong"."""
    schemas = {k: s for k, s in _schemas().items()}
    wrong, checked = [], 0
    for doc in DOCS:
        queries = r"kubectl get (\w+)\b[^\n`]*?jsonpath='\{([^}']+)\}'"
        for m in re.finditer(queries, doc.read_text()):
            kind = _SHORT.get(m.group(1).rstrip("s"))
            if kind is None:
                continue
            checked += 1
            node: Any = schemas[kind]
            for part in re.sub(r"\[[^\]]*\]", "", m.group(2)).strip(".").split("."):
                if node.get("type") == "array":
                    node = node.get("items", {})
                node = (node.get("properties") or {}).get(part)
                if node is None:
                    wrong.append(f"{doc.relative_to(ROOT)}: {m.group(2)}")
                    break
    assert checked, "the docs query no status path, so this checks nothing: the pattern drifted"
    assert not wrong, "\n".join(wrong)


def test_every_image_of_ours_the_docs_name_is_published():
    """Someone copies the name from here: one the release does not push cannot be pulled."""
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    apps = release["jobs"]["images"]["strategy"]["matrix"]["app"]
    published = {f"ghcr.io/agentic-operator/{name}"
                 for name in (*apps, "charts", "charts/agentic-operator")}
    named = {match for path in (README, DESIGN, *ROOT.glob("deploy/**/*.yaml"))
             for match in re.findall(r"ghcr\.io/[^\s:`\"')]+", path.read_text())}
    assert named - {"ghcr.io/agentic-operator"} <= published, sorted(named - published)
    assert "ghcr.io/agentic-operator/runner-claude-agent" in named, "a runtime is built FROM it"


# Where the README says what the operator is and does, for everyone.
_FOR_EVERYONE = ("Why use it", "How it works", "On the issue", "Operate", "Upgrade", "Uninstall",
                 "Security")
# A driver's own block in a CRD, and the options that go to one agent's SDK as they are.
_OWN_BLOCKS = {"gitlab", "github", "jira", "agentOptions"}
# A fact of one's own says whose it is: "On GitLab, ...", "With Anthropic, ...". The rest are names
# of things: a runner and its runtime, a file, a page, the chart's value, a plugin's format.
_OWN_FACT = re.compile(
    r"\bOn\s+GitLab\b|\bGitLab, for one\b|\bWith\s+Anthropic\b|\b(?:runner-)?claude-agent\b"
    r"|\.claude/settings\.json|https://platform\.claude\.com/\S+|\bgateway\.anthropic\w+"
    r"|\bClaude\s+Code\s+plugin\b")


def _names_one(text: str) -> bool:
    """Whether ``text`` says of GitLab, Anthropic or Claude what holds for whichever is used."""
    return bool(re.search(r"gitlab|anthropic|claude", _OWN_FACT.sub("", text), re.I))


def _descriptions(node: Any, path: str = "") -> list[tuple[str, str]]:
    """``(where, text)`` for every description in a CRD's schema, one's own blocks left out."""
    if isinstance(node, list):
        return [hit for item in node for hit in _descriptions(item, path)]
    if not isinstance(node, dict):
        return []
    said = node.get("description")
    return [(path, said)] * isinstance(said, str) + [
        hit for key, value in node.items() if key not in _OWN_BLOCKS
        for hit in _descriptions(value, f"{path}.{key}")]


def test_what_the_operator_is_and_does_is_said_of_any_tracker_and_provider():
    """It works with any issue tracker, code host and LLM provider. Said of GitLab or of Claude, a
    definition turns away everyone who uses another, and is wrong the day a second one ships. Each
    is named in its own facts, in the examples, and in the one paragraph of the front page that
    says which are ready and which are not built (the maintainer's call, 2026-12-28)."""
    top, *sections = re.split(r"^## ", README.read_text(), flags=re.M)
    [ready] = [text for text in top.split("\n\n") if _names_one(text)]
    said = " ".join(ready.split())
    assert "any issue tracker, any code host and any LLM provider" in said
    assert "GitLab" in said and "Claude" in said and "(#not-built)" in said
    by_name = {text.partition("\n")[0]: text for text in sections}
    assert [name for name in _FOR_EVERYONE if _names_one(by_name[name])] == []
    assert not _names_one(SECURITY.read_text()), "what counts as a hole is no driver's"
    assert [f"{path.name}{where}" for path in sorted(CRDS.glob("*.yaml"))
            for where, text in _descriptions(yaml.safe_load(path.read_text()))
            if _names_one(text)] == []
    # The README's first sentence is what the chart says it is, in `helm show chart` and a search.
    [first] = re.findall(r"^\*\*(.+?)\*\*$", top, re.M | re.S)
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert chart["description"] == " ".join(first.split())


# Names up to v0.29.0-dev: the API group was at a domain nobody had registered, the images were
# under agentic/, and the runner and its runtime carried a product's name that is not ours to use.
_OLD_NAME = re.compile(
    r"agentic-operator\.dev\b|runner-claude-code\b|(?<![\w-])agentic/(?:operator|receiver|broker"
    r"|runner|gateway)\b|/agentic-(?:operator|receiver|runner)[:@]"
    r"|(?:agent|runtime|name)\"?[:=] ?\"?claude-code\b")


def test_no_file_uses_a_name_from_before_v0_30():
    """An old name left where someone copies it from, or where the cluster reads it, is a
    resource the API server does not know, or an image that gets no new versions.
    docs/UPGRADING.md's sections keep the names their releases shipped with."""
    files = {*_sources(), *ROOT.glob("*/Dockerfile"), *ROOT.glob("shared/*/Dockerfile"),
             *ROOT.glob("*/pyproject.toml"), ROOT / "pyproject.toml", ROOT / "docker-bake.hcl",
             } - {UPGRADING}
    found = [f"{path.relative_to(ROOT)}:{number}" for path in sorted(files)
             for number, line in enumerate(path.read_text().splitlines(), 1)
             if _OLD_NAME.search(line)]
    assert found == []


def test_nothing_says_the_broker_runs_the_receivers_image():
    """Since v0.28.0-dev the broker runs its own image: someone mirroring the images by an old
    line would skip the broker's, and the broker could not be pulled."""
    files = [README, DESIGN, *ROOT.glob("deploy/**/*.yaml"), *ROOT.glob("broker/src/**/*.py")]
    found = [f"{path.relative_to(ROOT)}:{number}" for path in files
             for number, line in enumerate(path.read_text().splitlines(), 1)
             if re.search(r"receiver'?s image|receiver image", line)]
    assert found == []
