import subprocess
from pathlib import Path

import pytest

from agentic_operator.runner import gitops
from agentic_operator.runner.gitops import Remote
from gitserver import GitBackend, bare, serve


def _git(args: list[str], cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def _out(args: list[str], cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True).stdout.strip()


def _seed_remote(tmp_path: Path) -> Path:
    """Create a bare repo with an initial commit on main, acting as the remote."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(remote), str(seed)], check=True, capture_output=True)
    gitops.configure_identity(seed, "seed", "seed@example.com")
    (seed / "README.md").write_text("hello")
    _git(["add", "-A"], seed)
    _git(["commit", "-m", "init"], seed)
    _git(["branch", "-M", "main"], seed)
    _git(["push", "-u", "origin", "main"], seed)
    return remote


def _origin(workdir: Path) -> str:
    return _out(["remote", "get-url", "origin"], workdir)


def test_branch_commit_push_roundtrip(tmp_path):
    remote = Remote(str(_seed_remote(tmp_path)))
    workdir = tmp_path / "work"

    gitops.clone(workdir, remote)
    assert _origin(workdir) == remote.url
    gitops.configure_identity(workdir, "agent", "agent@example.com")
    gitops.ensure_branch(workdir, "agent/issue-1", "main", remote)
    (workdir / "new.txt").write_text("change")
    assert gitops.commit_all(workdir, "agent: work") is True
    gitops.push(workdir, remote, "agent/issue-1")

    assert "agent/issue-1" in _out(["ls-remote", "--heads", remote.url, "agent/issue-1"],
                                   tmp_path)


def test_resumes_an_existing_remote_branch(tmp_path):
    remote = Remote(str(_seed_remote(tmp_path)))
    first = tmp_path / "first"
    gitops.clone(first, remote)
    gitops.configure_identity(first, "agent", "agent@example.com")
    gitops.ensure_branch(first, "agent/issue-9", "main", remote)
    (first / "a.txt").write_text("one")
    gitops.commit_all(first, "first turn")
    gitops.push(first, remote, "agent/issue-9")

    # A later turn on a fresh clone must resume the branch, not restart from main.
    second = tmp_path / "second"
    gitops.clone(second, remote)
    gitops.configure_identity(second, "agent", "agent@example.com")
    gitops.ensure_branch(second, "agent/issue-9", "main", remote)
    assert (second / "a.txt").read_text() == "one"


def test_credentials_are_redacted_from_errors():
    """A failing git command must not leak a credential in a URL into logs or the message."""
    with pytest.raises(gitops.GitError) as exc:
        gitops.clone(
            Path("/tmp/agentic-nonexistent-clone-target"),
            Remote("https://oauth2:super-secret-token@example.invalid/group/project.git"),
        )
    assert "super-secret-token" not in str(exc.value)
    assert "***@" in str(exc.value)


def test_commit_all_noop_when_clean(tmp_path):
    remote = Remote(str(_seed_remote(tmp_path)))
    workdir = tmp_path / "work2"
    gitops.clone(workdir, remote)
    gitops.configure_identity(workdir, "agent", "agent@example.com")
    gitops.ensure_branch(workdir, "agent/issue-2", "main", remote)
    assert gitops.commit_all(workdir, "noop") is False


# --- the header a turn's git carries --------------------------------------------------------------


def test_every_remote_command_carries_the_header_and_the_repository_never_keeps_it(tmp_path):
    """The pod's token goes to the broker with each command, read when the command runs -- the
    kubelet replaces it during a long turn -- and is never written where the agent working in
    the checkout would find it."""
    bare(tmp_path / "srv", "repo.git")
    tokens = iter(["first", "second", "third", "fourth", "fifth", "sixth"])
    backend = GitBackend(tmp_path / "srv")
    with serve(backend) as url:
        remote = Remote(f"{url}/repo.git",
                        header=lambda: f"Authorization: Bearer {next(tokens)}")
        workdir = tmp_path / "work"
        gitops.clone(workdir, remote)
        gitops.configure_identity(workdir, "agent", "agent@example.com")
        gitops.ensure_branch(workdir, "agentic/issue-1", "main", remote)
        (workdir / "new.txt").write_text("change")
        gitops.commit_all(workdir, "agent: work")
        gitops.push(workdir, remote, "agentic/issue-1")

    sent = [s.headers.get("authorization") for s in backend.seen]
    assert sent and all(sent), "a request reached the remote without the header"
    assert {"Bearer first", "Bearer fourth"} <= set(sent), "read once, not per command"
    config = (workdir / ".git" / "config").read_text()
    assert "Bearer" not in config and "extraheader" not in config.lower()
    assert _origin(workdir) == f"{url}/repo.git"


def test_the_header_goes_to_the_remote_and_to_no_other_host(tmp_path):
    """Scoped by the remote's URL: a command that reaches anywhere else -- a second remote the
    agent added, a submodule -- sends it nothing."""
    bare(tmp_path / "srv", "repo.git")
    bare(tmp_path / "other", "elsewhere.git")
    ours, theirs = GitBackend(tmp_path / "srv"), GitBackend(tmp_path / "other")
    with serve(ours) as url, serve(theirs) as other:
        remote = Remote(f"{url}/repo.git", header=lambda: "Authorization: Bearer pod-token")
        workdir = tmp_path / "work"
        gitops.clone(workdir, remote)
        _git(["remote", "add", "planted", f"{other}/elsewhere.git"], workdir)
        gitops._run(["fetch", "planted"], cwd=workdir, remote=remote)
    assert theirs.seen, "the other host was never asked"
    assert not any("authorization" in s.headers for s in theirs.seen)
    assert all(s.headers.get("authorization") == "Bearer pod-token" for s in ours.seen)


def test_a_checkout_cloned_before_the_broker_is_pointed_at_it(tmp_path):
    """A volume a turn of the last release cloned has the code host itself as origin; the next
    turn must go through the broker, at the address its Service has now."""
    old = Remote(str(_seed_remote(tmp_path)))
    workdir = tmp_path / "work"
    gitops.clone(workdir, old)
    gitops.point_at(workdir, Remote("http://10.43.0.9:8080/git/conv"))
    assert _origin(workdir) == "http://10.43.0.9:8080/git/conv"


# --- delivering a turn's work ---------------------------------------------------------------------
#
# What a turn did reaches the remote whoever committed it. Each test starts where a turn does --
# the conversation's branch checked out by ensure_branch -- and plays the agent with plain git.

BRANCH = "agentic/issue-1"


def _turn_start(tmp_path: Path) -> tuple[Path, Path, Remote]:
    remote_path = _seed_remote(tmp_path)
    remote = Remote(str(remote_path))
    workdir = tmp_path / "work"
    gitops.clone(workdir, remote)
    gitops.configure_identity(workdir, "agent-engineer", "agent@example.com")
    gitops.ensure_branch(workdir, BRANCH, "main", remote)
    return remote_path, workdir, remote


def _deliver(workdir: Path, remote: Remote) -> bool:
    return gitops.deliver(workdir, BRANCH, "main", "agent(engineer): work", remote)


def _remote_log(remote: Path, branch: str = BRANCH) -> list[str]:
    out = subprocess.run(["git", "log", "--format=%s", branch], cwd=remote,
                         capture_output=True, text=True)
    return out.stdout.split("\n")[:-1] if out.returncode == 0 else []


def _agent_commits(workdir: Path, name: str, message: str) -> None:
    (workdir / name).write_text(message)
    _git(["add", "-A"], workdir)
    _git(["commit", "-m", message], workdir)


def test_work_the_agent_committed_itself_reaches_the_remote(tmp_path):
    """Commits the agents made themselves, a clean tree, and a runner that pushed only a commit
    of its own: nothing left the volume."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")

    assert _deliver(workdir, remote) is True
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"]


