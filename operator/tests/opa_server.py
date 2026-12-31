"""The decision policy, asked of a real OPA, loaded the way the chart loads it: the same build,
the same files, the same data paths. A test of the policy that asked anything else would test
something that never decides.

Its own module, not a conftest, so that the operator's tests and the top-level ones share it.
The policy is the chart's (deploy/chart/agentic-operator/files/policy). ``AGENTIC_POLICY_DIR``
names it where the repository is not around this file: the operator's test stage copies the
policy there.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

POLICY = Path(os.environ.get("AGENTIC_POLICY_DIR")
              or Path(__file__).resolve().parents[2] / "deploy/chart/agentic-operator/files/policy")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def opa_url() -> Iterator[str]:
    """An OPA server holding the operator's policy and the default flow."""
    port = _free_port()
    process = subprocess.Popen(
        [
            "opa", "run", "--server", f"--addr=127.0.0.1:{port}", "--log-level=error",
            f"agentic.catalog:{POLICY / 'catalog.yaml'}",
            f"agentic.flow:{POLICY / 'default-flow.yaml'}",
            str(POLICY / "engine.rego"), str(POLICY / "validate.rego"),
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    while True:
        if process.poll() is not None:
            why = process.stderr.read().decode() if process.stderr else ""
            raise RuntimeError(f"OPA did not start: {why}")
        try:
            with urllib.request.urlopen(f"{url}/health", timeout=1):
                break
        except (urllib.error.URLError, OSError):
            if time.monotonic() > deadline:
                process.kill()
                raise
            time.sleep(0.05)
    yield url
    process.terminate()
    process.wait(timeout=10)


@pytest.fixture
def opa(opa_url: str) -> Any:
    """The operator's client, asking the OPA above."""
    from agentic_operator.policy.opa import Opa

    return Opa(opa_url, timeout=30)


def put_flow(url: str, flow: Any) -> None:
    """Replace the flow OPA holds. Tests only: the operator's client cannot write."""
    request = urllib.request.Request(
        f"{url}/v1/data/agentic/flow", data=json.dumps(flow).encode(),
        headers={"Content-Type": "application/json"}, method="PUT",
    )
    with urllib.request.urlopen(request, timeout=5):
        pass


@pytest.fixture(scope="session")
def engine(opa_url: str) -> Any:
    """The operator's hold on the policy, as startup builds it: checked, with its catalog."""
    from agentic_operator.operator import main

    return main.load_policy(opa_url)


@pytest.fixture
def changed_flow(opa_url: str) -> Iterator[Callable[..., None]]:
    """The default flow with some of its rules changed, by name, and others added: one an
    organisation might write, and the operator loads. The default goes back after."""
    from agentic_operator.operator import main

    default = (POLICY / "default-flow.yaml").read_text()

    def put(changes: dict[str, dict[str, Any]], *more: dict[str, Any]) -> None:
        flow = yaml.safe_load(default)
        for name, change in changes.items():
            [rule] = [t for t in flow["transitions"] if t["name"] == name]
            rule.update(change)
        flow["transitions"] += more
        put_flow(opa_url, flow)
        main.load_policy(opa_url)

    yield put
    put_flow(opa_url, yaml.safe_load(default))
