"""The mocked GitLab's API (e2e/mock/gitlab), held to GitLab by the product's own client.

The operator, the receiver and the broker reach GitLab only through ``GitLabClient``; a person
reaches it through python-gitlab, as the scenarios do. So every test here drives the mock with
one of the two, never with hand-made requests: a mock that answered requests the client does not
send, or in shapes it does not read, would let every scenario pass against a GitLab that does not
exist. It is never more lenient than GitLab: an unknown token is refused, a project an account is
not in does not exist for it, and only a note's author or an admin edits it.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import gitlab
import httpx
import pytest
from gitlab.exceptions import GitlabAuthenticationError, GitlabGetError, GitlabUpdateError

from agentic_operator.providers.gitlab import GitLabClient
from e2e.harness.host import Host
from e2e.mock.gitlab.app import create_app
from e2e.mock.gitlab.state import Account, GitLab, ProjectSeed, Seed
from gitserver import serve

SEED = Seed(
    accounts=[
        Account(id=1, username="root", token="t-root", admin=True),
        Account(id=4471, username="agentic", token="t-agentic"),
        Account(id=9, username="alice", token="t-alice"),
        Account(id=10, username="bob", token="t-bob"),
        Account(id=11, username="olga", token="t-olga"),
        Account(id=66, username="mallory", token="t-mallory"),
        Account(id=12, username="gus", token="t-gus"),
    ],
    projects=[ProjectSeed(id=1, path="acme/main",
                          members={4471: 30, 9: 30, 10: 40, 11: 50, 12: 10}),
              ProjectSeed(id=2, path="gus/main", members={12: 50}, forked_from=1)],
)


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    state = GitLab(SEED, "http://placeholder", tmp_path)
    with serve(create_app(state)) as base:
        state.external_url = base
        yield base


def _person(url: str, token: str) -> gitlab.Gitlab:
    return gitlab.Gitlab(url, private_token=token)


def _issue(url: str, **attrs: object) -> int:
    project = _person(url, "t-alice").projects.get("acme/main")
    created = project.issues.create({"title": "S1 a plan", "description": "d", **attrs})
    return int(created.iid)


def test_the_products_client_reads_and_writes_issues_through_the_mock(url):
    iid = str(_issue(url, labels=["ai-agent"]))
    client = GitLabClient(url, "1", "t-agentic")
    item = client.get_work_item(iid)
    assert (item.title, item.description, item.labels, item.author, item.state) == (
        "S1 a plan", "d", ["ai-agent"], "alice", "opened")
    assert item.url == f"{url}/acme/main/-/issues/{iid}"
    note = client.post_comment(iid, "a plan")
    [said] = client.list_comments(iid)
    assert (said.id, said.author, said.author_id, said.body, said.system) == (
        note, "agentic", "4471", "a plan", False)
    client.add_labels(iid, ["plan-proposed"])
    client.remove_labels(iid, ["ai-agent"])
    assert client.get_work_item(iid).labels == ["plan-proposed"]


def test_the_products_client_sees_each_access_level_by_its_gitlab_name(url):
    client = GitLabClient(url, "acme/main", "t-agentic")
    assert [client.account_role(i) for i in ("9", "10", "11", "66")] == [
        "developer", "maintainer", "owner", "none"]


def test_the_products_client_knows_its_own_account(url):
    assert GitLabClient(url, "1", "t-agentic").self_identity() == "4471"


def test_the_products_client_opens_then_updates_a_merge_request(url):
    iid = str(_issue(url))
    client = GitLabClient(url, "1", "t-agentic")
    assert client.default_branch() == "main"
    assert client.git_remote()[0] == f"{url}/acme/main.git"
    client.ensure_branch("main", f"agent/issue-{iid}")
    client.ensure_branch("main", f"agent/issue-{iid}")  # a second time is no error
    opened = client.open_or_update_merge_request(f"agent/issue-{iid}", "main", "t", "b", iid)
    updated = client.open_or_update_merge_request(f"agent/issue-{iid}", "main", "t2", "b2", iid)
    assert (opened.created, updated.created, opened.url) == (True, False, updated.url)
    [mr] = _person(url, "t-bob").projects.get(1).mergerequests.list(state="opened")
    assert (mr.title, mr.description, mr.draft) == ("t2", f"b2\n\nCloses #{iid}", False)


def test_a_forks_merge_request_is_listed_beside_the_projects_own_as_gitlab_lists_it(url):
    """GitLab lists a merge request in the project it would be merged into, by its branch's name
    alone, with the project the branch is in: S37 stands on it. The product's client leaves a
    fork's as it is and opens the agents' own."""
    iid = str(_issue(url))
    branch = f"agent/issue-{iid}"
    host = Host(url, {"gus": "t-gus", "root": "t-root"}, keeps_log=True)
    theirs = host.fork_merge_request("acme/main", "gus/main", branch, "Mine", "Take it.", by="gus")

    client = GitLabClient(url, "1", "t-agentic")
    client.ensure_branch("main", branch)
    opened = client.open_or_update_merge_request(branch, "main", "t", "b", iid)
    assert opened.created is True
    agents, forks = host.merge_requests("acme/main", branch)  # the newest first
    assert (forks["iid"], forks["title"], forks["description"]) == (theirs, "Mine", "Take it.")
    assert (forks["project_id"], forks["source_project_id"]) == (1, 2)
    assert (agents["web_url"], agents["project_id"], agents["source_project_id"]) == (
        opened.url, 1, 1)


@pytest.mark.parametrize(("title", "draft"), [
    ("Add the notes", False), ("Draft: Add the notes", True), ("[Draft] Add the notes", True),
    ("(draft) add the notes", True), ("A draft of the notes", False)])
def test_a_merge_requests_draft_follows_its_title_as_gitlabs_does(url, title, draft):
    """GitLab reads a merge request as a draft from its title's prefix. A mock that always says
    ``draft: false`` lets S6's "not a draft" pass whatever title the product gives."""
    iid = str(_issue(url))
    client = GitLabClient(url, "1", "t-agentic")
    client.ensure_branch("main", f"agent/issue-{iid}")
    client.open_or_update_merge_request(f"agent/issue-{iid}", "main", title, "b", iid)
    [mr] = _person(url, "t-bob").projects.get(1).mergerequests.list(state="opened")
    assert mr.draft is draft


