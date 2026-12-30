"""The operator's own account never stands as a person.

The receiver has long skipped comments by ``operatorAccountIdentifier``, so the agent's own
summary cannot start the next turn. A label was another matter: one applied with the operator's
token -- by a person holding it, or by a ``/label`` an agent's text carried -- was judged
on that account's role, and a bot account is a developer or a maintainer, so it started paid
work, credited to nobody.

The operator's own account is the one the workspace configures and the one the tracker token
acts as, whichever of them is known: the token's is checked, so a wrong or missing identifier
cannot lend the operator a role. And the operator never answers its own comment -- were it to
refuse it, the refusal would be a comment of its own, refused in turn, without end.

Through the operator's real handlers, in the world of tests/world.py, whose tracker token acts
as ``OPERATOR_ID``.
"""

from __future__ import annotations

import logging

import pytest

from agentic_operator.operator import decide
from world import MEMBER, OPERATOR_ID, build, plan, workspace

OTHER = "1111"  # an account the workspace may name as its own, that the token is not


def _workspace(configured: str | None) -> dict:
    ws = workspace()
    if configured is None:
        del ws["tracker"]["gitlab"]["operatorAccountIdentifier"]
    else:
        ws["tracker"]["gitlab"]["operatorAccountIdentifier"] = configured
    return ws


TOKENS = "the one this operator's tracker token acts as"
NAMED = "`spec.tracker.gitlab.operatorAccountIdentifier`"


@pytest.mark.parametrize("configured, labeller, why", [
    (OPERATOR_ID, OPERATOR_ID, TOKENS),
    (None, OPERATOR_ID, TOKENS),
    (OTHER, OPERATOR_ID, TOKENS),
    (OTHER, OTHER, NAMED),
], ids=["configured-is-the-token", "none-configured", "token-not-configured", "configured"])
def test_a_label_the_operators_own_account_applied_starts_nothing(monkeypatch, engine,
                                                                   configured, labeller, why):
    """Whatever its role: here a maintainer, which would otherwise approve. The refusal says
    which it is: the token's account, whose token someone used -- or only the one the workspace
    names, which may be a person's, named by mistake."""
    w = build(monkeypatch, engine, ws=_workspace(configured), triggered_by=labeller)
    w.tracker_roles[labeller] = "maintainer"
    w.created(by=labeller)

    assert not w.jobs
    assert w.status.waiting_for.reason == "InsufficientRole"
    [said] = w.said
    assert "operator's own account" in said and f"`{labeller}`" in said
    assert "For the operator's admin" in said and why in said
    assert (TOKENS if why == NAMED else NAMED) not in said

    # ...and a person who may, still can.
    w.relabels(by=MEMBER)
    assert w.state == "planning" and len(w.jobs) == 1


def test_the_operator_never_answers_its_own_comment(monkeypatch, engine, caplog):
    """A workspace naming the wrong account hands the operator its own comment as a person's:
    answered, a refusal would wake it again, and again. Nothing is decided or said, and the
    log warns of the misnamed account, both ids in hand; a person's comment still moves it on."""
    w = build(monkeypatch, engine, ws=_workspace(OTHER), status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("done", "pending")})
    w.tracker_roles[OPERATOR_ID] = "maintainer"
    with caplog.at_level(logging.WARNING):
        w.says("**Software Engineer (L1)**\n\nBuilt it.", by=OPERATOR_ID)

    assert (w.state, w.status.turn) == ("step-done", 2)
    assert not w.jobs and not w.said
    assert any(getattr(r, "context", {}).get("token_account") == OPERATOR_ID
               and getattr(r, "context", {}).get("configured") == OTHER
               for r in caplog.records if r.levelno == logging.WARNING)

    w.says("next", by=MEMBER)
    assert (w.state, w.status.turn) == ("step-running", 3)


def test_the_operator_does_not_refuse_its_own_refusal(monkeypatch, engine):
    """The workspace names the wrong account, and the tracker says neither whose the token is
    nor anyone's role. The author of the operator's refusal is then a person whose role nobody
    can tell, to be refused, and so on, in one wake, until the tracker answers again. What the
    operator has just posted it knows by its id."""
    said = decide.Tracker.say

    def few(self: decide.Tracker, body: str) -> str | None:
        if len(w.said) == 3:
            pytest.fail("the operator answers itself, without end")
        return said(self, body)

    w = build(monkeypatch, engine, ws=_workspace(OTHER), status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("done", "pending")})
    monkeypatch.setattr(decide.Tracker, "self_id", lambda self: None)
    w.lookup_fails |= {MEMBER, OPERATOR_ID}
    monkeypatch.setattr(decide.Tracker, "say", few)
    w.says("next", by=MEMBER)

    assert len(w.said) == 1 and not w.jobs
