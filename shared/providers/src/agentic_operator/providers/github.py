"""GitHub driver -- not yet implemented.

Implements the same TrackerProvider/SCMProvider ports as the GitLab driver so the rest of the
system stays provider-agnostic. Issues, pull requests and webhook parsing land in a follow-up;
until then every operation raises GitHubNotImplementedError.
"""

from __future__ import annotations

from collections.abc import Mapping

from agentic_operator.models.events import Comment, WorkItem, WorkItemEvent
from agentic_operator.providers.base import MergeRequest, ProviderError

_MSG = "the GitHub provider is not implemented yet"


class GitHubNotImplementedError(ProviderError):
    """Raised by the placeholder GitHub driver until it is implemented."""


class GitHubClient:
    """Placeholder GitHub implementation of the provider ports."""

    provider_name = "github"

    def __init__(self, base_url: str, repo: str, token: str) -> None:
        self._base_url = base_url
        self._repo = repo
        self._token = token

    # --- TrackerProvider -------------------------------------------------------------------

    def verify_and_parse_webhook(
        self, headers: Mapping[str, str], raw_body: bytes, secret: str
    ) -> WorkItemEvent | None:
        raise GitHubNotImplementedError(_MSG)

    def get_work_item(self, work_item_id: str) -> WorkItem:
        raise GitHubNotImplementedError(_MSG)

    def list_comments(self, work_item_id: str) -> list[Comment]:
        raise GitHubNotImplementedError(_MSG)

    def account_role(self, account_identifier: str) -> str:
        raise GitHubNotImplementedError(_MSG)

    def self_identity(self) -> str | None:
        raise GitHubNotImplementedError(_MSG)

    def inert(self, text: str) -> str:
        raise GitHubNotImplementedError(_MSG)

    def visible(self, text: str) -> str:
        raise GitHubNotImplementedError(_MSG)

    def post_comment(self, work_item_id: str, body: str) -> str | None:
        raise GitHubNotImplementedError(_MSG)

    def add_labels(self, work_item_id: str, labels: list[str]) -> None:
        raise GitHubNotImplementedError(_MSG)

    def remove_labels(self, work_item_id: str, labels: list[str]) -> None:
        raise GitHubNotImplementedError(_MSG)

    # --- SCMProvider ------------------------------------------------------------------------

    def default_branch(self) -> str:
        raise GitHubNotImplementedError(_MSG)

    def git_remote(self) -> tuple[str, str]:
        raise GitHubNotImplementedError(_MSG)

    def ensure_branch(self, base: str, name: str) -> None:
        raise GitHubNotImplementedError(_MSG)

    def branch_commits(self, branch: str, base: str) -> list[str]:
        raise GitHubNotImplementedError(_MSG)

    def open_or_update_merge_request(
        self,
        source: str,
        target: str,
        title: str,
        body: str,
        close_work_item_id: str | None = None,
    ) -> MergeRequest:
        raise GitHubNotImplementedError(_MSG)
