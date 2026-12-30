"""The mocked GitLab as one ASGI app: its REST API, git over smart HTTP, its webhooks and its
request log -- and, for ``uvicorn --factory``, built from the environment: ``E2E_SEED`` (a YAML
file holding a ``Seed``), ``E2E_EXTERNAL_URL`` (the URL everyone reaches it at, which its links
and ``http_url_to_repo`` carry) and ``E2E_ROOT`` (where its repositories live)."""

from __future__ import annotations

import os
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import yaml
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse

from e2e.mock.gitlab import git, rest
from e2e.mock.gitlab.hooks import Hooks
from e2e.mock.gitlab.log import RequestLog
from e2e.mock.gitlab.state import ApiError, Change, GitLab, Issue, MergeRequest, Note, Seed


def create_app(state: GitLab) -> FastAPI:
    log = RequestLog()
    hooks = Hooks(state, log)

    def logged(change: Change) -> None:
        log.add(**_change(state, change))

    state.listeners.append(logged)
    git.prepare(state)
    app = FastAPI(title="mocked GitLab")

    @app.exception_handler(ApiError)
    async def refused(_: Request, error: ApiError) -> JSONResponse:
        # GitLab's error body is {"message": ...}, which python-gitlab reads.
        return JSONResponse({"message": error.message}, status_code=error.status)

    @app.middleware("http")
    async def record(request: Request,
                     call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if not request.url.path.startswith("/api/v4"):
            return await call_next(request)
        with hooks.collecting() as changes:
            response = await call_next(request)
        kind = "unknown" if getattr(request.state, "unknown", False) else "rest"
        log.add(kind=kind, method=request.method, path=request.url.path,
                account=_who(state, request), status=response.status_code)
        hooks.send(changes)
        return response

    @app.get("/_e2e/requests")
    def requests(since: int = 0) -> list[dict[str, Any]]:
        return log.since(since)

    app.include_router(rest.create_router(state, hooks))
    app.include_router(git.create_router(state, log))

    # Last, so only what no route above answers reaches it: a call the mock does not have.
    # Answered 404, as GitLab answers a route it does not have, and logged as unknown -- a
    # run that leaned on it did not test what it claims (e2e/scenarios/conftest.py).
    @app.api_route("/api/v4/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def unknown(request: Request, path: str) -> JSONResponse:
        request.state.unknown = True
        return JSONResponse({"message": "404 Not Found"}, status_code=404)

    return app


def from_env() -> FastAPI:
    seed = Seed.model_validate(yaml.safe_load(Path(os.environ["E2E_SEED"]).read_text()))
    root = Path(os.environ.get("E2E_ROOT", "/srv/gitlab"))
    root.mkdir(parents=True, exist_ok=True)
    return create_app(GitLab(seed, os.environ["E2E_EXTERNAL_URL"], root))


def _who(state: GitLab, request: Request) -> str | None:
    try:
        return state.account(request.headers.get("private-token")).username
    except ApiError:
        return None


def _change(state: GitLab, change: Change) -> dict[str, Any]:
    entry: dict[str, Any] = {"kind": "change", "change": f"{change.kind}.{change.action}",
                             "project": change.project_id,
                             "actor": state.accounts[change.actor_id].username}
    obj = change.obj
    if isinstance(obj, Issue):
        entry["issue"] = obj.iid
    elif isinstance(obj, Note):
        entry.update(issue=obj.issue_iid, note=obj.id)
    elif isinstance(obj, MergeRequest):
        entry["merge_request"] = obj.iid
    return entry
