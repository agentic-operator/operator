"""The chart runs the decision policy as README.md#the-decision-flow says, rendered by Helm.

What a flow is checked against before a deploy, and what OPA loads beside the operator, both
come out of templates; a test of the policy that never rendered the chart would not see a
template that ships the wrong flow, or a check that cannot fail.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import yaml

from conftest import POLICY, ROOT

CHART = ROOT / "deploy" / "chart" / "agentic-operator"
# The chart refuses to render without the API endpoint the broker's NetworkPolicy needs, and
# without the Secret holding the Anthropic key the model gateway calls with.
REQUIRED = ["--set", "networkPolicy.kubernetesApi.cidrs={10.43.0.1/32}",
            "--set", "gateway.anthropicApiKeySecretRef.name=anthropic",
            "--set", "gateway.anthropicApiKeySecretRef.key=api-key"]


def render(tmp_path: Path, values: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    args = ["helm", "template", "t", str(CHART), *REQUIRED]
    if values is not None:
        path = tmp_path / "values.yaml"
        path.write_text(yaml.safe_dump(values))
        args += ["-f", str(path)]
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


def one(docs: list[dict[str, Any]], kind: str, name: str) -> dict[str, Any]:
    [doc] = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return doc


def opa_check(tmp_path: Path, data: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Run the pre-install check's own command against the files it would mount."""
    for name, text in data.items():
        (tmp_path / name).write_text(text)
    return subprocess.run(
        ["opa", "eval", "--fail-defined", "--format=pretty",
         f"--data=agentic.catalog:{tmp_path / 'catalog.yaml'}",
         f"--data=agentic.flow:{tmp_path / 'flow.yaml'}",
         f"--data={tmp_path / 'engine.rego'}", f"--data={tmp_path / 'validate.rego'}",
         "data.agentic.validate.messages[_]"],
        capture_output=True, text=True,
    )


LOOPING = yaml.safe_load((POLICY / "default-flow.yaml").read_text())
LOOPING["transitions"].append({
    "name": "resume-by-itself", "from": "step-unfinished", "event": "turn-ended",
    "requires": "member", "as": "labeller", "to": "step-running", "run": "same-step",
})
[_quiet] = [r for r in LOOPING["ignore"] if r["name"] == "nothing-moves-by-itself"]
_quiet["in"] = [s for s in _quiet["in"] if s != "step-unfinished"]


def test_opa_loads_the_operators_policy_and_the_default_flow(tmp_path):
    data = one(render(tmp_path), "ConfigMap", "agentic-operator-policy")["data"]
    for name in ("catalog.yaml", "engine.rego", "validate.rego"):
        assert data[name] == (POLICY / name).read_text().rstrip("\n"), name
    assert yaml.safe_load(data["flow.yaml"]) == yaml.safe_load(
        (POLICY / "default-flow.yaml").read_text())


def test_a_flow_in_the_values_replaces_the_default(tmp_path):
    flow = yaml.safe_load((POLICY / "default-flow.yaml").read_text())
    flow["ignore"][0]["description"] = "mine"
    data = one(render(tmp_path, {"policy": {"flow": flow}}), "ConfigMap",
               "agentic-operator-policy")["data"]
    assert yaml.safe_load(data["flow.yaml"]) == flow


def test_a_changed_flow_rolls_the_operator(tmp_path):
    """OPA loads the policy once; only a new pod picks up a new flow."""
    def checksum(docs: list[dict[str, Any]]) -> str:
        pod = one(docs, "Deployment", "agentic-operator")["spec"]["template"]
        return str(pod["metadata"]["annotations"]["checksum/policy"])

    flow = yaml.safe_load((POLICY / "default-flow.yaml").read_text())
    flow["ignore"][0]["description"] = "mine"
    assert checksum(render(tmp_path)) != checksum(render(tmp_path, {"policy": {"flow": flow}}))


def test_a_misspelt_name_is_stopped_before_a_deploy_changes_anything(tmp_path):
    """The chart renders any flow; the check before the deploy is where a misspelt name stops.

    Deliberately not at render: a JSON Schema there repeated the validator's name checks in a
    thousand generated lines, to fail a sync's render instead of its pre-install hook.
    """
    flow = yaml.safe_load((POLICY / "default-flow.yaml").read_text())
    flow["transitions"][0]["from"] = "nwe"
    data = one(render(tmp_path, {"policy": {"flow": flow}}), "ConfigMap",
               "agentic-operator-policy-check")["data"]
    result = opa_check(tmp_path, data)
    assert result.returncode != 0
    assert "nwe" in result.stdout and "start-planning" in result.stdout


