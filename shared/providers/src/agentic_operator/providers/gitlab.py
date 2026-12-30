"""GitLab driver implementing both TrackerProvider and SCMProvider."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping
from typing import Any

import gitlab
from gitlab.const import AccessLevel
from gitlab.exceptions import GitlabGetError, GitlabListError

from agentic_operator.common.logging import get_logger
from agentic_operator.models.events import Comment, EventKind, WorkItem, WorkItemEvent
from agentic_operator.providers import hiding
from agentic_operator.providers.base import (
    MergeRequest,
    WebhookSecretError,
    WebhookVerificationError,
)

log = get_logger(__name__)

# How long a request may take, in seconds, unless its caller says: a little more than GitLab
# lets one run (60, GITLAB_RAILS_RACK_TIMEOUT), so it is GitLab that ends a slow one, and says
# so. Given up on sooner, a comment it was still writing would be posted a second time. Its
# library's own limit is none: a GitLab that took a request and never answered would hold
# whoever asked for good.
REQUEST_SECONDS = 65.0


def _identifier(value: Any) -> str | None:
    """Normalise a provider user id to an opaque string, or None when absent."""
    return str(value) if value is not None else None

# GitLab signing tokens are issued with this prefix; the remainder is the base64 HMAC key.
_SIGNING_TOKEN_PREFIX = "whsec_"
# Reject signatures whose webhook-timestamp is further away than this (replay protection).
_TIMESTAMP_TOLERANCE_SECONDS = 300


def _verify_signing_token(headers: Mapping[str, str], raw_body: bytes, signing_token: str) -> None:
    """Verify a GitLab signing-token webhook (Standard Webhooks: HMAC-SHA256).

    Signature is over ``{webhook-id}.{webhook-timestamp}.{body}``; the ``webhook-signature``
    header carries space-separated ``v1,{base64}`` values. Unlike the legacy secret token this
    also proves payload integrity, and the timestamp bounds replay.
    """
    try:
        key = base64.b64decode(signing_token.removeprefix(_SIGNING_TOKEN_PREFIX), validate=True)
    except ValueError as exc:
        raise WebhookSecretError("the signing token is not base64") from exc
    if not key:  # which anyone can sign with
        raise WebhookSecretError("the signing token is empty")

    message_id = headers.get("webhook-id", "")
    timestamp = headers.get("webhook-timestamp", "")
    received = headers.get("webhook-signature", "")
    if not received:
        raise WebhookVerificationError("missing webhook-signature header")

    try:
        sent_at = int(timestamp)
    except ValueError as exc:
        raise WebhookVerificationError("invalid webhook-timestamp") from exc
    if abs(time.time() - sent_at) > _TIMESTAMP_TOLERANCE_SECONDS:
        raise WebhookVerificationError("webhook-timestamp outside tolerance")

    # Build the signed message from the RAW body bytes, never a re-encoded string.
    message = f"{message_id}.{timestamp}.".encode() + raw_body
    expected = "v1," + base64.b64encode(hmac.new(key, message, hashlib.sha256).digest()).decode()
    # As bytes: compare_digest takes no string that is not ASCII, and a header can hold one.
    if not any(hmac.compare_digest(expected.encode(), sig.encode())
               for sig in received.split(" ") if sig):
        raise WebhookVerificationError("invalid webhook-signature")


# GitLab issue actions that mean "look at this issue again". `close` is handled before these,
# and a verb absent from both lists is dropped rather than guessed at.
_STARTS_WORK = frozenset({"open", "reopen", "update"})


def _same_project(project: Mapping[str, Any] | None, configured: str) -> bool:
    """Whether a webhook's ``project`` is the one a workspace names: by id when it names one by
    number, else by path, ignoring case as GitLab does. An event naming no project is no
    workspace's."""
    if not project:
        return False
    if configured.isdigit():
        return str(project.get("id")) == configured
    return str(project.get("path_with_namespace") or "").lower() == configured.lower()


# A line GitLab may run as a quick action: "/" and a word, then a space or the line's end. GitLab
# runs it when the word is one of its commands' names, outside code, HTML and quote blocks and
# inline code, deleting "\r" first (lib/gitlab/quick_actions/extractor.rb, 19.6.2). Matched by
# its shape, not by GitLab's names, which grow with each release and edition: a path such as
# /usr/bin/env, or a // or /* comment, is not of this shape. And every line, code blocks
# included: a parser of where blocks begin is one GitLab's own Markdown can disagree with.
_COMMAND_SHAPED = re.compile(r"^(?=/[^\s/*][^\s/]*(?:\s|$))", re.MULTILINE)


