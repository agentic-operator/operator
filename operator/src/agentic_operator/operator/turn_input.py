"""A turn's input, as the operator builds it and fits it into a Secret (``models.turn``).

The runner used to read all of this itself -- its workspace and role from the API server, the
issue and its thread from the tracker -- which is why its pod held the tracker's token and the
comment-signing key. Now the operator reads it, once, as it starts the turn, and the runner
reads one file.
"""

from __future__ import annotations

from collections.abc import Callable

from agentic_operator import kube
from agentic_operator.common import attribution, jobs
from agentic_operator.models.crd import AgentRoleSpec
from agentic_operator.models.events import Comment, WorkItem
from agentic_operator.models.turn import RoleSummary, ThreadComment, TurnInput


class TooLarge(Exception):
    """The input does not fit a Secret even without a single comment of the thread."""

    def __init__(self, size: int) -> None:
        super().__init__(f"the turn's input takes {size} bytes without its thread, over the "
                         f"{jobs.INPUT_LIMIT}-byte limit of a Secret")
        self.size = size


def work_item(item: WorkItem, visible: Callable[[str], str]) -> WorkItem:
    """The work item as an agent reads it: its description as a person reading the tracker sees
    it (``visible``: nothing the page hides). A title shows as written."""
    if not item.description:
        return item
    return item.model_copy(update={"description": visible(item.description)})


def thread(comments: list[Comment], key: str | None, self_id: str | None,
           visible: Callable[[str], str]) -> list[ThreadComment]:
    """The thread as an agent reads it: who each comment is from -- an agent only on a comment
    our own account (``self_id``) posted, by its signature over the raw text -- and its text as
    a person reading the tracker sees it (``visible``: nothing the page hides), without
    any marker. A system note, or a comment that shows nothing but a marker, says nothing to an
    agent and is left out."""
    read = [(c, attribution.strip(visible(c.body))) for c in comments if not c.system]
    return [ThreadComment(speaker=attribution.speaker(c, key, self_id), text=text)
            for c, text in read if text]


def roles(namespace: str) -> list[RoleSummary]:
    """Every AgentRole in the namespace, by name: what a planner may staff.

    There is no allow-list to keep in step with this; a role says when it should be involved
    through its own triageHints.
    """
    specs = {
        item["metadata"]["name"]: AgentRoleSpec.model_validate(item.get("spec") or {})
        for item in kube.list_cr(kube.ROLES, namespace)
    }
    return [
        RoleSummary(name=name, display_name=spec.display_name, discipline=spec.discipline,
                    available_levels=list(spec.available_levels),
                    triage_hints=spec.triage_hints or "")
        for name, spec in sorted(specs.items())
    ]


def size(document: str) -> int:
    """What a Secret holding ``document`` counts against its limit: its key and value."""
    return len(jobs.INPUT_KEY) + len(document.encode())


def bare(turn: TurnInput) -> TurnInput:
    """The input with none of its thread: the most that ``encode`` can leave out."""
    return turn.model_copy(update={"thread": [], "omitted": turn.omitted + len(turn.thread)})


def encode(turn: TurnInput) -> tuple[str, int]:
    """The input as its Secret holds it, fitted to the limit, and how many comments that left
    out: the thread's oldest go first, counted in ``omitted``, until it fits. The prompt says
    how many.

    Raises ``TooLarge`` when even the input without its thread does not fit.
    """
    document = turn.model_dump_json(by_alias=True)
    if size(document) <= jobs.INPUT_LIMIT:
        return document, 0
    base = size(bare(turn).model_dump_json(by_alias=True))
    if base > jobs.INPUT_LIMIT:
        raise TooLarge(base)
    room = jobs.INPUT_LIMIT - base
    # Each comment kept costs its JSON and a comma; keep the newest that fit.
    keep = 0
    for entry in reversed(turn.thread):
        cost = len(entry.model_dump_json(by_alias=True).encode()) + 1
        if cost > room:
            break
        room -= cost
        keep += 1
    while True:
        kept = turn.thread[len(turn.thread) - keep:] if keep else []
        fitted = turn.model_copy(update={
            "thread": kept, "omitted": turn.omitted + len(turn.thread) - len(kept)})
        document = fitted.model_dump_json(by_alias=True)
        if size(document) <= jobs.INPUT_LIMIT or keep == 0:
            return document, len(turn.thread) - len(kept)
        keep -= 1
