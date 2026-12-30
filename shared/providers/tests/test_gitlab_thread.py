"""What the GitLab driver hands over of an issue's thread, and what it says of an account.

Two answers the operator builds on without a second look (README.md#people). A comment it lists
is one that everyone who can read the issue can read: an internal note is its project team's,
and the agents would quote it in a comment everyone reads. And ``none`` is the role of an
account that has none: the operator does not answer such an account and does not show its
comments to the agents, so a tracker that did not answer must never read as ``none`` --
it would silence a colleague.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from gitlab.exceptions import GitlabCreateError, GitlabGetError

from agentic_operator.providers.gitlab import GitLabClient


def _client(**project: Any) -> GitLabClient:
    client = GitLabClient("https://gitlab.example", "1", "glpat-secret")
    client._project_cache = SimpleNamespace(**project)
    return client


def _note(note_id: int, body: str, **flags: Any) -> SimpleNamespace:
    """A note as GitLab 19 lists it: ``internal`` and ``confidential`` are the note's own, both
    false on a public comment of a confidential issue (lib/api/entities/note.rb)."""
    return SimpleNamespace(**{
        "id": note_id, "author": {"id": 9, "username": "alice"}, "body": body, "system": False,
        "created_at": "2026-12-28T10:00:00.000Z", "internal": False, "confidential": False,
        **flags})


def _thread(*notes: SimpleNamespace) -> GitLabClient:
    issue = SimpleNamespace(notes=SimpleNamespace(list=lambda **asked: list(notes)))
    return _client(issues=SimpleNamespace(get=lambda iid: issue))


def test_an_internal_note_is_not_in_the_thread():
    client = _thread(_note(1, "the plan looks good"),
                     _note(2, "the customer is Acme", internal=True, confidential=True),
                     _note(3, "/go"))
    assert [c.id for c in client.list_comments("7")] == ["1", "3"]


def test_an_older_gitlabs_internal_note_is_not_in_the_thread_either():
    """GitLab called it confidential before it called it internal, and listed only that."""
    old = _note(2, "the customer is Acme", confidential=True)
    del old.internal
    assert _thread(old).list_comments("7") == []


def _member(answer: Any) -> GitLabClient:
    def get(user_id: int, **asked: Any) -> Any:
        if isinstance(answer, Exception):
            raise answer
        return answer

    return _client(members_all=SimpleNamespace(get=get))


def test_an_account_that_is_no_member_has_no_role():
    nobody = GitlabGetError("404 Not found", response_code=404)
    assert _member(nobody).account_role("66") == "none"


@pytest.mark.parametrize("status", [403, 429, 500, 502])
def test_a_tracker_that_does_not_say_raises_rather_than_saying_none(status):
    with pytest.raises(GitlabGetError):
        _member(GitlabGetError("no answer", response_code=status)).account_role("9")


class _Stumbling(BaseHTTPRequestHandler):
    """A GitLab that has a project and an issue, and whose answers about a member, and to a
    comment, are the test's, in order: a status, or None for a connection closed without a word.
    After them it answers as it should."""

    answers: list[int | None] = []
    asked = 0

    def do_GET(self) -> None:
        if "/members/all/" in self.path:
            return self._answer({"id": 9, "access_level": 30})
        self._say(200, {"id": 1, "iid": 11})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        self._answer({"id": 77})

    def _answer(self, body: dict[str, Any]) -> None:
        type(self).asked += 1
        answer = self.answers.pop(0) if self.answers else 200
        if answer is None:
            self.close_connection = True
            return self.connection.close()
        self._say(answer, body)

    def _say(self, status: int, body: dict[str, Any]) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def stumbling() -> Iterator[tuple[GitLabClient, type[_Stumbling]]]:
    handler = type("Handler", (_Stumbling,), {"answers": [], "asked": 0})
    server = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield GitLabClient(f"http://127.0.0.1:{server.server_port}", "1", "glpat-secret"), handler
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("answer", [500, 502, 503, None], ids=["500", "502", "503", "no-answer"])
def test_a_gitlab_that_stumbles_is_asked_again(stumbling, answer):
    """A turn needs the role of everyone who commented, and one that stays unknown starts none. A
    plan that goes on by itself has nobody to ask again: one bad answer would leave it there."""
    client, gitlab = stumbling
    gitlab.answers[:] = [answer]
    assert client.account_role("9") == "developer"
    assert gitlab.asked == 2


def test_a_gitlab_that_keeps_failing_is_not_asked_for_ever(stumbling):
    """The operator has other issues to see to; the next wake asks again."""
    client, gitlab = stumbling
    gitlab.answers[:] = [502] * 100
    with pytest.raises(GitlabGetError):
        client.account_role("9")
    assert gitlab.asked == 6


def test_a_comment_that_failed_is_not_posted_again_at_once(stumbling):
    """GitLab may have kept it before it failed: asked again as a role is, one comment could
    stand there six times. The operator's next wake tries once more."""
    client, gitlab = stumbling
    gitlab.answers[:] = [502]
    with pytest.raises(GitlabCreateError):
        client.post_comment("11", "hello")
    assert gitlab.asked == 1
    assert client.post_comment("11", "hello") == "77"


def test_an_answer_is_not_asked_for_twice(stumbling):
    client, gitlab = stumbling
    gitlab.answers[:] = [404]
    assert client.account_role("9") == "none"
    assert gitlab.asked == 1


def test_a_project_the_token_cannot_see_is_no_answer_about_the_account():
    """Its 404 is the project's. Read as the account's, a renamed project or a token that lost
    its access would take everybody's role away, without a word."""
    client = GitLabClient("https://gitlab.example", "1", "glpat-secret")

    def missing(project_id: str) -> Any:
        raise GitlabGetError("404 Project Not Found", response_code=404)

    client._gl = SimpleNamespace(projects=SimpleNamespace(get=missing))  # type: ignore[assignment]
    with pytest.raises(GitlabGetError):
        client.account_role("9")


def test_an_id_that_is_not_gitlabs_has_no_role():
    """GitLab's ids are numbers: no account has another."""
    assert _member(AssertionError("asked")).account_role("alice") == "none"


def test_a_members_level_is_said_in_gitlabs_word():
    assert _member(SimpleNamespace(access_level=30)).account_role("9") == "developer"
