"""Provider factory dispatch.

The backend is chosen by which block is set on the spec (provider/scm), not by a ``type``
field. A missing/unsupported block must raise rather than silently no-op.
"""

import socket
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.providers import (
    GitHubClient,
    GitLabClient,
    UnsupportedProviderError,
    scm_provider,
    tracker_provider,
)
from agentic_operator.providers import gitlab as gitlab_driver


def _spec(tracker: dict, scm: dict) -> AgentWorkspaceSpec:
    return AgentWorkspaceSpec.model_validate(
        {
            "tracker": tracker,
            "scm": scm,
            "secrets": {},
        }
    )


def test_tracker_provider_picks_gitlab_by_block():
    spec = _spec({"gitlab": {"projectId": "1"}}, {"gitlab": {"projectId": "1"}})
    assert isinstance(tracker_provider(spec, "t"), GitLabClient)


def test_tracker_provider_picks_github_by_block():
    spec = _spec({"github": {"repo": "o/r"}}, {"gitlab": {"projectId": "1"}})
    assert isinstance(tracker_provider(spec, "t"), GitHubClient)


def test_scm_provider_picks_github_by_block():
    spec = _spec({"gitlab": {"projectId": "1"}}, {"github": {"repo": "o/r"}})
    assert isinstance(scm_provider(spec, "t"), GitHubClient)


def test_missing_tracker_block_raises():
    spec = _spec({}, {"gitlab": {"projectId": "1"}})
    with pytest.raises(UnsupportedProviderError):
        tracker_provider(spec, "t")


def test_missing_scm_block_raises():
    spec = _spec({"gitlab": {"projectId": "1"}}, {})
    with pytest.raises(UnsupportedProviderError):
        scm_provider(spec, "t")