def inert(text: str) -> str:
    """``text`` as GitLab must receive it to run none of it as a quick action, and to hide
    none of it from the person reading it.

    GitLab runs a quick action with the rights of the token that posted it -- the operator's --
    and takes its line out of what it stores. Each line it might run gets a backslash before its
    ``/``: ``\\/close`` is Markdown for ``/close``, so the text reads as it was written, and is
    no command. The backslash shows only where Markdown is not read -- a code block, an HTML
    block -- where GitLab would run nothing anyway. ``\\r`` goes, as GitLab deletes it before
    reading. And every tag and line that could hide -- a comment, a link reference definition --
    is escaped so it shows (``hiding.shown``): the operator posts nothing a reader cannot see.
    Inert text stays as it is when made inert again.
    """
    return hiding.shown(_COMMAND_SHAPED.sub(lambda _: "\\", text.replace("\r", "")))


def visible(text: str) -> str:
    """``text`` -- an issue's description, a comment -- with nothing in it that could hide
    from a person reading GitLab (``hiding.visible``): what the agents read."""
    return hiding.visible(text)


def _is_closed(state: str | None) -> bool:
    """Whether GitLab reports this work item as finished.

    Only an explicit "closed" counts. A missing state is never read as closed: resolution
    DELETES the conversation and its PVC, so an absent field must fail towards keeping the
    work alive rather than towards destroying it.
    """
    return state == "closed"


