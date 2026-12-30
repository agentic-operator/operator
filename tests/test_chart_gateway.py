"""The chart's model gateway and the closed runner network (release 3).

What breaks here is a seam or a hole: the operator told one name while the chart creates
another, so no key ever reaches the gateway; a config mounted by subPath, which the kubelet never
updates, so no new issue's key ever does; the Anthropic key mounted where a runner could read it;
the gateway's admin API -- UI, configuration dump, shutdown -- open to any pod but the operator's,
or to every pod once a value turns its policy off; a runner left a way out beside the gateway and
the broker.
"""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

import pytest
import yaml

from agentic_operator.common import gateway as names
from agentic_operator.common import jobs
from test_chart_policy import CHART, REQUIRED, one, render

GATEWAY = "agentic-operator-gateway"
# api.anthropic.com's addresses, IPv4, as Anthropic publishes them for allowlists
# (platform.claude.com/docs/en/api/ip-addresses, read 2026-12-16).
ANTHROPIC_API = ["160.79.104.0/23", "153.61.224.0/22"]
# agentgateway as its maker publishes it, by digest: the build docs/DESIGN.md#the-model-gateway
# was verified against.
AGENTGATEWAY = ("cr.agentgateway.dev/agentgateway:v1.8.1"
                "@sha256:d6298255637ec9712b02287d7eb097dc419dd2093b0946567714b51838b9b695")


def _deployment(docs: list[dict[str, Any]]) -> dict[str, Any]:
    return one(docs, "Deployment", GATEWAY)


def _containers(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in _deployment(docs)["spec"]["template"]["spec"]["containers"]}


def _env(container: dict[str, Any]) -> dict[str, Any]:
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env", [])}


