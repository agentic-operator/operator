"""The copied option list, and what it catches.

A hardcoded mirror of someone else's API is normally how a check rots. The first test is what
stops that: it compares the list against the SDK actually installed, so bumping
claude-agent-sdk without regenerating fails here rather than silently rejecting a valid option
or accepting one that no longer exists.
"""


from __future__ import annotations

from agentic_operator.operator import agent_options as ao


def test_the_copied_list_matches_the_sdk_actually_installed():
    """The operator image has no SDK to read this from, so it is copied -- and verified here.

    On failure, regenerate KNOWN with the command in the module docstring.
    """
    import dataclasses

    from claude_agent_sdk import ClaudeAgentOptions

    actual = {f.name for f in dataclasses.fields(ClaudeAgentOptions)}
    assert ao.KNOWN == actual, (
        f"agent_options.KNOWN has drifted from claude-agent-sdk: "
        f"missing {sorted(actual - ao.KNOWN)}, stale {sorted(ao.KNOWN - actual)}"
    )


def test_every_classified_option_is_one_the_sdk_has():
    """A typo in our own tables would silently classify nothing."""
    for name, group in (
        ("OVERRIDDEN", ao.OVERRIDDEN), ("CALLABLE_ONLY", ao.CALLABLE_ONLY),
        ("SESSION_MANAGED", ao.SESSION_MANAGED),
    ):
        assert group <= ao.KNOWN, f"{name} names options the SDK does not have: {group - ao.KNOWN}"


def test_a_typo_is_reported_with_what_it_probably_meant():
    """This is the whole point: the SDK's own message is good and nobody ever sees it."""
    found = ao.problems({"efort": "low"})
    assert len(found) == 1
    assert "efort" in found[0] and "effort" in found[0]
    assert ao.fatal({"efort": "low"}), "an unknown key stops the turn before the agent starts"


def test_a_valid_option_is_not_flagged():
    assert ao.problems({"effort": "low", "permission_mode": "bypassPermissions"}) == []
    assert not ao.fatal({"effort": "low"})


def test_an_overridden_option_is_reported_but_does_not_stop_the_turn():
    """It runs correctly; the consumer just configured something that does nothing."""
    found = ao.problems({"model": "claude-opus-5"})
    assert found and "ignored" in found[0]
    assert not ao.fatal({"model": "claude-opus-5"})


def test_a_callable_option_from_yaml_is_fatal_not_merely_ignored():
    """The SDK takes the string and fails when it tries to call it."""
    assert ao.fatal({"hooks": "my_hook"})


def test_session_options_are_reported_as_not_resuming_anything():
    """Whatever the SDK adds beside them: 0.2.205 brought resume_session_at and
    resume_drops_turn."""
    for name in (n for n in ao.KNOWN if n.startswith(("resume", "session_"))):
        found = ao.problems({name: "abc"})
        assert found and "PVC" in found[0], name


def test_the_fatal_problems_are_listed_before_the_merely_ineffective():
    """The first line is what a reader acts on."""
    found = ao.problems({"model": "x", "efort": "low"})
    assert "efort" in found[0] and "model" in found[1]
