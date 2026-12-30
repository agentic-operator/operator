"""Who acted, and what they may do: the facts a decision about a person rests on.

The receiver records who applied a label and never wakes a conversation for the operator's own
comments; the operator names who commented and looks their role up through the workspace's
map. What a role may then do is the policy's (tests/test_decisions.py, tests/policy).
"""


import base64
import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

OPERATOR_ID = "4471"


HUMAN_ID = "99"


SIGNING_TOKEN = "whsec_" + base64.b64encode(b"test-signing-key-0123456789").decode()


WORKSPACE = {
    "spec": {
        "tracker": {
            "gitlab": {
                "projectId": "1",
                "tokenSecretRef": {"name": "t", "key": "token"},
                "webhookSecretRef": {"name": "w", "key": "secret"},
                "operatorAccountIdentifier": OPERATOR_ID,
            }
        },
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}}},
        "secrets": {},
        "triggerLabel": "ai-agent",
    }
}


def _sign(body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    key = base64.b64decode(SIGNING_TOKEN.removeprefix("whsec_"))
    digest = hmac.new(key, f"m.{ts}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": "m",
        "webhook-timestamp": ts,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
    }


def _note(author_id: str, labels=(("title", "ai-agent"),)) -> bytes:
    return json.dumps(
        {
            "object_kind": "note",
            "user": {"username": "someone", "id": int(author_id)},
            "project": {"id": 1},
            "issue": {"iid": 7, "labels": [dict(labels)] if labels else []},
            "object_attributes": {"noteable_type": "Issue", "note": "please continue",
                                  "system": False},
        }
    ).encode()


def _post(monkeypatch, body: bytes, workspace=None) -> list[dict]:
    """Deliver a signed webhook and return the CR patches the receiver produced."""
    from agentic_operator.receiver import main as r

    patches: list[dict] = []
    monkeypatch.setattr(r.kube, "load_config", lambda: None)
    monkeypatch.setattr(r.kube, "secret_value", lambda ns, n, k: SIGNING_TOKEN)
    monkeypatch.setattr(r.kube, "get_cr", lambda plural, ns, name: workspace or WORKSPACE)
    monkeypatch.setattr(
        r.kube, "patch_cr", lambda plural, ns, name, patch: patches.append(patch)
    )
    with TestClient(r.app) as client:
        client.post("/webhook/ns/ws", content=body, headers=_sign(body))
    return patches


def test_a_comment_from_agentic_operator_never_pokes(monkeypatch):
    """Every turn ends by commenting; resuming on that would loop forever at real cost."""
    assert _post(monkeypatch, _note(OPERATOR_ID)) == []


def test_a_comment_from_someone_else_pokes(monkeypatch):
    assert len(_post(monkeypatch, _note(HUMAN_ID))) == 1


def test_no_configured_operator_identifier_disables_resume(monkeypatch):
    """Without knowing our own account we cannot rule out the loop, so we fail closed."""
    ws = json.loads(json.dumps(WORKSPACE))
    del ws["spec"]["tracker"]["gitlab"]["operatorAccountIdentifier"]
    assert _post(monkeypatch, _note(HUMAN_ID), workspace=ws) == []


def test_removing_the_label_stops_the_comment_path_too(monkeypatch):
    assert _post(monkeypatch, _note(HUMAN_ID, labels=None)) == []


def test_the_poke_says_a_comment_and_nothing_about_who(monkeypatch):
    """The receiver must not thread the commenter's identity onward.

    The operator derives who asked from the thread, so no provider-shaped identifier is
    annotated onto the CR -- one less thing every new provider must populate, and one less
    place a stale value can disagree with the thread. What it does say is that a comment woke
    it, which is the event the operator names.
    """
    from agentic_operator.receiver import main as r

    patches = _post(monkeypatch, _note(HUMAN_ID))
    [poke] = patches[0]["metadata"]["annotations"].items()
    assert poke[0] == r.POKE_ANNOTATION and poke[1].startswith("comment:")


def test_a_comment_poke_records_no_trigger(monkeypatch):
    """The thread names its own author; recording it again would only add a staleable copy."""
    patches = _post(monkeypatch, _note(HUMAN_ID))
    assert "spec" not in patches[0]


def test_claude_code_gets_no_budget_on_a_capped_workspace(monkeypatch, engine):
    """End to end: the operator -> the turn's input -> the SDK's options. The model
    gateway holds the cap on every call. A budget given to Claude Code is measured at its own
    prices, once fifty times over for claude-haiku-5-5, and stopped turns at a fiftieth of the
    money left. No link may hand it one: not the operator's input, and not the role's own
    max_budget_usd. 5.00 EUR cap, 1.84 EUR spent: money is left, so the turn runs.
    """
    from test_step_report import run_given
    from world import build, workspace

    ws = workspace(budget={"currency": "EUR", "fxRate": 0.92, "perIssueHardCap": 5.0})
    w = build(monkeypatch, engine, ws=ws, status={"spend": {"amount": 1.84, "currency": "EUR"}})
    w.crs[("agentroles", "lead")]["spec"]["agentOptions"] = {"max_budget_usd": 1.0}
    w.created()
    seen = run_given(monkeypatch, w.document(), {"summary": "s", "steps": []})

    assert w.jobs, "the turn did not start: money was left"
    assert seen["options"].max_budget_usd is None, "Claude Code was given a budget of its own"