def _policy(docs: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return one(docs, "NetworkPolicy", name)["spec"]


def test_the_chart_refuses_to_render_without_the_anthropic_key(tmp_path):
    """No key, no gateway: refused at install, not discovered on the first turn."""
    args = ["helm", "template", "t", str(CHART),
            "--set", "networkPolicy.kubernetesApi.cidrs={10.43.0.1/32}"]
    done = subprocess.run(args, capture_output=True, text=True)
    assert done.returncode != 0
    assert "gateway.anthropicApiKeySecretRef" in done.stderr


def test_the_gateway_is_one_pinned_replica_recreated(tmp_path):
    """One SQLite file holds every issue's spend: one writer, never two pods at once."""
    gateway = _deployment(render(tmp_path))
    assert gateway["spec"]["replicas"] == 1
    assert gateway["spec"]["strategy"] == {"type": "Recreate"}
    container = _containers(render(tmp_path))["gateway"]
    assert container["image"] == AGENTGATEWAY
    assert container["args"] == ["-f", f"{names.CONFIG_DIR}/{names.CONFIG_KEY}"]


def test_the_admin_api_listens_on_the_pods_network_at_a_fixed_address(tmp_path):
    """The operator reads each issue's spend from the gateway's admin API, so it listens beyond
    the pod's loopback: by the container's ADMIN_ADDR, which agentgateway reads before its file,
    and which no value sets. The gateway's NetworkPolicy lets the operator alone reach it."""
    container = _containers(render(tmp_path))["gateway"]
    assert _env(container)["ADMIN_ADDR"] == f"0.0.0.0:{names.ADMIN_PORT}"
    ports = {p["name"]: p["containerPort"] for p in container["ports"]}
    assert ports[names.ADMIN_PORT_NAME] == names.ADMIN_PORT


def test_the_config_is_mounted_whole_so_it_reloads(tmp_path):
    """A file mounted by subPath is never updated: no new issue's key would reach the gateway."""
    docs = render(tmp_path)
    pod = _deployment(docs)["spec"]["template"]["spec"]
    [mount] = [m for m in _containers(docs)["gateway"]["volumeMounts"]
               if m["mountPath"] == names.CONFIG_DIR]
    assert "subPath" not in mount and mount["readOnly"] is True
    [volume] = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    assert volume["secret"]["secretName"] == f"{GATEWAY}-config"


def test_the_anthropic_key_reaches_the_gateway_container_only(tmp_path):
    docs = render(tmp_path, {"gateway": {"anthropicApiKeySecretRef": {
        "name": "anthropic", "key": "api-key"}}})
    pod = _deployment(docs)["spec"]["template"]["spec"]
    [volume] = [v for v in pod["volumes"] if v.get("secret", {}).get("secretName") == "anthropic"]
    assert volume["secret"]["items"] == [{"key": "api-key", "path": "api-key"}]
    containers = _containers(docs)
    mounted = {name for name, c in containers.items()
               for m in c.get("volumeMounts", []) if m["name"] == volume["name"]}
    assert mounted == {"gateway"}
    [mount] = [m for m in containers["gateway"]["volumeMounts"] if m["name"] == volume["name"]]
    assert f"{mount['mountPath']}/api-key" == names.KEY_FILE
    others = [d for d in docs if d["kind"] in ("Deployment", "Job", "Pod")
              and d["metadata"]["name"] != GATEWAY]
    assert "anthropic" not in json.dumps([d["spec"] for d in others])


def test_spend_is_on_a_volume_the_gateway_owns(tmp_path):
    """The gateway runs as 65532 and writes its SQLite there; the volume survives a restart,
    and an uninstall: the issues' spend is a ledger."""
    docs = render(tmp_path)
    pod = _deployment(docs)["spec"]["template"]["spec"]
    assert pod["securityContext"]["fsGroup"] == 65532
    [mount] = [m for m in _containers(docs)["gateway"]["volumeMounts"]
               if m["mountPath"] == names.DATA_DIR]
    [volume] = [v for v in pod["volumes"] if v["name"] == mount["name"]]
    pvc = one(docs, "PersistentVolumeClaim", volume["persistentVolumeClaim"]["claimName"])
    assert pvc["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"


def test_the_operator_is_told_the_names_the_chart_gives(tmp_path):
    """The seam: the Service a runner finds the gateway by, the Secret the operator writes the
    gateway's file to, the Service ports the runner and the operator use by name."""
    docs = render(tmp_path, {"gateway": {"anthropicBaseUrl": "http://model:8080/v1"}})
    [operator] = [c for d in docs if d["kind"] == "Deployment"
                  for c in d["spec"]["template"]["spec"]["containers"] if c["name"] == "operator"]
    env = _env(operator)
    assert env["GATEWAY_SERVICE"] == GATEWAY
    assert env["GATEWAY_CONFIG_SECRET"] == f"{GATEWAY}-config"
    assert env["GATEWAY_UPSTREAM"] == "http://model:8080/v1"
    service = one(docs, "Service", GATEWAY)
    ports = {p["name"]: p["port"] for p in service["spec"]["ports"]}
    assert ports == {names.PORT_NAME: names.PORT, names.ADMIN_PORT_NAME: names.ADMIN_PORT}
    broker = one(docs, "Service", "agentic-operator-broker")
    assert {p["name"]: p["port"] for p in broker["spec"]["ports"]}[
        jobs.BROKER_FETCH_PORT_NAME] == 3128


def test_the_gateways_pod_runs_agentgateway_alone(tmp_path):
    """No container of ours beside the Anthropic key: the operator asks the gateway itself."""
    assert list(_containers(render(tmp_path))) == ["gateway"]


def test_the_broker_is_told_the_fetch_hosts(tmp_path):
    docs = render(tmp_path, {"broker": {"fetchHosts": ["docs.python.org", "*.readthedocs.io"]}})
    [broker] = [c for d in docs if d["kind"] == "Deployment"
                for c in d["spec"]["template"]["spec"]["containers"] if c["name"] == "broker"]
    assert _env(broker)["FETCH_HOSTS"] == "docs.python.org,*.readthedocs.io"
    assert {p["name"]: p["containerPort"] for p in broker["ports"]}["fetch"] == 3128


def test_no_fetch_host_by_default(tmp_path):
    docs = render(tmp_path)
    [broker] = [c for d in docs if d["kind"] == "Deployment"
                for c in d["spec"]["template"]["spec"]["containers"] if c["name"] == "broker"]
    assert _env(broker)["FETCH_HOSTS"] == ""


# --- the network -------------------------------------------------------------------------------


def _selects(peer: dict[str, Any], component: str) -> bool:
    return peer.get("podSelector", {}).get("matchLabels", {}).get(
        "app.kubernetes.io/component") == component


def test_the_runner_reaches_the_gateway_and_the_broker_only(tmp_path):
    """No DNS, no address block, nothing in the cluster but its two services; and nothing
    reaches a runner: a listener an agent opens is no one's to reach."""
    runner = _policy(render(tmp_path), "agentic-operator-runner-egress")
    assert sorted(runner["policyTypes"]) == ["Egress", "Ingress"]
    assert not runner.get("ingress")
    rules = {(_selects(peer, "gateway") and "gateway") or (_selects(peer, "broker") and "broker")
             or json.dumps(peer): sorted(p["port"] for p in rule["ports"])
             for rule in runner["egress"] for peer in rule.get("to", [{}])}
    assert rules == {"gateway": [names.PORT], "broker": [3128, 8080]}


def test_the_gateway_takes_runners_and_the_operator_only(tmp_path):
    """Runner pods call the proxy, the operator the admin API, and no pod anything else -- the
    admin API shuts the gateway down for whoever asks, and the metrics are no one's."""
    docs = render(tmp_path)
    gateway = _policy(docs, GATEWAY)
    pods = _deployment(docs)["spec"]["template"]["metadata"]["labels"]
    assert gateway["podSelector"]["matchLabels"].items() <= pods.items()
    assert sorted(gateway["policyTypes"]) == ["Egress", "Ingress"]
    operator = [{"podSelector": {"matchLabels": {
        **one(docs, "Deployment", "agentic-operator")["spec"]["selector"]["matchLabels"]}}}]
    taken = sorted((json.dumps(rule["from"], sort_keys=True),
                    sorted((p["protocol"], p["port"]) for p in rule["ports"]))
                   for rule in gateway["ingress"])
    assert taken == sorted([
        (json.dumps([{"podSelector": {"matchLabels": jobs.RUNNER_LABELS}}], sort_keys=True),
         [("TCP", names.PORT)]),
        (json.dumps(operator, sort_keys=True), [("TCP", names.ADMIN_PORT)])])


def test_the_gateway_reaches_dns_and_anthropics_api_alone(tmp_path):
    """The one host it calls is api.anthropic.com, at the addresses Anthropic publishes for it
    (platform.claude.com/docs/en/api/ip-addresses, which says they do not change without
    notice): no other address, not one in the cluster, holds the key's traffic. A stand-in
    upstream (gateway.anthropicBaseUrl) needs a NetworkPolicy of its own, as the end-to-end
    suite's has."""
    gateway = _policy(render(tmp_path), GATEWAY)
    dns = [rule for rule in gateway["egress"] if not rule.get("to")]
    assert [sorted((p["protocol"], p["port"]) for p in rule["ports"]) for rule in dns] == [
        [("TCP", 53), ("UDP", 53)]]
    [anthropic] = [rule for rule in gateway["egress"] if rule.get("to")]
    assert anthropic["to"] == [{"ipBlock": {"cidr": cidr}} for cidr in ANTHROPIC_API]
    assert anthropic["ports"] == [{"protocol": "TCP", "port": 443}]


def _opted_out(tmp_path, api_given: bool) -> list[dict[str, Any]]:
    """The chart with networkPolicy.enabled=false, the API server's addresses given or -- as
    README.md#network's opt-out leaves them -- not: rendered without the suite's REQUIRED,
    whose --set would give them back whatever a values file said."""
    if api_given:
        return render(tmp_path, {"networkPolicy": {"enabled": False}})
    args = ["helm", "template", "t", str(CHART), "--set", "networkPolicy.enabled=false",
            "--set", "gateway.anthropicApiKeySecretRef.name=anthropic",
            "--set", "gateway.anthropicApiKeySecretRef.key=api-key"]
    out = subprocess.run(args, capture_output=True, text=True, check=True).stdout
    return [doc for doc in yaml.safe_load_all(out) if doc]


@pytest.mark.parametrize("api_given", [True, False],
                         ids=["policies-off", "policies-off-without-the-api"])
def test_the_gateways_policy_is_the_charts_whatever_the_values_say(tmp_path, api_given):
    """The admin API answers whoever reaches it, and it can shut the gateway down: who reaches
    the gateway is not a value. With every other policy off, the gateway's is the same."""
    docs = _opted_out(tmp_path, api_given)
    assert _policy(docs, GATEWAY) == _policy(render(tmp_path), GATEWAY)
    assert [d["metadata"]["name"] for d in docs if d["kind"] == "NetworkPolicy"] == [GATEWAY]


def test_the_admin_port_is_one_number_from_the_listener_to_the_policy(tmp_path):
    """The seam: the port the gateway listens on, the pod declares, the Service forwards, the
    policy opens to the operator, and the operator asks -- one drifted, every spend reading
    fails and the issue falls back to what its runner says it spent."""
    docs = render(tmp_path)
    container = _containers(docs)["gateway"]
    listened = int(_env(container)["ADMIN_ADDR"].rpartition(":")[2])
    declared = {p["name"]: p["containerPort"] for p in container["ports"]}[names.ADMIN_PORT_NAME]
    service = one(docs, "Service", GATEWAY)
    [forwarded] = [p for p in service["spec"]["ports"] if p["name"] == names.ADMIN_PORT_NAME]
    [opened] = [p["port"] for rule in _policy(docs, GATEWAY)["ingress"]
                if _selects(rule["from"][0], "operator") for p in rule["ports"]]
    assert forwarded["targetPort"] == names.ADMIN_PORT_NAME
    assert listened == declared == forwarded["port"] == opened == names.ADMIN_PORT


def test_the_broker_takes_fetch_from_runners(tmp_path):
    broker = _policy(render(tmp_path), "agentic-operator-broker")
    [ingress] = broker["ingress"]
    assert ingress["from"] == [{"podSelector": {"matchLabels": jobs.RUNNER_LABELS}}]
    assert sorted(p["port"] for p in ingress["ports"]) == [3128, 8080]


@pytest.mark.parametrize("value", ["name", "key"])
def test_each_half_of_the_key_ref_is_needed(tmp_path, value):
    args = ["helm", "template", "t", str(CHART),
            "--set", "networkPolicy.kubernetesApi.cidrs={10.43.0.1/32}",
            "--set", f"gateway.anthropicApiKeySecretRef.{value}=x"]
    done = subprocess.run(args, capture_output=True, text=True)
    assert done.returncode != 0 and "gateway.anthropicApiKeySecretRef" in done.stderr


def test_the_values_file_documents_every_gateway_value():
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert set(values["gateway"]) == {"revisionHistoryLimit", "anthropicApiKeySecretRef",
                                      "anthropicBaseUrl", "resources"}
    assert values["broker"]["fetchHosts"] == []


@pytest.mark.parametrize("left", [
    {"gateway": {"image": "example.test/gw:1"}},
    # What v0.28.0-dev's and v0.29.0-dev's own values.yaml held: a copy, or --reuse-values.
    {"gateway": {"image": ""}},
    {"image": {"gateway": "gateway"}},
])
def test_the_gateway_build_is_the_charts_not_a_value(tmp_path, left):
    """The operator writes this build's configuration and reads its admin API, and its pod holds
    the Anthropic key: a value would let a deploy run a build none of that was tried on. One left
    over from an older release fails the install, naming it, rather than being ignored."""
    path = tmp_path / "values.yaml"
    path.write_text(yaml.safe_dump(left))
    done = subprocess.run(["helm", "template", "t", str(CHART), *REQUIRED, "-f", str(path)],
                          capture_output=True, text=True)
    [(section, values)] = left.items()
    assert done.returncode != 0
    assert f"/{section}" in done.stderr and f"'{next(iter(values))}'" in done.stderr


def test_the_end_to_end_stack_pulls_the_gateway_the_chart_runs():
    """The suite's pods never pull (image.pullPolicy=Never): the stack has k3s pull this image
    first. Another build there leaves the gateway's pod waiting on one the stack never pulled."""
    stack = (CHART.parents[2] / "e2e" / "stack.sh").read_text()
    assert re.findall(r"^gateway=(\S+)$", stack, re.M) == [AGENTGATEWAY]
