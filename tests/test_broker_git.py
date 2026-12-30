"""Real git through the broker, to a real git server: what a turn's pod can do with the
repository, and what it cannot.

The failures this file exists to prevent: a turn pushing anything but its conversation's branch
-- main, another issue's branch, a tag, the branch's deletion -- and the code host's token
reaching the pod. Both sides are real: git 2.39 (the runner image's) on one, and the broker's
HTTP app and ``git http-backend`` on the other, each served by uvicorn. Only who the pod is comes
from a cluster in memory (``broker_world``).
"""

from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentic_operator import kube
from agentic_operator.broker import main as broker
from agentic_operator.broker import pktline
from agentic_operator.common import jobs
from agentic_operator.models.crd import TurnReport
from agentic_operator.runner import broker as runner_broker
from agentic_operator.runner import gitops, skills
from agentic_operator.runner.skills import Source
from broker_world import CONVERSATION, NAMESPACE, TOKEN, Cluster, install
from gitserver import GitBackend, bare, serve

BRANCH = "agentic/issue-7"
CODE_HOST_TOKEN = "glpat-code-host-token"
SKILL = "---\nname: brainstorming\ndescription: d\n---\none\n"
# The options of each push the code host took, one JSON list a line: GitLab advertises push
# options and acts on them, and so does this code host -- else git would refuse to send
# any, and a test of the broker refusing them could not fail.
_READS_OPTIONS = """#!/usr/bin/env python3
import json, os
count = int(os.environ.get("GIT_PUSH_OPTION_COUNT") or 0)
with open("options-read", "a") as read:
    read.write(json.dumps([os.environ[f"GIT_PUSH_OPTION_{i}"] for i in range(count)]) + "\\n")
"""


def _like_gitlab(repo: Path) -> None:
    subprocess.run(["git", "-C", str(repo), "config", "receive.advertisePushOptions", "true"],
                   check=True)
    hook = repo / "hooks" / "pre-receive"
    hook.write_text(_READS_OPTIONS)
    hook.chmod(0o755)


class _CodeHost:
    """The GitLab driver's answer for the workspace's repository, at the test's git server:
    its address, and the Authorization git over HTTPS takes for the token it was given."""

    def __init__(self, url: str, token: str) -> None:
        self.url, self.token = url, token

    def git_remote(self) -> tuple[str, str]:
        credential = base64.b64encode(f"oauth2:{self.token}".encode()).decode()
        return self.url, f"Basic {credential}"


@pytest.fixture
def world(monkeypatch, tmp_path):
    cluster = install(monkeypatch, Cluster())
    monkeypatch.setattr(broker.settings, "namespace", NAMESPACE)
    root = tmp_path / "srv"
    _like_gitlab(bare(root, "group/project.git"))
    bare(root, "skills.git", files={"skills/brainstorming/SKILL.md": SKILL}, tags=("v1",))
    cluster.secrets[("push", "t")] = CODE_HOST_TOKEN
    upstream = GitBackend(root)
    with serve(upstream) as up, serve(broker.app) as url:
        repository = f"{up}/group/project.git"
        monkeypatch.setattr(broker, "scm_provider",
                            lambda ws, token: _CodeHost(repository, token))
        cluster.crs[(kube.SKILLS, "superpowers")] = {
            "spec": {"repository": f"{up}/skills.git", "version": "v1"}}
        yield SimpleNamespace(cluster=cluster, upstream=upstream, up=up, broker=url, root=root,
                              remote=f"{url}/git/{CONVERSATION}")


def git(*args: str, cwd: Path | None = None, token: str | None = TOKEN) -> Any:
    header = ["-c", f"http.extraHeader=Authorization: Bearer {token}"] if token else []
    return subprocess.run(["git", *header, *args], cwd=cwd, capture_output=True, text=True,
                          env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})


def heads(world: Any) -> dict[str, str]:
    out = subprocess.run(["git", "--git-dir", str(world.root / "group/project.git"),
                          "for-each-ref", "--format=%(refname) %(objectname)"],
                         capture_output=True, text=True, check=True).stdout
    return {ref: oid for ref, oid in (line.split(" ") for line in out.splitlines())}