@contextmanager
def _a_host_that_never_answers() -> Iterator[str]:
    """It takes a connection, and says nothing."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        yield f"http://127.0.0.1:{server.getsockname()[1]}"


@pytest.mark.parametrize("build", [tracker_provider, scm_provider])
def test_no_request_waits_for_good(monkeypatch, build):
    """The client's library waits as long as the host does. One that takes a connection and never
    answers would hold whoever asked: the check of a workspace, a conversation's next step, one
    of the broker's threads for each turn that wants its repository. An OSError, as every
    failure to reach the host is, so each caller deals with it as it does with those."""
    monkeypatch.setattr(gitlab_driver, "REQUEST_SECONDS", 0.2)
    with ThreadPoolExecutor() as pool, _a_host_that_never_answers() as url:
        block = {"gitlab": {"projectId": "1", "baseUrl": url}}
        asked = pool.submit(build(_spec(block, block), "t").account_role, "7")
        with pytest.raises(OSError, match="timed out"):
            asked.result(5)


def test_a_request_may_take_as_long_as_gitlab_takes_to_answer():
    """GitLab ends a request itself after 60 seconds, and says so. Given up on before that, a
    comment it was still writing would be there all the same, and posted once more."""
    assert 60 < gitlab_driver.REQUEST_SECONDS <= 90


# --- what the broker forwards a turn's git with ---------------------------------------------------


def test_gitlab_takes_a_token_over_https_git_as_basic_auth_and_names_no_credential_in_the_url():
    """The broker forwards to the address and adds the header; the address is the project's
    own, as GitLab gives it, with no token in it to reach a log."""
    import base64
    from types import SimpleNamespace

    client = GitLabClient("https://gitlab.example", "1", "glpat-secret")
    client._project_cache = SimpleNamespace(
        http_url_to_repo="https://gitlab.example/group/project.git")
    url, authorization = client.git_remote()
    assert url == "https://gitlab.example/group/project.git" and "glpat" not in url
    scheme, _, credential = authorization.partition(" ")
    assert scheme == "Basic"
    assert base64.b64decode(credential).decode() == "oauth2:glpat-secret"


def test_a_github_code_host_says_it_is_not_built_rather_than_forwarding_anywhere():
    from agentic_operator.providers.github import GitHubNotImplementedError

    with pytest.raises(GitHubNotImplementedError):
        GitHubClient("https://api.github.com", "o/r", "t").git_remote()


@pytest.mark.parametrize("scm_ref, expected", [
    ({"name": "push", "key": "t"}, "push"),
    (None, "tracker"),
], ids=["the-code-hosts-own", "the-trackers-when-it-names-none"])
def test_the_code_hosts_token_is_its_own_else_the_trackers(scm_ref, expected):
    """One answer for the broker, which pushes with it, and the operator, which opens the merge
    request with it: never two accounts for one branch."""
    scm = {"projectId": "1", **({"tokenSecretRef": scm_ref} if scm_ref else {})}
    spec = _spec({"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "tracker", "key": "t"}}},
                 {"gitlab": scm})
    ref = spec.code_host_token_ref()
    assert ref is not None and ref.name == expected


def test_a_work_items_branch_is_the_workspaces_prefix_and_its_id():
    spec = _spec({"gitlab": {"projectId": "1"}}, {"gitlab": {"projectId": "1"}})
    assert spec.branch("7") == "agent/issue-7"
    custom = AgentWorkspaceSpec.model_validate({
        **spec.model_dump(by_alias=True), "conversation": {"branchPrefix": "agentic/issue-"}})
    assert custom.branch("7") == "agentic/issue-7"


# --- what the operator asks of the code host at a plan's end -------------------------------------


class _MergeRequests:
    def __init__(self, open_: list) -> None:
        self.open, self.created, self.asked = open_, [], {}

    def list(self, **kwargs):
        self.asked = kwargs
        return list(self.open)

    def create(self, fields):
        from types import SimpleNamespace

        self.created.append(fields)
        return SimpleNamespace(web_url="https://gitlab.example/g/p/-/merge_requests/2")


def _gitlab(**project) -> GitLabClient:
    from types import SimpleNamespace

    client = GitLabClient("https://gitlab.example", "1", "glpat-secret")
    client._project_cache = SimpleNamespace(**project)
    return client


def test_a_merge_request_says_whether_it_was_opened_or_updated():
    """The log says which: "opened" for both hid a second announcement of one already
    open."""
    from types import SimpleNamespace

    saved: list = []
    existing = SimpleNamespace(web_url="https://gitlab.example/g/p/-/merge_requests/1",
                               source_project_id=1, title="", description="",
                               save=lambda: saved.append(True))
    client = _gitlab(id=1, mergerequests=_MergeRequests([existing]))
    updated = client.open_or_update_merge_request("agentic/issue-7", "main", "t", "body", "7")
    assert (updated.url, updated.created) == (existing.web_url, False)
    assert saved and existing.description == "body\n\nCloses #7"

    client = _gitlab(id=1, mergerequests=_MergeRequests([]))
    opened = client.open_or_update_merge_request("agentic/issue-7", "main", "t", "body", "7")
    assert (opened.url, opened.created) == ("https://gitlab.example/g/p/-/merge_requests/2", True)


@pytest.mark.parametrize("ours", [True, False], ids=["beside-the-agents", "alone"])
def test_a_merge_request_from_a_fork_is_never_taken_for_the_agents(ours):
    """Whoever can fork the project can open a merge request from a branch of any name, the
    agents' included, and GitLab lists it by that name beside the project's own. Taken for the
    agents', a stranger's was rewritten and announced on the issue as the work to review."""
    from types import SimpleNamespace

    def _open(number: int, source_project: int) -> SimpleNamespace:
        return SimpleNamespace(web_url=f"https://gitlab.example/g/p/-/merge_requests/{number}",
                               source_project_id=source_project, title="as it was",
                               description="as it was", save=lambda: None)

    theirs, agents = _open(8, 99), _open(1, 1)
    # The newest first, as GitLab lists them.
    requests = _MergeRequests([theirs, agents] if ours else [theirs])
    client = _gitlab(id=1, mergerequests=requests)
    result = client.open_or_update_merge_request("agentic/issue-7", "main", "t", "body", "7")
    assert (theirs.title, theirs.description) == ("as it was", "as it was")
    assert result.url != theirs.web_url and result.created is not ours
    assert [r["source_branch"] for r in requests.created] == ([] if ours else ["agentic/issue-7"])


def test_the_branchs_commits_are_asked_as_a_range_and_listed_oldest_first():
    """What the merge request shows: the branch beyond the base. GitLab lists the newest
    first."""
    from types import SimpleNamespace

    asked: dict = {}

    def listing(**kwargs):
        asked.update(kwargs)
        return [SimpleNamespace(title="test: second"), SimpleNamespace(title="feat: first")]

    client = _gitlab(commits=SimpleNamespace(list=listing))
    assert client.branch_commits("agentic/issue-7", "main") == ["feat: first", "test: second"]
    assert asked == {"ref_name": "main..agentic/issue-7", "get_all": True}


def test_a_branch_the_code_host_does_not_have_holds_no_commits_and_other_errors_are_raised():
    from types import SimpleNamespace

    from gitlab.exceptions import GitlabListError

    def missing(**kwargs):
        raise GitlabListError("404 Not Found", response_code=404)

    assert _gitlab(commits=SimpleNamespace(list=missing)).branch_commits("b", "main") == []

    def down(**kwargs):
        raise GitlabListError("500 Internal Server Error", response_code=500)

    with pytest.raises(GitlabListError):
        _gitlab(commits=SimpleNamespace(list=down)).branch_commits("b", "main")
