"""The mocked GitLab's git, webhooks and request log (e2e/mock/gitlab), held to what the product
does with them: git through the real git client, with GitLab's token auth and its protected
default branch, and every webhook verified and parsed by the product's own receiver code.

A webhook the receiver could not verify, or parsed into another event than GitLab's would be,
would fail -- or pass -- every scenario for the wrong reason; so would a push the mock let
through where GitLab refuses it.
"""

from __future__ import annotations

import base64
import json
import secrets
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import gitlab
import httpx
import pytest
from fastapi import FastAPI, Request, Response

from agentic_operator.providers.gitlab import GitLabClient
from e2e.mock.gitlab.app import create_app
from e2e.mock.gitlab.state import Account, GitLab, ProjectSeed, Seed
from gitserver import serve

SEED = Seed(
    accounts=[Account(id=4471, username="agentic", token="t-agentic"),
              Account(id=9, username="alice", token="t-alice"),
              Account(id=10, username="bob", token="t-bob")],
    projects=[ProjectSeed(id=1, path="acme/main", members={4471: 30, 9: 30, 10: 40})],
)


@pytest.fixture
def stack(tmp_path: Path) -> Iterator[SimpleNamespace]:
    state = GitLab(SEED, "http://placeholder", tmp_path / "srv")
    captured: list[tuple[dict[str, str], bytes]] = []
    receiver = FastAPI()

    @receiver.post("/hook")
    async def hook(request: Request) -> Response:
        captured.append((dict(request.headers), await request.body()))
        return Response(status_code=202)

    with serve(create_app(state)) as url, serve(receiver) as receiving:
        state.external_url = url
        yield SimpleNamespace(url=url, hook=f"{receiving}/hook", captured=captured,
                              work=tmp_path / "work")


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e2e.test", *args],
                          cwd=cwd, capture_output=True, text=True)


def _clone(stack: SimpleNamespace, token: str = "t-agentic") -> Path:
    remote = stack.url.replace("http://", f"http://oauth2:{token}@") + "/acme/main.git"
    stack.work.mkdir(exist_ok=True)
    cloned = _git("clone", "-q", remote, "repo", cwd=stack.work)
    assert cloned.returncode == 0, cloned.stderr
    return stack.work / "repo"


def _commit(repo: Path, title: str, branch: str) -> str:
    _git("checkout", "-q", "-B", branch, cwd=repo)
    (repo / f"{title}.txt").write_text(title)
    _git("add", "-A", cwd=repo)
    _git("commit", "-q", "-m", title, cwd=repo)
    return _git("rev-parse", "HEAD", cwd=repo).stdout.strip()


def _person(stack: SimpleNamespace, token: str) -> Any:
    return gitlab.Gitlab(stack.url, private_token=token).projects.get("acme/main")


def _token() -> str:
    return "whsec_" + base64.b64encode(secrets.token_bytes(32)).decode()


def _hooked(stack: SimpleNamespace, **triggers: bool) -> str:
    """A hook, its signing token made here and given, as GitLab 19 takes one."""
    token = _token()
    _person(stack, "t-bob").hooks.create({"url": stack.hook, "signing_token": token,
                                          "issues_events": True, "note_events": True,
                                          "merge_requests_events": True, **triggers})
    return token


def _hooks(stack: SimpleNamespace, count: int) -> list[tuple[dict[str, str], bytes]]:
    deadline = time.monotonic() + 5
    while len(stack.captured) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(stack.captured) >= count, f"{len(stack.captured)} of {count} hooks arrived"
    return stack.captured


# --- git ------------------------------------------------------------------------------------


def test_git_goes_through_with_a_members_token_as_gitlab_takes_it(stack):
    repo = _clone(stack)
    head = _commit(repo, "first", "agent/issue-1")
    pushed = _git("push", "-q", "origin", "agent/issue-1", cwd=repo)
    assert pushed.returncode == 0, pushed.stderr
    branch = _person(stack, "t-alice").branches.get("agent/issue-1")
    assert branch.commit["id"] == head


def test_a_push_to_the_default_branch_is_refused_as_gitlab_refuses_it(stack):
    repo = _clone(stack)
    _commit(repo, "sneaky", "main")
    refused = _git("push", "-q", "origin", "main", cwd=repo)
    assert refused.returncode != 0
    assert "pre-receive hook declined" in refused.stderr
    assert "protected branches" in refused.stderr


