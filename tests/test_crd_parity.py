"""The shipped CRD schema and the Python models must describe the same object.

A field the code writes that the CRD does not declare is silently pruned by the API server:
the write appears to succeed and the value is simply gone. A field the examples use that the
CRD rejects fails at ``kubectl apply``. Both are invisible to every other test in this suite,
because they all work on dicts that never touch a real API server.
"""

import re
from pathlib import Path
from typing import get_args

import pytest
import yaml

from agentic_operator import kube
from agentic_operator.models.crd import AgentRuntimeSpec, AgentSkillSpec, AgentWorkspaceSpec
from test_chart_policy import render

ROOT = Path(__file__).resolve().parents[1]
CRDS = ROOT / "deploy/chart/agentic-operator/crds"
TEMPLATES = ROOT / "deploy/chart/agentic-operator/templates"
EXAMPLES = ROOT / "deploy/examples"


def _schema(crd_file: str) -> dict:
    crd = yaml.safe_load((CRDS / crd_file).read_text())
    return crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]


def _declared(node: dict, path: str = "") -> set[str]:
    """Every dotted field path the schema declares. Map-typed nodes stop the walk."""
    out: set[str] = set()
    for name, child in (node.get("properties") or {}).items():
        here = f"{path}.{name}" if path else name
        out.add(here)
        if isinstance(child, dict) and child.get("properties"):
            out |= _declared(child, here)
    return out


def _used(value: object, path: str = "") -> set[str]:
    out: set[str] = set()
    if isinstance(value, dict):
        for name, child in value.items():
            here = f"{path}.{name}" if path else name
            out.add(here)
            out |= _used(child, here)
    return out


def test_one_api_group_everywhere(tmp_path):
    """The CRDs define it, the code watches it, and the chart's roles open it: where one of the
    three names another group, the operator watches resources nobody can create, or is refused
    its own -- and no test on dicts sees it."""
    for path in sorted(CRDS.glob("*.yaml")):
        crd = yaml.safe_load(path.read_text())
        assert crd["spec"]["group"] == kube.GROUP, path.name
        assert crd["metadata"]["name"] == f"{crd['spec']['names']['plural']}.{kube.GROUP}"
    docs = render(tmp_path)
    ours = [rule for doc in docs if doc["kind"] in ("Role", "ClusterRole")
            for rule in doc["rules"]
            if any(resource.startswith("agent") for resource in rule["resources"])]
    assert ours and {group for rule in ours for group in rule["apiGroups"]} == {kube.GROUP}
    [runtime] = [doc for doc in docs if doc["kind"] == "AgentRuntime"]
    assert runtime["apiVersion"] == f"{kube.GROUP}/{kube.VERSION}"


def test_the_sample_workspace_parses_into_the_model():
    spec = yaml.safe_load((EXAMPLES / "agentworkspace-sample.yaml").read_text())["spec"]
    AgentWorkspaceSpec.model_validate(spec)


def test_the_sample_workspace_uses_only_fields_the_crd_declares():
    """Otherwise `kubectl apply` prunes them and the operator silently reads defaults."""
    spec = yaml.safe_load((EXAMPLES / "agentworkspace-sample.yaml").read_text())["spec"]
    declared = _declared(_schema("agentworkspace.yaml"))
    # Values under a map-typed field (seniorityModels, authority, agentOptions) are data, not
    # schema, so only walk the fields the schema itself names.
    maps = {"seniorityModels", "authority", "agentOptions", "resources", "modelOverrideByLevel",
            "budgetOverrideByLevel", "personaByLevel"}
    undeclared = sorted(
        f for f in _used(spec)
        if f not in declared and not any(f.startswith(f"{m}.") or f".{m}." in f for m in maps)
    )
    assert not undeclared, f"used but not declared in the CRD: {undeclared}"


def test_the_sample_skill_parses_into_the_model():
    spec = yaml.safe_load((EXAMPLES / "agentskill-superpowers.yaml").read_text())["spec"]
    skill = AgentSkillSpec.model_validate(spec)
    assert (skill.repository, skill.version) == (
        "https://github.com/obra/superpowers.git", "v7.0.2")


