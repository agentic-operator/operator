"""Skill repositories for the runner's tests: a bare repository with tagged skills, and the
install the runner does, fetched from it. Its own module so that the seams at the top level take
the same ones (tests/test_runner_skills.py)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from agentic_operator.runner import skills
from agentic_operator.runner.gitops import Remote
from agentic_operator.runner.skills import (
    Installed,
    Source,
)


def install(wanted: list[Source], root: Path) -> list[Installed]:
    """As the runner installs, each tag fetched from the AgentSkill's repository itself -- what
    the broker forwards the runner's fetch to (tests/test_broker.py has the broker between)."""
    return skills.install(wanted, root, fetch_from=lambda source: Remote(source.repository))


SKILL = "---\nname: brainstorming\ndescription: d\n---\none\n"


SKILL_MD = "skills/brainstorming/SKILL.md"


def _git(*args: str, cwd: Path | None = None) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=seed", "-c", "user.email=seed@example.com", *args],
        cwd=cwd, check=True, capture_output=True, text=True,
    )
    return out.stdout.strip()


def seed(tmp_path: Path, tags: dict[str, dict[str, str]], name: str = "remote",
         annotated: bool = False) -> Path:
    """A bare repository ``tmp_path/<name>.git`` with one commit per tag, in order, each
    holding exactly ``files`` (path -> text). Its branch ``main`` is the last commit."""
    remote = tmp_path / f"{name}.git"
    work = tmp_path / f"{name}-work"
    _git("init", "-q", "--bare", str(remote))
    _git("init", "-q", str(work))
    for tag, files in tags.items():
        for old in work.iterdir():
            if old.name != ".git":
                shutil.rmtree(old) if old.is_dir() else old.unlink()
        for path, text in files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text)
        _git("add", "-A", cwd=work)
        _git("commit", "-q", "--allow-empty", "-m", tag, cwd=work)
        _git("tag", *(["-a", "-m", tag] if annotated else []), tag, cwd=work)
    _git("push", "-q", str(remote), "HEAD:refs/heads/main", "--tags", cwd=work)
    return remote


def _commit(remote: Path, tag: str) -> str:
    return _git("--git-dir", str(remote), "rev-parse", f"{tag}^{{commit}}")