def test_an_unknown_token_cannot_fetch(stack):
    remote = stack.url.replace("http://", "http://oauth2:not-a-token@") + "/acme/main.git"
    refused = _git("ls-remote", remote, cwd=Path("/"))
    assert refused.returncode != 0 and "Authentication failed" in refused.stderr


def test_the_products_client_lists_a_branchs_commits_oldest_first(stack):
    repo = _clone(stack)
    _commit(repo, "first", "agent/issue-1")
    _commit(repo, "second", "agent/issue-1")
    assert _git("push", "-q", "origin", "agent/issue-1", cwd=repo).returncode == 0
    client = GitLabClient(stack.url, "1", "t-agentic")
    assert client.branch_commits("agent/issue-1", "main") == ["first", "second"]
    assert client.branch_commits("agent/no-such-branch", "main") == []


def test_the_log_names_the_refs_a_push_updated(stack):
    repo = _clone(stack)
    head = _commit(repo, "first", "agent/issue-1")
    _git("push", "-q", "origin", "agent/issue-1", cwd=repo)
    entries = httpx.get(f"{stack.url}/_e2e/requests").json()
    [pushed] = [e for e in entries if e["kind"] == "git" and e.get("refs")]
    assert pushed["path"].endswith("/acme/main.git/git-receive-pack")
    assert (pushed["account"], pushed["refs"]) == ("agentic", {"refs/heads/agent/issue-1": head})


def test_push_options_are_advertised_and_those_a_push_carried_are_logged(stack):
    """GitLab advertises push options and acts on them. So does the mock advertise them
    -- else git sends none, and S19 could not fail -- and its log says which a push carried."""
    repo = _clone(stack)
    _commit(repo, "first", "agent/issue-1")
    plain = _git("push", "-q", "origin", "agent/issue-1", cwd=repo)
    _commit(repo, "second", "agent/issue-1")
    asked = _git("push", "-q", "-o", "merge_request.create", "-o", "ci.skip", "origin",
                 "agent/issue-1", cwd=repo)
    assert (plain.returncode, asked.returncode) == (0, 0), asked.stderr
    pushes = [e for e in httpx.get(f"{stack.url}/_e2e/requests").json()
              if e["kind"] == "git" and e.get("refs")]
    assert [p.get("options") for p in pushes] == [None, ["merge_request.create", "ci.skip"]]


def test_a_push_is_counted_by_its_own_commands_not_by_what_moved_meanwhile(stack, monkeypatch):
    """Scenarios push to one repository at once: a ref another push moved while this one ran
    is not this push's -- S4 once read two pushes for one."""
    from e2e.mock.gitlab import git as mock_git

    repo = _clone(stack)
    head = _commit(repo, "first", "agent/issue-1")
    real = mock_git._backend
    bare = stack.work.parent / "srv" / "acme" / "main.git"

    async def meanwhile(*args: Any, **kwargs: Any) -> Any:
        answered = await real(*args, **kwargs)
        if args[4] == "git-receive-pack":  # the push itself, not git's GET before it
            main = subprocess.run(["git", "-C", str(bare), "rev-parse", "main"],
                                  capture_output=True, text=True).stdout.strip()
            subprocess.run(["git", "-C", str(bare), "update-ref", "refs/heads/elsewhere",
                            main], check=True)
        return answered

    monkeypatch.setattr(mock_git, "_backend", meanwhile)
    assert _git("push", "-q", "origin", "agent/issue-1", cwd=repo).returncode == 0
    [pushed] = [e for e in httpx.get(f"{stack.url}/_e2e/requests").json()
                if e["kind"] == "git" and e.get("refs")]
    assert pushed["refs"] == {"refs/heads/agent/issue-1": head}


# --- webhooks -------------------------------------------------------------------------------


def test_a_hook_needs_a_maintainer(stack):
    with pytest.raises(gitlab.exceptions.GitlabCreateError) as refused:
        _person(stack, "t-alice").hooks.create({"url": stack.hook, "issues_events": True})
    assert refused.value.response_code == 403


def test_a_hooks_signing_token_is_its_makers_and_never_shown_back(stack):
    """GitLab 19's hooks API takes the signing token -- whsec_ and a base64 32-byte key -- and
    never returns it. A mock that made it up and handed it back would let the bootstrap work
    here and fail against GitLab CE."""
    created = _person(stack, "t-bob").hooks.create(
        {"url": stack.hook, "signing_token": _token(), "issues_events": True})
    assert "signing_token" not in created.attributes
    for refused in ("not-whsec", "whsec_" + base64.b64encode(b"short").decode()):
        with pytest.raises(gitlab.exceptions.GitlabCreateError) as said:
            _person(stack, "t-bob").hooks.create({"url": stack.hook, "signing_token": refused,
                                                  "issues_events": True})
        assert said.value.response_code == 400