def test_work_the_agent_left_uncommitted_is_committed_and_pushed(tmp_path):
    remote_path, workdir, remote = _turn_start(tmp_path)
    (workdir / "metrics.txt").write_text("change")

    assert _deliver(workdir, remote) is True
    assert _remote_log(remote_path) == ["agent(engineer): work", "init"]


def test_a_turn_with_no_work_pushes_nothing(tmp_path):
    """A branch identical to the base would open a merge request with nothing in it."""
    remote_path, workdir, remote = _turn_start(tmp_path)

    assert _deliver(workdir, remote) is False
    assert _remote_log(remote_path) == []


def test_a_review_turn_after_work_still_has_work_to_review(tmp_path):
    """A security review commits nothing, and may be the plan's last step: what the branch
    already holds is still what the merge request shows."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)

    reviewer = tmp_path / "review"
    gitops.clone(reviewer, remote)
    gitops.configure_identity(reviewer, "agent-security", "agent@example.com")
    gitops.ensure_branch(reviewer, BRANCH, "main", remote)
    assert _deliver(reviewer, remote) is True
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"]


def test_work_on_a_branch_of_the_agents_own_is_brought_back(tmp_path):
    """An agent told "one branch, one merge request" may make its own. When it continues the
    conversation's branch, that branch moves up to it, and the work is pushed there."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _git(["checkout", "-b", "feature/metrics"], workdir)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")

    assert _deliver(workdir, remote) is True
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"]
    assert _out(["branch", "--show-current"], workdir) == BRANCH


