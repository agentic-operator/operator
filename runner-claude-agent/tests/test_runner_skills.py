"""A turn installs its workspace's skills before the agent, or its agent does not run.

These drive the real ``run_turn`` (``_turn``, tests/test_step_report.py) against real git
remotes (``seed``, tests/test_skills.py): the seam from the AgentSkills in the turn's input,
through the volume, to the options the SDK receives and to what the conversation and the issue
are told.
"""


from __future__ import annotations


def test_a_skill_that_could_not_be_installed_is_not_said_to_be_unfetched():
    """Fetched fine and refused on extraction: "could not be fetched" would send the reader to
    check a repository that works."""
    from agentic_operator.runner import messages

    said = messages.skill_unavailable("superpowers", "unusable", "https://r", "v1", "escape")
    assert "could not be installed" in said and "fetched" not in said
