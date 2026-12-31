"""An issue's spend is the model gateway's count.

The gateway counts every call of every turn against the issue's key, a turn that died included,
and keeps counting across a close and a reopen. The operator reads that count before it starts a
turn and after one ends: the per-issue cap, the issue's spend and each turn's comment are then
what the gateway counted -- not what a runner reported, which a dead turn never does, a
new conversation starts again from nothing, and an agent in the pod could write itself.
When the gateway cannot be read, a turn's spend is unknown -- the runner reports no figure of
its own -- and the next reading counts it.
"""

from __future__ import annotations

from typing import Any

import pytest

from agentic_operator.operator import main as op
from test_comments import KEY, _signed
from test_decisions import at
from world import APPROVER, World, build, plan, workspace


def _meter(monkeypatch: pytest.MonkeyPatch, *readings: float | None) -> list[str]:
    """The gateway's count, in USD, one reading after another; the last stays. Returns which
    conversations were read."""
    pending = list(readings)
    asked: list[str] = []

    def spent_usd(namespace: str, conversation: str) -> float | None:
        asked.append(conversation)
        return pending.pop(0) if len(pending) > 1 else pending[0]

    monkeypatch.setattr(op.gateway, "spent_usd", spent_usd)
    return asked


def _running(monkeypatch: pytest.MonkeyPatch, engine: Any, spent: float, *,
             advance: str = "onComment", **ws: Any) -> World:
    """Step 1 of 2 running, turn 2, with ``spent`` recorded on the issue so far."""
    status = at("step-running", "running", "pending", turn=2, approved=APPROVER, running=True)
    status["spend"] = {"amount": spent, "currency": "USD", "inputTokens": 0, "outputTokens": 0}
    w = build(monkeypatch, engine, status=status, advance=advance,
              ws=workspace(**ws) if ws else None)
    w.running("conv-engineer-l1-t2")
    return w


def _launched(monkeypatch: pytest.MonkeyPatch, engine: Any, spent: float | None,
              *readings: float | None, kept: float | None = None,
              budget: dict[str, Any] | None = None) -> tuple[World, list[str]]:
    """Step one done with ``spent`` recorded; a member's comment starts step two, as turn 3 --
    launched, so its input holds the role the comment is signed as (tests/test_comments.py).
    ``readings``: the gateway's, from the launch on; ``kept``: the count last kept on the
    issue's key, in USD; ``budget``: the workspace's. Returns which conversations were read."""
    status: dict[str, Any] = {"state": "step-done", "phase": "AwaitingHuman", "turn": 2,
                              "plan": plan("done", "pending")}
    if spent is not None:
        status["spend"] = {"amount": spent, "currency": "USD", "inputTokens": 0,
                           "outputTokens": 0}
    ws = _signed()
    if budget is not None:
        ws["budget"] = budget
    w = build(monkeypatch, engine, ws=ws, status=status)
    w.secrets[("marker", "key")] = KEY
    asked = _meter(monkeypatch, *readings)
    if kept is not None:
        w.keys_recorded["conv"] = kept
    w.says("next")
    assert (w.state, w.status.turn) == ("step-running", 3)
    return w, asked


def _turn_comment(w: World) -> str:
    [said] = [s for s in w.said if "_Spend this turn:" in s]
    return said


def test_a_reported_turns_spend_is_the_gateways_count(monkeypatch, engine):
    """The runner reports no amount; the gateway counted 0.10 when the turn started and
    0.12 when it ended: the turn cost 0.02, and that is what the issue is told."""
    w, asked = _launched(monkeypatch, engine, 0.10, 0.10, 0.12)
    w.turn_ends("reported-done", comment="Exposed the metrics.")
    assert w.status.spend.amount == 0.12
    assert w.status.plan[1].spend.amount == 0.02
    assert "_Spend this turn: ~0.02 USD_" in _turn_comment(w)
    assert asked and set(asked) == {"conv"}


def test_a_lost_turns_spend_is_recorded(monkeypatch, engine):
    """The runner was killed and reported nothing; the gateway counted what it spent."""
    w = _running(monkeypatch, engine, 0.10)
    _meter(monkeypatch, 0.15)
    w.job_ends(failed=True)
    assert w.state == "failed"
    assert w.status.spend.amount == 0.15
    assert w.status.plan[0].spend.amount == 0.05


