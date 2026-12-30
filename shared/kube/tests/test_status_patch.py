



import pytest
from kubernetes.client.exceptions import ApiException

from agentic_operator.kube import conversation_status
from agentic_operator.models.crd import TurnReport


def _report(**fields) -> TurnReport:
    return TurnReport.model_validate({"turn": 2, "outcome": "reported-done", **fields})


def _sent(monkeypatch, existing, mutate, owned):
    sent = {}
    monkeypatch.setattr(conversation_status.kube, "get_cr", lambda plural, ns, name: {
        "metadata": {"resourceVersion": "1"}, "status": existing})
    monkeypatch.setattr(conversation_status.kube, "patch_cr_status",
                        lambda plural, ns, name, status, **kw: sent.update(status))
    conversation_status.patch("ns", "conv", mutate, owned)
    return sent


def test_a_cleared_field_is_sent_as_an_explicit_null(monkeypatch):
    """A merge patch that omits a key leaves the old value, so clearing must send null.

    Without this, a conversation that moves on cannot clear the waitingFor its last stop left,
    and keeps advertising that it is waiting on a person.
    """
    sent = _sent(
        monkeypatch, {"waitingFor": {"kind": "human"}, "message": "hit the cap"},
        lambda s: (setattr(s, "waiting_for", None), setattr(s, "message", None)),
        ("waitingFor", "message"),
    )
    assert "waitingFor" in sent and sent["waitingFor"] is None
    assert "message" in sent and sent["message"] is None


def test_nested_optionals_are_still_omitted_rather_than_nulled(monkeypatch):
    """Only the writer's own top-level fields get the null treatment.

    An undetermined cost must stay absent, not be written as an explicit null that a reader
    could mistake for a recorded value.
    """
    sent = _sent(monkeypatch, {}, lambda s: setattr(s, "last_turn", _report()), ("lastTurn",))
    assert "amount" not in sent["lastTurn"]["spend"]


def test_status_patch_retries_when_someone_else_wrote_first(monkeypatch):
    """A 409 means a concurrent write; re-read and re-apply rather than clobbering it."""
    reads, writes = {"n": 0}, {"n": 0}

    def _get(plural, ns, name):
        reads["n"] += 1
        return {"metadata": {"resourceVersion": str(reads["n"])}, "status": {}}

    def _patch(plural, ns, name, status, **kw):
        writes["n"] += 1
        if writes["n"] == 1:
            raise ApiException(status=409, reason="Conflict")
        return {}

    monkeypatch.setattr(conversation_status.kube, "get_cr", _get)
    monkeypatch.setattr(conversation_status.kube, "patch_cr_status", _patch)
    conversation_status.patch("ns", "conv", lambda s: setattr(s, "message", "x"), ("message",))

    assert writes["n"] == 2  # retried
    assert reads["n"] == 2   # and re-read first, so it did not resend stale data


def test_status_patch_does_not_swallow_other_api_errors(monkeypatch):
    monkeypatch.setattr(conversation_status.kube, "get_cr", lambda plural, ns, name: {
        "metadata": {"resourceVersion": "1"}, "status": {}})

    def _patch(plural, ns, name, status, **kw):
        raise ApiException(status=403, reason="Forbidden")

    monkeypatch.setattr(conversation_status.kube, "patch_cr_status", _patch)
    with pytest.raises(ApiException):
        conversation_status.patch("ns", "conv", lambda s: None, ("message",))