def test_notes_come_newest_first_unless_asked_as_gitlab_lists_them(url):
    """GitLab lists an issue's notes newest first by default. A mock that gave them oldest
    first would let a client that forgot to ask for ``asc`` read the thread backwards unseen."""
    iid = _issue(url)
    issue = _person(url, "t-alice").projects.get("acme/main").issues.get(iid)
    for body in ("one", "two"):
        issue.notes.create({"body": body})
    assert [n.body for n in issue.notes.list(get_all=True)] == ["two", "one"]
    assert [c.body for c in GitLabClient(url, "1", "t-agentic").list_comments(str(iid))] == [
        "one", "two"]


def test_an_internal_note_is_the_teams_own_as_gitlab_keeps_it(url):
    """S35 rests on this: GitLab shows an internal note from Reporter up, and marks it
    both ``internal`` and, its older name, ``confidential``. The product's own client, whose
    account is a developer and is shown it, leaves it out of the thread."""
    iid = _issue(url)
    alices, guss = (_person(url, token).projects.get("acme/main").issues.get(iid)
                    for token in ("t-alice", "t-gus"))
    alices.notes.create({"body": "please"})
    kept = alices.notes.create({"body": "the customer is Acme", "internal": True})
    assert (kept.internal, kept.confidential) == (True, True)

    listed = alices.notes.list(get_all=True, sort="asc")
    assert [(n.body, n.internal, n.confidential) for n in listed] == [
        ("please", False, False), ("the customer is Acme", True, True)]
    assert [n.body for n in guss.notes.list(get_all=True)] == ["please"]
    with pytest.raises(GitlabGetError) as missed:
        guss.notes.get(kept.id)
    assert missed.value.response_code == 404
    assert [c.body for c in GitLabClient(url, "1", "t-agentic").list_comments(str(iid))] == [
        "please"]


def test_a_guests_internal_note_is_public_as_gitlab_makes_it(url):
    """GitLab does not refuse it: it drops the flag (app/services/notes/build_service.rb)."""
    issue = _person(url, "t-gus").projects.get("acme/main").issues.get(_issue(url))
    assert issue.notes.create({"body": "x", "internal": True}).internal is False


def test_a_merge_request_naming_an_issue_leaves_a_system_note_on_it_as_gitlab_does(url):
    """GitLab cross-links: a merge request whose description names an issue -- "Closes #N"
    among others -- puts "mentioned in merge request !M" on that issue, a system note, once. A
    thread with no system notes leaves the product's filters for them untried."""
    iid = str(_issue(url))
    client = GitLabClient(url, "1", "t-agentic")
    client.ensure_branch("main", f"agent/issue-{iid}")
    client.open_or_update_merge_request(f"agent/issue-{iid}", "main", "t", "b", iid)
    client.open_or_update_merge_request(f"agent/issue-{iid}", "main", "t2", "b2", iid)
    [mr] = _person(url, "t-bob").projects.get(1).mergerequests.list(state="opened")
    assert [(c.body, c.system) for c in client.list_comments(iid)] == [
        (f"mentioned in merge request !{mr.iid}", True)]


