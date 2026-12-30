"""The plugin a turn builds is one the SDK we ship loads, under the name the docs promise.

Every other skills test checks files on a volume. This one hands them to the real SDK and its
bundled CLI, which report what they loaded before they ever call a model -- and nothing here is
reachable, so nothing is spent.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, SystemMessage

from agentic_operator.runner.skills import Source
from skill_repos import SKILL, SKILL_MD, install, seed


async def _loaded(plugin: Path, cwd: Path) -> list[str]:
    """The skills the SDK's session reports at start, with this plugin loaded."""
    options = ClaudeAgentOptions(
        plugins=[{"type": "local", "path": str(plugin)}], cwd=str(cwd), max_turns=1)
    async with ClaudeSDKClient(options=options) as client:
        await client.query("hi")
        async for message in client.receive_messages():
            if isinstance(message, SystemMessage) and message.subtype == "init":
                return list(message.data.get("skills", []))
    return []


def test_the_sdk_we_ship_loads_an_installed_skill_under_its_agentskill_name(tmp_path, monkeypatch):
    """An SDK bump that named plugin skills differently, or stopped loading a local plugin,
    would leave every agent without its skills while every other test passed."""
    remote = seed(tmp_path, {"v1": {SKILL_MD: SKILL}})
    [installed] = install([Source("superpowers", str(remote), "v1")], tmp_path / "skills")
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:9")

    assert "superpowers:brainstorming" in asyncio.run(_loaded(installed.plugin, tmp_path))
