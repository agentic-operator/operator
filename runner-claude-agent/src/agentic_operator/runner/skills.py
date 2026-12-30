"""A workspace's skills on the conversation's volume (docs/DESIGN.md#skills).

An AgentSkill names a git repository and a tag. Before a turn's agent runs, the runner keeps
every AgentSkill its workspace lists under ``<workdir>/skills`` -- beside the repository
checkout, never in it, so the push after a turn cannot commit them:

    <root>/<name>/source.git    the fetched tag, in a bare repository whose config records the
                                repository and the version it came from
    <root>/<name>/plugin/       what the agent loads, rebuilt from that commit every turn
    <root>/.partial-<name>/     where a fetch happens; renamed into place only once complete

A tag is fetched only when the AgentSkill's repository or version is not what the volume
holds: fetching every turn would slow every turn down and run into the host's rate limits. The
plugin is rebuilt every turn all the same, locally, because the agent can write to the volume
and a skill it edited must not steer the turns after it. Only the repository's ``skills/``
folder goes into the plugin -- never a plugin's hooks, agents, commands or MCP servers.

The runner fetches a tag through the broker, which forwards to the repository the AgentSkill
names (docs/DESIGN.md#the-broker): ``install`` is told where each one is fetched from. What is
recorded is the repository itself, so a changed AgentSkill is fetched again.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tarfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agentic_operator.models.turn import SkillSource
from agentic_operator.runner.gitops import GitError, Remote, _redact, _run

# Where the skills live on the conversation's volume, beside the checkout (``repo/``).
DIRECTORY = "skills"

Why = Literal["missing", "unreadable", "unfetchable", "empty", "unusable"]

# The folder, in an AgentSkill's repository, whose subfolders are its skills.
_SKILLS = "skills"
_PARTIAL = ".partial-"
_RECORD_REPOSITORY = "agentic.repository"
_RECORD_VERSION = "agentic.version"
_RECORD_COMMIT = "agentic.commit"


@dataclass(frozen=True)
class Source:
    """One AgentSkill a workspace lists, as the cluster holds it now."""

    name: str
    repository: str
    version: str


@dataclass(frozen=True)
class Installed:
    """What a turn's agent gets: the commit the tag resolved to, and the plugin to load."""

    name: str
    version: str
    commit: str
    plugin: Path


class SkillUnavailable(RuntimeError):
    """A skill the workspace lists cannot be installed, so the turn's agent must not run.

    ``why``: ``missing`` -- no AgentSkill of that name in the namespace; ``unreadable`` -- the
    AgentSkill could not be read; ``unfetchable`` -- its repository or its tag could not be
    fetched; ``empty`` -- the tag holds no ``skills/<skill>/SKILL.md``; ``unusable`` -- the tag
    was fetched and could not be installed (a link out of a skill's folder, a full volume).
    Credentials in the repository URL or in git's error are redacted here, before anything
    logs or posts them.
    """

    def __init__(
        self, name: str, why: Why, *, repository: str = "", version: str = "", error: str = ""
    ) -> None:
        self.name = name
        self.why = why
        self.repository = _redact(repository)
        self.version = version
        self.error = _redact(error)
        super().__init__(
            f"skill {name!r} is unavailable ({why})" + (f": {self.error}" if self.error else "")
        )


def wanted(listed: Sequence[SkillSource]) -> list[Source]:
    """What to install, from a turn's input. Raises ``SkillUnavailable`` for the first AgentSkill
    the operator could not read, before anything is fetched."""
    for skill in listed:
        if skill.unavailable is not None:
            raise SkillUnavailable(skill.name, skill.unavailable, error=skill.error)
    return [Source(skill.name, skill.repository, skill.version) for skill in listed]


def install(
    wanted: Sequence[Source], root: Path, fetch_from: Callable[[Source], Remote]
) -> list[Installed]:
    """Make ``root`` hold exactly the AgentSkills ``wanted``, each as a plugin rebuilt now.

    Fetches only an AgentSkill whose repository or version is not what ``root`` already holds,
    from where ``fetch_from`` says. Raises ``SkillUnavailable`` for the first one that cannot be
    installed.
    """
    if not wanted and not root.exists():
        return []
    root.mkdir(parents=True, exist_ok=True)
    names = {source.name for source in wanted}
    for entry in root.iterdir():
        if entry.name not in names:
            _remove(entry)
    installed = []
    for source in wanted:
        entry = root / source.name
        try:
            commit = _held(entry, source) or _fetch(source, root, fetch_from(source))
            plugin = _restore(entry, source.name, commit)
        except (GitError, OSError, tarfile.TarError) as exc:
            # Fetched, and still not installable: say so as every other failure does, rather
            # than crash past the log line and the issue's comment.
            raise SkillUnavailable(
                source.name, "unusable", repository=source.repository, version=source.version,
                error=_reason(exc) if isinstance(exc, GitError) else str(exc),
            ) from exc
        installed.append(Installed(source.name, source.version, commit, plugin))
    return installed


