"""The mocked GitLab's git over smart HTTP, through ``git http-backend``.

As GitLab takes it: HTTP Basic, any user name, a member's token as the password; reporters and
up fetch, developers and up push. The default branch is protected as GitLab protects it by
default: a pre-receive hook refuses a push to it from anyone below maintainer, and git reports
``pre-receive hook declined``. Push options are advertised, as GitLab advertises them, and acted
on not at all. A push's entry in the log holds the refs it changed, and the options it
carried.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import os
import subprocess
import tempfile
from pathlib import Path

from fastapi import APIRouter, Request, Response

from e2e.mock.gitlab.log import RequestLog
from e2e.mock.gitlab.state import (
    DEVELOPER,
    MAINTAINER,
    REPORTER,
    Account,
    ApiError,
    GitLab,
    ProjectSeed,
)

_PROTECTED = """#!/bin/sh
# The options the push carried, one a line, for the log.
i=0
while [ "$i" -lt "${{GIT_PUSH_OPTION_COUNT:-0}}" ]; do
  eval "printf '%s\\n' \\"\\$GIT_PUSH_OPTION_$i\\"" >> "$E2E_PUSH_OPTIONS"
  i=$((i + 1))
done
# GitLab's default protection of the default branch: only maintainers push to it.
while read old new ref; do
  if [ "$ref" = "refs/heads/{branch}" ] && [ "${{E2E_PUSHER_LEVEL:-0}}" -lt {maintainer} ]; then
    echo "GitLab: You are not allowed to push code to protected branches on this project." >&2
    exit 1
  fi
done
exit 0
"""


def prepare(state: GitLab) -> None:
    """Every project's repository takes pushes over HTTP, with their options, and protects its
    default branch."""
    for project in state.projects.values():
        repo = state.repository(project)
        for setting in (["http.receivepack", "true"], ["receive.advertisePushOptions", "true"]):
            subprocess.run(["git", "-C", str(repo), "config", *setting], check=True)
        hook = repo / "hooks" / "pre-receive"
        hook.write_text(_PROTECTED.format(branch=project.default_branch, maintainer=MAINTAINER))
        hook.chmod(0o755)


def create_router(state: GitLab, log: RequestLog) -> APIRouter:
    router = APIRouter()

    @router.api_route("/{repo:path}.git/{tail:path}", methods=["GET", "POST"])
    async def git(repo: str, tail: str, request: Request) -> Response:
        project = next((p for p in state.projects.values()
                        if p.path.lower() == repo.lower()), None)
        service = request.query_params.get("service") or tail.rsplit("/", 1)[-1]
        entry = {"kind": "git", "method": request.method, "path": request.url.path,
                 "service": service}
        account = _basic(state, request)
        if project is None or account is None:
            log.add(**entry, account=account.username if account else None, status=401)
            return Response(b"HTTP Basic: Access denied\n", status_code=401,
                            headers={"WWW-Authenticate": 'Basic realm="GitLab"'})
        level = state.level(project, account)
        pushing = service == "git-receive-pack"
        if level < (DEVELOPER if pushing else REPORTER):
            log.add(**entry, account=account.username, status=403)
            return Response(b"You are not allowed to do that on this project.\n",
                            status_code=403)
        body = await request.body()
        asked = _commands(body) if tail == "git-receive-pack" else {}
        with tempfile.TemporaryDirectory() as scratch:
            carried = Path(scratch) / "options"
            status, headers, payload = await _backend(state, project, account, level, tail,
                                                      request, body, carried)
            options = carried.read_text().splitlines() if carried.exists() else []
        # What this push changed: the refs it asked for that are now where it asked -- read
        # from its own commands, so a push to the same repository at the same moment is never
        # counted as this one's.
        now = _refs(state.repository(project)) if asked else {}
        refs: dict[str, str | None] = {
            ref: (None if set(new) == {"0"} else new) for ref, new in asked.items()
            if (now.get(ref) == new) or (set(new) == {"0"} and ref not in now)}
        log.add(**entry, account=account.username, status=status, refs=refs or None,
                options=options or None)
        return Response(payload, status_code=status, headers=headers)

    return router


def _basic(state: GitLab, request: Request) -> Account | None:
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return None
    try:
        _, _, token = base64.b64decode(encoded).decode().partition(":")
        return state.account(token)
    except (binascii.Error, UnicodeDecodeError, ApiError):
        return None


async def _backend(state: GitLab, project: ProjectSeed, account: Account, level: int,
                   tail: str, request: Request, body: bytes,
                   options: Path) -> tuple[int, dict[str, str], bytes]:
    """``git http-backend`` answering the request; the options a push carried are written to
    ``options``, one a line, by the repository's pre-receive hook."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "GIT_PROJECT_ROOT": str(state.root),
        "GIT_HTTP_EXPORT_ALL": "1",
        "REMOTE_USER": account.username,
        "E2E_PUSHER_LEVEL": str(level),
        "E2E_PUSH_OPTIONS": str(options),
        "REQUEST_METHOD": request.method,
        "PATH_INFO": f"/{project.path}.git/{tail}",
        "QUERY_STRING": request.url.query,
        "CONTENT_TYPE": request.headers.get("content-type", ""),
        "CONTENT_LENGTH": str(len(body)),
    }
    for name in ("git-protocol", "content-encoding"):
        if name in request.headers:
            env[f"HTTP_{name.upper().replace('-', '_')}"] = request.headers[name]
    # In a thread, with subprocess's own pipe handling: http-backend answers a GET without
    # reading its input, and an event loop's pipe to a process gone already can raise.
    done = await asyncio.to_thread(subprocess.run, ["git", "http-backend"], env=env,
                                   input=body, capture_output=True)
    head, found, payload = done.stdout.partition(b"\r\n\r\n")
    if not found:
        head, _, payload = done.stdout.partition(b"\n\n")
    status, headers = 200, {}
    for line in head.decode(errors="replace").splitlines():
        name, _, value = line.partition(":")
        if name.lower() == "status":
            status = int(value.split()[0])
        elif name:
            headers[name.strip()] = value.strip()
    return status, headers, payload


def _commands(body: bytes) -> dict[str, str]:
    """The refs a push asks to update, and to what: the pkt-lines before its pack, each
    ``<old> <new> <ref>``, the first one followed by NUL and the capabilities."""
    asked: dict[str, str] = {}
    at = 0
    while at + 4 <= len(body):
        try:
            size = int(body[at:at + 4], 16)
        except ValueError:
            return asked
        if size == 0:
            return asked
        line = body[at + 4:at + size].split(b"\0")[0].decode(errors="replace").strip()
        parts = line.split(" ", 2)
        if len(parts) == 3:
            asked[parts[2]] = parts[1]
        at += size
    return asked


def _refs(repo: Path) -> dict[str, str]:
    listed = subprocess.run(["git", "-C", str(repo), "for-each-ref",
                             "--format=%(refname) %(objectname)"],
                            capture_output=True, text=True, check=True)
    return dict(line.split(" ", 1) for line in listed.stdout.splitlines() if line)