def test_the_sample_skill_uses_only_fields_the_crd_declares():
    """Otherwise `kubectl apply` prunes them, and the runner fetches nothing it was told to."""
    spec = yaml.safe_load((EXAMPLES / "agentskill-superpowers.yaml").read_text())["spec"]
    assert set(_used(spec)) <= _declared(_schema("agentskill.yaml"))


def test_the_skill_crd_requires_a_repository_and_a_version():
    """Neither has a default the runner could fetch."""
    assert set(_schema("agentskill.yaml")["required"]) == {"repository", "version"}
    assert {"repository", "version"} <= set(AgentSkillSpec.model_fields)


@pytest.mark.parametrize("url, accepted", [
    ("https://github.com/obra/superpowers.git", True),
    ("https://gitlab.example.com", True),
    ("http://github.com/obra/superpowers.git", False),
    ("git@github.com:obra/superpowers.git", False),
    ("https://user:token@github.com/obra/superpowers.git", False),
    ("https://token@github.com/obra/superpowers.git", False),
], ids=["https", "host-only", "http", "ssh", "user-and-token", "token"])
def test_a_skill_repository_is_public_https_without_credentials(url, accepted):
    """The runner fetches without credentials and the chart's NetworkPolicy lets it reach public
    HTTPS only: a repository it could never fetch is refused at apply, not at a turn. A URL
    carrying a token would put that token on the agent's volume, in the record of what was
    fetched -- where the runner keeps every other token out of the agent's reach. The API server
    searches the pattern unanchored, as re.search does."""
    pattern = _schema("agentskill.yaml")["properties"]["repository"]["pattern"]
    assert bool(re.search(pattern, url)) is accepted


def test_a_workspace_lists_each_skill_once():
    """Listed twice, the same plugin would be loaded into one agent twice."""
    skills = _schema("agentworkspace.yaml")["properties"]["skills"]
    assert skills["x-kubernetes-list-type"] == "set"


@pytest.mark.parametrize("field", ["tracker", "scm"])
def test_the_workspace_crd_requires_what_the_model_requires(field):
    crd = yaml.safe_load((CRDS / "agentworkspace.yaml").read_text())
    required = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"]
    assert field in required["required"]
    assert AgentWorkspaceSpec.model_fields[field].is_required()


def test_authority_is_on_the_tracker_and_not_on_the_scm():
    """Standing is read from the tracker. Putting it on the code host would invite the
    conflation the vocabulary exists to prevent -- see docs/DESIGN.md#authority."""
    props = _schema("agentworkspace.yaml")["properties"]
    for driver in ("gitlab", "github"):
        assert "authority" in props["tracker"]["properties"][driver]["properties"]
        assert "operatorAccountIdentifier" in props["tracker"]["properties"][driver]["properties"]
    assert "authority" not in props["scm"]["properties"]["gitlab"]["properties"]


def test_the_authority_enum_matches_the_operator_roles():
    """The CRD must reject a value the code would treat as no standing at all."""
    from agentic_operator.policy import authority

    props = _schema("agentworkspace.yaml")["properties"]
    schema = props["tracker"]["properties"]["gitlab"]["properties"]["authority"]
    assert tuple(schema["additionalProperties"]["enum"]) == authority.ROLES


@pytest.mark.parametrize("writer", ["broker", "operator"])
def test_every_status_field_a_writer_sends_is_declared(writer):
    """Each writer's patch is scoped to its own fields; an undeclared one is pruned in silence.
    The broker writes a turn's report for its runner, which writes nothing itself."""
    if writer == "broker":
        from agentic_operator.broker.report import OWNED as sent
    else:
        from agentic_operator.operator.decide import DECIDED as sent

    crd = yaml.safe_load((CRDS / "agentconversation.yaml").read_text())
    status = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]
    missing = sorted(f for f in sent if f not in status["properties"])
    assert not missing, f"the {writer} writes but the CRD does not declare: {missing}"


def test_every_field_a_turn_reports_is_declared():
    """The API server prunes an undeclared field in silence: a report field the CRD does not
    declare is written, accepted and gone -- and the record of a turn's skills with it."""
    from agentic_operator.models.crd import SkillRecord, TurnReport

    crd = yaml.safe_load((CRDS / "agentconversation.yaml").read_text())
    status = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]
    last_turn = status["properties"]["lastTurn"]["properties"]
    sent = set(TurnReport.model_json_schema(by_alias=True)["properties"])
    assert not sent - set(last_turn), f"undeclared under lastTurn: {sent - set(last_turn)}"
    record = set(SkillRecord.model_json_schema(by_alias=True)["properties"])
    declared = set(last_turn["skills"]["items"]["properties"])
    assert not record - declared, f"undeclared under lastTurn.skills: {record - declared}"


