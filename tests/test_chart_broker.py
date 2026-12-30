"""The chart runs the broker as the code expects to find it, rendered by Helm.

Every link here is one the code cannot see from inside: the name the operator hands each turn's
pod and the Service it must name; the port's name the pod reads the variable of; the image and
command the broker is; the grants its requests need; and the network policies that let a
runner reach it and keep everything else from it. A broker that works and that no pod can
reach, or that a 403 stops on its first request, passes every test of the code alone.
"""

from __future__ import annotations

import re
from importlib.metadata import entry_points
from typing import Any

import yaml

from agentic_operator.common import jobs
from conftest import ROOT
from test_chart_policy import CHART, one, render

API = "10.43.0.1/32"  # test_chart_policy.REQUIRED


def _deployment(docs: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return one(docs, "Deployment", name)


def _container(deployment: dict[str, Any], name: str = "broker") -> dict[str, Any]:
    [container] = [c for c in deployment["spec"]["template"]["spec"]["containers"]
                   if c["name"] == name]
    return container


def _env(container: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env", [])}


def _grants(rules: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
    return {(group, resource, verb) for rule in rules for group in rule["apiGroups"]
            for resource in rule["resources"] for verb in rule["verbs"]}


# --- what it is -----------------------------------------------------------------------------------


def test_the_broker_runs_its_own_image_as_its_own_entrypoint(tmp_path):
    """Its own image, built from broker/ (docs/DESIGN.md#build-and-release); the command is one
    the image installs."""
    docs = render(tmp_path)
    broker = _container(_deployment(docs, "agentic-operator-broker"))
    receiver = _container(_deployment(docs, "agentic-operator-receiver"), "receiver")
    app_version = yaml.safe_load((CHART / "Chart.yaml").read_text())["appVersion"]
    assert broker["image"] == f"ghcr.io/agentic-operator/broker:{app_version}"
    assert broker["image"] != receiver["image"]
    assert broker["command"] == ["agentic-broker"]
    [script] = entry_points(group="console_scripts", name="agentic-broker")
    assert script.value == "agentic_operator.broker.main:main"


def test_the_broker_serves_the_namespace_it_runs_in(tmp_path):
    env = _env(_container(_deployment(render(tmp_path), "agentic-operator-broker")))
    assert env["POD_NAMESPACE"] == {"fieldRef": {"fieldPath": "metadata.namespace"}}


def test_the_broker_holds_nothing_on_disk_and_nothing_to_escalate_to(tmp_path):
    deployment = _deployment(render(tmp_path), "agentic-operator-broker")
    context = _container(deployment)["securityContext"]
    assert context["readOnlyRootFilesystem"] is True
    assert context["allowPrivilegeEscalation"] is False
    assert context["capabilities"]["drop"] == ["ALL"]
    assert deployment["spec"]["template"]["spec"]["securityContext"]["runAsNonRoot"] is True


# --- how a turn's pod finds it --------------------------------------------------------------------


def test_each_turns_pod_finds_the_broker_by_the_service_the_chart_names(tmp_path):
    """The operator is told the Service's name, and hands each pod references to the variables
    Kubernetes sets for that Service and its named port: a name that drifted on either side is a
    pod whose every request goes nowhere."""
    docs = render(tmp_path, {"fullnameOverride": "agents"})
    operator = _env(_container(_deployment(docs, "agents"), "operator"))
    service = one(docs, "Service", operator["BROKER_SERVICE"])
    [port] = [p for p in service["spec"]["ports"] if p["name"] == jobs.BROKER_PORT_NAME]

    refs = {e["name"]: e["value"] for e in jobs.broker_env(operator["BROKER_SERVICE"])}
    prefix = service["metadata"]["name"].upper().replace("-", "_")
    assert refs[jobs.ENV_BROKER_HOST] == f"$({prefix}_SERVICE_HOST)"
    assert refs[jobs.ENV_BROKER_PORT] == (
        f"$({prefix}_SERVICE_PORT_{port['name'].upper().replace('-', '_')})")

    broker = _deployment(docs, service["metadata"]["name"])
    labels = broker["spec"]["template"]["metadata"]["labels"]
    assert service["spec"]["selector"].items() <= labels.items()
    listening = {p["name"] for p in _container(broker)["ports"]}
    assert port["targetPort"] in listening
    # And its web-fetch proxy's port, the CLI's HTTPS_PROXY (release 3).
    [fetch] = [p for p in service["spec"]["ports"] if p["name"] == jobs.BROKER_FETCH_PORT_NAME]
    assert refs[jobs.ENV_BROKER_FETCH_PORT] == f"$({prefix}_SERVICE_PORT_FETCH)"
    assert fetch["targetPort"] in listening


# --- what it may do -------------------------------------------------------------------------------


def test_the_broker_may_read_what_tells_it_who_calls_and_write_the_report_alone(tmp_path):
    """Each grant is a call it makes: the pod, its Job, the conversation, its workspace and the
    step's role -- and the AgentSkill a fetch names -- to know who calls; the workspace's code
    host token to forward its git; the conversation's status to write the report. Nothing that
    lists, watches or creates: a broker that holds a code host's token for every request must
    have no reach it does not use."""
    docs = render(tmp_path)
    role = one(docs, "Role", "agentic-operator-broker")
    assert _grants(role["rules"]) == {
        ("", "pods", "get"), ("batch", "jobs", "get"), ("", "secrets", "get"),
        *{("agentic-operator.github.io", r, "get") for r in (
            "agentconversations", "agentworkspaces", "agentroles", "agentskills")},
        ("agentic-operator.github.io", "agentconversations/status", "patch"),
    }
    cluster = one(docs, "ClusterRole", "agentic-operator-broker-tokenreview")
    assert _grants(cluster["rules"]) == {("authentication.k8s.io", "tokenreviews", "create")}
    for kind, name in (("RoleBinding", "agentic-operator-broker"),
                       ("ClusterRoleBinding", "agentic-operator-broker-tokenreview")):
        binding = one(docs, kind, name)
        assert binding["roleRef"]["name"] == name
        assert [s["name"] for s in binding["subjects"]] == ["agentic-broker"]
    deployment = _deployment(docs, "agentic-operator-broker")
    assert deployment["spec"]["template"]["spec"]["serviceAccountName"] == "agentic-broker"
    one(docs, "ServiceAccount", "agentic-broker")


# --- who reaches it, and what it reaches ----------------------------------------------------------


def _policy(docs: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return one(docs, "NetworkPolicy", name)["spec"]


def test_a_runner_may_reach_the_broker_and_not_the_api_server(tmp_path):
    """It has no token the API server takes; the rule that let it through goes to the broker."""
    docs = render(tmp_path)
    runner = _policy(docs, "agentic-operator-runner-egress")
    assert runner["podSelector"]["matchLabels"] == jobs.RUNNER_LABELS
    broker_pods = _deployment(docs, "agentic-operator-broker")["spec"]["template"]["metadata"]
    [to_broker] = [r for r in runner["egress"] if any(
        t.get("podSelector", {}).get("matchLabels", {}).get("app.kubernetes.io/component")
        == "broker" for t in r.get("to", []))]
    [peer] = to_broker["to"]
    assert peer["podSelector"]["matchLabels"].items() <= broker_pods["labels"].items()
    assert peer["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "broker"
    assert sorted(p["port"] for p in to_broker["ports"]) == [3128, 8080]
    blocks = [t["ipBlock"]["cidr"] for r in runner["egress"] for t in r.get("to", [])
              if "ipBlock" in t]
    assert API not in blocks


def test_only_a_runner_reaches_the_broker_and_the_broker_reaches_the_api_server(tmp_path):
    docs = render(tmp_path)
    broker = _policy(docs, "agentic-operator-broker")
    pods = _deployment(docs, "agentic-operator-broker")["spec"]["template"]["metadata"]["labels"]
    assert broker["podSelector"]["matchLabels"].items() <= pods.items()
    assert broker["podSelector"]["matchLabels"]["app.kubernetes.io/component"] == "broker"
    assert sorted(broker["policyTypes"]) == ["Egress", "Ingress"]
    [ingress] = broker["ingress"]
    assert ingress["from"] == [{"podSelector": {"matchLabels": jobs.RUNNER_LABELS}}]
    assert sorted(p["port"] for p in ingress["ports"]) == [3128, 8080]
    api = [r for r in broker["egress"] for t in r.get("to", [])
           if t.get("ipBlock", {}).get("cidr") == API]
    assert api and sorted(p["port"] for p in api[0]["ports"]) == [443, 6443]


def test_the_manuals_policy_for_a_private_code_host_opens_it_to_the_broker_alone(tmp_path):
    """README.md#network's example. Without it every turn on such a host fails: labels that select
    no pod would leave it so in silence, and ones that select more would let more out."""
    manual = (ROOT / "README.md").read_text()
    [body] = re.findall(r"^```yaml\n(# a NetworkPolicy of your own\n.*?)^```", manual, re.M | re.S)
    policy = yaml.safe_load(body)
    assert (policy["apiVersion"], policy["kind"]) == ("networking.k8s.io/v1", "NetworkPolicy")
    assert policy["spec"]["policyTypes"] == ["Egress"], "it opens a way out and closes nothing"
    chosen = policy["spec"]["podSelector"]["matchLabels"].items()
    pods = {d["metadata"]["name"]: d["spec"]["template"]["metadata"]["labels"]
            for d in render(tmp_path) if d["kind"] == "Deployment"}
    assert [n for n, labels in pods.items() if chosen <= labels.items()] == [
        "agentic-operator-broker"]
    assert not chosen <= jobs.RUNNER_LABELS.items()


def test_the_manuals_check_of_the_network_runs_under_the_runners_policy(tmp_path):
    """README.md#check-it-is-ready's pod says whether the cluster enforces the runners' policy:
    under a label that policy does not select, it would call every cluster unconfined."""
    [label] = re.findall(r"kubectl run probe .*--labels=(\S+)", (ROOT / "README.md").read_text())
    selected = _policy(render(tmp_path), "agentic-operator-runner-egress")["podSelector"]
    assert selected == {"matchLabels": dict([label.split("=")])}


def test_a_chart_without_network_policies_renders_neither_the_runners_nor_the_brokers(tmp_path):
    """networkPolicy.enabled turns off what it names; the model gateway's policy is not a value
    (test_chart_gateway)."""
    docs = render(tmp_path, {"networkPolicy": {"enabled": False}})
    rendered = {d["metadata"]["name"] for d in docs if d["kind"] == "NetworkPolicy"}
    assert not rendered & {"agentic-operator-runner-egress", "agentic-operator-broker"}
