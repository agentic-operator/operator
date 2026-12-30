import jinja2
import pytest

from agentic_operator.runner.prompts import render_prompt


class _WorkItem:
    title = "Fix login bug"
    description = "Users cannot log in."


def test_render_with_workitem_and_persona():
    out = render_prompt(
        '{{ Persona }}\nIssue "{{ WorkItem.title }}": {{ WorkItem.description }}',
        Persona="You are a senior engineer.",
        WorkItem=_WorkItem(),
    )
    assert "senior engineer" in out
    assert "Fix login bug" in out
    assert "cannot log in" in out


def test_missing_variable_raises():
    with pytest.raises(jinja2.UndefinedError):
        render_prompt("{{ Missing }}")


def test_sandbox_blocks_dunder_access():
    with pytest.raises(jinja2.exceptions.SecurityError):
        render_prompt("{{ WorkItem.__class__ }}", WorkItem=object())
