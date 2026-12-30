"""Which build produced this, and is what I am looking at current?

Neither question was answerable from a cluster. `__version__` was a hardcoded "0.1.0" that
nothing ever updated -- v0.2.0-dev still said so -- and no status carried a generation, so a
spec the operator had not reconciled looked identical to one it had.
"""










import agentic_operator.common.version


def test_the_operator_stamps_its_build_and_the_generation_it_saw(monkeypatch):
    """Without both, a stale status is indistinguishable from a current one."""
    from agentic_operator.operator import main as op

    spec = {
        "tracker": {"gitlab": {"projectId": "1",
                               "tokenSecretRef": {"name": "t", "key": "token"},
                               "operatorAccountIdentifier": "1"}},
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "p", "key": "token"}}},
        "secrets": {},
        "triage": {"roleName": "triage"},
    }

    monkeypatch.setattr(op.kube, "secret_has_key", lambda ns, n, k: True)
    monkeypatch.setattr(op.kube, "cr_exists", lambda plural, ns, r: True)
    monkeypatch.setattr(op.kube, "get_cr", lambda plural, ns, r: {
        "spec": {"systemPromptTemplate": "plan with {{ Roles }}"}})
    monkeypatch.setattr(op.kube, "list_cr", lambda plural, ns: [])
    monkeypatch.setattr(op.kopf, "event", lambda body, **kw: None)
    monkeypatch.setattr(op, "_token_account", lambda namespace, ws: "1")  # the tracker's
    # The chart's runtime exists.
    monkeypatch.setattr(op.kube, "cluster_cr_exists", lambda plural, name: True)

    patch = type("P", (), {"status": {}})()
    op.on_workspace(
        spec=spec, body={"metadata": {"generation": 7}}, status={}, name="ws", namespace="ns",
        patch=patch,
    )
    assert patch.status["observedGeneration"] == 7
    assert patch.status["operatorVersion"] == agentic_operator.common.version.__version__