def test_a_lost_turn_under_the_recorded_total_gives_its_step_nothing(monkeypatch, engine):
    """The recorded total was a runner's overstated figure; the gateway's count corrects it,
    and the dead turn's step is not given a negative amount."""
    w = _running(monkeypatch, engine, 1.68)
    _meter(monkeypatch, 0.06)
    w.job_ends(failed=True)
    assert w.status.spend.amount == 0.06
    assert not w.status.plan[0].spend.amount


def test_a_reopened_issue_starts_from_its_count(monkeypatch, engine):
    """A new conversation of a reopened issue records nothing yet; the gateway kept the
    issue's count, and -- reopened before the gateway dropped the closed issue's key -- still
    says it. The cap counts it, and the issue's spend starts there."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0}))
    _meter(monkeypatch, 0.46)
    w.created()
    assert w.jobs, "0.46 of a 10.00 cap leaves money: the turn starts"
    assert w.status.spend.amount == 0.46


def test_a_reopened_issue_over_its_cap_starts_nothing(monkeypatch, engine):
    """Closing and reopening an issue no longer buys its cap again."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0}))
    _meter(monkeypatch, 10.2)
    w.created()
    assert not w.jobs
    assert any("has spent 10.20 of its 10.00 USD budget" in s for s in w.said), w.said


def test_a_reopened_issue_whose_key_the_gateway_dropped_starts_from_the_count_kept(
        monkeypatch, engine):
    """As an issue is reopened in use: closing it took its key out of the gateway's file,
    and the key is listed again only as the first turn launches -- the gateway cannot say what
    the issue spent. What it last counted, kept on the key, is what the issue spent."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0}))
    w.keys_recorded["conv"] = 0.46
    _meter(monkeypatch, None)
    w.created()
    assert w.jobs, "0.46 of a 10.00 cap leaves money: the turn starts"
    assert w.status.spend.amount == 0.46


def test_a_reopened_issue_over_its_cap_starts_nothing_while_the_gateway_dropped_its_key(
        monkeypatch, engine):
    """Refused at once, as the issue says -- not started, to be refused by the gateway
    once its key is listed again, after the turn's runner waited for it."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0}))
    w.keys_recorded["conv"] = 10.2
    _meter(monkeypatch, None)
    w.created()
    assert not w.jobs
    assert any("has spent 10.20 of its 10.00 USD budget" in s for s in w.said), w.said


def test_a_reopened_issues_first_turn_is_given_only_what_it_spent(monkeypatch, engine):
    """The gateway cannot say when the turn starts, and counts 0.50 when it ends: the turn cost
    0.04 past the 0.46 kept on the key -- not the issue's whole 0.50, which its comment would
    otherwise claim."""
    w = build(monkeypatch, engine)
    w.keys_recorded["conv"] = 0.46
    _meter(monkeypatch, None, 0.50)
    w.created()
    w.turn_ends("plan-written", plan=plan("pending"), comment="Planned.")
    assert w.status.spend.amount == 0.50
    assert "_Spend this turn: ~0.04 USD_" in _turn_comment(w)


def test_the_count_kept_is_in_usd_and_converted(monkeypatch, engine):
    """Kept as the gateway counts, in USD; the issue's spend is in the workspace's currency."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "EUR", "fxRate": 2.0, "perIssueHardCap": 10.0}))
    w.keys_recorded["conv"] = 0.46
    _meter(monkeypatch, None)
    w.created()
    assert w.status.spend.amount == 0.92


def test_the_gateways_reading_comes_before_the_count_kept(monkeypatch, engine):
    """The count kept is a past reading; the gateway, when it can say, says what is so now."""
    w, _ = _launched(monkeypatch, engine, 0.30, 0.46, kept=0.30)
    assert w.status.spend.amount == 0.46


def test_the_count_kept_never_takes_the_issues_spend_below_what_its_conversation_recorded(
        monkeypatch, engine):
    """A total past the count kept on the key -- a runner's own figure, folded in by an older
    release while the gateway could not be read: unreadable again now, the total stands."""
    w, _ = _launched(monkeypatch, engine, 0.55, None, kept=0.30)
    assert w.status.spend.amount == 0.55


def test_each_reading_at_a_turns_end_is_kept_on_the_issues_key(monkeypatch, engine):
    """Kept in USD, as the gateway counts -- the fallback above reads it back."""
    w = _running(monkeypatch, engine, 0.0, budget={"currency": "EUR", "fxRate": 2.0})
    _meter(monkeypatch, 0.10)
    w.turn_ends("reported-done")
    assert w.keys_recorded == {"conv": 0.10}
    assert w.status.spend.amount == 0.20


def test_a_dead_turns_reading_is_kept_too(monkeypatch, engine):
    """What the gateway counted for a turn that never reported is the issue's too."""
    w = _running(monkeypatch, engine, 0.10)
    _meter(monkeypatch, 0.15)
    w.job_ends(failed=True)
    assert w.keys_recorded == {"conv": 0.15}


