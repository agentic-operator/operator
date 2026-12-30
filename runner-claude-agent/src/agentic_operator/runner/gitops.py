"""Git operations for the agent-runner, via subprocess.

A turn's pod holds no code-host credential: its remote is the broker (docs/DESIGN.md#the-broker),
which clones and pushes with the code host's token for it. What the pod sends the broker -- its
own token, good at the broker only -- goes as an HTTP header in each command's environment,
scoped to the remote's URL. Never in the remote URL and never in the repository's config, where
an agent working in the checkout would find it, and never to any other host.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

# https://user:token@host -> https://***@host, so credentials never reach logs or exceptions.
_CREDENTIALS_IN_URL = re.compile(r"(https?://)[^/\s]*@")


class GitError(RuntimeError):
    """A git subprocess exited non-zero."""


@dataclass(frozen=True)
class Remote:
    """Where a repository's remote operations go, and the header each one carries.

    ``url`` holds no credential: it is what ``origin`` is set to, and the agent may read it.
    ``header`` is called for every command that contacts the remote, so a token the kubelet
    replaced during the turn is the one sent.
    """

    url: str
    header: Callable[[], str] | None = None


def _redact(text: str) -> str:
    return _CREDENTIALS_IN_URL.sub(r"\1***@", text)


def _env(remote: Remote | None = None) -> dict[str, str]:
    # GIT_TERMINAL_PROMPT=0: never block on a credential prompt in a non-interactive pod --
    # a missing credential must fail immediately and visibly.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    if remote is not None and remote.header is not None:
        # Configuration from the environment applies to this one command only. Scoped by URL,
        # git sends the header to the remote and to nothing else it might be pointed at.
        env.update({
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.{remote.url}.extraHeader",
            "GIT_CONFIG_VALUE_0": remote.header(),
        })
    return env


def _run(args: list[str], cwd: Path | None = None, remote: Remote | None = None) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, env=_env(remote)
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        raise GitError(_redact(f"git {' '.join(args)} failed: {detail}"))
    return proc.stdout.strip()


def clone(workdir: Path, remote: Remote) -> None:
    """Clone ``remote`` into ``workdir``; ``origin`` is the remote's credential-free URL."""
    _run(["clone", remote.url, str(workdir)], remote=remote)


def point_at(workdir: Path, remote: Remote) -> None:
    """Make ``origin`` the remote this turn uses. Every turn, not only the one that cloned: a
    checkout cloned before the broker points at the code host itself, and the broker's address
    is the one its Service has now."""
    _run(["remote", "set-url", "origin", remote.url], cwd=workdir)


def configure_identity(workdir: Path, name: str, email: str) -> None:
    _run(["config", "user.name", name], cwd=workdir)
    _run(["config", "user.email", email], cwd=workdir)


def ensure_branch(workdir: Path, branch: str, base: str, remote: Remote) -> None:
    """Check out ``branch``, resuming it if it exists on the remote, else branching from base.

    What the volume already holds on ``branch`` is kept: commits the remote never received are
    work, and resetting the branch to the remote's dropped them -- the commits an agent made
    itself before turns pushed them. Whatever someone pushed to it meanwhile is caught
    up with; a branch that went two ways at once is raised, never guessed at.

    ``fetch`` and ``ls-remote`` both contact the remote, so they carry the header. The checkout
    itself is local.
    """
    _run(["fetch", "origin"], cwd=workdir, remote=remote)
    heads = _run(["ls-remote", "--heads", "origin", branch], cwd=workdir, remote=remote)
    if not _run(["branch", "--list", branch], cwd=workdir):
        start = f"origin/{branch}" if heads else f"origin/{base}"
        _run(["checkout", "-b", branch, start], cwd=workdir)
        return
    _run(["checkout", branch], cwd=workdir)
    if heads:
        try:
            _run(["merge", "--ff-only", f"origin/{branch}"], cwd=workdir)
        except GitError as exc:
            raise GitError(
                f"{branch} on the volume and on the remote have both moved on; neither is "
                f"dropped, and the turn does not start"
            ) from exc


def head(workdir: Path) -> str:
    return _run(["rev-parse", "HEAD"], cwd=workdir)


def commit_all(workdir: Path, message: str) -> bool:
    """Stage and commit all changes. Returns False (no commit) when the tree is clean."""
    _run(["add", "-A"], cwd=workdir)
    if not _run(["status", "--porcelain"], cwd=workdir):
        return False
    _run(["commit", "-m", message], cwd=workdir)
    return True


def deliver(workdir: Path, branch: str, base: str, message: str, remote: Remote) -> bool:
    """Put everything a turn did on ``branch`` on the remote. True when it has work to review.

    Whoever committed it. What the agent left uncommitted is committed here; what it committed
    itself -- on ``branch``, or on a branch of its own that continues it -- goes with it. A push
    that waited for a commit of ours left an agent's own commits on the volume, to be deleted
    with it. A branch with nothing beyond ``base`` is not pushed: there is nothing to
    review.
    """
    commit_all(workdir, message)
    _return_to(workdir, branch)
    if not int(_run(["rev-list", "--count", f"origin/{base}..{branch}"], cwd=workdir)):
        return False
    push(workdir, remote, branch)
    return True


def discard(workdir: Path, branch: str, start: str) -> None:
    """Undo whatever a turn did to the checkout since ``start``, the commit it began on.

    For a role that may not change the repository: what its agent changed or committed must
    not reach the branch with the next turn that may push, which shares this volume. Back on
    ``branch`` wherever the agent left HEAD, even had it deleted the branch. Files git ignores
    are left -- nothing commits them -- and so is what the agent wrote into ``.git`` itself or
    outside the checkout (#30)."""
    _run(["checkout", "-f", "-B", branch, start], cwd=workdir)
    _run(["clean", "-fd"], cwd=workdir)


def commit_titles(workdir: Path, since: str, until: str) -> list[str]:
    """The first line of each commit ``until`` holds beyond ``since``, oldest first."""
    out = _run(["log", "--reverse", "--format=%s", f"{since}..{until}"], cwd=workdir)
    return [line for line in out.split("\n") if line]


def fetched(workdir: Path, branch: str) -> str | None:
    """The commit the code host's ``branch`` was at when it was last fetched, or None when the
    code host does not have it."""
    try:
        return _run(["rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}"],
                    cwd=workdir)
    except GitError:
        return None


def _return_to(workdir: Path, branch: str) -> None:
    """Leave the repo on ``branch``, with whatever the agent committed elsewhere brought onto it.

    Only when that continues ``branch``: work that does not would need a merge nobody reviewed,
    so it is raised -- never pushed, and never left behind without a word.
    """
    current_head = head(workdir)
    current = _run(["branch", "--show-current"], cwd=workdir)  # empty on a detached HEAD
    if current == branch:
        return
    _run(["checkout", branch], cwd=workdir)
    try:
        _run(["merge", "--ff-only", current_head], cwd=workdir)
    except GitError as exc:
        raise GitError(
            f"the agent left {branch} for {current or current_head[:12]}, whose commits do not "
            f"continue {branch}; they were not pushed"
        ) from exc


def push(workdir: Path, remote: Remote, branch: str) -> None:
    """Push ``branch``, the header carried for the push alone -- and no push option, whatever
    the checkout's config says: an agent can write ``push.pushOption`` there, GitLab would act
    on it with the code host's token, and the broker refuses a push that carries one. An
    empty value given on the command line clears every value the config sets."""
    _run(["-c", "push.pushOption=", "push", "-u", "origin", branch], cwd=workdir, remote=remote)
