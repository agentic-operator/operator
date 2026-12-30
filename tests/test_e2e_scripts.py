"""The scripts the mocked model plays (e2e/mock/scripts.py), found where its requests carry them.

The mocked model never sees the issue: it sees the prompt the runner built and the CLI sent. So
every prompt here is built by the runner's own ``_build_user_prompt`` -- a script found in a
hand-written prompt would prove nothing about the one a turn sends. The failure this prevents is
the mocked model playing the wrong turn's script: a person's revision ignored, an agent's echo of
an old plan replayed, a step running the planner's script.
"""

from __future__ import annotations

import pytest

from agentic_operator.models.events import WorkItem
from agentic_operator.models.turn import ThreadComment
from agentic_operator.runner.main import _build_user_prompt
from e2e.mock import scripts

A = [{"say": "from the description"}]
B = [{"say": "from a comment"}]
C = [{"say": "from a newer comment"}]
D = [{"say": "from the objective"}]


def _prompt(description: str = "", thread: tuple[tuple[str, str], ...] = (),
            objective: str | None = None) -> str:
    item = WorkItem(provider="gitlab", id="7", project_id="1", title="S1 a plan",
                    description=description)
    said = [ThreadComment(speaker=speaker, text=text) for speaker, text in thread]
    return _build_user_prompt(item, said, objective, 0, "write", "agent/issue-7", "main")


def test_a_steps_objective_script_wins():
    prompt = _prompt(scripts.fenced(A), (("human:alice", scripts.fenced(B)),),
                     "Write the notes.\n" + scripts.fenced(D))
    assert scripts.script_for(prompt) == D


def test_the_newest_persons_script_wins_over_the_description():
    prompt = _prompt(scripts.fenced(A), (("human:alice", "Revise.\n" + scripts.fenced(B)),
                                         ("human:bob", "No, this.\n" + scripts.fenced(C))))
    assert scripts.script_for(prompt) == C


def test_an_agents_comment_never_carries_a_script():
    """A plan comment shows its steps' objectives, scripts and all: replaying one would run a
    step's script on the planner's turn."""
    prompt = _prompt(scripts.fenced(A), (("agent:lead(L1)", "The plan:\n" + scripts.fenced(B)),
                                         ("agent:lead(L1) [unsigned]", scripts.fenced(C))))
    assert scripts.script_for(prompt) == A


def test_the_description_script_is_the_fallback():
    assert scripts.script_for(_prompt(scripts.fenced(A), (("human:alice", "thanks"),))) == A


def test_a_prompt_without_a_script_has_none():
    assert scripts.script_for(_prompt("Add a /metrics endpoint.")) is None


def test_fenced_reads_back_as_written_even_holding_a_steps_script():
    """A planner's script carries each step's script in its objective: a block in a block."""
    step = "Write the notes.\n" + scripts.fenced(D)
    planner = [{"bash": "true", "cost": 0.0044},
               {"result": {"summary": "one step",
                           "steps": [{"role": "engineer", "level": 1, "objective": step}]}}]
    [block] = scripts.blocks(_prompt(scripts.fenced(planner)))
    assert (block.section, block.actions) == ("description", planner)
    assert scripts.script_for(_prompt(objective=step)) == D


@pytest.mark.parametrize("actions", [
    [{"say": "x", "bash": "y"}],          # two actions in one
    [{"sing": "x"}],                       # no such action
    [{"write": {"path": "a"}}],            # a write with no content
    [{"fetch": {"url": "https://x"}}],    # a fetch with no question
    [{"fetch": "https://x"}],              # a fetch that is not a mapping
    [{"say": "x", "cost": -1}],            # a cost below nothing
    [{"say": "x", "searches": -1}],        # searches below none
    [{"say": "x", "searches": 1.5}],       # half a search
    [{"say": "x", "searches": True}],      # a flag, not a count
    {"say": "x"},                          # not a list
], ids=["two-in-one", "unknown", "write-without-content", "fetch-without-prompt",
        "fetch-not-a-mapping", "negative-cost", "negative-searches", "fractional-searches",
        "boolean-searches", "not-a-list"])
def test_a_malformed_script_fails_loudly(actions):
    """A typo in a scenario must fail that scenario, not play as some other turn."""
    with pytest.raises(scripts.ScriptError):
        scripts.blocks(_prompt("```e2e-script\n" + _yaml(actions) + "```"))


def _yaml(value: object) -> str:
    import yaml

    return str(yaml.safe_dump(value, sort_keys=False))
