"""Naming what happened, in the catalog's words (README.md#events).

Something woke the conversation; this says which event that is and whose act it was. Reading
facts, not deciding: what the event does is the policy's.
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from datetime import datetime

from agentic_operator.models.crd import AgentConversationStatus, AgentWorkspaceSpec
from agentic_operator.models.events import Comment
from agentic_operator.policy import approval


def settled(
    comments: list[Comment], own: Collection[str], since: str | None = None
) -> set[str]:
    """The comments that ask for nothing any more, by id: each one up to the operator's own last.

    The operator ends every turn with a comment and answers what it refuses, so what stands
    before its last one was acted on, answered, or read by the turn that ended. Without that
    line, a wake nobody spoke for -- a comment edited, or deleted before it was read -- would
    act on the authority of whoever commented last, however long ago.

    ``own``: the ids the operator's own account goes by. ``since``: when the conversation was
    created, for one that nothing has moved yet: what people wrote before it asked it for
    nothing, and a label refused without a word leaves no comment of the operator's to
    tell that by.
    """
    ours = [i for i, c in enumerate(comments) if _ours(c, own)]
    done = {c.id for c in comments[: ours[-1] + 1]} if ours else set()
    if since is not None:
        done |= {c.id for c in comments if not _made_since(c, since)}
    return done


def comment(
    comments: list[Comment],
    ws: AgentWorkspaceSpec,
    *,
    own: Collection[str],
    settled: Collection[str],
    stranger: Callable[[str | None], bool],
) -> tuple[str, Comment] | None:
    """What people said that is not ``settled``, as ``(event, the comment that makes it)``: the
    approval command -- the first comment that says exactly ``triage.approvalCommand``
    (``policy.approval``) -- or else the latest comment. None when nobody said anything.

    A ``stranger``, an account without a role here, asks for nothing. The latest of
    their comments is named only when nobody else spoke, to be refused and logged: otherwise
    anyone could keep a colleague from being heard by commenting right after them.
    """
    said = [c for c in comments
            if not c.system and c.author_id not in own and c.id not in settled]
    said = [c for c in said if not stranger(c.author_id)] or said[-1:]
    if not said:
        return None
    # A plan is shown in a comment of the operator's: with none there, nothing can be approved.
    shown = any(_ours(c, own) for c in comments)
    approving = approval.given(said, ws.triage.approval_command if shown else None)
    return ("approval-command", approving) if approving else ("commented", said[-1])


def _ours(comment: Comment, own: Collection[str]) -> bool:
    return not comment.system and comment.author_id in own


def _made_since(comment: Comment, moment: str) -> bool:
    """Whether the comment was made at ``moment`` or later. One the tracker gives no time for
    cannot be told from an old one."""
    return comment.created_at is not None and _at(comment.created_at) >= _at(moment)


def _at(written: str) -> datetime:
    """A moment as Kubernetes or a tracker writes it. Python 3.10 does not read the ``Z``."""
    return datetime.fromisoformat(written.replace("Z", "+00:00"))


def turn_outcome(status: AgentConversationStatus) -> str:
    """What the turn that was running produced, now that its Job has ended.

    Its runner's report, if it reported on this turn; otherwise the runner is lost. A report
    left from an earlier turn says nothing about this one.
    """
    report = status.last_turn
    if report is not None and report.turn == status.turn:
        return report.outcome
    return "runner-lost"
