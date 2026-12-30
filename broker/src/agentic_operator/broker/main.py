"""The broker's HTTP server (docs/DESIGN.md#the-broker).

Every request but the probes carries the calling pod's token as ``Authorization: Bearer``, and
is served for the turn the broker works out from it (``identity``):

* ``GET /whoami`` -- that turn, for the runner to check before anything is spent; a runner of
  another release is refused there, after the conversation is told what to rebuild
  (README.md#runtimes);
* ``POST /report`` -- the turn's report, written as the conversation's ``status.lastTurn``;
* ``/git/<conversation>/...`` -- git's smart HTTP, forwarded to the workspace's repository with
  the code host's token: fetch for a role that may read it, and a push of the conversation's
  branch alone for one that may write it -- recorded as ``status.lastPush`` once the code host
  says it took it;
* ``/skills/<name>/...`` -- a fetch of an AgentSkill the workspace lists, forwarded to its
  repository without any credential.

Nothing else is routed: no dumb HTTP, no LFS, no other repository.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import httpx
import uvicorn
from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from gitlab.exceptions import GitlabError
from kubernetes.client.exceptions import ApiException
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from agentic_operator import kube
from agentic_operator.broker import fetch, identity, messages, pktline, report
from agentic_operator.broker.identity import Caller, Refused
from agentic_operator.common.config import Settings
from agentic_operator.common.logging import adopt_uvicorn_logs, get_logger
from agentic_operator.common.version import __version__
from agentic_operator.models.broker import RUNNER_VERSION_HEADER, BrokerTurn
from agentic_operator.models.crd import AgentSkillSpec, Spend, TurnReport
from agentic_operator.providers import UnsupportedProviderError, scm_provider
from agentic_operator.providers.github import GitHubNotImplementedError

log = get_logger(__name__)

PORT = 8080
# A git operation can be long between two bytes -- a large pack being built upstream -- but a
# connection that never opens is a code host that is not there.
TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=300.0, pool=10.0)
# Headers of git's request the code host needs, and of its answer git needs. Nothing else is
# passed through: the caller's Authorization is the pod's, never the code host's.
_TO_UPSTREAM = ("accept", "accept-encoding", "content-encoding", "content-length",
                "content-type", "git-protocol", "user-agent")
_FROM_UPSTREAM = ("cache-control", "content-encoding", "content-type", "expires", "pragma")

Service = Literal["git-upload-pack", "git-receive-pack"]

settings = Settings.from_env()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    adopt_uvicorn_logs(quiet_paths=frozenset({"/healthz", "/readyz"}))
    kube.load_config()
    # Redirects are never followed: git's next request would go wherever the first was sent,
    # around the broker (``_forward``).
    client = httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False)
    app.state.upstream = client
    # Web fetch for runner pods: CONNECT to the chart's listed hosts only (broker/fetch.py).
    hosts = fetch.FetchHosts.parse(settings.fetch_hosts)
    app.state.fetch_hosts = hosts
    app.state.fetch = await fetch.serve("0.0.0.0", fetch.PORT, hosts=hosts,
                                        namespace=settings.namespace)
    log.info("the web-fetch proxy is listening", extra={"context": {
        "port": fetch.PORT, "hosts": sorted(hosts.exact) + [f"*{s}" for s in hosts.suffixes]}})
    yield
    app.state.fetch.close()
    await client.aclose()


app = FastAPI(title="agentic-operator broker", lifespan=lifespan)


@app.exception_handler(Refused)
async def _refused(request: Request, exc: Refused) -> JSONResponse:
    # The caller is told one word; what the cluster said stays in this log.
    log.warning("refused", extra={"context": {
        "path": request.url.path, "status": exc.status, "reason": exc.reason,
        "detail": exc.detail}})
    return JSONResponse({"reason": exc.reason}, status_code=exc.status)


# Both ``async``, so they answer on the event loop: requests are looked up in a pool of threads,
# and a probe that needed one of those would fail whenever they were all held.
@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/whoami")
async def whoami(request: Request) -> BrokerTurn:
    me = await _caller(request)
    await _same_release(request, me, tell=True)
    return me.as_turn()


@app.post("/report", status_code=204)
async def post_report(request: Request) -> Response:
    me = await _caller(request)
    await _same_release(request, me, tell=False)
    checked = report.check(await _body(request, report.LIMIT), me)
    await run_in_threadpool(report.write, me, checked)
    log.info("report written", extra={"context": {
        "conversation": me.conversation, "turn": me.turn, "outcome": checked.outcome}})
    return Response(status_code=204)


# --- the repository ------------------------------------------------------------------------------


@app.get("/git/{conversation}/info/refs")
async def repository_refs(conversation: str, request: Request,
                          service: Annotated[Service, Query()]) -> Response:
    me = await _caller(request, conversation)
    _may(me, service)
    url, authorization = await run_in_threadpool(_repository, me)
    return await _forward(request, "GET", f"{url}/info/refs", authorization,
                          params={"service": service})


@app.post("/git/{conversation}/git-upload-pack")
async def repository_fetch(conversation: str, request: Request) -> Response:
    me = await _caller(request, conversation)
    _may(me, "git-upload-pack")
    url, authorization = await run_in_threadpool(_repository, me)
    return await _forward(request, "POST", f"{url}/git-upload-pack", authorization,
                          content=request.stream())


@app.post("/git/{conversation}/git-receive-pack")
async def repository_push(conversation: str, request: Request) -> Response:
    me = await _caller(request, conversation)
    _may(me, "git-receive-pack")
    if request.headers.get("content-encoding", "identity") != "identity":
        # git does not compress a push; one that is cannot be read, so it is not forwarded.
        raise Refused(415, "encoded-push", request.headers["content-encoding"])
    reader = pktline.Reader(request.stream())
    try:
        push = await pktline.read_push(reader)
    except pktline.Malformed as exc:
        raise Refused(400, "unreadable-push", str(exc)) from exc
    # A push with no commands updates nothing: git's probe before a body too large to resend,
    # which it sends to see that it may push at all. It is forwarded, as git means it.
    if push.commands and not push.reports:
        raise Refused(400, "unreadable-push", "the client asked for no report-status")
    refused = pktline.refusals(push, me.branch)
    if refused:
        await reader.drain()
        log.warning("push refused", extra={"context": {
            "conversation": me.conversation, "turn": me.turn,
            "refs": [ref for ref, _ in refused], "asked": pktline.beyond(push)}})
        return Response(pktline.refusal(push, refused),
                        media_type="application/x-git-receive-pack-result",
                        headers={"cache-control": "no-cache"})
    url, authorization = await run_in_threadpool(_repository, me)
    answer = await _send(request, "POST", f"{url}/git-receive-pack", authorization,
                         content=reader.replay())
    # Read whole, not streamed: it is the code host's report, a few lines, and what it says is
    # recorded before git hears it -- a client gone by then does not undo a push that landed.
    try:
        result = await answer.aread()
    except httpx.HTTPError as exc:
        raise Refused(502, "upstream-unreachable", type(exc).__name__) from exc
    finally:
        await answer.aclose()
    if push.commands:  # git's probe updates nothing, and is answered nothing worth recording
        await _record(me, push, result)
    # Decoded by the read: sent on without the code host's content-encoding.
    return Response(result, status_code=answer.status_code, headers={
        name: answer.headers[name] for name in _FROM_UPSTREAM
        if name in answer.headers and name != "content-encoding"})


# --- skills -------------------------------------------------------------------------------------


@app.get("/skills/{name}/info/refs")
async def skill_refs(name: str, request: Request,
                     service: Annotated[Literal["git-upload-pack"], Query()]) -> Response:
    me = await _caller(request)
    url = await run_in_threadpool(_skill, me, name)
    return await _forward(request, "GET", f"{url}/info/refs", None, params={"service": service})


@app.post("/skills/{name}/git-upload-pack")
async def skill_fetch(name: str, request: Request) -> Response:
    me = await _caller(request)
    url = await run_in_threadpool(_skill, me, name)
    return await _forward(request, "POST", f"{url}/git-upload-pack", None,
                          content=request.stream())


# --- the parts --------------------------------------------------------------------------------


async def _caller(request: Request, conversation: str | None = None) -> Caller:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise Refused(403, "no-token", "no bearer token")
    me = await run_in_threadpool(identity.resolve, token.strip(), settings.namespace)
    if conversation is not None and conversation != me.conversation:
        raise Refused(403, "wrong-conversation",
                      f"pod {me.pod} is {me.conversation}'s, not {conversation}'s")
    return me


async def _same_release(request: Request, me: Caller, *, tell: bool) -> None:
    """Refuse a runner that is not of this release (README.md#runtimes): an image an admin built
    FROM an older runner and did not rebuild, or one from before runners named their release.
    Its report may not be one this broker reads, and its turn would spend under rules it does
    not know. At ``/whoami``, its first call, before anything is spent, the conversation is told
    first -- the turn's report, with what to rebuild. Its report after that is refused, so the
    crash it reports next does not replace the refusal's. A report from a runner the broker never
    refused is read: a turn in flight across an upgrade asked the old broker who it was, and
    keeps its work and spend. 403, which the runner takes as final."""
    runner = request.headers.get(RUNNER_VERSION_HEADER)
    if runner == __version__ or not (tell or me.reported):
        return
    if tell:
        told = TurnReport(
            turn=me.turn, step=me.step, outcome="turn-errored",
            detail=f"runner {runner or 'of an earlier release'}, operator {__version__}",
            spend=Spend(amount=0.0),
            comment=messages.runner_mismatch(
                runner, __version__, me.image, me.runtime, settings.runner_base_image,
                charts=me.runtime == settings.default_runtime),
            branch=me.branch,
        )
        try:
            await run_in_threadpool(report.write, me, told)
        except Refused as exc:
            log.warning("could not tell the conversation its runner is of another release",
                        extra={"context": {"conversation": me.conversation, "turn": me.turn,
                                           "reason": exc.reason}})
    raise Refused(403, "runner-version",
                  f"pod {me.pod} runs {me.image} with a runner of "
                  f"{runner or 'an earlier release'}; this broker is {__version__}")


def _may(me: Caller, service: Service) -> None:
    """Whether the caller's role may fetch (``read``, ``write``) or push (``write``)."""
    allowed = ("read", "write") if service == "git-upload-pack" else ("write",)
    if me.scm not in allowed:
        raise Refused(403, "scm-forbidden",
                      f"role {me.role} has capabilities.scm {me.scm}: no {service}")


def _repository(me: Caller) -> tuple[str, str]:
    """The workspace's repository, and the code host's Authorization for it."""
    ref = me.workspace.code_host_token_ref()
    if ref is None:
        raise Refused(502, "no-code-host-token", "the workspace names no code host token")
    try:
        token = kube.secret_value(me.namespace, ref.name, ref.key)
    except (KeyError, ApiException) as exc:
        raise Refused(502, "no-code-host-token", f"{ref.name}/{ref.key}: {exc}") from exc
    try:
        url, authorization = scm_provider(me.workspace, token).git_remote()
    except (UnsupportedProviderError, GitHubNotImplementedError) as exc:
        raise Refused(502, "code-host-unsupported", str(exc)) from exc
    except (GitlabError, OSError) as exc:  # its API is not reachable, or refused the token
        raise Refused(502, "code-host-unreachable", type(exc).__name__) from exc
    return url.rstrip("/"), authorization


def _skill(me: Caller, name: str) -> str:
    """The repository of an AgentSkill the caller's workspace lists."""
    if name not in me.workspace.skills:
        raise Refused(404, "not-a-listed-skill", f"the workspace lists no skill {name}")
    try:
        spec = AgentSkillSpec.model_validate(
            kube.get_cr(kube.SKILLS, me.namespace, name)["spec"])
    except ApiException as exc:
        raise Refused(404 if exc.status == 404 else 503, "no-skill",
                      f"AgentSkill {name}: {exc.status}") from exc
    return spec.repository.rstrip("/")


async def _record(me: Caller, push: pktline.Push, answer: bytes) -> None:
    """Record the commit the code host says ``push`` moved the turn's branch to, if it did.

    Never fails the push: the code host has answered, so the branch is where it is whatever is
    written here. What could not be read or written is logged, and the turn's report then says
    it pushed nothing."""
    context = {"conversation": me.conversation, "turn": me.turn}
    try:
        commit = pktline.landed(answer, push, me.branch)
    except pktline.Malformed as exc:
        log.warning("the code host's answer to a push could not be read; no push recorded",
                    extra={"context": {**context, "error": str(exc)}})
        return
    if commit is None:
        log.info("the code host did not take the push", extra={"context": context})
        return
    try:
        recorded = await run_in_threadpool(report.record_push, me, commit)
    except Exception as exc:  # the API server: the branch moved all the same
        log.error("could not record a push the code host took", extra={"context": {
            **context, "commit": commit, "error": type(exc).__name__}})
        return
    if recorded:
        log.info("push recorded", extra={"context": {**context, "commit": commit}})
    else:
        log.warning("push not recorded: the turn was decided while it was sent",
                    extra={"context": {**context, "commit": commit}})


async def _forward(request: Request, method: str, url: str, authorization: str | None, *,
                   params: dict[str, str] | None = None,
                   content: AsyncIterator[bytes] | None = None) -> Response:
    """Send git's request on to ``url``, and its answer back as it streams."""
    answer = await _send(request, method, url, authorization, params=params, content=content)
    return StreamingResponse(
        answer.aiter_raw(), status_code=answer.status_code,
        headers={name: answer.headers[name] for name in _FROM_UPSTREAM
                 if name in answer.headers},
        background=BackgroundTask(answer.aclose),
    )


async def _send(request: Request, method: str, url: str, authorization: str | None, *,
                params: dict[str, str] | None = None,
                content: AsyncIterator[bytes] | None = None) -> httpx.Response:
    """Send git's request on to ``url``: the code host's answer, open, if it is git's."""
    headers = {name: request.headers[name] for name in _TO_UPSTREAM if name in request.headers}
    if authorization:
        headers["authorization"] = authorization
    client: httpx.AsyncClient = request.app.state.upstream
    sent = client.build_request(method, url, params=params, headers=headers, content=content)
    try:
        answer = await client.send(sent, stream=True)
    except httpx.HTTPError as exc:
        raise Refused(502, "upstream-unreachable", type(exc).__name__) from exc
    if answer.status_code >= 300 or (
            method == "GET" and not answer.headers.get("content-type", "").startswith(
                "application/x-git-")):
        await answer.aclose()
        # A redirect is refused, not passed on: git would follow it around the broker. A
        # repository that moved is named where it is now.
        reason = ("upstream-redirect" if 300 <= answer.status_code < 400
                  else "upstream-not-smart" if answer.status_code < 300
                  else f"upstream-{answer.status_code}")
        raise Refused(502, reason, f"{method} {url}: {answer.status_code}")
    return answer


async def _body(request: Request, limit: int) -> bytes:
    received = bytearray()
    async for chunk in request.stream():
        received += chunk
        if len(received) > limit:
            raise Refused(413, "too-large", f"more than {limit} bytes")
    return bytes(received)


def main() -> None:
    uvicorn.run(app, host="0.0.0.0", port=PORT, server_header=False)


if __name__ == "__main__":
    main()