def checkout(world: Any, tmp_path: Path, branch: str = BRANCH) -> Path:
    work = tmp_path / "work"
    assert git("clone", "-q", world.remote, str(work)).returncode == 0
    for setting in (["user.name", "agent"], ["user.email", "agent@example.com"]):
        subprocess.run(["git", "config", *setting], cwd=work, check=True)
    subprocess.run(["git", "checkout", "-q", "-b", branch], cwd=work, check=True)
    (work / "work.txt").write_text("a turn's work")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: work"], cwd=work, check=True)
    return work


def pushes_upstream(world: Any) -> list[Any]:
    return [s for s in world.upstream.seen if s.path.endswith("/git-receive-pack")]


def options_read(world: Any) -> list[list[str]]:
    """The options of each push the code host took, in order."""
    read = world.root / "group/project.git" / "options-read"
    return [json.loads(line) for line in read.read_text().splitlines()] if read.exists() else []


# --- fetching -------------------------------------------------------------------------------------


def test_a_turn_clones_and_fetches_through_the_broker_with_the_code_hosts_token(world,
                                                                                 tmp_path):
    """The code host sees the code host's token and never the pod's; the pod never holds it."""
    world.cluster.turn(scm="read")
    work = tmp_path / "work"
    assert git("clone", "-q", world.remote, str(work)).returncode == 0
    assert (work / "README.md").read_text() == "hello"
    assert git("fetch", "-q", "origin", cwd=work).returncode == 0

    sent = {s.headers.get("authorization") for s in world.upstream.seen}
    expected = "Basic " + base64.b64encode(f"oauth2:{CODE_HOST_TOKEN}".encode()).decode()
    assert sent == {expected}
    assert all(TOKEN not in str(s.headers) for s in world.upstream.seen)
    assert CODE_HOST_TOKEN not in (work / ".git" / "config").read_text()


def test_git_protocol_v2_is_spoken_end_to_end(world, tmp_path):
    world.cluster.turn(scm="read")
    assert git("-c", "protocol.version=2", "ls-remote", world.remote).returncode == 0
    assert any(s.headers.get("git-protocol") == "version=2" for s in world.upstream.seen)


def test_a_role_with_no_access_to_the_repository_cannot_fetch_it(world, tmp_path):
    world.cluster.turn(scm="none")
    result = git("clone", "-q", world.remote, str(tmp_path / "work"))
    assert result.returncode != 0 and "403" in result.stderr
    assert world.upstream.seen == [], "the broker asked the code host anyway"


def test_a_pod_without_its_token_gets_nothing(world, tmp_path):
    world.cluster.turn()
    result = git("clone", "-q", world.remote, str(tmp_path / "work"), token=None)
    assert result.returncode != 0
    assert world.upstream.seen == []


def test_a_pod_cannot_reach_another_conversations_repository(world, tmp_path):
    world.cluster.turn()
    result = git("clone", "-q", f"{world.broker}/git/ws-issue-8", str(tmp_path / "work"))
    assert result.returncode != 0 and "403" in result.stderr
    assert world.upstream.seen == []


@pytest.mark.parametrize("path", ["/info/refs", "/info/lfs/objects/batch", "/HEAD",
                                  "/objects/info/packs"],
                         ids=["dumb-http", "lfs", "head", "objects"])
def test_nothing_but_smart_http_is_forwarded(world, path):
    import httpx

    world.cluster.turn()
    answer = httpx.get(f"{world.remote}{path}", headers={"Authorization": f"Bearer {TOKEN}"})
    assert answer.status_code in (404, 405, 422)
    assert world.upstream.seen == []


# --- pushing --------------------------------------------------------------------------------------


def test_a_turn_pushes_its_conversations_branch_and_pushes_it_again(world, tmp_path):
    world.cluster.turn()
    work = checkout(world, tmp_path)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    (work / "more.txt").write_text("more")
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: more"], cwd=work, check=True)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    assert heads(world)[f"refs/heads/{BRANCH}"] == subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=work, capture_output=True, text=True).stdout.strip()


