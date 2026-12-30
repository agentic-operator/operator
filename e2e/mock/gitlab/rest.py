"""The mocked GitLab's REST API, under ``/api/v4``: the calls ``providers/gitlab.py`` makes and the
ones a person makes through python-gitlab, in the shapes they read.

Authenticated by the ``PRIVATE-TOKEN`` header, as python-gitlab sends it. A project is named by
its id or its path. Labels are strings, users are ``{id, username}``, every list is one page
(no ``x-next-page``, so python-gitlab's ``get_all`` stops), and timestamps are UTC.
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Request

from e2e.mock.gitlab.hooks import Hooks
from e2e.mock.gitlab.state import (
    MAINTAINER,
    Account,
    ApiError,
    GitLab,
    Issue,
    MergeRequest,
    Note,
    ProjectSeed,
)


def create_router(state: GitLab, hooks: Hooks) -> APIRouter:
    router = APIRouter(prefix="/api/v4")

    def who(request: Request) -> Account:
        return state.account(request.headers.get("private-token"))

    def where(request: Request, ref: str) -> tuple[Account, ProjectSeed]:
        account = who(request)
        return account, state.project(ref, account)

    async def body(request: Request) -> dict[str, Any]:
        raw = await request.body()
        return dict(await request.json()) if raw else {}

    # Most specific first: a project's path holds a slash, so /projects/{ref:path} is last.

    @router.get("/user")
    def user(request: Request) -> dict[str, Any]:
        account = who(request)
        return {**_user(account), "name": account.username, "state": "active",
                "is_admin": account.admin}

    @router.get("/projects/{ref:path}/members/all/{user_id}")
    def member(request: Request, ref: str, user_id: int) -> dict[str, Any]:
        _, project = where(request, ref)
        level = project.members.get(user_id)
        found = state.accounts.get(user_id)
        if level is None or found is None:
            raise ApiError(404, "404 Not found")
        return {**_user(found), "state": "active", "access_level": level}

    @router.get("/projects/{ref:path}/issues/{iid}/notes/{note_id}")
    def note(request: Request, ref: str, iid: int, note_id: int) -> dict[str, Any]:
        account, project = where(request, ref)
        return _note(state, state.note(project, account, iid, note_id))

    @router.put("/projects/{ref:path}/issues/{iid}/notes/{note_id}")
    async def edit_note(request: Request, ref: str, iid: int, note_id: int) -> dict[str, Any]:
        account, project = where(request, ref)
        data = await body(request)
        return _note(state, state.update_note(project, account, iid, note_id,
                                              str(data.get("body", ""))))

    @router.get("/projects/{ref:path}/issues/{iid}/notes")
    def notes(request: Request, ref: str, iid: int) -> list[dict[str, Any]]:
        """Newest first unless asked for ``asc``, as GitLab lists them."""
        account, project = where(request, ref)
        found = state.issue_notes(project, account, iid)
        if request.query_params.get("sort", "desc") == "desc":
            found.reverse()
        return [_note(state, n) for n in found]

    @router.post("/projects/{ref:path}/issues/{iid}/notes", status_code=201)
    async def new_note(request: Request, ref: str, iid: int) -> dict[str, Any]:
        account, project = where(request, ref)
        data = await body(request)
        return _note(state, state.add_note(project, account, iid, str(data.get("body", "")),
                                           internal=bool(data.get("internal"))))

    @router.get("/projects/{ref:path}/issues/{iid}")
    def issue(request: Request, ref: str, iid: int) -> dict[str, Any]:
        _, project = where(request, ref)
        return _issue(state, project, state.issue(project, iid))

    @router.put("/projects/{ref:path}/issues/{iid}")
    async def edit_issue(request: Request, ref: str, iid: int) -> dict[str, Any]:
        account, project = where(request, ref)
        data = await body(request)
        changed = state.update_issue(
            project, account, iid,
            labels=_labels(data["labels"]) if "labels" in data else None,
            add=_labels(data.get("add_labels")), remove=_labels(data.get("remove_labels")),
            state_event=data.get("state_event"), title=data.get("title"),
            description=data.get("description"))
        return _issue(state, project, changed)

    @router.get("/projects/{ref:path}/issues")
    def issues(request: Request, ref: str) -> list[dict[str, Any]]:
        _, project = where(request, ref)
        found = [i for i in state.issues.values() if i.project_id == project.id]
        return [_issue(state, project, i) for i in sorted(found, key=lambda i: -i.iid)]

    @router.post("/projects/{ref:path}/issues", status_code=201)
    async def new_issue(request: Request, ref: str) -> dict[str, Any]:
        account, project = where(request, ref)
        data = await body(request)
        created = state.new_issue(project, account, str(data.get("title", "")),
                                  str(data.get("description") or ""),
                                  _labels(data.get("labels")))
        return _issue(state, project, created)

    @router.get("/projects/{ref:path}/repository/branches/{branch:path}")
    def branch(request: Request, ref: str, branch: str) -> dict[str, Any]:
        _, project = where(request, ref)
        commit = state.branch(project, branch)
        if commit is None:
            raise ApiError(404, "404 Branch Not Found")
        return _branch(project, branch, commit)

    @router.post("/projects/{ref:path}/repository/branches", status_code=201)
    async def new_branch(request: Request, ref: str) -> dict[str, Any]:
        account, project = where(request, ref)
        data = {**dict(request.query_params), **(await body(request))}
        name = str(data.get("branch", ""))
        return _branch(project, name, state.create_branch(project, account, name,
                                                          str(data.get("ref", ""))))

    @router.get("/projects/{ref:path}/repository/commits")
    def commits(request: Request, ref: str) -> list[dict[str, str]]:
        _, project = where(request, ref)
        return state.commits(project, request.query_params.get("ref_name")
                             or project.default_branch)

    @router.get("/projects/{ref:path}/merge_requests/{iid}")
    def merge_request(request: Request, ref: str, iid: int) -> dict[str, Any]:
        _, project = where(request, ref)
        return _merge_request(state, project, state.merge_request(project, iid))

    @router.put("/projects/{ref:path}/merge_requests/{iid}")
    async def edit_merge_request(request: Request, ref: str, iid: int) -> dict[str, Any]:
        account, project = where(request, ref)
        data = await body(request)
        changed = state.update_merge_request(
            project, account, iid, title=data.get("title"), description=data.get("description"),
            state_event=data.get("state_event"))
        return _merge_request(state, project, changed)

    @router.get("/projects/{ref:path}/merge_requests")
    def merge_requests(request: Request, ref: str) -> list[dict[str, Any]]:
        _, project = where(request, ref)
        found = state.merge_requests_of(project,
                                        source_branch=request.query_params.get("source_branch"),
                                        state=request.query_params.get("state"))
        return [_merge_request(state, project, mr) for mr in found]

    @router.post("/projects/{ref:path}/merge_requests", status_code=201)
    async def new_merge_request(request: Request, ref: str) -> dict[str, Any]:
        """Asked of the project the branch is in; into that one, or the one it names."""
        account, origin = where(request, ref)
        data = await body(request)
        project = state.project(str(data.get("target_project_id") or origin.id), account)
        created = state.new_merge_request(
            project, account, str(data.get("source_branch", "")),
            str(data.get("target_branch", "")), str(data.get("title", "")),
            str(data.get("description") or ""), origin)
        return _merge_request(state, project, created)

    @router.post("/projects/{ref:path}/hooks", status_code=201)
    async def new_hook(request: Request, ref: str) -> dict[str, Any]:
        """A project's webhook, as a maintainer adds one. Its signing token is the maker's,
        and -- as GitLab 19's API documents -- never in the response."""
        account, project = where(request, ref)
        state.require(project, account, MAINTAINER)
        data = await body(request)
        token = data.get("signing_token")
        hook = hooks.add(project, str(data.get("url", "")),
                         signing_token=str(token) if token is not None else None,
                         issues_events=bool(data.get("issues_events")),
                         note_events=bool(data.get("note_events")),
                         confidential_note_events=bool(data.get("confidential_note_events")),
                         merge_requests_events=bool(data.get("merge_requests_events")))
        return {"id": hook.id, "url": hook.url, "project_id": project.id,
                "issues_events": hook.issues_events, "note_events": hook.note_events,
                "confidential_note_events": hook.confidential_note_events,
                "merge_requests_events": hook.merge_requests_events}

    @router.get("/projects/{ref:path}")
    def project(request: Request, ref: str) -> dict[str, Any]:
        """A project -- or, when ``ref`` is a project's id or path and more, a call the mock
        does not have, which this pattern would otherwise answer as a missing project."""
        account = who(request)
        if any(ref.startswith((f"{p.id}/", f"{p.path}/")) for p in state.projects.values()):
            request.state.unknown = True
            raise ApiError(404, "404 Not Found")
        return _project(state, state.project(ref, account))

    return router


