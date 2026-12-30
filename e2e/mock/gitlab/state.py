"""The mocked GitLab's state: accounts, projects, issues, notes and merge requests in memory, and
each project's repository a bare git repository under ``root``.

It is never more lenient than GitLab: an account sees only the projects it is a member of (an
admin sees all), changes need GitLab's access levels, and only a note's author or an admin edits
a note. Every change is told to the ``listeners`` (the webhooks, ``e2e.mock.gitlab.hooks``).
"""

from __future__ import annotations

import itertools
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

GUEST, REPORTER, DEVELOPER, MAINTAINER, OWNER = 10, 20, 30, 40, 50


class Account(BaseModel):
    id: int
    username: str
    token: str
    admin: bool = False


class ProjectSeed(BaseModel):
    id: int
    path: str
    default_branch: str = "main"
    # Account id -> GitLab's access level: 10 guest, 20 reporter, 30 developer, 40 maintainer,
    # 50 owner.
    members: dict[int, int] = Field(default_factory=dict)
    # The project this one is a fork of, by id: its branches can be offered to that one.
    forked_from: int | None = None


class Seed(BaseModel):
    accounts: list[Account]
    projects: list[ProjectSeed]


class ApiError(Exception):
    """An answer GitLab gives as an error: its status, and its ``message``."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Issue:
    id: int
    iid: int
    project_id: int
    title: str
    description: str
    labels: list[str]
    state: str
    author_id: int
    created_at: str
    updated_at: str


@dataclass
class Note:
    id: int
    project_id: int
    issue_iid: int
    body: str
    author_id: int
    created_at: str
    updated_at: str
    system: bool = False  # GitLab's own, such as a cross-link from a merge request
    internal: bool = False  # the project team's own: read and written from Reporter up


@dataclass
class MergeRequest:
    id: int
    iid: int
    project_id: int
    title: str
    description: str
    state: str
    source_project_id: int  # another project's than ``project_id``: a merge request from a fork
    source_branch: str
    target_branch: str
    author_id: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Change:
    """A change to tell the webhooks: ``kind`` is issue, note or merge_request; ``action`` is
    GitLab's (open, update, close, reopen; a note's is create); ``changes`` holds what an update
    changed, as GitLab's ``changes`` does -- ``{"labels": {"previous": [...], "current": [...]}}``.
    """

    kind: str
    action: str
    project_id: int
    actor_id: int
    obj: Any
    changes: dict[str, Any]


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())


class GitLab:
    def __init__(self, seed: Seed, external_url: str, root: Path) -> None:
        self.external_url = external_url.rstrip("/")
        self.root = root
        self.accounts = {a.id: a for a in seed.accounts}
        self._by_token = {a.token: a for a in seed.accounts}
        self.projects = {p.id: p for p in seed.projects}
        self.issues: dict[tuple[int, int], Issue] = {}
        self.notes: dict[int, Note] = {}
        self.merge_requests: dict[tuple[int, int], MergeRequest] = {}
        self.listeners: list[Callable[[Change], None]] = []
        self.lock = threading.RLock()
        self._ids = {kind: itertools.count(1) for kind in ("issue", "note", "mr")}
        self._iids = {(kind, p.id): itertools.count(1) for p in seed.projects
                      for kind in ("issue", "mr")}
        for project in seed.projects:
            self._seed(project)

    # --- who and where --------------------------------------------------------------------

    def account(self, token: str | None) -> Account:
        found = self._by_token.get(token or "")
        if found is None:
            raise ApiError(401, "401 Unauthorized")
        return found

    def project(self, ref: str, account: Account) -> ProjectSeed:
        """The project ``ref`` names -- by id, or by path ignoring case -- as ``account`` may see
        it: not at all, unless it is a member or an admin."""
        found = (self.projects.get(int(ref)) if ref.isdigit()
                 else next((p for p in self.projects.values()
                            if p.path.lower() == ref.lower()), None))
        if found is None or not (account.admin or account.id in found.members):
            raise ApiError(404, "404 Project Not Found")
        return found

    def level(self, project: ProjectSeed, account: Account) -> int:
        return OWNER if account.admin else project.members.get(account.id, 0)

    def require(self, project: ProjectSeed, account: Account, level: int) -> None:
        if self.level(project, account) < level:
            raise ApiError(403, "403 Forbidden")

    def repository(self, project: ProjectSeed) -> Path:
        return self.root / f"{project.path}.git"

    # --- issues and notes -----------------------------------------------------------------

    def new_issue(self, project: ProjectSeed, account: Account, title: str, description: str,
                  labels: list[str]) -> Issue:
        self.require(project, account, GUEST)
        with self.lock:
            stamp = now()
            issue = Issue(id=next(self._ids["issue"]), iid=next(self._iids["issue", project.id]),
                          project_id=project.id, title=title, description=description,
                          labels=_unique(labels), state="opened", author_id=account.id,
                          created_at=stamp, updated_at=stamp)
            self.issues[project.id, issue.iid] = issue
        self._tell(Change("issue", "open", project.id, account.id, issue, {}))
        return issue

    def issue(self, project: ProjectSeed, iid: int) -> Issue:
        found = self.issues.get((project.id, iid))
        if found is None:
            raise ApiError(404, "404 Issue Not Found")
        return found

    def update_issue(self, project: ProjectSeed, account: Account, iid: int, *,
                     labels: list[str] | None = None, add: list[str] | None = None,
                     remove: list[str] | None = None, state_event: str | None = None,
                     title: str | None = None, description: str | None = None) -> Issue:
        issue = self.issue(project, iid)
        if account.id != issue.author_id or labels is not None or add or remove:
            self.require(project, account, REPORTER)
        with self.lock:
            before = list(issue.labels)
            if labels is not None:
                issue.labels = _unique(labels)
            issue.labels = _unique([*issue.labels, *(add or [])])
            issue.labels = [label for label in issue.labels if label not in set(remove or [])]
            if title is not None:
                issue.title = title
            if description is not None:
                issue.description = description
            action = "update"
            if state_event == "close" and issue.state != "closed":
                issue.state, action = "closed", "close"
            elif state_event == "reopen" and issue.state == "closed":
                issue.state, action = "opened", "reopen"
            issue.updated_at = now()
        changes = ({"labels": {"previous": before, "current": list(issue.labels)}}
                   if before != issue.labels else {})
        self._tell(Change("issue", action, project.id, account.id, issue, changes))
        return issue

    def issue_notes(self, project: ProjectSeed, account: Account, iid: int) -> list[Note]:
        """The issue's notes, oldest first, as ``account`` may see them."""
        self.issue(project, iid)
        team = self.level(project, account) >= REPORTER
        return sorted((n for n in self.notes.values()
                       if (n.project_id, n.issue_iid) == (project.id, iid)
                       and (team or not n.internal)), key=lambda n: n.id)

    def note(self, project: ProjectSeed, account: Account, iid: int, note_id: int) -> Note:
        for found in self.issue_notes(project, account, iid):
            if found.id == note_id:
                return found
        raise ApiError(404, "404 Note Not Found")

    def add_note(self, project: ProjectSeed, account: Account, iid: int, body: str,
                 internal: bool = False) -> Note:
        """A note, its quick actions run as GitLab runs them (``quick_actions``): with the
        poster's rights, after the note is saved without their lines. ``internal`` from anyone
        below Reporter is dropped, and the note public, as GitLab does."""
        self.require(project, account, GUEST)
        issue = self.issue(project, iid)
        kept, actions = quick_actions(body)
        if not kept:
            raise ApiError(400, "the mock keeps no note that holds only quick actions")
        with self.lock:
            stamp = now()
            note = Note(id=next(self._ids["note"]), project_id=project.id, issue_iid=iid,
                        body=kept, author_id=account.id, created_at=stamp, updated_at=stamp,
                        internal=internal and self.level(project, account) >= REPORTER)
            self.notes[note.id] = note
        self._tell(Change("note", "create", project.id, account.id, note, {"issue": issue}))
        for name, argument in actions:
            self._quick_action(project, account, iid, name, argument)
        return note

    def _quick_action(self, project: ProjectSeed, account: Account, iid: int, name: str,
                      argument: str) -> None:
        """One quick action, with ``account``'s rights: one it may not run, GitLab skips."""
        labels = [quoted or bare for quoted, bare in _LABEL.findall(argument)]
        try:
            if name in ("close", "reopen"):
                self.update_issue(project, account, iid, state_event=name)
            elif name == "label":
                self.update_issue(project, account, iid, add=labels)
            elif name == "unlabel":
                self.update_issue(project, account, iid,
                                  remove=labels or list(self.issue(project, iid).labels))
        except ApiError as refused:
            if refused.status != 403:
                raise

    def update_note(self, project: ProjectSeed, account: Account, iid: int, note_id: int,
                    body: str) -> Note:
        note = self.note(project, account, iid, note_id)
        if not (account.admin or account.id == note.author_id):
            raise ApiError(403, "403 Forbidden")
        with self.lock:
            note.body, note.updated_at = body, now()
        # GitLab sends a Note Hook for an edit too, its action update and its user the editor.
        self._tell(Change("note", "update", project.id, account.id, note,
                          {"issue": self.issue(project, iid)}))
        return note

    # --- merge requests -------------------------------------------------------------------

    def merge_requests_of(self, project: ProjectSeed, *, source_branch: str | None = None,
                          state: str | None = None) -> list[MergeRequest]:
        """The merge requests into ``project``, from its own branches and its forks', newest
        first. ``source_branch`` is a name alone, whichever project the branch is in."""
        found = [mr for mr in self.merge_requests.values() if mr.project_id == project.id
                 and (source_branch is None or mr.source_branch == source_branch)
                 and (state in (None, "all") or mr.state == state)]
        return sorted(found, key=lambda mr: -mr.iid)

    def merge_request(self, project: ProjectSeed, iid: int) -> MergeRequest:
        found = self.merge_requests.get((project.id, iid))
        if found is None:
            raise ApiError(404, "404 Merge Request Not Found")
        return found

    def new_merge_request(self, project: ProjectSeed, account: Account, source: str,
                          target: str, title: str, description: str,
                          origin: ProjectSeed | None = None) -> MergeRequest:
        """A merge request into ``project`` from ``origin``'s branch ``source``: its own, or a
        fork's, by whoever may push there and can read ``project``."""
        origin = origin or project
        self.require(origin, account, DEVELOPER)
        if project.id not in (origin.id, origin.forked_from):
            raise ApiError(422, "The target project is not one this project was forked from")
        if self.branch(origin, source) is None:
            raise ApiError(400, "400 Bad Request: source_branch does not exist")
        if any(mr.source_project_id == origin.id for mr in self.merge_requests_of(
                project, source_branch=source, state="opened")):
            raise ApiError(409, "Another open merge request already exists for this source "
                                "branch")
        with self.lock:
            stamp = now()
            mr = MergeRequest(id=next(self._ids["mr"]), iid=next(self._iids["mr", project.id]),
                              project_id=project.id, title=title, description=description,
                              state="opened", source_project_id=origin.id, source_branch=source,
                              target_branch=target, author_id=account.id, created_at=stamp,
                              updated_at=stamp)
            self.merge_requests[project.id, mr.iid] = mr
            self._cross_reference(project, account, mr)
        self._tell(Change("merge_request", "open", project.id, account.id, mr, {}))
        return mr

    def update_merge_request(self, project: ProjectSeed, account: Account, iid: int, *,
                             title: str | None = None, description: str | None = None,
                             state_event: str | None = None) -> MergeRequest:
        self.require(project, account, DEVELOPER)
        mr = self.merge_request(project, iid)
        with self.lock:
            if title is not None:
                mr.title = title
            if description is not None:
                mr.description = description
                self._cross_reference(project, account, mr)
            action = "update"
            if state_event == "close" and mr.state == "opened":
                mr.state, action = "closed", "close"
            elif state_event == "reopen" and mr.state == "closed":
                mr.state, action = "opened", "reopen"
            mr.updated_at = now()
        self._tell(Change("merge_request", action, project.id, account.id, mr, {}))
        return mr

    def _cross_reference(self, project: ProjectSeed, account: Account, mr: MergeRequest) -> None:
        """GitLab's cross-link: each issue of the project the merge request's description names
        (``#N``, a closing pattern among others) gets "mentioned in merge request !M" as a
        system note, once. GitLab sends no webhook for a system note. Called holding the lock."""
        mention = f"mentioned in merge request !{mr.iid}"
        for iid in sorted({int(n) for n in re.findall(r"(?<![\w&])#(\d+)\b", mr.description)}):
            if (project.id, iid) not in self.issues or any(
                    n.system and n.body == mention for n in self.notes.values()
                    if (n.project_id, n.issue_iid) == (project.id, iid)):
                continue
            stamp = now()
            note = Note(id=next(self._ids["note"]), project_id=project.id, issue_iid=iid,
                        body=mention, author_id=account.id, created_at=stamp, updated_at=stamp,
                        system=True)
            self.notes[note.id] = note

    # --- the repository -------------------------------------------------------------------

    def branch(self, project: ProjectSeed, name: str) -> str | None:
        """The commit branch ``name`` is at, or None when there is no such branch."""
        return self._resolve(project, f"refs/heads/{name}")

    def create_branch(self, project: ProjectSeed, account: Account, name: str,
                      ref: str) -> str:
        self.require(project, account, DEVELOPER)
        if self.branch(project, name) is not None:
            raise ApiError(400, "Branch already exists")
        commit = self.branch(project, ref) or self._resolve(project, ref)
        if commit is None:
            raise ApiError(400, "Invalid reference name")
        self._git(project, "update-ref", f"refs/heads/{name}", commit)
        return commit

    def commits(self, project: ProjectSeed, ref_name: str) -> list[dict[str, str]]:
        """``git log ref_name``, newest first; a range ``a..b`` reads as git reads it."""
        for ref in ref_name.split(".."):
            if ref and self.branch(project, ref) is None and self._resolve(project, ref) is None:
                raise ApiError(404, "404 Reference Not Found")
        out = self._git(project, "log", "--format=%H%x1f%s%x1f%B%x1f%an%x1f%ae%x1f%aI%x1e",
                        ref_name)
        commits = []
        for record in out.split("\x1e"):
            fields = record.strip("\n").split("\x1f")
            if len(fields) == 6:
                sha, title, message, name, email, at = fields
                commits.append({"id": sha, "short_id": sha[:8], "title": title,
                                "message": message.strip(), "author_name": name,
                                "author_email": email, "created_at": at})
        return commits

    # --- inside ---------------------------------------------------------------------------

    def _tell(self, change: Change) -> None:
        for listener in list(self.listeners):
            listener(change)

    def _resolve(self, project: ProjectSeed, ref: str) -> str | None:
        found = subprocess.run(
            ["git", "-C", str(self.repository(project)), "rev-parse", "--verify", "--quiet",
             f"{ref}^{{commit}}"], capture_output=True, text=True)
        return found.stdout.strip() or None if found.returncode == 0 else None

    def _git(self, project: ProjectSeed, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.repository(project)), *args],
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise ApiError(400, done.stderr.strip() or "git failed")
        return done.stdout

    def _seed(self, project: ProjectSeed) -> None:
        """The project's repository: one commit on its default branch, a README."""
        repo = self.repository(project)
        repo.parent.mkdir(parents=True, exist_ok=True)
        branch = project.default_branch
        subprocess.run(["git", "init", "--bare", "-q", "-b", branch, str(repo)], check=True)
        seed = self.root / f".seed-{project.id}"
        subprocess.run(["git", "init", "-q", "-b", branch, str(seed)], check=True)
        (seed / "README.md").write_text(f"# {project.path}\n")
        git = ["git", "-C", str(seed), "-c", "user.name=seed", "-c", "user.email=seed@e2e.test"]
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
        subprocess.run([*git, "push", "-q", str(repo), branch], check=True)