def test_an_unreadable_gateway_keeps_nothing(monkeypatch, engine):
    """No reading, no record: the one kept stays what the gateway last said."""
    w = _running(monkeypatch, engine, 0.10)
    w.keys_recorded["conv"] = 0.10
    _meter(monkeypatch, None)
    w.turn_ends("reported-done")
    assert w.keys_recorded == {"conv": 0.10}


def test_an_unreadable_gateway_leaves_a_turn_unknown_and_the_next_reading_counts_it(
        monkeypatch, engine):
    """Unreadable at the end of turn 2: what it spent is unknown, and the total stands at 0.10
    -- the runner reports no figure of its own. Readable at the end of turn 3, the total
    is the gateway's again, 0.40, and turn 3 is given what the gateway counted past what was
    recorded: turn 2's unread share with its own, since nothing can tell them apart."""
    w = _running(monkeypatch, engine, 0.10, advance="automatic")
    _meter(monkeypatch, None)
    w.turn_ends("reported-done")
    assert w.status.spend.amount == 0.10
    assert w.status.plan[1].state == "running", "the next step started"
    _meter(monkeypatch, 0.40)
    w.turn_ends("reported-done")
    assert w.status.spend.amount == 0.40
    assert w.status.plan[1].spend.amount == 0.30


def test_a_count_below_the_recorded_corrects_it_and_no_turn_costs_less_than_nothing(
        monkeypatch, engine):
    """A total recorded from a runner's own figure, by an older release, can be over the
    gateway's -- the runner's CLI priced some models wrongly. The gateway's count stands; the
    turn cost nothing more."""
    # Unreadable when the turn starts, readable when it ends.
    w, _ = _launched(monkeypatch, engine, 1.68, None, 0.06)
    w.turn_ends("reported-done", comment="Fixed it.")
    assert w.status.spend.amount == 0.06
    assert w.status.plan[1].spend.amount == 0.0
    assert "_Spend this turn: ~0.00 USD_" in _turn_comment(w)


def test_the_currency_is_converted(monkeypatch, engine):
    """The gateway counts USD; the issue's spend is in the workspace's currency (fxRate:
    units per USD)."""
    w = _running(monkeypatch, engine, 0.0,
                 budget={"currency": "EUR", "fxRate": 2.0})
    _meter(monkeypatch, 0.10)
    w.turn_ends("reported-done")
    assert w.status.spend.amount == 0.20


def test_the_turns_report_says_what_the_gateway_counted_once_posted(monkeypatch, engine):
    """status.lastTurn says what the turn spent as its comment does: the gateway's 0.02. The
    runner reports no figure -- the CLI's misprices a model it does not know, and the
    agent in its pod could write any -- so the status holds no other one at any time."""
    w, _ = _launched(monkeypatch, engine, 0.10, 0.10, 0.12)
    w.turn_ends("reported-done", comment="Exposed the metrics.")
    assert w.status.last_turn is not None
    assert w.status.last_turn.spend.amount == 0.02


def test_a_turn_the_cap_stopped_shows_the_issues_spend_against_its_cap(monkeypatch, engine):
    """The gateway counted 0.0051 against a cap of 0.002 -- one call, which crossed
    it. The comment says so in the gateway's figures, which tell spent from cap; Claude Code's
    own figure for the same call, 0.26, was fifty times over and is never said."""
    w, _ = _launched(monkeypatch, engine, 0.0, 0.0, 0.0051,
                     budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 0.002})
    w.turn_ends("budget-exhausted", comment="Read the code.\n\n**The work stopped:** the agent "
                "stopped at the per-issue budget cap with the work unfinished")
    [said] = [s for s in w.said if "Read the code." in s]
    assert ("_Spend this turn: ~0.0051 USD. This issue has spent 0.0051 of its 0.0020 USD "
            "budget._") in said, said
    assert w.status.last_turn is not None and w.status.last_turn.spend.amount == 0.0051


def test_a_turn_below_a_cent_says_what_it_spent(monkeypatch, engine):
    """0.0049 read "~0.00 USD": the same as a turn that cost nothing (#95)."""
    w, _ = _launched(monkeypatch, engine, 0.10, 0.10, 0.1049)
    w.turn_ends("reported-done", comment="Exposed the metrics.")
    assert "_Spend this turn: ~0.0049 USD_" in _turn_comment(w)


