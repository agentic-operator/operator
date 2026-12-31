"""What the operator and the runner say to people goes through gettext.

The owner's rule: text a person reads is localised, even while it exists in one language, so a
translation needs no code change. Each message is checked to come out of ``_()`` -- one written
as a bare string would read fine in English and stay English forever.
"""


from __future__ import annotations

import pytest

from agentic_operator.common import text as common_text
from agentic_operator.operator import messages


@pytest.fixture
def marked(monkeypatch):
    """Translate everything into a marked form, so untranslated text stands out."""
    monkeypatch.setattr(messages, "_", lambda text: f"<<{text}>>")
    monkeypatch.setattr(common_text, "_", lambda text: f"<<{text}>>")


ROLE = {"basis": "role", "account": "9", "tracker_role": "reporter", "role": "none",
        "map": "workspace", "driver": "gitlab"}


@pytest.mark.parametrize("facts", [
    ROLE,
    {**ROLE, "map": "default"},
    {"basis": "lookup", "account": "9", "error": "Timeout", "driver": "gitlab"},
    {"basis": "unattributed", "driver": "gitlab"},
    {"basis": "absent"},
    {"basis": "operator", "account": "4471", "known_by": "token", "driver": "gitlab"},
    {"basis": "operator", "account": "1111", "known_by": "configured", "driver": "gitlab"},
], ids=["role-own-map", "role-default-map", "lookup", "unattributed", "absent",
        "operator-token", "operator-configured"])
@pytest.mark.parametrize("approving", [True, False], ids=["approving", "requesting"])
def test_every_part_of_a_refusal_is_translatable(marked, facts, approving):
    comment, why = messages.refusal(approving, facts, "member", "lifecycle", after="")
    parts = comment.split("\n\n")
    assert all(part.startswith("<<") for part in parts), parts
    assert why.startswith("<<")


def test_guidance_names_the_one_thing_to_do():
    """A comment is how people talk to it: where one makes a move, the label and the approval
    command that make the same move are not listed beside it."""
    same = [{"event": e, "rule": "next", "requires": "member", "run": "next-step"}
            for e in ("approval-command", "commented", "relabelled")]
    assert messages.next_steps(same, "/go") == (
        "A comment from a member or above starts the next step.")


def test_guidance_says_what_each_move_needs_and_does():
    guidance = [
        {"event": "approval-command", "rule": "approve", "requires": "approver",
         "to": "plan-approved"},
        {"event": "commented", "rule": "revise", "requires": "member", "run": "planner"},
    ]
    assert messages.next_steps(guidance, "/go").split("\n") == [
        "The approval command `/go` from an approver or above approves the plan.",
        "A comment from a member or above sends it to the planner.",
    ]


def test_a_spent_budget_stands_before_the_moves_that_start_a_turn():
    """And only before those: the approval here starts none, so nobody has to wait with it."""
    guidance = [
        {"event": "approval-command", "rule": "approve", "requires": "approver",
         "to": "plan-approved"},
        {"event": "commented", "rule": "revise", "requires": "member", "run": "planner"},
    ]
    assert messages.next_steps(guidance, "/go", spent=True).split("\n\n") == [
        "The approval command `/go` from an approver or above approves the plan.",
        "This issue's budget is spent. Once it is raised (`budget.perIssueHardCap` on the "
        "workspace):",
        "A comment from a member or above sends it to the planner.",
    ]


def test_nothing_to_do_is_said_plainly():
    assert messages.next_steps([], None) == "Nothing a person does moves this conversation on."


def test_a_lost_runner_says_what_kubernetes_recorded():
    """With the pod gone, the Job's own reason and message are the cause there is."""
    said = messages.runner_lost("failed", None, None, "BackoffLimitExceeded",
                                "Job has reached the specified backoff limit")
    assert "Kubernetes recorded BackoffLimitExceeded: Job has reached the specified backoff " \
           "limit" in said
    assert "Kubernetes recorded BackoffLimitExceeded." in messages.runner_lost(
        "failed", None, None, "BackoffLimitExceeded", None)
    assert messages.runner_lost("failed", None, None) == (
        "The turn's pod failed before the turn reported; the conversation's status says what "
        "Kubernetes recorded."), "with no reason recorded, the sentence it always said"


def test_what_kubernetes_recorded_is_said_in_translatable_words(marked):
    for said in (messages.runner_lost("failed", None, None, "R", "M"),
                 messages.runner_lost("failed", None, None, "R", None)):
        assert said.startswith("<<"), said


def test_no_turn_started_tells_spent_from_cap_below_a_cent():
    """0.17.0: the reply to a comment past a cap of 0.002 said "0.00 of its 0.00"."""
    said = messages.not_started(
        "budget-exhausted", {"spent": 0.0044, "cap": 0.002, "currency": "USD"}, "")
    assert "spent 0.0044 of its 0.0020 USD budget" in said