def _unique(labels: list[str]) -> list[str]:
    return list(dict.fromkeys(label for label in labels if label))


# A note's line GitLab runs as a quick action (lib/gitlab/quick_actions/extractor.rb, 19.6.2):
# "/" and a command's name at the line's start, then a space and its argument, or the line's
# end. The mock runs the four a scenario uses; GitLab runs many more, in descriptions too.
_QUICK_ACTION = re.compile(r"/(?P<name>close|reopen|label|unlabel)(?:[ ](?P<argument>.*))?\s*",
                           re.IGNORECASE)
_LABEL = re.compile(r'~"([^"]+)"|~([^\s~"]+)')


def quick_actions(body: str) -> tuple[str, list[tuple[str, str]]]:
    """``body`` as GitLab keeps it -- each quick action's line taken out, ``\\r`` deleted, the
    end trimmed -- and the quick actions it runs, in order. None inside a fenced code block, as
    GitLab runs none there; GitLab also skips HTML and quote blocks and inline code."""
    kept: list[str] = []
    actions: list[tuple[str, str]] = []
    fenced = False
    for line in body.replace("\r", "").split("\n"):
        if line.startswith(("```", "~~~")):
            fenced = not fenced
        found = None if fenced else _QUICK_ACTION.fullmatch(line)
        if found is None:
            kept.append(line)
        else:
            actions.append((found["name"].lower(), (found["argument"] or "").strip()))
    return "\n".join(kept).rstrip(), actions