def test_a_turn_may_force_its_own_branch(world, tmp_path):
    """It is the agent's own branch (docs/DESIGN.md#threat-model, residual risks)."""
    world.cluster.turn()
    work = checkout(world, tmp_path)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    subprocess.run(["git", "commit", "-q", "--amend", "-m", "feat: rewritten"], cwd=work,
                   check=True)
    assert git("push", "-q", "--force", "origin", BRANCH, cwd=work).returncode == 0


@pytest.mark.parametrize("refspec", [
    f"{BRANCH}:main", f"{BRANCH}:agentic/issue-8", f"{BRANCH}:refs/tags/v1",
], ids=["main", "another-issues-branch", "a-tag"])
def test_a_push_of_anything_but_the_branch_is_refused_in_gits_own_words(world, tmp_path,
                                                                        refspec):
    """Refused as receive-pack refuses, so the runner's log reads why -- and never forwarded:
    the code host sees no push at all."""
    world.cluster.turn()
    work = checkout(world, tmp_path)
    before = heads(world)
    result = git("push", "origin", refspec, cwd=work)
    assert result.returncode != 0
    assert "[remote rejected]" in result.stderr
    assert "not this issue's branch" in result.stderr and BRANCH in result.stderr
    assert heads(world) == before, "a ref was created or moved"
    assert pushes_upstream(world) == []


def test_the_branch_cannot_be_deleted(world, tmp_path):
    world.cluster.turn()
    work = checkout(world, tmp_path)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    before = heads(world)
    result = git("push", "origin", f":{BRANCH}", cwd=work)
    assert result.returncode != 0 and "does not delete it" in result.stderr
    assert heads(world) == before


def test_a_push_of_the_branch_beside_another_ref_pushes_neither(world, tmp_path):
    world.cluster.turn()
    work = checkout(world, tmp_path)
    before = heads(world)
    result = git("push", "origin", BRANCH, f"{BRANCH}:main", cwd=work)
    assert result.returncode != 0 and "refused with the rest of this push" in result.stderr
    assert heads(world) == before
    assert pushes_upstream(world) == []


def test_a_push_with_options_is_refused_in_gits_own_words_and_never_forwarded(world, tmp_path,
                                                                             caplog):
    """GitLab acts on a push's options with the code host's token: a merge request opened and
    set to merge itself, CI variables, secret detection skipped. An agent with a shell
    and the pod's token pushes with ``-o``: refused whole, saying why, and the code host sees
    none of it. The broker's log names what was asked, not only the branch it was for."""
    world.cluster.turn()
    work = checkout(world, tmp_path)
    before = heads(world)
    result = git("push", "-o", "merge_request.create",
                 "-o", "merge_request.merge_when_pipeline_succeeds", "origin", BRANCH, cwd=work)
    assert result.returncode != 0
    assert "[remote rejected]" in result.stderr
    assert "may not ask the code host for push-options" in result.stderr
    assert heads(world) == before
    assert pushes_upstream(world) == [] and options_read(world) == []
    [logged] = [r for r in caplog.records if r.getMessage() == "push refused"]
    assert (logged.context["refs"], logged.context["asked"]) == (
        [f"refs/heads/{BRANCH}"], ["push-options"])


def test_the_runners_push_lands_without_the_options_a_checkout_plants(world, tmp_path):
    """An agent with no shell can still write ``push.pushOption`` into the checkout's config,
    and the runner's own push at the end of the turn would send what it says. The
    runner's push carries none: it lands, and the code host read no option."""
    world.cluster.turn()
    work = checkout(world, tmp_path)
    for option in ("merge_request.create", "merge_request.merge_when_pipeline_succeeds"):
        subprocess.run(["git", "config", "--add", "push.pushOption", option], cwd=work,
                       check=True)
    gitops.push(work, gitops.Remote(world.remote, lambda: f"Authorization: Bearer {TOKEN}"),
                BRANCH)
    assert heads(world)[f"refs/heads/{BRANCH}"] == _head(work)
    assert options_read(world) == [[]]