class GitLabClient:
    """GitLab implementation of the provider ports.

    Construct one per (project, token). Used for the issue board (tracker.gitlab) and/or the
    code host (scm.gitlab) -- those may carry different tokens/projects, so instantiate
    separately for each role.
    """

    provider_name = "gitlab"

    def __init__(
        self, base_url: str, project_id: str, token: str, timeout: float | None = None
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._project_id = project_id
        self._token = token
        self._gl = gitlab.Gitlab(self._base_url, private_token=token,
                                 timeout=REQUEST_SECONDS if timeout is None else timeout)
        self._project_cache: Any = None

    @property
    def _project(self) -> Any:
        if self._project_cache is None:
            self._project_cache = self._gl.projects.get(self._project_id)
        return self._project_cache

    # --- TrackerProvider -------------------------------------------------------------------

    def verify_and_parse_webhook(
        self, headers: Mapping[str, str], raw_body: bytes, secret: str
    ) -> WorkItemEvent | None:
        """Verify with the GitLab **signing token** and parse. ``secret`` is the signing token.

        The legacy ``X-Gitlab-Token`` secret token is deliberately not accepted: it is a
        plaintext shared value that proves neither payload integrity nor freshness (GitLab
        itself marks it "not recommended").
        """
        _verify_signing_token({k.lower(): v for k, v in headers.items()}, raw_body, secret)
        payload: dict[str, Any] = json.loads(raw_body.decode("utf-8"))
        # The URL and the signing token name a workspace; the event must also be its project's.
        # A hook from another project signed with this token -- a group hook, or one URL
        # and token on two projects -- would otherwise act on this workspace's issue with the
        # same number, and a close would delete its conversation.
        if not _same_project(payload.get("project"), self._project_id):
            project = payload.get("project") or {}
            log.warning(
                "a webhook from another project was dropped",
                extra={"context": {
                    "event_project": project.get("path_with_namespace") or project.get("id"),
                    "workspace_project": self._project_id}},
            )
            return None
        kind = payload.get("object_kind")
        if kind == "issue":
            return self._parse_issue(payload)
        if kind == "note":
            return self._parse_note(payload)
        return None

    def _parse_issue(self, payload: dict[str, Any]) -> WorkItemEvent | None:
        attrs = payload.get("object_attributes", {})
        action = attrs.get("action")
        event_kind: EventKind
        # State outranks action. The action says what just happened; the state says where the
        # work item now IS, and a closed one is finished no matter what was just done to it.
        # `close` is also honoured on its own, so a payload that omits state still resolves.
        if action == "close" or _is_closed(attrs.get("state")):
            event_kind = "resolved"
        elif action in _STARTS_WORK:
            # GitLab distinguishes opening, reopening and editing; the operator does not. All
            # three mean the same thing to it -- look at the issue, start work if it is
            # labelled -- so they cross the boundary as one kind. The allow-list stays
            # explicit: a verb this driver has never seen is dropped, not waved through.
            event_kind = "triggered"
        else:
            return None
        iid = str(attrs.get("iid"))
        labels = _label_titles(payload.get("labels", []))
        return WorkItemEvent(
            kind=event_kind,
            provider="gitlab",
            project_id=str(payload.get("project", {}).get("id", self._project_id)),
            work_item_id=iid,
            work_item_iid=iid,
            actor=payload.get("user", {}).get("username"),
            actor_identifier=_identifier(payload.get("user", {}).get("id")),
            labels=labels,
            labels_added=labels if action in ("open", "reopen") else _added_labels(payload),
            raw=payload,
        )

    def _parse_note(self, payload: dict[str, Any]) -> WorkItemEvent | None:
        attrs = payload.get("object_attributes", {})
        if attrs.get("noteable_type") != "Issue" or attrs.get("system"):
            return None  # only human comments on issues
        issue = payload.get("issue", {})
        iid = str(issue.get("iid"))
        actor = _identifier(payload.get("user", {}).get("id"))
        if attrs.get("internal") and not _is_closed(issue.get("state")):
            # The thread the operator reads leaves it out (list_comments), so a wake it caused
            # would be read as whoever commented before it.
            log.info("an internal note wakes nothing: the operator reads only comments that "
                     "everyone who can read the issue can read",
                     extra={"context": {"issue": iid, "actor": actor}})
            return None
        # Talking about a finished work item must not spend money on it. GitLab sends no
        # webhook when an issue is deleted (see #13), so a comment carrying a closed state is
        # also the only chance to notice a close whose own webhook never arrived.
        kind: EventKind = "resolved" if _is_closed(issue.get("state")) else "commented"
        return WorkItemEvent(
            kind=kind,
            provider="gitlab",
            project_id=str(payload.get("project", {}).get("id", self._project_id)),
            work_item_id=iid,
            work_item_iid=iid,
            actor=payload.get("user", {}).get("username"),
            actor_identifier=actor,
            comment_body=attrs.get("note"),
            labels=_label_titles(issue.get("labels", [])),
            raw=payload,
        )

    def get_work_item(self, work_item_id: str) -> WorkItem:
        issue = self._project.issues.get(int(work_item_id))
        return WorkItem(
            provider="gitlab",
            id=str(issue.iid),
            iid=str(issue.iid),
            project_id=str(self._project.id),
            title=issue.title or "",
            description=issue.description or "",
            labels=list(issue.labels or []),
            url=getattr(issue, "web_url", None),
            author=(issue.author or {}).get("username"),
            state=issue.state,
        )

    def list_comments(self, work_item_id: str) -> list[Comment]:
        issue = self._project.issues.get(int(work_item_id))
        notes = issue.notes.list(get_all=True, sort="asc", order_by="created_at")
        return [
            Comment(
                id=str(n.id),
                author=(n.author or {}).get("username", "unknown"),
                author_id=(str((n.author or {}).get("id")) if (n.author or {}).get("id") else None),
                body=n.body or "",
                created_at=getattr(n, "created_at", None),
                system=bool(getattr(n, "system", False)),
            )
            for n in notes
            if not _internal(n)
        ]

    def account_role(self, account_identifier: str) -> str:
        """This account's role on the project, in GitLab's own words ("developer", "owner").

        Names come from python-gitlab's ``AccessLevel`` enum rather than a local table of
        integers, so the numbers stay GitLab's. What any of them is *allowed* to do here is the
        consumer's mapping, not ours -- see ``policy.authority``.

        ``members_all`` is used rather than ``members`` so inherited group membership counts.
        A level this client's GitLab version does not name is returned as its raw number, which
        the mapping then reports as unmapped instead of guessing a bucket for it.

        ``none`` is GitLab's own answer that the account is no member: a 404 on the account.
        Anything else -- a token that may not read members, a GitLab that did not answer, a
        project that is not there -- is no answer, and raises. A GitLab that stumbles is asked
        again for some three seconds first: a turn needs the role of everyone who commented,
        and a plan that goes on by itself has nobody to ask again.
        """
        members = self._project.members_all
        try:
            # Here, not on the client: a comment whose request failed may be there all the same.
            member = members.get(int(account_identifier), retry_transient_errors=True,
                                 max_retries=5)
        except ValueError:
            return "none"  # GitLab's ids are numbers
        except GitlabGetError as exc:
            if exc.response_code != 404:
                raise
            return "none"
        level = int(getattr(member, "access_level", 0) or 0)
        try:
            return str(AccessLevel(level).name).lower()
        except ValueError:
            return str(level)

    def self_identity(self) -> str | None:
        """Provider user id this token acts as, so we can recognise our own comments."""
        self._gl.auth()
        user = self._gl.user
        uid = getattr(user, "id", None) if user else None
        return str(uid) if uid is not None else None

    def inert(self, text: str) -> str:
        return inert(text)

    def visible(self, text: str) -> str:
        return visible(text)

    def post_comment(self, work_item_id: str, body: str) -> str | None:
        issue = self._project.issues.get(int(work_item_id))
        # Whatever is posted, inert: the operator's own messages quote Kubernetes and runners.
        note = issue.notes.create({"body": inert(body)})
        # Only report an id if the client actually gave us one -- never invent a placeholder.
        note_id = getattr(note, "id", None)
        return str(note_id) if note_id is not None else None

    def add_labels(self, work_item_id: str, labels: list[str]) -> None:
        issue = self._project.issues.get(int(work_item_id))
        issue.labels = sorted(set(issue.labels or []) | set(labels))
        issue.save()

    def remove_labels(self, work_item_id: str, labels: list[str]) -> None:
        issue = self._project.issues.get(int(work_item_id))
        remove = set(labels)
        issue.labels = [label for label in (issue.labels or []) if label not in remove]
        issue.save()

    # --- SCMProvider ------------------------------------------------------------------------

    def default_branch(self) -> str:
        branch: str = self._project.default_branch
        return branch

    def git_remote(self) -> tuple[str, str]:
        # GitLab takes a token over HTTPS git as the password of basic auth, under any user
        # name; oauth2 is the one its documentation gives for every kind of token.
        url: str = self._project.http_url_to_repo
        credential = base64.b64encode(f"oauth2:{self._token}".encode()).decode()
        return url, f"Basic {credential}"

    def ensure_branch(self, base: str, name: str) -> None:
        try:
            self._project.branches.get(name)
            return
        except GitlabGetError:
            pass
        self._project.branches.create({"branch": name, "ref": base})

    def open_or_update_merge_request(
        self,
        source: str,
        target: str,
        title: str,
        body: str,
        close_work_item_id: str | None = None,
    ) -> MergeRequest:
        # GitLab runs quick actions in a description too: /merge and /approve among them.
        description = inert(body)
        if close_work_item_id:
            description = f"{description}\n\nCloses #{close_work_item_id}"
        # GitLab lists the merge requests from forks too, and a fork's branch can have any name:
        # one from another project is a stranger's, not the agents'.
        existing = [mr for mr in self._project.mergerequests.list(
                        source_branch=source, state="opened", get_all=True)
                    if mr.source_project_id == self._project.id]
        if existing:
            mr = existing[0]
            mr.title = title
            mr.description = description
            mr.save()
            return MergeRequest(url=str(mr.web_url), created=False)
        mr = self._project.mergerequests.create(
            {
                "source_branch": source,
                "target_branch": target,
                "title": title,
                "description": description,
            }
        )
        return MergeRequest(url=str(mr.web_url), created=True)

    def branch_commits(self, branch: str, base: str) -> list[str]:
        # A revision range, as git log takes one; the API lists the newest first.
        try:
            commits = self._project.commits.list(ref_name=f"{base}..{branch}", get_all=True)
        except GitlabListError as exc:
            if exc.response_code == 404:  # no such branch
                return []
            raise
        return [str(c.title) for c in reversed(commits)]


def _internal(note: Any) -> bool:
    """Whether a note is internal, which only the project's team reads (Reporter and above);
    ``confidential`` is GitLab's older name for it. A comment on a confidential issue is not:
    everyone who can read that issue reads it."""
    return bool(getattr(note, "internal", False) or getattr(note, "confidential", False))


def _added_labels(payload: dict[str, Any]) -> list[str]:
    """The labels an issue edit added, from GitLab's ``changes.labels``. None if it added none.

    An edit that does not touch the labels carries no ``changes.labels`` at all, and adds none.
    """
    change = (payload.get("changes") or {}).get("labels") or {}
    before = set(_label_titles(change.get("previous") or []))
    return [title for title in _label_titles(change.get("current") or []) if title not in before]


def _label_titles(labels: list[Any]) -> list[str]:
    """Extract label titles from a GitLab payload's label list (list of {title: ...})."""
    titles: list[str] = []
    for label in labels:
        if isinstance(label, dict) and label.get("title"):
            titles.append(str(label["title"]))
    return titles