def test_no_budget_knob_is_declared_without_a_reader():
    """A field that validates and does nothing manufactures false confidence.

    Six budget/concurrency knobs once shipped with zero readers, described in the CRD as
    controls. Only the two that are enforced remain: maxTurns (passed to the agent SDK) and
    perIssueHardCap (the budget of the issue's key at the model gateway).
    """
    props = _schema("agentworkspace.yaml")["properties"]
    assert sorted(props["budget"]["properties"]) == ["currency", "fxRate", "perIssueHardCap"]
    assert sorted(
        props["seniorityModels"]["additionalProperties"]["properties"]["budget"]["properties"]
    ) == ["maxTurns"]
    assert "concurrency" not in props


def _declared_explicitly(schema: dict, path: list[str]) -> bool:
    """Whether every segment is a NAMED property.

    x-kubernetes-preserve-unknown-fields is deliberately not honoured here. It makes the API
    server accept anything under that node, which is why a column reading a field nobody
    writes validated fine and printed blank forever. For a printer column the question is not
    "would this be accepted" but "is this a field we actually define".
    """
    node = schema
    for part in path:
        node = (node.get("properties") or {}).get(part)
        if node is None:
            return False
    return True


@pytest.mark.parametrize(
    "crd_file",
    ["agentworkspace.yaml", "agentconversation.yaml", "agentrole.yaml", "agentskill.yaml",
     "agentruntime.yaml"],
)
def test_every_printer_column_reads_a_field_the_schema_declares(crd_file):
    """`kubectl get` printed an Active column reading .status.activeConversations, which nothing
    has ever written -- so it was permanently blank and looked like a real, empty metric."""
    crd = yaml.safe_load((CRDS / crd_file).read_text())
    version = crd["spec"]["versions"][0]
    root = version["schema"]["openAPIV3Schema"]
    undeclared = []
    for col in version.get("additionalPrinterColumns", []):
        path = col["jsonPath"].lstrip(".").split(".")
        if path[0] == "metadata":
            continue
        if not _declared_explicitly(root, path):
            undeclared.append(f'{col["name"]} -> {col["jsonPath"]}')
    assert not undeclared, f"printer columns reading undeclared fields: {undeclared}"


def test_the_workspace_declares_no_approval_gate():
    """It was config that validated, printed as `gate` in kubectl, and gated nothing.

    A control that appears configured but does not hold is worse than an absent one. The
    field returns when the gate does.
    """
    from agentic_operator.models.crd import AgentWorkspaceSpec as Spec

    assert "approval" not in _schema("agentworkspace.yaml")["properties"]
    assert "approval" not in Spec.model_fields


def test_the_phase_enum_only_offers_phases_the_code_can_write():
    """Triaging and AwaitingApproval were advertised for months and never written by anything.

    The phase is the operator's, from the kind of state the policy moved the conversation to.
    No Done: a resolved work item is deleted, not marked -- so nothing writes it.
    """
    from agentic_operator.policy.apply import PHASE

    crd = yaml.safe_load((CRDS / "agentconversation.yaml").read_text())
    status = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]
    assert set(status["properties"]["phase"]["enum"]) == set(PHASE.values())


@pytest.mark.parametrize(
    "crd_file",
    ["agentworkspace.yaml", "agentconversation.yaml", "agentrole.yaml", "agentskill.yaml"],
)
def test_every_declared_field_has_its_own_description(crd_file):
    """Inserting a key into a neighbour's block scalar silently steals its description.

    requireAttributedTrigger was added inside authority's `description: >-`, so YAML folded
    authority's text onto the new key and left authority documented as "". `kubectl explain`
    returned nothing for the one field with a genuinely sharp edge -- that a supplied map
    REPLACES the default rather than merging.
    """
    crd = yaml.safe_load((CRDS / crd_file).read_text())
    root = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]

    def walk(node, path=""):
        bad = []
        for name, child in (node.get("properties") or {}).items():
            here = f"{path}.{name}" if path else name
            if isinstance(child, dict):
                if child.get("description") == "":
                    bad.append(here)
                bad += walk(child, here)
        return bad

    empty = walk(root)
    assert not empty, f"declared with an empty description: {empty}"