def test_only_a_turn_the_cap_stopped_shows_the_cap(monkeypatch, engine):
    """Any other turn says what it spent and nothing of the cap: a cap line under every turn
    would bury the one that matters."""
    w, _ = _launched(monkeypatch, engine, 0.0, 0.0, 0.02,
                     budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0})
    w.turn_ends("reported-done", comment="Exposed the metrics.")
    [said] = [s for s in w.said if "Exposed the metrics." in s]
    assert "_Spend this turn: ~0.02 USD_" in said
    assert "budget" not in said


def test_an_unreadable_gateway_leaves_the_turns_spend_unknown(monkeypatch, engine):
    """No count to say: the turn's spend is unknown, never a figure the runner made up or the
    0.0 of a free turn, and its comment says the gateway could not be read."""
    w, _ = _launched(monkeypatch, engine, 0.10, 0.10, None)
    w.turn_ends("reported-done", comment="Exposed the metrics.")
    assert w.status.last_turn is not None
    assert w.status.last_turn.spend.amount is None
    [said] = [s for s in w.said if "Exposed the metrics." in s]
    assert "could not be read from the model gateway" in said, said
    assert "_Spend this turn:" not in said


# --- web searches: charged on top of tokens, which the gateway cannot count ----------------


def _searched(searches: int) -> dict[str, Any]:
    """A report of ``searches`` web searches -- and, as every runner's, no amount."""
    return {"spend": {"inputTokens": 10, "outputTokens": 5, "currency": "USD",
                      "webSearches": searches}}


def test_a_turns_web_searches_are_counted_at_their_fee(monkeypatch, engine):
    """The gateway counted 0.02 for the turn's calls; the turn reports 3 web searches, which it
    cannot count, at USD 0.01 each: the turn cost 0.05, and the issue 0.15."""
    w, _ = _launched(monkeypatch, engine, 0.10, 0.10, 0.12)
    w.turn_ends("reported-done", comment="Searched.", **_searched(3))
    assert w.status.spend.amount == 0.15
    assert w.status.spend.web_searches == 3
    assert w.status.plan[1].spend.amount == 0.05
    assert "_Spend this turn: ~0.05 USD_" in _turn_comment(w)
    assert (w.keys_recorded, w.keys_searched) == ({"conv": 0.12}, {"conv": 3})


def test_a_reopened_issue_goes_on_from_its_searches(monkeypatch, engine):
    """What the gateway cannot count goes on too: the 4 searches kept on the key are the issue's --
    in its spend and its cap -- and its next turn's are added to them."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 10.0}))
    w.keys_recorded["conv"], w.keys_searched["conv"] = 0.46, 4
    _meter(monkeypatch, None, 0.50)
    w.created()
    assert w.status.spend.amount == 0.50
    assert w.status.spend.web_searches == 4
    w.turn_ends("plan-written", plan=plan("pending"), comment="Planned.", **_searched(1))
    assert w.status.spend.amount == 0.55
    assert "_Spend this turn: ~0.05 USD_" in _turn_comment(w)
    assert w.keys_searched == {"conv": 5}


def test_a_reopened_issue_whose_searches_reach_its_cap_starts_nothing(monkeypatch, engine):
    """0.95 counted and 6 searches: 1.01 of a 1.00 cap."""
    w = build(monkeypatch, engine, ws=workspace(
        budget={"currency": "USD", "fxRate": 1.0, "perIssueHardCap": 1.0}))
    w.keys_recorded["conv"], w.keys_searched["conv"] = 0.95, 6
    _meter(monkeypatch, 0.95)
    w.created()
    assert not w.jobs
    assert any("has spent 1.01 of its 1.00 USD budget" in s for s in w.said), w.said


def test_an_unreadable_gateway_counts_a_turns_searches_at_the_next_reading(monkeypatch, engine):
    """No reading at turn 2's end: what it spent is unknown, and its 2 searches are kept; the
    next reading adds every search the issue made to what the gateway counted: 0.40 and 3."""
    w = _running(monkeypatch, engine, 0.10, advance="automatic")
    _meter(monkeypatch, None)
    w.turn_ends("reported-done", **_searched(2))
    assert (w.status.spend.amount, w.status.spend.web_searches) == (0.10, 2)
    _meter(monkeypatch, 0.40)
    w.turn_ends("reported-done", **_searched(1))
    assert w.status.spend.amount == 0.43
