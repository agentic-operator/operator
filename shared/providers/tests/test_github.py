import pytest

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.providers import scm_provider, tracker_provider
from agentic_operator.providers.github import GitHubNotImplementedError

WS = {
    "tracker": {
        "type": "github",
        "github": {
            "repo": "owner/repo",
            "tokenSecretRef": {"name": "gh", "key": "token"},
            "webhookSecretRef": {"name": "ghw", "key": "secret"},
        },
    },
    "scm": {
        "type": "github",
        "github": {"repo": "owner/repo", "tokenSecretRef": {"name": "gh", "key": "token"}},
    },
    "secrets": {},
}


def test_github_tracker_provider_is_stub():
    ws = AgentWorkspaceSpec.model_validate(WS)
    provider = tracker_provider(ws, "token")
    with pytest.raises(GitHubNotImplementedError):
        provider.get_work_item("1")


def test_github_scm_provider_is_stub():
    ws = AgentWorkspaceSpec.model_validate(WS)
    code = scm_provider(ws, "token")
    with pytest.raises(GitHubNotImplementedError):
        code.default_branch()