def test_the_operator_may_read_the_secrets_it_validates():
    """It reports SecretsResolvable. Without the RBAC it gets 403 on every read and reports a
    correctly configured cluster as broken -- which shipped in 0.3.1-dev."""
    text = (ROOT / "deploy/chart/agentic-operator/templates/rbac.yaml").read_text()
    operator_block = text.split("Receiver")[0]
    assert '"secrets"' in operator_block, "the operator Role cannot read the Secrets it checks"


def test_the_operator_may_read_agentskills(tmp_path):
    """The operator checks that a workspace's AgentSkills exist, and reads them into each turn's
    input. Without the rule it gets 403: the workspace reads as broken, and every turn errors."""
    from test_chart_policy import one, render

    rules = one(render(tmp_path), "ClusterRole", "agentic-operator-operator")["rules"]
    assert any("agentskills" in rule.get("resources", []) and "get" in rule.get("verbs", [])
               for rule in rules), "the operator may not read AgentSkills"


def test_the_operator_may_list_the_pods_of_the_turns_it_watches(tmp_path):
    """What killed a lost runner is on its pod. Without the rule the list is refused, and
    every lost runner reads as "typically an OOM kill, an eviction..." -- a guess."""
    from test_chart_policy import one, render

    rules = one(render(tmp_path), "ClusterRole", "agentic-operator-operator")["rules"]
    assert ("pods", "list") in _grants(rules)


def _grants(rules: list[dict]) -> set[tuple[str, str]]:
    return {(resource, verb) for rule in rules for resource in rule.get("resources", [])
            for verb in rule.get("verbs", [])}


def test_the_operator_writes_turn_inputs_in_its_own_namespace_only(tmp_path):
    """Granted cluster-wide, Secret writes would reach every namespace's, kube-system's
    included: the ClusterRole reads Secrets and writes none. And the verbs are the calls the
    operator makes: one it makes and lacks is a 403 on every turn, which no test of the code
    alone can see."""
    import re

    from test_chart_policy import one, render

    docs = render(tmp_path)
    cluster = one(docs, "ClusterRole", "agentic-operator-operator")["rules"]
    assert {v for resource, v in _grants(cluster) if resource == "secrets"} == {"get"}

    role = one(docs, "Role", "agentic-operator-operator-turns")
    binding = one(docs, "RoleBinding", "agentic-operator-operator-turns")
    assert binding["roleRef"]["name"] == role["metadata"]["name"]
    assert [s["name"] for s in binding["subjects"]] == ["agentic-operator"]

    verb = {"create": "create", "replace": "update", "read": "get", "delete": "delete",
            "patch": "patch", "list": "list"}
    operator = ROOT / "operator/src/agentic_operator/operator"
    src = "\n".join(p.read_text() for p in operator.glob("*.py"))
    called = {verb[m] for m in re.findall(r"\.(\w+?)_namespaced_secret\(", src)}
    assert {"create", "update", "delete"} <= called, (
        "the operator no longer writes Secrets the way this test finds")
    granted = {v for resource, v in _grants(role["rules"]) if resource == "secrets"}
    assert called == granted, f"called {sorted(called)}, granted {sorted(granted)}"


def test_the_chart_binds_a_runner_to_nothing(tmp_path):
    """A turn's pod mounts no token the API server takes, and the chart grants its
    ServiceAccount nothing either: a grant -- in a Role of its own, or one meant for the
    operator, the receiver or the broker -- is reach an injected agent would have the day a
    token is mounted again. Once it let any runner patch any field of any conversation's status;
    a Secret grant would let it read every turn's input in the namespace."""
    from test_chart_policy import render

    docs = render(tmp_path)
    values = yaml.safe_load((ROOT / "deploy/chart/agentic-operator/values.yaml").read_text())
    runners = set(values["serviceAccounts"]["roles"])
    assert runners, "no runner ServiceAccount is configured: this test checks nothing"
    subjects = [(d["metadata"]["name"], s["name"]) for d in docs
                if d["kind"] in ("RoleBinding", "ClusterRoleBinding")
                for s in d.get("subjects") or [] if s.get("kind") == "ServiceAccount"]
    assert subjects, "the chart renders no binding: this test checks nothing"
    bound = [(binding, account) for binding, account in subjects if account in runners]
    assert not bound, f"bindings that name a runner's ServiceAccount: {bound}"


