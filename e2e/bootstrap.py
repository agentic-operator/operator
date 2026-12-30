"""Set the end-to-end cluster up, then write ``out/e2e/<profile>/stack.json`` for the scenarios.

Run in the driver container, after ``e2e/stack.sh up``: ``python -m e2e.bootstrap --profile
mocked``, or ``--profile live`` once ``e2e.live.gitlab_ce`` set GitLab CE up. In order: the
kubeconfig k3s wrote, pointed at ``k3s`` on the stack's network; each workspace's webhook, made
through its code host's API as a person makes one, its signing token kept; the chart from the
working tree, with the images the stack imported; the fixtures; and the receiver answering at
the node's port 80, as the code hosts reach it.

The live run's model key comes from ``ANTHROPIC_API_KEY`` and goes only into the cluster's
Secret: ``stack.json`` leaves it out, and the records are scrubbed of it from the environment
(``e2e.harness.records.secrets_of``).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from typing import Any, NamedTuple

import gitlab
import httpx
import yaml
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException

from e2e.fixtures import (
    FETCH_HOST,
    NS,
    PLANNER_OF,
    RUNTIME_OF,
    SHIPPED,
    Access,
    Net,
    Workspace,
    manifests,
)

SEEDS = Path(__file__).parent / "seeds"
MODEL_KEY = "e2e-model-key"  # e2e/compose.yaml's E2E_MODEL_KEY
# The live run's cap on each main issue. A flow cost a few tenths of a USD on claude-haiku-4-5,
# whose tokens cost ten times what claude-haiku-5-5's do: a whole run stays well under 1 USD.
LIVE_CAP = 0.5


class Hosts(NamedTuple):
    """A profile's code hosts and who acts on them."""

    urls: dict[str, str]  # by name, as the cluster reaches each
    tokens: dict[str, dict[str, str]]  # by host, then username: each host's accounts' own
    operator_id: str  # the account the tracker token is
    model_key: str
    planned: list[tuple[str, str, str, float | None]]  # workspace, host, project, cap


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["mocked", "live"], required=True)
    profile = parser.parse_args().profile
    net = Net(os.environ.get("E2E_NET", "172.31.250"))
    out = Path("out/e2e") / profile
    kubeconfig = _kubeconfig(out)
    config.load_kube_config(str(kubeconfig))

    hosts, tokens, operator_id, model_key, planned = (
        _mocked(net) if profile == "mocked" else _live(out))
    workspaces = [Workspace(name, hosts[host], project,
                            _hook(hosts[host], tokens[host]["root"], project,
                                  f"http://{net.k3s}/webhook/{NS}/{name}"),
                            tracker_token=tokens[host]["agentic"],
                            push_token=tokens[host]["pusher"], cap=cap,
                            runtime=RUNTIME_OF.get(name), planner=PLANNER_OF.get(name, "lead"))
                  for name, host, project, cap in planned]
    access = Access(operator_id=operator_id, model_key=model_key,
                    marker_key=secrets.token_hex(32), workspaces=workspaces)

    every = manifests(profile, net, access)
    # The Secrets first: the model gateway reads the Anthropic key from one, and helm waits for
    # the gateway to be ready.
    _namespace()
    for manifest in (m for m in every if m["kind"] == "Secret"):
        _apply(manifest)
    _helm(kubeconfig, _api_cidrs(),
          f"http://{net.model}:8080/v1" if profile == "mocked" else "",
          [FETCH_HOST] if profile == "mocked" else [])
    for manifest in (m for m in every if m["kind"] != "Secret"):
        _apply(manifest)
    _wait("the receiver", lambda: httpx.get(f"http://{net.k3s}/healthz", timeout=5)
          .status_code == 200, 180)

    (out / "stack.json").write_text(json.dumps({
        "profile": profile, "namespace": NS, "kubeconfig": str(kubeconfig),
        "receiver": f"http://{net.k3s}",
        "model": f"http://{net.model}:8080" if profile == "mocked" else None,
        "hosts": hosts, "tokens": tokens, "marker_key": access.marker_key,
        "secrets": [access.marker_key, *(t for held in tokens.values() for t in held.values()),
                    *(w.signing for w in workspaces)],
        "workspaces": {w.name: {"host": next(k for k, v in hosts.items() if v == w.host),
                                "project": w.project, "signing": w.signing, "cap": w.cap}
                       for w in workspaces},
    }, indent=1))
    print(f"the {profile} stack is up: {out / 'stack.json'}")


def _mocked(net: Net) -> Hosts:
    """The two mocked GitLabs, their seeds' accounts, and the mocked model's key."""
    return Hosts({"gitlab-1": f"http://{net.gitlab_1}:8080",
                  "gitlab-2": f"http://{net.gitlab_2}:8080"},
                 {host: {a["username"]: a["token"] for a in _seed(host)["accounts"]}
                  for host in ("gitlab-1", "gitlab-2")},
                 "4471", MODEL_KEY,
                 [("main", "gitlab-1", "acme/main", None),
                  ("budget", "gitlab-1", "acme/budget", 0.002),
                  ("left", "gitlab-1", "acme/left", None),
                  ("right", "gitlab-2", "other/right", None),
                  ("scribe", "gitlab-1", "acme/scribe", None),
                  ("runtime", "gitlab-1", "acme/runtime", None),
                  ("older", "gitlab-1", "acme/older", None),
                  ("audit", "gitlab-1", "acme/audit", None),
                  ("fetch", "gitlab-1", "acme/fetch", None),
                  ("thrifty", "gitlab-1", "acme/thrifty", 0.01),
                  (SHIPPED, "gitlab-1", "acme/example", None)])  # its cap is the example's