def _labels(value: Any) -> list[str]:
    """python-gitlab sends labels as one comma-separated string; a list is taken too."""
    if not value:
        return []
    items = value.split(",") if isinstance(value, str) else value
    return [str(item).strip() for item in items if str(item).strip()]


def _user(account: Account) -> dict[str, Any]:
    return {"id": account.id, "username": account.username}


def _author(state: GitLab, account_id: int) -> dict[str, Any]:
    return _user(state.accounts[account_id])


def _project(state: GitLab, project: ProjectSeed) -> dict[str, Any]:
    return {"id": project.id, "path_with_namespace": project.path,
            "name": project.path.rsplit("/", 1)[-1], "default_branch": project.default_branch,
            "http_url_to_repo": f"{state.external_url}/{project.path}.git",
            "web_url": f"{state.external_url}/{project.path}"}


def _issue(state: GitLab, project: ProjectSeed, issue: Issue) -> dict[str, Any]:
    return {"id": issue.id, "iid": issue.iid, "project_id": issue.project_id,
            "title": issue.title, "description": issue.description,
            "labels": list(issue.labels), "state": issue.state,
            "author": _author(state, issue.author_id),
            "web_url": f"{state.external_url}/{project.path}/-/issues/{issue.iid}",
            "created_at": issue.created_at, "updated_at": issue.updated_at}