def test_a_push_that_cannot_be_read_is_refused_unread_and_not_forwarded(world):
    """git does not compress a push; one that is cannot have its commands checked."""
    import gzip

    import httpx

    world.cluster.turn()
    answer = httpx.post(f"{world.remote}/git-receive-pack", content=gzip.compress(b"0000"),
                        headers={"Authorization": f"Bearer {TOKEN}", "Content-Encoding": "gzip",
                                 "Content-Type": "application/x-git-receive-pack-request"})
    assert (answer.status_code, answer.json()) == (415, {"reason": "encoded-push"})
    garbled = httpx.post(f"{world.remote}/git-receive-pack", content=b"zzzz not a push",
                         headers={"Authorization": f"Bearer {TOKEN}"})
    assert (garbled.status_code, garbled.json()) == (400, {"reason": "unreadable-push"})
    assert pushes_upstream(world) == []


def test_a_role_that_may_only_read_cannot_push(world, tmp_path):
    world.cluster.turn(scm="read")
    work = checkout(world, tmp_path)
    result = git("push", "origin", BRANCH, cwd=work)
    assert result.returncode != 0 and "403" in result.stderr
    assert f"refs/heads/{BRANCH}" not in heads(world)


def test_a_push_over_a_mebibyte_goes_through_chunked(world, tmp_path, caplog):
    """git sends a body past http.postBuffer in chunks, with no length: the broker reads its
    commands from the first chunks and streams the rest."""
    world.cluster.turn(turn=3)
    work = checkout(world, tmp_path)
    (work / "large.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "feat: large"], cwd=work, check=True)
    result = git("push", "-q", "origin", BRANCH, cwd=work)
    assert result.returncode == 0, result.stderr
    # git first probes with an empty request -- it cannot resend a body that large -- then
    # sends the push itself; the broker forwards the probe as it is.
    probe, sent = pushes_upstream(world)
    assert probe.body == b"0000"
    assert len(sent.body) > 3 * 1024 * 1024
    assert f"refs/heads/{BRANCH}" in heads(world)
    # The probe asked nothing of the branch: only the push itself is read for a record -- the
    # probe's answer reads neither as a push declined nor as one that could not be read.
    assert world.cluster.conversation["status"]["lastPush"]["turn"] == 3
    about_pushes = [r.getMessage() for r in caplog.records
                    if r.name == "agentic_operator.broker.main" and "push" in r.getMessage()]
    assert about_pushes == ["push recorded"]


# --- the code host --------------------------------------------------------------------------------


def test_a_code_host_that_redirects_is_not_followed(world, monkeypatch, tmp_path):
    """git would send its next request wherever the first went, around the broker."""

    elsewhere = GitBackend(world.root)

    async def moved(scope, receive, send):
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 301,
                    "headers": [(b"location", f"{target}/group/project.git/info/refs".encode())]})
        await send({"type": "http.response.body", "body": b""})

    world.cluster.turn(scm="read")
    with serve(elsewhere) as target, serve(moved) as redirecting:
        monkeypatch.setattr(broker, "scm_provider",
                            lambda ws, token: _CodeHost(f"{redirecting}/group/project.git", token))
        result = git("clone", "-q", world.remote, str(tmp_path / "work"))
    assert result.returncode != 0
    assert elsewhere.seen == []


@pytest.mark.parametrize("path", ["/git-upload-pack", "/git-receive-pack"],
                         ids=["fetch", "push"])
def test_a_code_host_that_redirects_a_post_is_not_followed_either(world, monkeypatch, path):
    """A redirect on the second request of a fetch or a push is refused as on the first: passed
    on, git would be sent around the broker for the rest of the operation."""
    import httpx

    elsewhere = GitBackend(world.root)

    async def moved(scope, receive, send):
        if scope["type"] != "http":
            return
        await send({"type": "http.response.start", "status": 307,
                    "headers": [(b"location", f"{target}/group/project.git{path}".encode())]})
        await send({"type": "http.response.body", "body": b""})

    world.cluster.turn()
    with serve(elsewhere) as target, serve(moved) as redirecting:
        monkeypatch.setattr(broker, "scm_provider",
                            lambda ws, token: _CodeHost(f"{redirecting}/group/project.git", token))
        answer = httpx.post(f"{world.remote}{path}", content=b"0000",
                            headers={"Authorization": f"Bearer {TOKEN}"})
    assert (answer.status_code, answer.json()) == (502, {"reason": "upstream-redirect"})
    assert elsewhere.seen == []


