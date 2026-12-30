"""A proposed plan is shown whole.

The runner bounded a planning turn's comment at 6000 characters with the plan inside it, so a
long plan was cut -- ``... (truncated)`` -- while the conversation kept every step, and a ``/go``
approved steps nobody was shown. The operator now draws the plan from the report's ``plan``,
outside the bound on the agent's text, as it draws the plan that still stands.

Through the operator's real handlers, in the world of tests/world.py, and the runner's real
``run_turn``.
"""


from __future__ import annotations

from typing import Any

import pytest

from world import World, build


def _long_plan(n: int = 10) -> list[dict[str, Any]]:
    """``n`` steps, each objective as long as a plan allows, ending in a mark of its own."""
    return [{"role": "engineer", "level": 1, "order": i + 1, "state": "pending",
             "objective": "o" * 1990 + f" END-{i + 1:02d}"} for i in range(n)]


def _planning(monkeypatch: Any, engine: Any) -> World:
    w = build(monkeypatch, engine)
    w.created()
    assert w.input().role == "lead"
    return w


def test_the_runner_reports_the_plan_and_leaves_it_out_of_its_text(monkeypatch, engine):
    """Said once: the report's plan carries it to the operator, which draws it; in the runner's
    text too, it would show twice, and be cut with the text."""
    from test_step_report import run_given

    w = _planning(monkeypatch, engine)
    steps = [{"role": "engineer", "level": 1, "objective": s["objective"]}
             for s in _long_plan(3)]
    seen = run_given(monkeypatch, w.document(), {"summary": "Short.", "steps": steps})
    assert "**Plan**" not in seen["comment"] and "END-01" not in seen["comment"]
    reported = seen["written"]["lastTurn"]["plan"]
    assert [s["objective"][-6:] for s in reported] == ["END-01", "END-02", "END-03"]


MARKER = "agentic-operator role=lead level=1 turn=1"


@pytest.mark.parametrize("summary, texts", [(" ", ()), (MARKER, ()), (" ", (MARKER,))],
                         ids=["blank", "marker-only", "blank-over-marker-only-text"])
def test_a_plan_whose_summary_says_nothing_still_has_a_comment(monkeypatch, engine, summary,
                                                               texts):
    """A summary blank, or only a marker-shaped line that goes -- or blank over text that is --
    left the runner's text empty, and an empty comment is never posted: the plan was shown
    nowhere while /go approved it."""
    from test_step_report import run_given

    w = _planning(monkeypatch, engine)
    seen = run_given(monkeypatch, w.document(), {"summary": summary, "steps": [
        {"role": "engineer", "level": 1, "objective": "step 1"}]}, texts=texts)
    assert seen["comment"], "the turn's text is empty"
    assert seen["written"]["lastTurn"]["plan"]
