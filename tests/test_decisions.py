"""What the operator does with the policy's answers, through its real handlers.

Each test is a moment in a conversation's life, driven the way the cluster drives it -- a
creation, a comment, a label, a Job ending -- against the real policy in a real OPA, and read
back from what the operator wrote, started and said (tests/world.py). The decisions are the
default flow's; what is tested here is that they are asked, carried out, and recorded.
"""


from __future__ import annotations

from pathlib import Path
from typing import Any

import kopf
import pytest
import yaml

from agentic_operator.operator import main as op
from conftest import ROOT


def _installed_crd(drop: str | None = None) -> Any:
    """``kube.crd`` as the cluster answers: this release's CRDs, but a conversation CRD without
    ``drop`` -- ``lastTurn.<field>`` or a status field -- as a release older than that field
    left it."""
    crds = ROOT / "deploy/chart/agentic-operator/crds"
    files = {yaml.safe_load(f.read_text())["metadata"]["name"]: f for f in crds.glob("*.yaml")}
    return lambda name: _one_crd(files[name], drop if name.startswith("agentconversations.")
                                 else None)


def _one_crd(path: Path, drop: str | None) -> dict[str, Any]:
    crd = yaml.safe_load(path.read_text())
    if drop:
        status = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]
        parent, _, field = drop.rpartition(".")
        del (status["properties"][parent] if parent else status)["properties"][field]
    return dict(crd)


@pytest.mark.parametrize("drop", ["lastTurn.comment", "lastPush", "mergeRequestCommit"])
def test_an_operator_on_an_older_crd_does_not_start(monkeypatch, caplog, drop):
    """Its schema would prune the field on write, without an error: every turn's comment, never
    posted; every push the broker records, so no turn pushed and no merge request moved.
    Through the startup handler, which is what runs it."""
    monkeypatch.setattr(op, "ENGINE", op.ENGINE)  # startup sets it; put it back after
    monkeypatch.setattr(op.kube, "load_config", lambda: None)
    monkeypatch.setattr(op.health, "serve_readiness", lambda: None)
    monkeypatch.setattr(op, "load_policy", lambda url: None)
    monkeypatch.setattr(op.kube, "crd", _installed_crd(drop=drop))
    monkeypatch.setattr(op.settings, "broker_service", "agentic-operator-broker")
    monkeypatch.setattr(op.settings, "gateway_service", "agentic-operator-gateway")
    monkeypatch.setattr(op.settings, "gateway_config_secret", "agentic-operator-gateway-config")
    monkeypatch.setattr(op.gateway, "sync", lambda namespace: True)
    with pytest.raises(kopf.PermanentError, match=drop):
        op.startup()
    assert any("older than this operator" in r.getMessage() for r in caplog.records)

    monkeypatch.setattr(op.kube, "crd", _installed_crd())
    op.startup()  # this release's CRD: it starts


def test_the_operator_checks_the_crd_for_every_field_the_broker_writes():
    """The broker's fields are named again where the operator checks them: the two lists may
    not drift, or a field the broker writes could be pruned with nothing to say so."""
    from agentic_operator.broker import report

    assert set(report.OWNED) <= set(op.BROKER_WRITES)