def test_a_workspace_that_names_no_code_host_token_is_not_forwarded_at_all(world):
    """Neither the code host's nor the tracker's: the broker does not guess one, nor go without."""
    import httpx

    world.cluster.turn()
    spec = world.cluster.crs[(kube.WORKSPACES, "ws")]["spec"]
    del spec["scm"]["gitlab"]["tokenSecretRef"]
    del spec["tracker"]["gitlab"]["tokenSecretRef"]
    answer = httpx.get(f"{world.remote}/info/refs", params={"service": "git-upload-pack"},
                       headers={"Authorization": f"Bearer {TOKEN}"})
    assert (answer.status_code, answer.json()) == (502, {"reason": "no-code-host-token"})
    assert world.upstream.seen == []


def test_a_workspace_with_no_code_host_token_is_not_forwarded_anonymously(world, tmp_path):
    world.cluster.turn(scm="read")
    del world.cluster.secrets[("push", "t")]
    result = git("clone", "-q", world.remote, str(tmp_path / "work"))
    assert result.returncode != 0
    assert world.upstream.seen == []


# --- skills ---------------------------------------------------------------------------------------


def test_a_listed_skill_is_fetched_through_the_broker_with_no_credential(world, tmp_path):
    """An AgentSkill's repository is public and fetched without one: the code host's token must
    not travel to a skill host."""
    world.cluster.turn(scm="none")  # skills are not the repository: every role gets them
    work = tmp_path / "skill.git"
    subprocess.run(["git", "init", "--bare", "-q", str(work)], check=True)
    result = git("--git-dir", str(work), "fetch", "--depth", "1", "-q",
                 f"{world.broker}/skills/superpowers", "+refs/tags/v1:refs/tags/v1")
    assert result.returncode == 0, result.stderr
    assert world.upstream.seen and all("authorization" not in s.headers
                                       for s in world.upstream.seen)


@pytest.mark.parametrize("name", ["not-listed", "superpowers-fork"])
def test_a_skill_the_workspace_does_not_list_is_not_fetched(world, tmp_path, name):
    world.cluster.turn()
    world.cluster.crs[(kube.SKILLS, name)] = {
        "spec": {"repository": f"{world.up}/skills.git", "version": "v1"}}
    result = git("ls-remote", f"{world.broker}/skills/{name}")
    assert result.returncode != 0 and "not found" in result.stderr
    assert world.upstream.seen == []


def test_a_skill_cannot_be_pushed_to(world, tmp_path):
    import httpx

    world.cluster.turn()
    answer = httpx.post(f"{world.broker}/skills/superpowers/git-receive-pack",
                        headers={"Authorization": f"Bearer {TOKEN}"}, content=b"0000")
    assert answer.status_code in (404, 405)
    assert world.upstream.seen == []


# --- what the broker records of a push ------------------------------------------------------------
#
# A planner, which may only read, reported `pushed: true` and four turns' commits: the runner
# described the branch, not its turn. The broker relays every push, and reads the code
# host's answer to it: that is the fact the report and the operator's announcements rest on.


def _head(work: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=work, capture_output=True,
                          text=True, check=True).stdout.strip()


def _commit(work: Path, name: str) -> None:
    (work / name).write_text(name)
    subprocess.run(["git", "add", "-A"], cwd=work, check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"feat: {name}"], cwd=work, check=True)


def _status(world: Any) -> dict[str, Any]:
    return dict(world.cluster.conversation["status"])