def test_a_route_the_mock_does_not_have_is_answered_404_and_logged_unknown(url):
    """A call the mocked GitLab does not implement is answered as GitLab answers a route it
    does not have -- 404 -- and logged as unknown, so a run that leaned on it can fail. A
    project that is not there is an ordinary 404, not an unknown route."""
    headers = {"PRIVATE-TOKEN": "t-alice"}
    for method, path in (("GET", "/api/v4/projects/1/no_such_thing"),
                         ("POST", "/api/v4/projects/acme%2Fmain/no_such_thing"),
                         ("GET", "/api/v4/projects/999")):
        assert httpx.request(method, f"{url}{path}", headers=headers).status_code == 404
    logged = [(e["kind"], e["method"], e["path"])
              for e in httpx.get(f"{url}/_e2e/requests").json()]
    assert logged == [("unknown", "GET", "/api/v4/projects/1/no_such_thing"),
                      ("unknown", "POST", "/api/v4/projects/acme/main/no_such_thing"),
                      ("rest", "GET", "/api/v4/projects/999")]


def test_an_unknown_token_is_refused(url):
    with pytest.raises(GitlabAuthenticationError):
        GitLabClient(url, "1", "not-a-token").self_identity()


def test_a_project_an_account_is_not_in_does_not_exist_for_it(url):
    with pytest.raises(GitlabGetError) as missed:
        _person(url, "t-mallory").projects.get("acme/main")
    assert missed.value.response_code == 404


def test_a_person_labels_comments_edits_closes_and_reopens_as_the_scenarios_do(url):
    iid = _issue(url)
    issue = _person(url, "t-alice").projects.get("acme/main").issues.get(iid)
    issue.labels = ["ai-agent"]
    issue.save()
    note = issue.notes.create({"body": "please"})
    note.body = "please, now"
    note.save()
    issue.state_event = "close"
    issue.save()
    closed = _person(url, "t-bob").projects.get(1).issues.get(iid)
    assert (closed.state, closed.labels) == ("closed", ["ai-agent"])
    assert [n.body for n in closed.notes.list(get_all=True)] == ["please, now"]
    closed.state_event = "reopen"
    closed.save()
    assert _person(url, "t-alice").projects.get(1).issues.get(iid).state == "opened"


def test_a_notes_quick_actions_run_with_its_posters_rights_as_gitlabs_do(url):
    """S17 rests on this: a note's /close or /label runs with the rights of whoever
    posted it, and its line is not kept. An escaped one, or one in a code block, is text."""
    iid = _issue(url, labels=["ai-agent"])
    issue = _person(url, "t-agentic").projects.get(1).issues.get(iid)
    issue.notes.create({"body": "Built it.\n\\/close\n/label ~injected\n/unlabel ~ai-agent\n"
                                "```\n/close\n```"})
    seen = _person(url, "t-alice").projects.get(1).issues.get(iid)
    assert (seen.state, seen.labels) == ("opened", ["injected"])
    assert [n.body for n in seen.notes.list(get_all=True)] == [
        "Built it.\n\\/close\n```\n/close\n```"]

    issue.notes.create({"body": "Closing.\n/CLOSE  "})
    assert _person(url, "t-alice").projects.get(1).issues.get(iid).state == "closed"


def test_a_quick_action_its_poster_may_not_run_is_skipped_as_gitlab_skips_it(url):
    """A guest may comment on alice's issue, not close it: the line still goes, the issue
    stays open, and the note is posted."""
    iid = _issue(url)
    _person(url, "t-gus").projects.get(1).issues.get(iid).notes.create(
        {"body": "Not mine.\n/close"})
    seen = _person(url, "t-alice").projects.get(1).issues.get(iid)
    assert seen.state == "opened"
    assert [n.body for n in seen.notes.list(get_all=True)] == ["Not mine."]


def test_only_a_notes_author_or_an_admin_edits_it(url):
    iid = _issue(url)
    note_id = _person(url, "t-alice").projects.get(1).issues.get(iid).notes.create(
        {"body": "mine"}).id
    theirs = _person(url, "t-bob").projects.get(1).issues.get(iid).notes.get(note_id)
    theirs.body = "not yours"
    with pytest.raises(GitlabUpdateError):
        theirs.save()
    admin = _person(url, "t-root").projects.get(1).issues.get(iid).notes.get(note_id)
    admin.body = "restored"
    admin.save()
    assert _person(url, "t-alice").projects.get(1).issues.get(iid).notes.get(
        note_id).body == "restored"