def _note(state: GitLab, note: Note) -> dict[str, Any]:
    return {"id": note.id, "body": note.body, "author": _author(state, note.author_id),
            "system": note.system, "noteable_type": "Issue", "noteable_iid": note.issue_iid,
            "internal": note.internal, "confidential": note.internal,
            "created_at": note.created_at, "updated_at": note.updated_at}


def _merge_request(state: GitLab, project: ProjectSeed, mr: MergeRequest) -> dict[str, Any]:
    return {"id": mr.id, "iid": mr.iid, "project_id": mr.project_id, "title": mr.title,
            "description": mr.description, "state": mr.state,
            "source_project_id": mr.source_project_id, "target_project_id": mr.project_id,
            "source_branch": mr.source_branch, "target_branch": mr.target_branch,
            "draft": _draft(mr.title), "work_in_progress": _draft(mr.title),
            "author": _author(state, mr.author_id),
            "web_url": f"{state.external_url}/{project.path}/-/merge_requests/{mr.iid}",
            "created_at": mr.created_at, "updated_at": mr.updated_at}


def _draft(title: str) -> bool:
    """A draft by its title's prefix, as GitLab reads one: ``Draft:``, ``[Draft]`` or
    ``(Draft)``, in any case."""
    return re.match(r"\s*(\[draft\]|\(draft\)|draft:)", title, re.IGNORECASE) is not None


def _branch(project: ProjectSeed, name: str, commit: str) -> dict[str, Any]:
    return {"name": name, "commit": {"id": commit, "short_id": commit[:8]},
            "default": name == project.default_branch,
            "protected": name == project.default_branch}