class _StrictLoader(yaml.SafeLoader):
    """A loader that refuses duplicate keys instead of silently keeping the last one."""


def _no_duplicates(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise AssertionError(f"duplicate key {key!r} at line {key_node.start_mark.line + 1}")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_duplicates
)


@pytest.mark.parametrize(
    "crd_file",
    ["agentworkspace.yaml", "agentconversation.yaml", "agentrole.yaml", "agentskill.yaml"],
)
def test_no_crd_declares_a_key_twice(crd_file):
    """A duplicate key is silent everywhere: yaml.safe_load keeps the last, the API server
    accepts it, `helm lint` passes, and the earlier value is simply discarded.

    `triage` shipped with two `description` keys in 0.3.2-dev, so the placeholder note that
    prompted the whole sweep was dropped before it reached any cluster -- on the one field it
    mattered most for.
    """
    yaml.load((CRDS / crd_file).read_text(), Loader=_StrictLoader)


def test_every_waiting_reason_the_code_emits_is_described_in_the_crd():
    """`waitingFor.reason` is free-form, so nothing stops the two drifting.

    A consumer reading `kubectl explain` was told the field held one of three values while the
    image emitted seven, and the one they actually hit was not among them. Every path that
    writes one is taken here: a move into a parked state by each event, an approval, and a
    refusal for each reason the policy gives.
    """
    from agentic_operator.models.crd import AgentConversationStatus
    from agentic_operator.policy import apply

    kinds = {"plan-proposed": "parked", "step-running": "running"}
    emitted: set[str] = set()
    for event in [*apply.REASON, "commented"]:
        for approves in (False, True):
            status = AgentConversationStatus()
            apply.move(status, {"rule": "a-rule", "to": "plan-proposed", "approves": approves},
                       event=event, actor="9", kinds=kinds, policy=None)
            emitted.add(status.waiting_for.reason)
    for why in ("role", "lookup-failed", "unattributed", "absent"):
        for approves in (False, True):
            status = AgentConversationStatus()
            apply.refuse(status, {"why": why, "approves": approves}, why="x")
            emitted.add(status.waiting_for.reason)

    crd = yaml.safe_load((CRDS / "agentconversation.yaml").read_text())
    described = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"][
        "properties"
    ]["waitingFor"]["properties"]["reason"]["description"]

    # A move no reason covers gives its rule's name, which the description says in words.
    emitted.discard("a-rule")
    assert "A rule's name" in described
    undocumented = sorted(r for r in emitted if r not in described)
    assert not undocumented, (
        f"the image can report {undocumented} in waitingFor.reason, and the CRD description "
        f"does not mention them -- so `kubectl explain` misleads whoever hits one"
    )


def test_every_deployment_bounds_its_replicaset_history():
    """Kubernetes keeps 10 dead ReplicaSets per Deployment by default.

    Nobody rolls these back by hand, so nine stale ReplicaSets per component is noise in
    `kubectl get rs` and in ArgoCD's resource tree. Checks every Deployment template rather
    than the two that exist today, so one added later cannot silently inherit the default.

    Asserted on the template source, not on rendered output: helm is not in the test image,
    and what can go wrong here -- a missing field, or a hardcoded one -- is visible in the
    source. `helm lint` in CI covers that the chart still renders.
    """
    templates = list(TEMPLATES.glob("*.yaml"))
    assert templates, "no chart templates found -- has the chart moved?"

    found = 0
    for path in templates:
        text = path.read_text()
        if "kind: Deployment" not in text:
            continue
        found += 1
        assert "revisionHistoryLimit:" in text, (
            f"{path.name} declares a Deployment that keeps the default 10 ReplicaSets"
        )
        component = path.stem
        assert f".Values.{component}.revisionHistoryLimit" in text, (
            f"{path.name} hardcodes its ReplicaSet history instead of reading it from values, "
            f"so a consumer who needs deeper rollback history has to fork the chart"
        )
    assert found >= 2, f"expected the operator and receiver Deployments, found {found}"