def test_a_hook_without_a_signing_token_sends_no_signature(stack):
    _person(stack, "t-bob").hooks.create({"url": stack.hook, "issues_events": True})
    _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    headers, _ = _hooks(stack, 1)[-1]
    assert "webhook-id" in headers and "webhook-signature" not in headers


@pytest.mark.parametrize("asked", [True, False])
def test_an_internal_note_goes_to_the_webhooks_that_ask_for_confidential_comments(stack, asked):
    """A trigger of its own, and a hook of its own name (app/services/notes/
    post_process_service.rb). The receiver's parser takes it for nobody's request."""
    token = _hooked(stack, confidential_note_events=asked)
    issue = _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    issue.notes.create({"body": "the customer is Acme", "internal": True})
    issue.notes.create({"body": "go"})

    sent = _hooks(stack, 3 if asked else 2)
    assert [(h["x-gitlab-event"], json.loads(b)["event_type"]) for h, b in sent] == [
        ("Issue Hook", "issue"),
        *([("Confidential Note Hook", "confidential_note")] if asked else []),
        ("Note Hook", "note")]
    notes = [(json.loads(b)["object_attributes"]["internal"],
              GitLabClient(stack.url, "1", "").verify_and_parse_webhook(h, b, token) is None)
             for h, b in sent[1:]]
    assert notes == [*([(True, True)] if asked else []), (False, False)]


@pytest.mark.parametrize("change", ["label", "note", "close"])
def test_each_change_sends_a_hook_the_receivers_parser_accepts(stack, change):
    token = _hooked(stack)
    issue = _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    if change == "label":
        issue.labels = ["ai-agent"]
        issue.save()
    elif change == "note":
        issue.notes.create({"body": "go"})
    else:
        issue.state_event = "close"
        issue.save()
    headers, body = _hooks(stack, 2)[-1]
    event = GitLabClient(stack.url, "1", "").verify_and_parse_webhook(headers, body, token)
    assert event is not None and event.work_item_id == str(issue.iid)
    if change == "label":
        assert (event.kind, event.labels_added, headers["x-gitlab-event"]) == (
            "triggered", ["ai-agent"], "Issue Hook")
    elif change == "note":
        assert (event.kind, event.actor_identifier, event.comment_body) == (
            "commented", "9", "go")
        assert headers["x-gitlab-event"] == "Note Hook"
    else:
        assert event.kind == "resolved"


def test_an_edited_comment_sends_a_note_hook_as_gitlab_does(stack):
    """GitLab sends a Note Hook when a comment is edited -- ``object_attributes.action`` update,
    ``user`` the editor -- as when one is made, with create. A mock silent on edits would hide
    what the product does with them."""
    _hooked(stack)
    issue = _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    note = issue.notes.create({"body": "first"})
    note.body = "first, edited"
    note.save()
    sent = [json.loads(body) for _, body in _hooks(stack, 3)]
    notes = [(b["object_attributes"]["action"], b["object_attributes"]["note"],
              b["user"]["username"]) for b in sent if b.get("object_kind") == "note"]
    assert notes == [("create", "first", "alice"), ("update", "first, edited", "alice")]


def test_the_log_names_the_issue_each_hook_was_about(stack):
    """A scenario reads its own issue's hooks from the log, not every hook on the host."""
    _hooked(stack)
    issue = _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    issue.notes.create({"body": "go"})
    _hooks(stack, 2)
    deadline, logged = time.monotonic() + 5, []
    while len(logged) < 2 and time.monotonic() < deadline:
        logged = [e for e in httpx.get(f"{stack.url}/_e2e/requests").json()
                  if e["kind"] == "hook"]
        time.sleep(0.05)
    assert [(e["event"], e.get("issue")) for e in logged] == [
        ("Issue Hook", issue.iid), ("Note Hook", issue.iid)]


def test_hooks_arrive_in_order(stack):
    _hooked(stack)
    issue = _person(stack, "t-alice").issues.create({"title": "S1", "description": "d"})
    for body in ("one", "two", "three"):
        issue.notes.create({"body": body})
    said = [json.loads(body).get("object_attributes", {}).get("note")
            for _, body in _hooks(stack, 4)]
    assert said == [None, "one", "two", "three"]