def test_work_that_does_not_continue_the_branch_is_raised_not_left(tmp_path):
    """Delivering it would take a merge nobody reviewed; leaving it silently loses it."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)  # an earlier step's work, on the branch
    _git(["checkout", "-b", "elsewhere", "origin/main"], workdir)
    _agent_commits(workdir, "other.txt", "feat: something else")

    with pytest.raises(gitops.GitError, match="left agentic/issue-1 for elsewhere"):
        _deliver(workdir, remote)
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"], "it was pushed anyway"


# --- the next turn starts from what the volume holds ----------------------------------------------


def test_work_the_volume_holds_is_kept_when_the_next_turn_starts(tmp_path):
    """Commits the agents made, never pushed. The next turn once reset the branch to the
    remote's and dropped them; it must start from them, and push them."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")  # a turn that pushed nothing

    gitops.ensure_branch(workdir, BRANCH, "main", remote)  # the next turn
    assert (workdir / "metrics.txt").read_text() == "feat: expose metrics"
    assert _deliver(workdir, remote) is True
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"]


def test_a_branch_someone_pushed_to_meanwhile_is_caught_up_with(tmp_path):
    """A person fixing the merge request pushes to the branch; the next turn builds on that."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)

    person = tmp_path / "person"
    gitops.clone(person, remote)
    gitops.configure_identity(person, "person", "person@example.com")
    gitops.ensure_branch(person, BRANCH, "main", remote)
    _agent_commits(person, "fix.txt", "fix: review comment")
    gitops.push(person, remote, BRANCH)

    gitops.ensure_branch(workdir, BRANCH, "main", remote)
    assert (workdir / "fix.txt").read_text() == "fix: review comment"


def test_a_branch_that_went_two_ways_at_once_is_raised(tmp_path):
    """Neither side may be dropped to make the other fit."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)

    person = tmp_path / "person"
    gitops.clone(person, remote)
    gitops.configure_identity(person, "person", "person@example.com")
    gitops.ensure_branch(person, BRANCH, "main", remote)
    _agent_commits(person, "fix.txt", "fix: review comment")
    gitops.push(person, remote, BRANCH)
    _agent_commits(workdir, "more.txt", "feat: more")  # unpushed, on the volume

    with pytest.raises(gitops.GitError, match="both moved on"):
        gitops.ensure_branch(workdir, BRANCH, "main", remote)


