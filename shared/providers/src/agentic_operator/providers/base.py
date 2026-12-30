"""Provider ports.

Two interfaces because some trackers (Jira) host no code:

* :class:`TrackerProvider` -- the issue board: webhook parsing, read, comment, label.
* :class:`SCMProvider` -- code host: clone URL, branch, open/update merge request.

A driver may implement one or both. Drivers receive an already-resolved token string; secret
resolution from Kubernetes lives in the operator/receiver, keeping drivers free of cluster deps.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from agentic_operator.models.events import Comment, WorkItem, WorkItemEvent


@dataclass(frozen=True)
class MergeRequest:
    """A merge request the code host holds for a branch: its web URL, and whether this call
    opened it -- or updated the one that was open."""

    url: str
    created: bool


class ProviderError(Exception):
    """Base class for provider driver errors."""


class WebhookVerificationError(ProviderError):
    """The webhook signature/token did not validate."""


class WebhookSecretError(ProviderError):
    """What the workspace's webhooks are signed with can verify none of them, and why: its
    admin's to mend, whoever sent the webhook."""


class UnsupportedProviderError(ProviderError):
    """No driver is registered for the configured provider type."""


@runtime_checkable
class TrackerProvider(Protocol):
    """Issue/board backend."""

    def verify_and_parse_webhook(
        self, headers: Mapping[str, str], raw_body: bytes, secret: str
    ) -> WorkItemEvent | None:
        """Validate the webhook and normalize it, or return None if it is not actionable.
        Raises ``WebhookVerificationError`` for one ``secret`` did not sign, and
        ``WebhookSecretError`` for a ``secret`` that can verify none."""
        ...

    def get_work_item(self, work_item_id: str) -> WorkItem: ...

    def list_comments(self, work_item_id: str) -> list[Comment]:
        """The thread, oldest first: every comment that everyone who can read the work item can
        read, and no other -- GitLab's internal notes are left out. The agents read what
        this lists, and answer where everyone reads."""
        ...

    def account_role(self, account_identifier: str) -> str:
        """This account's role in the TRACKER'S OWN words, e.g. "developer", "admin".

        Deliberately not normalized: mapping a tracker's vocabulary onto the operator's four
        roles is consumer policy (see ``policy.authority``), not a decision a driver may make
        on the consumer's behalf.

        Return "none" when the tracker says the account has no standing at all, and only then:
        such an account is not answered, and the agents do not read it. Raise when the
        tracker does not say.
        """
        ...

    def self_identity(self) -> str | None:
        """Provider user id this token acts as, or None if the provider cannot report it."""
        ...

    def inert(self, text: str) -> str:
        """``text`` as this tracker must receive it to run none of it as a command, reading as
        it was written -- GitLab runs quick actions with the rights of the token that posted
        them -- and to hide none of it from its reader. The operator signs what
        this returns, so what the tracker keeps is what was signed; ``post_comment`` applies it
        again, which changes nothing it returned."""
        ...

    def visible(self, text: str) -> str:
        """``text`` -- an issue's description, a comment -- as a person reading this tracker
        sees it: without what the tracker does not show, the rest as written. What the agents
        read of the work item, so nobody can give them words no one else sees."""
        ...

    def post_comment(self, work_item_id: str, body: str) -> str | None:
        """Post a comment, inert; return the provider's id for it, or None if it offers none."""
        ...

    def add_labels(self, work_item_id: str, labels: list[str]) -> None: ...

    def remove_labels(self, work_item_id: str, labels: list[str]) -> None: ...


@runtime_checkable
class SCMProvider(Protocol):
    """Code host backend."""

    def default_branch(self) -> str: ...

    def git_remote(self) -> tuple[str, str]:
        """The repository's address for git over HTTPS, with no credential in it, and the
        ``Authorization`` header value git over HTTPS takes for this token: what the broker
        forwards a turn's git to (docs/DESIGN.md#the-broker)."""
        ...

    def ensure_branch(self, base: str, name: str) -> None: ...

    def branch_commits(self, branch: str, base: str) -> list[str]:
        """The title of each commit the code host's ``branch`` holds beyond ``base``, oldest
        first: what its merge request would show. Empty when it holds none, or there is no such
        branch."""
        ...

    def open_or_update_merge_request(
        self,
        source: str,
        target: str,
        title: str,
        body: str,
        close_work_item_id: str | None = None,
    ) -> MergeRequest:
        """Create the MR/PR for ``source``, or update the open one -- this repository's: one
        from a fork's branch of the same name is somebody else's, and is left alone."""
        ...