def test_a_push_the_code_host_took_is_recorded_as_the_turns(world, tmp_path):
    world.cluster.turn(turn=3)
    work = checkout(world, tmp_path)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    assert _status(world)["lastPush"] == {"turn": 3, "commit": _head(work)}

    _commit(work, "more.txt")
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    assert _status(world)["lastPush"] == {"turn": 3, "commit": _head(work)}
    assert heads(world)[f"refs/heads/{BRANCH}"] == _head(work)


def test_a_push_the_code_host_refused_is_not_recorded(world, tmp_path, caplog):
    """Forwarded, and declined by the code host itself: git hears why, and nothing says the
    branch moved."""
    hook = world.root / "group/project.git/hooks/pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    world.cluster.turn()
    work = checkout(world, tmp_path)
    result = git("push", "origin", BRANCH, cwd=work)
    assert result.returncode != 0 and "pre-receive hook declined" in result.stderr
    assert pushes_upstream(world), "the push never reached the code host"
    assert "lastPush" not in _status(world)
    messages = [r.getMessage() for r in caplog.records]
    assert "the code host did not take the push" in messages
    assert "could not record a push the code host took" not in messages


def test_an_answer_the_broker_cannot_read_is_relayed_and_records_nothing(world, caplog):
    """The code host's answer is git's to read; one the broker cannot read records nothing, and
    is never the reason a push fails."""
    import asyncio

    from agentic_operator.broker import identity

    world.cluster.turn()
    me = identity.resolve(TOKEN, NAMESPACE)
    push = pktline.Push([pktline.Command("1" * 40, "2" * 40, f"refs/heads/{BRANCH}")],
                        frozenset({"report-status", "side-band-64k"}))
    asyncio.run(broker._record(me, push, b"not a report"))
    assert "lastPush" not in _status(world)
    assert any(r.getMessage() == "the code host's answer to a push could not be read; no push "
               "recorded" for r in caplog.records)


def test_a_turn_that_only_reads_records_no_push(world, tmp_path):
    world.cluster.turn(scm="read")
    work = tmp_path / "work"
    assert git("clone", "-q", world.remote, str(work)).returncode == 0
    assert git("fetch", "-q", "origin", cwd=work).returncode == 0
    assert "lastPush" not in _status(world)


@pytest.mark.parametrize("decided", [{"phase": "AwaitingHuman"}, {"turn": 4}],
                         ids=["parked", "the-next-turn-started"])
def test_a_push_that_lands_after_its_turn_was_decided_is_relayed_and_not_recorded(
        world, monkeypatch, tmp_path, decided):
    """Taken for the turn when it arrived; the turn was decided while the code host took it.
    git hears the code host, and the push is not the decided turn's to be credited with."""
    world.cluster.turn(turn=3)
    work = checkout(world, tmp_path)
    inner = world.upstream

    async def deciding(scope, receive, send):
        if scope["type"] == "http" and scope["path"].endswith("/git-receive-pack"):
            world.cluster.conversation["status"].update(decided)
        await inner(scope, receive, send)

    with serve(deciding) as up:
        monkeypatch.setattr(broker, "scm_provider",
                            lambda ws, token: _CodeHost(f"{up}/group/project.git", token))
        assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    assert heads(world)[f"refs/heads/{BRANCH}"] == _head(work)
    assert "lastPush" not in _status(world)


def test_a_push_the_broker_cannot_record_still_reaches_git_as_the_code_host_answered(
        world, monkeypatch, tmp_path, caplog):
    """The branch moved whatever the API server says: failing the push would tell git it did
    not."""
    from kubernetes.client.exceptions import ApiException

    world.cluster.turn()
    work = checkout(world, tmp_path)

    def down(*args: Any, **kwargs: Any) -> Any:
        raise ApiException(status=503, reason="Service Unavailable")

    monkeypatch.setattr(kube, "patch_cr_status", down)
    assert git("push", "-q", "origin", BRANCH, cwd=work).returncode == 0
    assert heads(world)[f"refs/heads/{BRANCH}"] == _head(work)
    assert any(r.getMessage() == "could not record a push the code host took"
               for r in caplog.records)