def test_a_turns_commits_are_those_beyond_what_it_fetched_oldest_first(tmp_path):
    """What a turn reports it added: beyond the commit the code host's branch was at when the
    turn fetched it -- not an earlier turn's -- and, counted from the base, every turn's
    and nothing the base already had."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)

    second = tmp_path / "second"
    gitops.clone(second, remote)
    gitops.configure_identity(second, "agent-tester", "agent@example.com")
    gitops.ensure_branch(second, BRANCH, "main", remote)
    fetched = gitops.fetched(second, BRANCH)
    _agent_commits(second, "test.txt", "test: verify metrics")
    _agent_commits(second, "more.txt", "test: cover the edge")
    gitops.deliver(second, BRANCH, "main", "agent(tester): work", remote)

    assert fetched is not None
    assert gitops.commit_titles(second, fetched, BRANCH) == [
        "test: verify metrics", "test: cover the edge"]
    assert gitops.commit_titles(second, "origin/main", BRANCH) == [
        "feat: expose metrics", "test: verify metrics", "test: cover the edge"]


# --- a role that may read the repository and not change it ----------------------------------------


def test_what_a_read_turn_changed_is_undone_so_the_next_turn_pushes_none_of_it(tmp_path):
    """Its agent edits, commits, adds files and wanders off to a branch of its own. All of it is
    undone at the turn's end: the next turn that may push shares the volume, and would push it.
    What the volume held before the turn -- the branch's own commits -- stays."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)
    start = gitops.head(workdir)

    (workdir / "metrics.txt").write_text("edited by the reviewer")
    (workdir / "planted.txt").write_text("new")
    _agent_commits(workdir, "review.txt", "review: notes")
    _git(["checkout", "-b", "reviewer-branch"], workdir)
    _agent_commits(workdir, "more.txt", "review: more")
    (workdir / "left-behind.txt").write_text("never added")  # untracked when the turn ends

    gitops.discard(workdir, BRANCH, start)
    assert _out(["branch", "--show-current"], workdir) == BRANCH
    assert gitops.head(workdir) == start
    assert (workdir / "metrics.txt").read_text() == "feat: expose metrics"
    assert not (workdir / "planted.txt").exists() and not (workdir / "review.txt").exists()
    assert not (workdir / "left-behind.txt").exists(), "an untracked file outlived the turn"
    assert _out(["status", "--porcelain"], workdir) == ""

    assert _deliver(workdir, remote) is True  # the next turn, which may push
    assert _remote_log(remote_path) == ["feat: expose metrics", "init"]


def test_a_read_turn_whose_agent_deleted_the_branch_is_put_back_on_it(tmp_path):
    remote_path, workdir, remote = _turn_start(tmp_path)
    start = gitops.head(workdir)
    _git(["checkout", "--detach"], workdir)
    _git(["branch", "-D", BRANCH], workdir)

    gitops.discard(workdir, BRANCH, start)
    assert _out(["branch", "--show-current"], workdir) == BRANCH
    assert gitops.head(workdir) == start


def test_what_was_fetched_is_the_code_hosts_branch_not_the_checkouts(tmp_path):
    """None while the code host has no such branch; then the commit it is at, whatever the
    checkout has committed since."""
    remote_path, workdir, remote = _turn_start(tmp_path)
    assert gitops.fetched(workdir, BRANCH) is None

    _agent_commits(workdir, "metrics.txt", "feat: expose metrics")
    _deliver(workdir, remote)
    pushed = gitops.head(workdir)
    reader = tmp_path / "reader"
    gitops.clone(reader, remote)
    gitops.configure_identity(reader, "agent-security", "agent@example.com")
    gitops.ensure_branch(reader, BRANCH, "main", remote)
    _agent_commits(reader, "local.txt", "review: never pushed")
    assert gitops.fetched(reader, BRANCH) == pushed
