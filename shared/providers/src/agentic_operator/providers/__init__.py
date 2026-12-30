"""Provider ports and driver factories.

``tracker_provider`` / ``scm_provider`` pick the driver from whichever block is set on the
AgentWorkspace spec (provider/scm) and return it bound to an already-resolved token.
"""

from __future__ import annotations

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.providers.base import (
    ProviderError,
    SCMProvider,
    TrackerProvider,
    UnsupportedProviderError,
    WebhookSecretError,
    WebhookVerificationError,
)
from agentic_operator.providers.github import GitHubClient
from agentic_operator.providers.gitlab import GitLabClient

__all__ = [
    "TrackerProvider",
    "SCMProvider",
    "ProviderError",
    "WebhookSecretError",
    "WebhookVerificationError",
    "UnsupportedProviderError",
    "GitLabClient",
    "GitHubClient",
    "tracker_provider",
    "scm_provider",
]


def tracker_provider(
    spec: AgentWorkspaceSpec, token: str, timeout: float | None = None
) -> TrackerProvider:
    """Build the tracker driver from whichever block is set on ``spec.tracker``. ``timeout``:
    the seconds each of its requests may take; None leaves it to the driver."""
    if spec.tracker.gitlab is not None:
        gl = spec.tracker.gitlab
        return GitLabClient(gl.base_url, gl.project_id or "", token, timeout=timeout)
    if spec.tracker.github is not None:
        gh = spec.tracker.github
        return GitHubClient(gh.base_url, gh.repo or "", token)
    raise UnsupportedProviderError("provider: set a supported block (gitlab or github)")


def scm_provider(spec: AgentWorkspaceSpec, token: str) -> SCMProvider:
    """Build the code-host provider from whichever block is set on ``spec.scm``."""
    if spec.scm.gitlab is not None:
        gl = spec.scm.gitlab
        return GitLabClient(gl.base_url, gl.project_id or "", token)
    if spec.scm.github is not None:
        gh = spec.scm.github
        return GitHubClient(gh.base_url, gh.repo or "", token)
    raise UnsupportedProviderError("scm: set a supported block (gitlab or github)")
