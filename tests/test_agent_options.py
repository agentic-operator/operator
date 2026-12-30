"""The copied option list, and what it catches.

A hardcoded mirror of someone else's API is normally how a check rots. The first test is what
stops that: it compares the list against the SDK actually installed, so bumping
claude-agent-sdk without regenerating fails here rather than silently rejecting a valid option
or accepting one that no longer exists.
"""


from __future__ import annotations

from agentic_operator.operator import agent_options as ao


def test_overridden_is_exactly_what_the_runner_overwrites():
    """The list says which options a role cannot set. It drifted once: since v0.8.0 every turn
    forces output_format, the list still said planning turns only, and a role's own value was
    dropped without a word. So it is checked against what the runner actually builds."""
    from agentic_operator.models.crd import AgentRoleSpec
    from agentic_operator.runner import main as runner
    from agentic_operator.runner.report import StepReport

    mine = {name: f"role's own {name}" for name in ao.KNOWN}
    role = AgentRoleSpec(display_name="E", discipline="e", system_prompt_template="x",
                         agent_options=mine)
    built = runner._ask_for(
        runner._agent_kwargs(role, "prompt", "model", "/work", 30, False),
        StepReport.model_json_schema(),
    )
    assert {name for name in ao.KNOWN if built.get(name) != mine[name]} == ao.OVERRIDDEN
