"""Finding a plan approval in the issue thread.

The gate has to be structural, not a judgement. An LLM deciding what unlocks spending is the
inert-gate problem: it validates, it looks like a control, and it is satisfied by whatever the
model felt like. So approval is an exact string a person typed, matched here, and the *only*
other input is whether that person's tracker role maps to ``APPROVE_SPEND``.

Comments rather than labels, deliberately. Labels look tidier and add a second gate we do not
model and cannot report: the tracker's own labelling ACL. Someone the consumer's authority map
calls an approver may simply be unable to apply a label in GitLab, and the operator would have
no way to say why nothing happened. Commenting is the one action every tracker grants to the
people we can already identify.

Nothing here reads roles: who may approve is the policy's to say, asked with the standing the
operator looked up (``policy.people``).
"""

from __future__ import annotations

from collections.abc import Iterable

from agentic_operator.models.events import Comment


def _says(body: str, command: str) -> bool:
    """Whether this comment is the approval command and nothing else.

    Exact, but not brittle against humans: surrounding whitespace and case do not change what
    was meant, and a trailing newline is an artefact of the text box rather than a decision.
    Anything else in the comment -- a sentence around it, a second line -- is a discussion, and
    a discussion is not consent.
    """
    return body.strip().casefold() == command.strip().casefold()


def given(said: Iterable[Comment], command: str | None) -> Comment | None:
    """The comment that approves the standing plan, or None if there is none.

    ``said`` is what people said **after the operator's most recent comment** (``events``). The
    plan was posted by the operator, so anything before it approved something the reader had
    not seen -- and a ``/go`` from an earlier round would silently approve a plan that was later
    rewritten.

    The first match rather than the last: approval is the moment consent was given, and later
    chatter on the thread does not re-give it.

    ``command`` unset means the workspace runs no gate, so nothing is an approval.
    """
    if not command:
        return None
    return next((c for c in said if _says(c.body, command)), None)