def _git(git_dir: Path, *args: str, remote: Remote | None = None) -> str:
    return _run(["--git-dir", str(git_dir), *args], remote=remote)


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _held(entry: Path, source: Source) -> str | None:
    """The commit recorded when ``source``'s tag was fetched into ``entry`` -- if it was fetched
    from this repository at this version, and is still there. None for anything else,
    including a copy nobody recorded.

    The tag is not consulted again: the copy is on the agent's volume, and a tag the agent
    moved there must not decide what the next turn loads, or what it records as the tag's.
    The repository is matched as written: a different spelling of the same one is fetched
    again, which costs one fetch and is never wrong."""
    git_dir = entry / "source.git"
    if not git_dir.is_dir():
        return None
    try:
        recorded = (
            _git(git_dir, "config", "--get", _RECORD_REPOSITORY),
            _git(git_dir, "config", "--get", _RECORD_VERSION),
        )
        if recorded != (source.repository, source.version):
            return None
        commit = _git(git_dir, "config", "--get", _RECORD_COMMIT)
        _git(git_dir, "rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
        return commit
    except GitError:
        return None


def _fetch(source: Source, root: Path, remote: Remote) -> str:
    """Fetch ``source``'s tag from ``remote`` aside, check it holds skills, record it, and move
    it into place. Returns the commit the tag resolved to."""
    partial = root / f"{_PARTIAL}{source.name}"
    _remove(partial)
    git_dir = partial / "source.git"
    try:
        _run(["init", "--bare", "-q", str(git_dir)])
        _git(git_dir, "fetch", "--depth", "1", "--no-tags", "-q", remote.url,
             f"+refs/tags/{source.version}:refs/tags/{source.version}", remote=remote)
        # ^{commit} peels an annotated tag: the record names what was checked out, not the tag.
        commit = _git(git_dir, "rev-parse", f"refs/tags/{source.version}^{{commit}}")
        paths = _git(git_dir, "ls-tree", "-r", "--name-only", commit, "--", _SKILLS)
    except GitError as exc:
        _remove(partial)
        raise SkillUnavailable(
            source.name, "unfetchable",
            repository=source.repository, version=source.version, error=_reason(exc),
        ) from exc
    if not any(_is_skill(path) for path in paths.splitlines()):
        _remove(partial)
        raise SkillUnavailable(
            source.name, "empty", repository=source.repository, version=source.version
        )
    _git(git_dir, "config", _RECORD_REPOSITORY, source.repository)
    _git(git_dir, "config", _RECORD_VERSION, source.version)
    _git(git_dir, "config", _RECORD_COMMIT, commit)
    entry = root / source.name
    _remove(entry)
    partial.rename(entry)
    return commit


def _reason(exc: GitError) -> str:
    """Git's own first line, without the command that failed: it is posted on the issue, where
    our command line and the volume's paths say nothing a person can act on."""
    text = str(exc)
    _, separator, detail = text.partition(" failed: ")
    lines = (detail if separator else text).strip().splitlines()
    return lines[0] if lines else text


def _is_skill(path: str) -> bool:
    """Whether ``path`` is a skill's definition: ``skills/<skill>/SKILL.md``."""
    parts = path.split("/")
    return len(parts) == 3 and parts[0] == _SKILLS and parts[2] == "SKILL.md"


def _restore(entry: Path, name: str, commit: str) -> Path:
    """Rebuild the plugin the agent loads from ``commit``: a manifest naming it ``name`` -- the
    skills' prefix -- and the repository's ``skills/`` folder. Nothing else."""
    plugin = entry / "plugin"
    _remove(plugin)
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": name}))
    # git archive writes a tar to stdout: bytes, which gitops._run would decode as text.
    archive = subprocess.run(
        ["git", "--git-dir", str(entry / "source.git"), "archive", "--format=tar", commit,
         _SKILLS],
        capture_output=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
    )
    if archive.returncode != 0:
        raise GitError(_redact(f"git archive {commit} failed: {archive.stderr.decode().strip()}"))
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(plugin, filter="data")
    return plugin