def test_a_code_host_that_compresses_its_answer_is_read_and_git_still_hears_it(
        world, monkeypatch, tmp_path):
    """git accepts gzip, so a code host may send its report compressed. The broker reads it
    decoded, and passes it on decoded: with the code host's content-encoding left on, git would
    try to decompress it again."""
    import gzip

    inner = world.upstream

    async def compressing(scope, receive, send):
        if scope["type"] != "http" or not scope["path"].endswith("/git-receive-pack"):
            await inner(scope, receive, send)
            return
        started: dict[str, Any] = {}

        async def capture(message):
            if message["type"] == "http.response.start":
                started.update(message)
                return
            body = gzip.compress(message.get("body", b""))
            headers = [(k, v) for k, v in started["headers"] if k != b"content-length"]
            await send({**started, "headers": [*headers, (b"content-encoding", b"gzip"),
                                               (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})

        await inner(scope, receive, capture)

    world.cluster.turn(turn=3)
    work = checkout(world, tmp_path)
    with serve(compressing) as up:
        monkeypatch.setattr(broker, "scm_provider",
                            lambda ws, token: _CodeHost(f"{up}/group/project.git", token))
        result = git("push", "origin", BRANCH, cwd=work)
    assert result.returncode == 0, result.stderr
    assert _status(world)["lastPush"] == {"turn": 3, "commit": _head(work)}


# --- the runner's side, whole ---------------------------------------------------------------------


def test_a_runner_clones_pushes_installs_and_reports_through_the_broker(world, monkeypatch,
                                                                       tmp_path):
    """The seam, with the runner's own code on one side and the broker's on the other: the
    address the kubelet fills in, the token the kubelet mounts -- replaced mid-turn, as it is
    before it expires -- the turn the broker takes the pod for, and the report it writes."""
    host, _, port = world.broker.removeprefix("http://").partition(":")
    monkeypatch.setenv(jobs.ENV_BROKER_HOST, host)
    monkeypatch.setenv(jobs.ENV_BROKER_PORT, port)
    token_file = tmp_path / "token"
    token_file.write_text(TOKEN)
    monkeypatch.setattr(jobs, "BROKER_TOKEN_PATH", str(token_file))
    world.cluster.turn(turn=3, step=0, role="engineer", scm="write")

    me = runner_broker.whoami()
    assert (me.conversation, me.turn, me.step, me.branch) == (CONVERSATION, 3, 0, BRANCH)
    remote = runner_broker.repository(CONVERSATION)
    repo = tmp_path / "repo"
    gitops.clone(repo, remote)
    gitops.configure_identity(repo, "agent-engineer", "agent@example.com")
    gitops.ensure_branch(repo, me.branch, "main", remote)
    (repo / "work.txt").write_text("the turn's work")

    world.cluster.reviews["rotated"] = copy.deepcopy(world.cluster.reviews[TOKEN])
    token_file.write_text("rotated")
    assert gitops.deliver(repo, me.branch, "main", "agent(engineer): work", remote) is True
    assert f"refs/heads/{BRANCH}" in heads(world)
    assert "rotated" in world.cluster.reviewed, "the token was read once, not per request"

    [installed] = skills.install(
        [Source("superpowers", f"{world.up}/skills.git", "v1")], tmp_path / "skills",
        fetch_from=lambda source: runner_broker.skill(source.name))
    assert (installed.plugin / "skills" / "brainstorming" / "SKILL.md").read_text() == SKILL

    # The runner names the commits; whether they were pushed is the broker's, which relayed it.
    runner_broker.report(TurnReport(turn=3, step=0, outcome="reported-done", branch=me.branch,
                                    commits=["agent(engineer): work"]))
    status = world.cluster.conversation["status"]
    last = status["lastTurn"]
    assert (last["turn"], last["step"], last["outcome"]) == (3, 0, "reported-done")
    assert (last["pushed"], last["commits"]) == (True, ["agent(engineer): work"])
    assert status["lastPush"] == {"turn": 3, "commit": gitops.head(repo)}


# --- what else can go wrong -----------------------------------------------------------------------


def _get(world: Any, path: str, **params: str) -> Any:
    import httpx

    return httpx.get(f"{world.broker}{path}", params=params,
                     headers={"Authorization": f"Bearer {TOKEN}"})


def test_the_probes_answer_without_a_token_on_the_paths_the_chart_probes(world, tmp_path):
    """The kubelet's probes carry no token; a probe the broker refused would keep it out of
    service, and every turn with it."""
    import httpx

    from test_chart_policy import one, render

    deployment = one(render(tmp_path), "Deployment", "agentic-operator-broker")
    [container] = deployment["spec"]["template"]["spec"]["containers"]
    for probe in ("readinessProbe", "livenessProbe"):
        path = container[probe]["httpGet"]["path"]
        assert httpx.get(f"{world.broker}{path}").status_code == 200, path


def test_a_push_that_asks_for_no_report_is_refused_not_forwarded(world):
    """Without report-status a client reads any answer as success: it cannot be refused in
    git's words, so it is refused outright. git always asks."""
    import httpx

    from test_broker_pktline import NEW, OLD, push_body

    world.cluster.turn()
    body = push_body((OLD, NEW, f"refs/heads/{BRANCH}"), caps="side-band-64k")
    answer = httpx.post(f"{world.remote}/git-receive-pack", content=body,
                        headers={"Authorization": f"Bearer {TOKEN}"})
    assert (answer.status_code, answer.json()) == (400, {"reason": "unreadable-push"})
    assert pushes_upstream(world) == []


def test_a_code_host_the_broker_has_no_driver_for_is_said_so(world, monkeypatch):
    """GitHub validates and is not built (#27): said so, never forwarded anywhere."""
    from agentic_operator import providers

    world.cluster.turn()
    spec = world.cluster.crs[(kube.WORKSPACES, "ws")]["spec"]
    spec["scm"] = {"github": {"repo": "o/r", "tokenSecretRef": {"name": "push", "key": "t"}}}
    monkeypatch.setattr(broker, "scm_provider", providers.scm_provider)  # the real factory
    answer = _get(world, f"/git/{CONVERSATION}/info/refs", service="git-upload-pack")
    assert (answer.status_code, answer.json()) == (502, {"reason": "code-host-unsupported"})


@pytest.mark.parametrize("error", ["gitlab", "connection"])
def test_a_code_host_whose_api_does_not_answer_is_said_so(world, monkeypatch, error):
    """The project's address comes from GitLab's API; a token it refuses or a host it cannot
    reach is the code host's, not the pod's."""
    from gitlab.exceptions import GitlabGetError

    class _Down:
        def git_remote(self):
            raise GitlabGetError("401 Unauthorized") if error == "gitlab" else ConnectionError()

    world.cluster.turn()
    monkeypatch.setattr(broker, "scm_provider", lambda ws, token: _Down())
    answer = _get(world, f"/git/{CONVERSATION}/info/refs", service="git-upload-pack")
    assert (answer.status_code, answer.json()) == (502, {"reason": "code-host-unreachable"})


def test_a_repository_the_broker_cannot_reach_is_said_so(world, monkeypatch):
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed = probe.getsockname()[1]
    world.cluster.turn()
    monkeypatch.setattr(broker, "scm_provider",
                        lambda ws, token: _CodeHost(f"http://127.0.0.1:{closed}/g/p.git", token))
    answer = _get(world, f"/git/{CONVERSATION}/info/refs", service="git-upload-pack")
    assert (answer.status_code, answer.json()) == (502, {"reason": "upstream-unreachable"})


def test_a_listed_skill_with_no_agentskill_is_said_so(world):
    world.cluster.turn()
    world.cluster.crs[(kube.WORKSPACES, "ws")]["spec"]["skills"].append("ghost")
    answer = _get(world, "/skills/ghost/info/refs", service="git-upload-pack")
    assert (answer.status_code, answer.json()) == (404, {"reason": "no-skill"})
    world.cluster.unavailable.add(kube.SKILLS)
    answer = _get(world, "/skills/superpowers/info/refs", service="git-upload-pack")
    assert (answer.status_code, answer.json()) == (503, {"reason": "no-skill"})
