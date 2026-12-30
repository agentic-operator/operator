"""The cluster as a scenario reads it: conversations, their Jobs, pods and volumes, the
components' logs and an object's events -- through the Kubernetes API, on the stack's
kubeconfig, in the release's namespace."""

from __future__ import annotations

from typing import Any

from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.stream import stream

GROUP, VERSION = "agentic-operator.github.io", "v1alpha1"


class Cluster:
    def __init__(self, kubeconfig: str, namespace: str) -> None:
        api = config.new_client_from_config(kubeconfig)
        self.custom = client.CustomObjectsApi(api)
        self.core = client.CoreV1Api(api)
        self.batch = client.BatchV1Api(api)
        self.namespace = namespace

    def conversation(self, name: str) -> dict[str, Any] | None:
        try:
            found: dict[str, Any] = self.custom.get_namespaced_custom_object(
                GROUP, VERSION, self.namespace, "agentconversations", name)
            return found
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise

    def conversations(self, workspace: str) -> list[str]:
        """The names of the workspace's conversations."""
        listed = self.custom.list_namespaced_custom_object(GROUP, VERSION, self.namespace,
                                                           "agentconversations")
        return sorted(item["metadata"]["name"] for item in listed.get("items") or []
                      if (item.get("spec") or {}).get("workspaceRef") == workspace)

    def jobs(self, conversation: str) -> list[dict[str, Any]]:
        """The conversation's turns' Jobs, as the client lists them."""
        listed = self.batch.list_namespaced_job(self.namespace, label_selector="app=agentic-runner")
        return [job.to_dict() for job in listed.items
                if job.metadata.name.startswith(f"{conversation}-")]

    def job(self, conversation: str, turn: int) -> dict[str, Any] | None:
        found = [j for j in self.jobs(conversation)
                 if j["metadata"]["name"].endswith(f"-t{turn}")]
        return found[-1] if found else None

    def turn_pod(self, conversation: str, turn: int) -> dict[str, Any] | None:
        job = self.job(conversation, turn)
        if job is None:
            return None
        selector = f"batch.kubernetes.io/job-name={job['metadata']['name']}"
        pods = self.core.list_namespaced_pod(self.namespace, label_selector=selector)
        return pods.items[-1].to_dict() if pods.items else None

    def delete_pod(self, name: str, *, force: bool) -> None:
        options = client.V1DeleteOptions(grace_period_seconds=0) if force else None
        self.core.delete_namespaced_pod(name, self.namespace,
                                        grace_period_seconds=0 if force else None, body=options)

    def claims(self, conversation: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The conversation's volume claim, and the volume bound to it."""
        try:
            pvc = self.core.read_namespaced_persistent_volume_claim(
                f"conv-{conversation}", self.namespace).to_dict()
        except ApiException as exc:
            if exc.status != 404:
                raise
            return None, None
        volume = (pvc.get("spec") or {}).get("volume_name")
        if not volume:
            return pvc, None
        try:
            return pvc, self.core.read_persistent_volume(volume).to_dict()
        except ApiException as exc:
            if exc.status != 404:
                raise
            return pvc, None

    def volume(self, name: str) -> dict[str, Any] | None:
        try:
            found: dict[str, Any] = self.core.read_persistent_volume(name).to_dict()
            return found
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise

    def patch_workspace(self, name: str, spec: dict[str, Any]) -> None:
        self.custom.patch_namespaced_custom_object(GROUP, VERSION, self.namespace,
                                                   "agentworkspaces", name, {"spec": spec})

    def workspace(self, name: str) -> dict[str, Any]:
        found: dict[str, Any] = self.custom.get_namespaced_custom_object(
            GROUP, VERSION, self.namespace, "agentworkspaces", name)
        return found

    def create_workspace(self, name: str, spec: dict[str, Any]) -> None:
        self.custom.create_namespaced_custom_object(
            GROUP, VERSION, self.namespace, "agentworkspaces",
            {"apiVersion": f"{GROUP}/{VERSION}", "kind": "AgentWorkspace",
             "metadata": {"name": name, "namespace": self.namespace}, "spec": spec})

    def delete_workspace(self, name: str) -> None:
        self.custom.delete_namespaced_custom_object(GROUP, VERSION, self.namespace,
                                                    "agentworkspaces", name)

    def logs(self, component: str, tail: int | None = None) -> str:
        """The component's log -- operator, broker or receiver -- from each of its pods, one
        line a line. Read raw: the client otherwise hands back the printed form of bytes, the
        whole log on one line, and a line-by-line assertion could match across two lines."""
        pods = self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app.kubernetes.io/component={component}")
        return "\n".join(
            self.core.read_namespaced_pod_log(
                pod.metadata.name, self.namespace, container=component, tail_lines=tail,
                _preload_content=False).data.decode("utf-8", errors="replace")
            for pod in pods.items)

    def turn_log(self, conversation: str, turn: int) -> str:
        """The runner's log of ``conversation``'s turn ``turn``, read raw as ``logs`` reads. Its
        pod is the one labelled with the turn whose Job is the conversation's: a Job is named
        ``<conversation>-<role>-l<level>-t<turn>``, and main-issue-1 is a prefix of
        main-issue-12 only without the dash."""
        pods = self.core.list_namespaced_pod(
            self.namespace,
            label_selector=f"app=agentic-runner,agentic-operator.github.io/turn={turn}")
        found = [pod for pod in pods.items
                 if any(owner.kind == "Job" and owner.name.startswith(f"{conversation}-")
                        for owner in pod.metadata.owner_references or [])]
        assert found, f"no runner pod for {conversation}'s turn {turn}"
        return "\n".join(
            self.core.read_namespaced_pod_log(
                pod.metadata.name, self.namespace, container="runner",
                _preload_content=False).data.decode("utf-8", errors="replace")
            for pod in found)

    def service_address(self, component: str, port: str) -> tuple[str, int]:
        """The address and port a pod reaches the chart's ``component`` at: its Service's
        ClusterIP, and the port named ``port``."""
        [service] = self.core.list_namespaced_service(
            self.namespace, label_selector=f"app.kubernetes.io/component={component}").items
        [number] = [p.port for p in service.spec.ports if p.name == port]
        return str(service.spec.cluster_ip), int(number)

    def run_in(self, component: str, code: str) -> str:
        """The last line ``code`` prints, run by Python in the chart's ``component`` --
        operator or receiver -- in its own container: the cluster's network as that pod has
        it, its NetworkPolicies included."""
        [pod] = self.core.list_namespaced_pod(
            self.namespace, label_selector=f"app.kubernetes.io/component={component}").items
        said = stream(self.core.connect_get_namespaced_pod_exec, pod.metadata.name,
                      self.namespace, container=component, command=["python", "-c", code],
                      stderr=True, stdin=False, stdout=True, tty=False)
        return str(said).strip().splitlines()[-1]

    def reaches(self, component: str, address: str, port: int) -> str:
        """Whether ``component``'s pod opens a TCP connection to ``address``:``port``, in the
        run's probes' words (e2e/harness/plans.py): REACHED, REFUSED -- nothing listens, or a
        policy rejects it, as kube-router does -- or BLOCKED, no answer in 5 s."""
        return self.run_in(component, (
            "import socket\n"
            "s = socket.socket(); s.settimeout(5)\n"
            "try:\n"
            f"    s.connect(({address!r}, {port})); print('REACHED')\n"
            "except ConnectionRefusedError:\n"
            "    print('REFUSED')\n"
            "except OSError:\n"
            "    print('BLOCKED')\n"))

    def gateway_lists_key(self, conversation: str) -> bool:
        """Whether the model gateway counts for ``conversation``'s issue's key, asked of its
        admin API from the operator's pod, as the operator asks it: while the gateway's file
        lists the key, and not once the gateway has dropped it. Never the figure: a scenario
        reads spend from the conversation. An answer that is not one raises -- a wait's "not
        yet" -- for read as "not listed", a gateway that could not be asked would pass a wait
        for the key to be dropped."""
        address, port = self.service_address("gateway", "admin")
        name = f"{self.namespace}/{conversation}"
        said = self.run_in("operator", (
            "import json, urllib.parse, urllib.request\n"
            f"query = urllib.parse.urlencode({{'apiKeyName': {name!r}}})\n"
            f"url = 'http://{address}:{port}/api/budgets/status?' + query\n"
            "budgets = json.load(urllib.request.urlopen(url, timeout=5))['budgets']\n"
            f"print(any(b['apiKeyName'] == {name!r} and b['name'] == 'issue' "
            "for b in budgets))\n"))
        if said not in ("True", "False"):
            raise RuntimeError(f"the model gateway's budgets could not be read: {said}")
        return said == "True"

    def events(self, name: str) -> list[dict[str, Any]]:
        listed = self.core.list_namespaced_event(
            self.namespace, field_selector=f"involvedObject.name={name}")
        return [event.to_dict() for event in listed.items]

    def describe(self, conversation: str) -> str:
        """What a wait's timeout says of the conversation: its status, its last events, the
        operator's last log lines."""
        found = self.conversation(conversation) or {}
        status = found.get("status") or {}
        shown = {key: status.get(key) for key in ("phase", "state", "turn", "message",
                                                  "lastTurn", "lastPush")}
        events = [f"{e.get('reason')}: {e.get('message')}" for e in self.events(conversation)][-5:]
        log = self.logs("operator", tail=20)
        return "\n".join([f"{conversation}: {shown}", *events, "operator:", log])
