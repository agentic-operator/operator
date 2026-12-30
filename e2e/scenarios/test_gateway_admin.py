"""S33: the model gateway's admin API answers the operator alone -- on the built images and the
chart, on a CNI that enforces NetworkPolicy (k3s's kube-router). The operator reads every
issue's spend there; the same port shuts the gateway down for whoever reaches it, so the chart's
policy for it is not a value (README.md#network)."""

from __future__ import annotations

from e2e.harness.scenario import Scenario


def test_s33_the_gateways_admin_api_answers_the_operator_alone(scenario: Scenario) -> None:
    """S33: the operator's pod is answered on the gateway Service's admin port, as for every
    issue's spend; the receiver's pod, which takes calls from outside the cluster and is held by
    no policy of its own -- so the gateway's alone can refuse it -- is not. The operator's
    answer is the control: a refusal from a port nothing listened on would prove nothing. A
    runner's pod is refused too (S01)."""
    cluster = scenario.stack.cluster
    address, port = cluster.service_address("gateway", "admin")
    answered = cluster.run_in("operator", (
        "import urllib.request\n"
        f"print(urllib.request.urlopen('http://{address}:{port}/api/budgets/status', "
        "timeout=5).status)\n"))
    assert answered == "200", answered
    assert cluster.reaches("receiver", address, port) in ("REFUSED", "BLOCKED")