def test_the_replicaset_history_default_is_declared_for_every_deployment():
    """A template reading .Values.x.revisionHistoryLimit with no default renders it empty."""
    values = yaml.safe_load((ROOT / "deploy/chart/agentic-operator/values.yaml").read_text())
    for path in TEMPLATES.glob("*.yaml"):
        if "kind: Deployment" not in path.read_text():
            continue
        assert values.get(path.stem, {}).get("revisionHistoryLimit") == 2, (
            f"values.yaml has no revisionHistoryLimit for {path.stem}"
        )


def test_every_template_variable_the_runner_passes_is_documented_on_the_crd():
    """`kubectl explain` is the discoverable surface; a variable missing from it is invisible.

    The CRD once listed four variables while the runner passed five, so a triage role written
    from `kubectl explain` was never told which roles exist. It renders, it runs, every
    condition stays green -- and the first plan it must actually staff guesses role names out
    of the issue text.
    """
    import re

    src = (ROOT / "runner-claude-agent/src/agentic_operator/runner/main.py").read_text()
    call = re.search(r"render_prompt\((.*?)\n    \)", src, re.S)
    assert call, "render_prompt is no longer called the way this test finds it"
    passed = set(re.findall(r"^\s*([A-Z][A-Za-z]*)=", call.group(1), re.M))
    assert passed, "no template variables found -- has the call shape changed?"

    crd = yaml.safe_load((CRDS / "agentrole.yaml").read_text())
    described = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"][
        "properties"
    ]["systemPromptTemplate"]["description"]

    undocumented = sorted(v for v in passed if v not in described)

    assert not undocumented, (
        f"the runner passes {undocumented} into every template and the CRD description does "
        f"not mention them, so nobody writing a role from `kubectl explain` knows they exist"
    )


def test_the_crd_names_every_option_the_operator_overrides():
    """A consumer setting an option the operator overwrites gets silence, not an error.

    So the list of overridden keys has to be in the description, and it has to stay in step
    with `_agent_kwargs` -- which is the only place that decides them.
    """
    import re

    src = (ROOT / "runner-claude-agent/src/agentic_operator/runner/main.py").read_text()
    start = src.index("def _agent_kwargs(")
    body = src[start:src.index("\ndef ", start + 1)]  # the whole function, however long
    body = body[: body.index("return kwargs")]

    forced = set(re.findall(r"kwargs\.update\(([^)]*)\)", body))
    forced = {k.split("=")[0].strip() for group in forced for k in group.split(",") if "=" in k}
    forced |= set(re.findall(r'kwargs\["([a-z_]+)"\]\s*=', body))
    # Dropped is overridden too: a role's value has no effect (max_budget_usd).
    forced |= set(re.findall(r'kwargs\.pop\("([a-z_]+)"', body))
    defaulted = set(re.findall(r'kwargs\.setdefault\("([a-z_]+)"', body))
    assert forced and defaulted, "the shape of _agent_kwargs changed; this test cannot see it"

    crd = yaml.safe_load((CRDS / "agentrole.yaml").read_text())
    described = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["spec"][
        "properties"
    ]["agentOptions"]["description"]

    missing = sorted(k for k in forced | defaulted if k not in described)
    assert not missing, (
        f"_agent_kwargs decides {missing} but the agentOptions description does not mention "
        f"them, so a consumer setting one gets no error and no effect"
    )


def test_the_package_is_not_nested_inside_itself():
    """A `cp -r` into an existing directory silently nests the whole package under itself.

    It happened during mutation testing and shipped in six releases before anyone noticed: 28
    stale files, imported by nothing, but carried in every image and type-checked as if real
    -- mypy reporting 55 source files instead of 27 was the only sign, and it read as growth.
    """
    nested = [str(path.relative_to(ROOT)) for pattern in ("*", "shared/*")
              for path in ROOT.glob(f"{pattern}/src/agentic_operator/agentic_operator")]
    assert not nested, (
        f"{nested} exist: the package has been copied into itself. Delete them -- nothing "
        "imports them, and they are stale copies that drift."
    )