def _live(out: Path) -> Hosts:
    """GitLab CE as ``e2e.live.gitlab_ce`` set it up, and the real model's key from the shell.
    S16's workspaces need a second code host, which the live run does not have."""
    ce = json.loads((out / "gitlab.json").read_text())
    accounts: dict[str, dict[str, Any]] = ce["accounts"]
    return Hosts({"gitlab": str(ce["url"])},
                 {"gitlab": {"root": str(ce["root"]["token"]),
                             **{name: str(a["token"]) for name, a in accounts.items()}}},
                 str(accounts["agentic"]["id"]), os.environ["ANTHROPIC_API_KEY"],
                 [("main", "gitlab", "acme/main", LIVE_CAP),
                  ("budget", "gitlab", "acme/budget", 0.0002)])


def _kubeconfig(out: Path) -> Path:
    """The kubeconfig k3s wrote, its server the k3s service on the stack's network."""
    written = yaml.safe_load((out / "k3s" / "kubeconfig.yaml").read_text())
    for cluster in written["clusters"]:
        cluster["cluster"]["server"] = "https://k3s:6443"
    path = out / "kubeconfig.yaml"
    path.write_text(yaml.safe_dump(written))
    return path


def _seed(host: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((SEEDS / f"{host}.yaml").read_text())
    return loaded


def _hook(host: str, root_token: str, project: str, url: str) -> str:
    """The project's webhook, made as a maintainer makes one, with a signing token made here:
    GitLab 19 takes it -- ``whsec_`` and a base64 32-byte key -- and never shows it back. It asks
    for confidential comments too, so an internal note reaches the receiver (S35)."""
    token = "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()
    gitlab.Gitlab(host, private_token=root_token).projects.get(project).hooks.create(
        {"url": url, "signing_token": token, "issues_events": True, "note_events": True,
         "confidential_note_events": True, "merge_requests_events": True})
    return token


def _api_cidrs() -> list[str]:
    """Where the broker reaches the API server: its ClusterIP, and the endpoint behind it."""
    core = client.CoreV1Api()
    service = core.read_namespaced_service("kubernetes", "default").spec.cluster_ip
    endpoint = core.read_namespaced_endpoints("kubernetes", "default").subsets[0].addresses[0].ip
    return [f"{service}/32", f"{endpoint}/32"]


def _helm(kubeconfig: Path, cidrs: list[str], upstream: str, fetch_hosts: list[str]) -> None:
    """The chart, as the suite runs it: every image already in k3s (e2e/stack.sh), so that no pod
    pulls; the model gateway calling ``upstream`` (the mocked model; empty, Anthropic's API)
    with the key in Secret anthropic; and the broker fetching from ``fetch_hosts``."""
    listed = ["--set", "broker.fetchHosts={" + ",".join(fetch_hosts) + "}"] if fetch_hosts else []
    subprocess.run(
        ["helm", "install", "agentic", "deploy/chart/agentic-operator", "--namespace", NS,
         "--create-namespace", "--kubeconfig", str(kubeconfig),
         "--set", "image.tag=e2e", "--set", "image.pullPolicy=Never",
         "--set", "receiver.service.type=LoadBalancer",
         "--set", "networkPolicy.kubernetesApi.cidrs={" + ",".join(cidrs) + "}",
         "--set", "gateway.anthropicApiKeySecretRef.name=anthropic",
         "--set", "gateway.anthropicApiKeySecretRef.key=api-key",
         "--set", f"gateway.anthropicBaseUrl={upstream}", *listed,
         "--wait", "--timeout", "5m"], check=True)


def _namespace() -> None:
    """The release namespace, enforcing the restricted Pod Security Standard as a hardened
    cluster's does: a pod of ours that does not meet it never starts, and every scenario fails."""
    try:
        client.CoreV1Api().create_namespace({"metadata": {"name": NS, "labels": {
            "pod-security.kubernetes.io/enforce": "restricted"}}})
    except ApiException as exc:
        if exc.status != 409:
            raise


def _apply(manifest: dict[str, Any]) -> None:
    kind, name = manifest["kind"], manifest["metadata"]["name"]
    try:
        if kind == "Secret":
            client.CoreV1Api().create_namespaced_secret(NS, manifest)
        elif kind == "NetworkPolicy":
            client.NetworkingV1Api().create_namespaced_network_policy(NS, manifest)
        elif kind == "AgentRuntime":  # cluster-scoped
            group, version = manifest["apiVersion"].split("/")
            client.CustomObjectsApi().create_cluster_custom_object(
                group, version, "agentruntimes", manifest)
        else:
            group, version = manifest["apiVersion"].split("/")
            client.CustomObjectsApi().create_namespaced_custom_object(
                group, version, NS, f"{kind.lower()}s", manifest)
    except ApiException as exc:
        raise SystemExit(f"could not create {kind} {name}: {exc.status} {exc.body}") from exc


def _wait(what: str, ready: Any, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if ready():
                return
        except (httpx.HTTPError, OSError):
            pass
        if time.monotonic() > deadline:
            raise SystemExit(f"{what} was not ready after {timeout:.0f} s")
        time.sleep(2)


if __name__ == "__main__":
    main()
