"""The plan gate: an exact word from someone entitled to say it.

The failure this file exists to prevent is a gate that looks like a control and is not -- one
satisfied by a model's reading of a comment, or by anyone who can type.
"""

from __future__ import annotations

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.models.events import Comment
from agentic_operator.policy import events

OPERATOR = "4242"


def _c(author: str, body: str, system: bool = False) -> Comment:
    return Comment(id="1", author=author, author_id=author, body=body, system=system)


def _plan_then(*after: Comment) -> list[Comment]:
    """A thread where we posted the plan and the given comments followed it."""
    return [_c("7", "please fix this"), _c(OPERATOR, "**Plan**\n1. engineer L3"), *after]


def _found(comments, command="/go", own=(OPERATOR,)):
    """Who approved the plan, as the operator names what woke it (``events.comment``)."""
    ws = AgentWorkspaceSpec.model_validate({
        "tracker": {}, "scm": {}, "secrets": {}, "triage": {"approvalCommand": command}})
    thread = [c.model_copy(update={"id": str(i)}) for i, c in enumerate(comments, 1)]
    said = events.comment(thread, ws, own=own, settled=events.settled(thread, own),
                          stranger=lambda account: False)
    return said[1].author_id if said and said[0] == "approval-command" else None


# --- what counts -------------------------------------------------------------------------------


def test_the_command_alone_approves():
    assert _found(_plan_then(_c("9", "/go"))) == "9"


def test_whitespace_and_case_do_not_change_what_was_meant():
    """A trailing newline is the text box, not a decision."""
    for body in ("/go\n", "  /go  ", "/GO", "\t/Go\n"):
        assert _found(_plan_then(_c("9", body))) == "9", body


def test_a_sentence_around_the_command_is_discussion_not_consent():
    """This is the whole reason the match is exact: 'looks good but what about X' is not a yes."""
    for body in ("/go if you think it is right", "I think /go", "/go\nbut check the tests first"):
        assert _found(_plan_then(_c("9", body))) is None, body


def test_a_different_word_is_not_the_command():
    assert _found(_plan_then(_c("9", "approved"))) is None
    assert _found(_plan_then(_c("9", "lgtm"))) is None


# --- when it counts ----------------------------------------------------------------------------


def test_an_approval_before_the_plan_does_not_approve_it():
    """Otherwise a /go from an earlier round silently approves a plan written after it, which
    the approver never saw."""
    thread = [_c("9", "/go"), _c(OPERATOR, "**Plan**\n1. engineer L3")]
    assert _found(thread) is None


def test_the_first_approval_after_the_plan_wins():
    """Approval is the moment consent was given; later chatter does not re-give it."""
    assert _found(_plan_then(_c("9", "/go"), _c("11", "/go"))) == "9"


def test_our_own_comment_can_never_approve():
    """The agent ends every turn by commenting; self-approval would be a loop that spends.

    Guaranteed by the window rather than by a filter: the scan starts after our LAST comment,
    so one of ours can never fall inside it. Asserted from both sides -- ours alone, and ours
    followed by someone else's -- because either could break if the window moved.
    """
    assert _found(_plan_then(_c(OPERATOR, "/go"))) is None
    assert _found(_plan_then(_c(OPERATOR, "/go"), _c("9", "thanks"))) is None


def test_a_system_note_can_never_approve():
    assert _found(_plan_then(_c("9", "/go", system=True))) is None


# --- when the gate is off ------------------------------------------------------------------------


def test_no_command_configured_means_no_gate():
    """Unset is the behaviour before this existed: a plan runs as soon as it is written."""
    assert _found(_plan_then(_c("9", "/go")), command=None) is None


def test_without_an_operator_identity_nothing_is_approved():
    """We cannot tell our own comments apart, so we cannot find the plan -- and must not guess.
    The same reason resume is disabled without it."""
    assert _found(_plan_then(_c("9", "/go")), own=()) is None


def test_a_thread_we_have_not_posted_in_has_no_plan_to_approve():
    assert _found([_c("9", "/go")]) is None
