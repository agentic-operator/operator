"""A turn's report is cut to what its conversation can hold, and no more than that.

The failure this file exists to prevent: a turn whose work is done and pushed, and whose report is
lost over the length of one part of it -- the titles of a branch it merged, an exception's text.
"""


from __future__ import annotations

from agentic_operator.common import text
from agentic_operator.models.crd import PlanStep, TurnReport


def _long() -> TurnReport:
    return TurnReport(
        turn=3, outcome="reported-done", comment="c" * 7000, detail="d" * 5000,
        reasons=["r" * 2000, "short"], commits=[f"{i}: {'t' * 300}" for i in range(60)],
        plan=[PlanStep(role="engineer", level=1, order=1, objective="o" * 2000)])


def test_what_a_turn_says_is_cut_and_its_plan_is_not():
    """A plan's bounds are its contract's, and a person approves every word of it."""
    cut = text.fitted(_long())
    assert cut.comment is not None and cut.comment.startswith("c" * 6000)
    assert cut.comment.endswith("(truncated)")
    assert cut.detail == "d" * 3997 + "..."
    assert cut.reasons == ["r" * 997 + "...", "short"]
    assert cut.plan == _long().plan


def test_the_newest_commits_are_the_ones_kept():
    """A report names them oldest first."""
    kept = text.fitted(_long()).commits
    assert [title.split(":")[0] for title in kept] == [str(i) for i in range(10, 60)]
    assert {len(title) for title in kept} == {200}


def test_cutting_a_cut_report_changes_nothing():
    """The runner cuts what it sends, and the broker cuts what it writes."""
    cut = text.fitted(_long())
    assert text.fitted(cut) == cut


def test_a_report_within_its_bounds_is_left_as_it_is():
    """An unset text stays unset: a comment of "" would read as one the turn wrote."""
    for report in (TurnReport(turn=1, outcome="questions-asked"),
                   TurnReport(turn=1, outcome="reported-done", comment="c" * 6000,
                              detail="d" * 4000, reasons=["r" * 1000], commits=["t" * 200] * 50)):
        assert text.fitted(report) == report