def test_the_check_before_a_deploy_passes_the_default_flow(tmp_path):
    data = one(render(tmp_path), "ConfigMap", "agentic-operator-policy-check")["data"]
    result = opa_check(tmp_path, data)
    assert result.returncode == 0, result.stdout


def test_the_check_before_a_deploy_stops_a_flow_that_loops(tmp_path):
    """A loop is made only of names the catalog has, and is exactly what the check exists
    to catch before it can spend with nobody watching."""
    docs = render(tmp_path, {"policy": {"flow": LOOPING}})
    data = one(docs, "ConfigMap", "agentic-operator-policy-check")["data"]
    result = opa_check(tmp_path, data)
    assert result.returncode != 0
    assert "resume-by-itself" in result.stdout


def test_the_check_runs_before_anything_changes_and_with_its_own_copy(tmp_path):
    docs = render(tmp_path)
    job = one(docs, "Job", "agentic-operator-policy-check")
    config = one(docs, "ConfigMap", "agentic-operator-policy-check")
    assert job["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    assert config["metadata"]["annotations"]["helm.sh/hook"] == "pre-install,pre-upgrade"
    # The data it checks comes before the Job that checks it.
    assert (int(config["metadata"]["annotations"]["helm.sh/hook-weight"])
            < int(job["metadata"]["annotations"]["helm.sh/hook-weight"]))
    pod = job["spec"]["template"]["spec"]
    assert pod["volumes"][0]["configMap"]["name"] == "agentic-operator-policy-check"
    assert pod["automountServiceAccountToken"] is False
    assert "--fail-defined" in pod["containers"][0]["args"]


def test_opa_beside_the_operator_answers_only_the_operator(tmp_path):
    deployment = one(render(tmp_path), "Deployment", "agentic-operator")
    pod = deployment["spec"]["template"]["spec"]
    [opa] = [c for c in pod["containers"] if c["name"] == "opa"]
    assert "--addr=127.0.0.1:8181" in opa["args"]
    assert opa["securityContext"]["readOnlyRootFilesystem"] is True
    [operator] = [c for c in pod["containers"] if c["name"] == "operator"]
    env = {e["name"]: e.get("value") for e in operator["env"]}
    assert env["OPA_URL"] == "http://127.0.0.1:8181"
    assert deployment["spec"]["strategy"]["type"] == "Recreate"


def test_one_opa_build_everywhere(tmp_path):
    """The sidecar, the check before a deploy, and the dev image that tests the policy. Each
    container is found by its name, not by an image that names OPA: a template that stopped
    rendering the build would otherwise drop out of the comparison and pass it."""
    docs = render(tmp_path)
    pod = one(docs, "Deployment", "agentic-operator")["spec"]["template"]["spec"]
    sidecar = [c["image"] for c in pod["containers"] if c["name"] == "opa"]
    check = one(docs, "Job", "agentic-operator-policy-check")["spec"]["template"]["spec"]
    dockerfile = (ROOT / "docker" / "dev.Dockerfile").read_text()
    [build] = [line.split()[1] for line in dockerfile.splitlines()
               if line.startswith("FROM openpolicyagent/opa:")]
    assert sidecar == [build]
    assert [c["image"] for c in check["containers"]] == [build]


def test_the_opa_build_is_the_charts_not_a_value(tmp_path):
    """One OPA build runs the policy everywhere: the dev image and the operator's test stage test
    it on that build (test_one_opa_build_everywhere), and the chart runs it. A value would let a
    deploy decide on a build no test ran on, or a private one the check before a deploy cannot
    pull: it runs as the namespace's default ServiceAccount, with no pull secret. A value
    left over from an older release fails the install, rather than being ignored."""
    assert "image" not in yaml.safe_load((CHART / "values.yaml").read_text())["policy"]
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump({"policy": {"image": "registry.example.com/opa:mirror"}}))
    done = subprocess.run(["helm", "template", "t", str(CHART), *REQUIRED, "-f", str(path)],
                          capture_output=True, text=True)
    assert done.returncode != 0
    assert "'image'" in done.stderr and "/policy" in done.stderr