def test_the_runtime_crd_is_cluster_scoped_and_requires_an_agent_and_an_image():
    """A runtime is an admin's offer to every workspace: cluster-scoped, so no namespace's users
    can add one (the image runs beside the conversation's credentials), and never without the
    two things a turn needs from it. An empty image would start a Job that cannot pull."""
    crd = yaml.safe_load((CRDS / "agentruntime.yaml").read_text())
    assert crd["spec"]["scope"] == "Cluster"
    # Without it, `spec:` left empty is accepted (null is dropped), and every turn on that
    # runtime fails on a runtime that reports present.
    assert crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["required"] == ["spec"]
    spec = _schema("agentruntime.yaml")
    assert sorted(spec["required"]) == ["agent", "image"]
    assert spec["properties"]["image"]["minLength"] == 1
    assert spec["properties"]["agent"]["enum"] == ["claude-agent"]


def test_the_runtime_agent_enum_is_the_models():
    """An agent the CRD admits and the model refuses fails every turn on that runtime; one the
    model knows and the CRD refuses cannot be applied. Each new agent adds a value to both."""
    enum = _schema("agentruntime.yaml")["properties"]["agent"]["enum"]
    assert enum == list(get_args(AgentRuntimeSpec.model_fields["agent"].annotation))


def test_the_workspace_crd_declares_runtime_name():
    """Undeclared, the API server prunes runtimeName on apply, and the workspace silently runs
    on the default runtime's image -- without the toolchain it was given a runtime for."""
    spec = _schema("agentworkspace.yaml")
    assert spec["properties"]["runtimeName"]["type"] == "string"
    # The runtime's name labels each turn's pod, and a label holds 63 characters: a longer one
    # would fail every turn's Job. A runtime named longer is one no workspace can name.
    assert spec["properties"]["runtimeName"]["maxLength"] == 63
    sample = yaml.safe_load((EXAMPLES / "agentworkspace-sample.yaml").read_text())["spec"]
    assert AgentWorkspaceSpec.model_validate(
        {**sample, "runtimeName": "kotlin"}).runtime_name == "kotlin"


def _sample_workspace() -> dict:
    spec: dict = yaml.safe_load((EXAMPLES / "agentworkspace-sample.yaml").read_text())["spec"]
    return spec


def test_audit_logs_verbosity_is_the_same_enum_in_the_crd_and_the_model():
    """A level the CRD takes and the model refuses fails every turn of that workspace in the
    runner; one the model takes and the CRD refuses is a level nobody can set."""
    from typing import get_args

    from agentic_operator.models.crd import AuditLogsVerbosity

    field = _schema("agentworkspace.yaml")["properties"]["auditLogsVerbosity"]
    assert field["type"] == "string"
    assert field["enum"] == ["none", "actions", "full"]
    assert field["default"] == "none"
    assert list(get_args(AuditLogsVerbosity)) == field["enum"]


def test_an_unset_audit_logs_verbosity_is_none():
    """Unset, a workspace writes no audit record: what every workspace did before."""
    spec = AgentWorkspaceSpec.model_validate(_sample_workspace())
    assert spec.audit_logs_verbosity == "none"


def test_an_unknown_audit_logs_verbosity_is_refused():
    """A misspelt level must not quietly record less, or more, than the admin chose."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AgentWorkspaceSpec.model_validate({**_sample_workspace(), "auditLogsVerbosity": "debug"})


def test_the_workspace_holds_no_model_key():
    """Release 3: the Anthropic key is the model gateway's, named on the chart
    (gateway.anthropicApiKeySecretRef), and no runner holds it. Still declared, a workspace would
    set it believing its turns used it. Undeclared, kubectl refuses a workspace that still sets
    it (strict field validation); and secrets, holding nothing required, is optional."""
    from agentic_operator.models.crd import SecretsConfig

    spec = _schema("agentworkspace.yaml")
    secrets = spec["properties"]["secrets"]
    assert "anthropicApiKeySecretRef" not in secrets["properties"]
    assert "required" not in secrets
    assert "secrets" not in spec["required"]
    assert "anthropic_api_key_secret_ref" not in SecretsConfig.model_fields
    sample = yaml.safe_load((EXAMPLES / "agentworkspace-sample.yaml").read_text())["spec"]
    assert "anthropicApiKeySecretRef" not in sample.get("secrets", {})
    assert AgentWorkspaceSpec.model_validate(
        {k: v for k, v in sample.items() if k != "secrets"}).secrets.marker_signing_key_secret_ref \
        is None
