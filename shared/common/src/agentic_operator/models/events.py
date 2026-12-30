"""Normalized, provider-agnostic work-item events.

Each TrackerProvider translates its native webhook payload into these models so the rest of
the system never depends on a specific tracker's schema.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

# One kind per operator outcome, and no more. A driver knows its own tracker's vocabulary in
# full -- GitLab tells open from reopen from relabel -- but that richness stops at this
# boundary, because the operator does the same thing for all of them: start the work if the
# issue carries the trigger label. Four separate names for one behaviour only invited readers
# to hunt for a distinction that was never there.
#
#   triggered -> start the conversation, if this event applied the trigger label
#   commented -> wake it; the agent takes another turn
#   resolved  -> delete it; the tracker says the work item is finished
#
# Only the driver knows which of its own events mean "finished" -- closed, deleted, archived,
# whatever that tracker calls it. The operator never decides a ticket is done on its own.
EventKind = Literal["triggered", "commented", "resolved"]


class Comment(BaseModel):
    """A single comment/note on a work item."""

    id: str
    author: str
    # Immutable provider user id. Preferred over `author` for identity checks: a GitLab
    # username can be changed, and a freed one can be re-registered by someone else.
    author_id: str | None = None
    body: str
    created_at: str | None = None  # ISO 8601, with its offset
    system: bool = False  # provider-generated notes (label changes, etc.), not human text


class WorkItem(BaseModel):
    """A normalized issue/work item. ``description`` and comment bodies are UNTRUSTED."""

    provider: str
    id: str  # globally addressable id used for API calls
    iid: str | None = None  # human/per-project number (GitLab iid, GitHub number)
    project_id: str
    title: str
    description: str = ""
    labels: list[str] = Field(default_factory=list)
    url: str | None = None
    author: str | None = None
    state: str | None = None


class WorkItemEvent(BaseModel):
    """A normalized inbound event derived from a provider webhook."""

    kind: EventKind
    provider: str
    project_id: str
    work_item_id: str
    work_item_iid: str | None = None
    actor: str | None = None
    # Immutable provider identifier of whoever caused the event. Opaque on purpose: numeric on
    # GitLab and GitHub, an accountId string on Jira.
    actor_identifier: str | None = None
    comment_body: str | None = None
    labels: list[str] = Field(default_factory=list)
    # The labels this event applied: on an open or a reopen every label the item carries, on an
    # edit only the ones the edit added. A trigger counts only when it is applied, so editing an
    # issue that already carries it -- its description, milestone, assignee -- starts nothing.
    labels_added: list[str] = Field(default_factory=list)
    raw: dict[str, Any] = Field(default_factory=dict)  # original payload, for debugging only
