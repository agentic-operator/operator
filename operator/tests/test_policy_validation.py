"""The validator's checks (README.md#validation), asked of a real OPA.

The default flow passes, and each check fails a flow broken in exactly the way it exists to
catch. Every broken flow is the default flow with one thing changed: the smallest realistic
mistake, not a toy flow that might fail for some other reason.

Here rather than in Rego: `opa test` traces every evaluation, and the validator's search
through every state a conversation can reach turns a one-second check into minutes there.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterator
from typing import Any

import pytest
import yaml

from agentic_operator.policy.opa import Opa
from conftest import POLICY, put_flow

DEFAULT: dict[str, Any] = yaml.safe_load((POLICY / "default-flow.yaml").read_text())

Check = Callable[[Any], list[dict[str, Any]]]


@pytest.fixture
def check(opa_url: str) -> Iterator[Check]:
    """Validate a flow: put it in OPA and ask. The default flow goes back afterwards."""
    opa = Opa(opa_url, timeout=60)

    def _check(flow: Any) -> list[dict[str, Any]]:
        put_flow(opa_url, flow)
        return opa.errors()

    yield _check
    put_flow(opa_url, DEFAULT)


def codes(errors: list[dict[str, Any]]) -> set[str]:
    return {e["code"] for e in errors}


def says(errors: list[dict[str, Any]]) -> str:
    return "\n".join(e["message"] for e in errors)


def changed(name: str, patch: dict[str, Any] | None = None, drop: tuple[str, ...] = ()) -> Any:
    """The default flow with one transition changed."""
    flow = copy.deepcopy(DEFAULT)
    [rule] = [t for t in flow["transitions"] if t["name"] == name]
    rule.update(patch or {})
    for field in drop:
        del rule[field]
    return flow


def plus(*transitions: dict[str, Any]) -> Any:
    flow = copy.deepcopy(DEFAULT)
    flow["transitions"].extend(transitions)
    return flow


def ignoring(flow: Any, name: str, *, add: str | None = None, remove: str | None = None) -> Any:
    """``flow`` with the ignore rule ``name`` covering one more state, or one fewer."""
    flow = copy.deepcopy(flow)
    [rule] = [r for r in flow["ignore"] if r["name"] == name]
    states = rule["in"] if isinstance(rule["in"], list) else [rule["in"]]
    rule["in"] = [s for s in states if s != remove] + ([add] if add else [])
    return flow


# --- the default flow ----------------------------------------------------------------------


def test_the_default_flow_is_valid_under_every_setting(check: Check):
    """Every combination of approval and advance is tried, including automatic advance -- a
    cycle of moves nobody causes, which passes because it moves forward through a plan."""
    assert check(DEFAULT) == []


# --- the shape of the flow -----------------------------------------------------------------


@pytest.mark.parametrize("flow", ["transitions", {}, {"transitions": []}])
def test_a_flow_that_is_not_a_flow(check: Check, flow: Any):
    assert codes(check(flow)) == {"flow-shape"}


def test_a_field_the_flow_does_not_have(check: Check):
    assert "unknown-field" in codes(check({**DEFAULT, "transition": []}))


def test_ignore_that_is_not_a_list(check: Check):
    errors = check({**DEFAULT, "ignore": "stopped"})
    assert "flow-shape" in codes(errors)
    assert "ignore must be a list" in says(errors)


def test_a_misspelt_requirement_is_an_error_not_a_rule_anyone_may_cause(check: Check):
    errors = check(changed("revise-plan", {"requries": "member"}, drop=("requires",)))
    assert "unknown-field" in codes(errors)
    assert '"requries"' in says(errors)


def test_a_rule_that_is_not_a_mapping(check: Check):
    assert "rule-shape" in codes(check(plus("start")))  # type: ignore[arg-type]


def test_a_name_that_is_not_lower_case_words(check: Check):
    assert "bad-name" in codes(check(changed("revise-plan", {"name": "Revise Plan"})))


def test_two_rules_with_one_name(check: Check):
    assert "duplicate-name" in codes(check(changed("revise-plan", {"name": "start-plan"})))


def test_a_rule_without_states(check: Check):
    assert "missing-field" in codes(check(changed("revise-plan", drop=("from",))))


def test_an_unknown_state(check: Check):
    errors = check(changed("revise-plan", {"from": "plan-propsed"}))
    assert "unknown-state" in codes(errors)
    assert '"plan-propsed" is not a state' in says(errors)


def test_a_rule_without_events(check: Check):
    assert "missing-field" in codes(check(changed("revise-plan", drop=("event",))))


def test_an_unknown_event(check: Check):
    errors = check(changed("revise-plan", {"event": ["commnted"]}))
    assert "unknown-event" in codes(errors)
    assert '"commnted" is not an event' in says(errors)


def test_a_transition_answering_events_of_different_kinds(check: Check):
    flow = changed("step-finished", {"event": ["reported-done", "commented"]})
    assert "mixed-events" in codes(check(flow))


def test_an_ignore_rule_may_mix_kinds_of_event(check: Check):
    """It runs nothing and rests on nobody, so the kind does not matter -- the default flow's
    `stopped` ignores comments and turn-ended alike."""
    assert "mixed-events" not in codes(check(DEFAULT))


def test_an_event_where_it_cannot_occur(check: Check):
    flow = changed("step-finished", {"event": ["reported-done", "plan-written"]})
    assert "impossible-event" in codes(check(flow))


def test_when_that_is_not_a_mapping(check: Check):
    assert "bad-when" in codes(check(changed("revise-plan", {"when": "approval"})))


def test_an_unknown_fact(check: Check):
    assert "unknown-fact" in codes(check(changed("revise-plan", {"when": {"gate": "required"}})))


@pytest.mark.parametrize("value", ["on", True])
def test_a_value_a_fact_cannot_take(check: Check, value: Any):
    """True is what YAML 1.1 makes of `on`; it is not a value of approval either."""
    flow = changed("revise-plan", {"when": {"approval": value}})
    assert "unknown-value" in codes(check(flow))


def test_a_transition_going_nowhere(check: Check):
    assert "missing-field" in codes(check(changed("revise-plan", drop=("to",))))


def test_a_transition_to_an_unknown_state(check: Check):
    assert "unknown-state" in codes(check(changed("approve-plan", {"to": "plan-aproved"})))


def test_nothing_moves_to_new(check: Check):
    assert "bad-target" in codes(check(changed("turn-broke", {"to": "new"})))


def test_an_unknown_run(check: Check):
    assert "unknown-run" in codes(check(changed("start-plan", {"run": "step"})))


def test_a_running_state_without_what_runs_there(check: Check):
    assert "missing-run" in codes(check(changed("start-plan", drop=("run",))))


def test_a_run_that_starts_somewhere_else(check: Check):
    assert "misplaced-run" in codes(check(changed("start-plan", {"run": "planner"})))


def test_a_turn_outcome_cannot_start_the_next_turn(check: Check):
    flow = changed("step-finished", {
        "to": "step-running", "run": "next-step", "as": "plan-approver", "requires": "member",
    })
    assert "misplaced-run" in codes(check(flow))


def test_a_persons_act_while_a_turn_runs_can_only_be_ignored(check: Check):
    stop = {
        "name": "stop-the-work", "from": "step-running", "event": "commented",
        "requires": "owner", "as": "actor", "to": "failed",
    }
    flow = ignoring(plus(stop), "turn-in-progress", remove="step-running")
    assert "misplaced-move" in codes(check(flow))


@pytest.mark.parametrize("event", ["runner-lost", "thread-edited"])
def test_ignoring_a_turns_end_where_a_turn_runs(check: Check, event: str):
    """The conversation would stay running with nothing running, and nothing a person does
    may move it from there. Answered, so coverage alone could not see it: the operator used
    to refuse such a table at runtime; a flow is refused before it decides anything."""
    flow = copy.deepcopy(DEFAULT)
    for rule in flow["transitions"]:
        if event in rule["event"] and "step-running" in rule["from"]:
            rule["from"] = [s for s in rule["from"] if s != "step-running"]
    flow["ignore"].append({"name": "shrug", "in": "step-running", "event": event})
    errors = check(flow)
    assert "ignored-turn-end" in codes(errors), says(errors)
    assert f"shrug ignores {event} in step-running" in says(errors)


def test_a_persons_act_without_a_requirement(check: Check):
    assert "missing-requirement" in codes(check(changed("revise-plan", drop=("requires",))))


def test_a_requirement_that_never_applies(check: Check):
    flow = changed("plan-written", {"requires": "member", "as": "labeller"})
    assert "idle-requirement" in codes(check(flow))


def test_an_unknown_person_to_rest_on(check: Check):
    assert "unknown-as" in codes(check(changed("revise-plan", {"as": "approver"})))


def test_an_unknown_role(check: Check):
    assert "unknown-role" in codes(check(changed("revise-plan", {"requires": "admin"})))


def test_the_actor_of_an_event_nobody_caused(check: Check):
    assert "misplaced-as" in codes(check(changed("advance-plan", {"as": "actor"})))


def test_a_requirement_below_the_floor(check: Check):
    assert "below-floor" in codes(check(changed("revise-plan", {"requires": "none"})))


def test_an_approval_below_the_floor(check: Check):
    assert "below-floor" in codes(check(changed("approve-plan", {"requires": "member"})))


def test_approves_that_is_not_true_or_false(check: Check):
    assert "bad-approves" in codes(check(changed("approve-plan", {"approves": "yes"})))


def test_approving_on_anything_but_the_approval_command(check: Check):
    """From plan-proposed, where a plan does wait for approval: only the events are wrong."""
    flow = changed("approve-plan", {"event": ["approval-command", "commented"]})
    errors = check(flow)
    assert "misplaced-approves" in codes(errors)
    assert ("approve-plan approves a plan, so it answers approval-command and nothing else"
            in says(errors))


def test_shape_comes_first(check: Check):
    """A misspelt state must not also show up as every event it fails to answer."""
    errors = check(changed("revise-plan", {"from": "plan-propsed"}))
    assert "unanswered" not in codes(errors)


# --- coverage --------------------------------------------------------------------------------


def test_an_event_nothing_answers(check: Check):
    flow = copy.deepcopy(DEFAULT)
    flow["ignore"] = [r for r in flow["ignore"] if r["name"] != "await-comment"]
    errors = check(flow)
    assert "unanswered" in codes(errors)
    assert "in step-done (approval required, advance onComment" in says(errors)


def test_an_event_two_rules_answer(check: Check):
    flow = ignoring(DEFAULT, "nothing-moves-by-itself", add="step-done")
    assert "ambiguous" in codes(check(flow))


def test_a_rule_that_can_never_apply(check: Check):
    flow = changed("approve-plan", {"when": {"approval": "not-required", "advance": "onComment"}})
    assert "never-applies" in codes(check(flow))


def test_a_rule_on_a_state_the_flow_never_reaches(check: Check):
    """Nothing approves without starting, so plan-approved is never reached."""
    flow = changed("approve-and-start-plan", drop=("when",))
    flow["transitions"] = [t for t in flow["transitions"] if t["name"] != "approve-plan"]
    errors = check(flow)
    assert "unreached-state" in codes(errors)
    assert "start-approved-plan lists plan-approved, which this flow never reaches" in says(errors)


# --- targets ---------------------------------------------------------------------------------


@pytest.mark.parametrize("flow, message", [
    (changed("standing-plan-kept", {"to": "no-plan"}),
     "standing-plan-kept moves to no-plan while a plan stands"),
    (changed("finished-plan-kept", {"to": "plan-proposed"}),
     "finished-plan-kept moves to plan-proposed while the plan is complete"),
    (changed("start-plan", {"to": "plan-approved"}, drop=("run",)),
     "start-plan moves to plan-approved without an approved plan"),
    (changed("nothing-planned-yet", {"to": "step-unfinished"}),
     "nothing-planned-yet moves to step-unfinished before any step has run"),
    (changed("last-step-finished", {"to": "step-done"}),
     "last-step-finished moves to step-done where no step follows"),
    (changed("step-finished", {"to": "plan-complete"}),
     "step-finished moves to plan-complete while a step remains"),
    (changed("plan-written", {"to": "plan-complete"}),
     "plan-written moves to plan-complete before any step has run"),
    (changed("replan-from-thread", {"to": "step-running", "run": "first-step"}),
     "replan-from-thread starts the first step where no plan stands"),
    (changed("start-approved-plan", {"run": "next-step"}),
     "start-approved-plan runs next-step before any step has run"),
    (changed("resume-step", {"run": "next-step"}),
     "resume-step starts the next step where none follows"),
], ids=["no-plan", "plan-proposed", "plan-approved", "step-state", "step-done", "complete-early",
        "complete-unstarted", "first-step", "next-step-unstarted", "next-step-none"])
def test_a_move_that_cannot_hold_where_it_lands(check: Check, flow: Any, message: str):
    errors = check(flow)
    assert "bad-target" in codes(errors)
    assert message in says(errors)


def test_resting_on_an_approver_nobody_is(check: Check):
    errors = check(changed("advance-plan", {"as": "plan-approver"}))
    assert "absent-person" in codes(errors)


def test_approving_where_nothing_waits_for_approval(check: Check):
    flow = changed("start-approved-plan", {
        "event": "approval-command", "approves": True, "requires": "approver",
    })
    assert "start-approved-plan approves where no plan waits for approval" in says(check(flow))


def test_starting_a_plan_nobody_approved_where_approval_is_required(check: Check):
    flow = changed("revise-plan", {"to": "step-running", "run": "first-step"})
    errors = check(flow)
    assert "below-floor" in codes(errors)
    assert ("revise-plan starts a plan nobody approved, though the workspace requires approval"
            in says(errors))


# --- loops -----------------------------------------------------------------------------------


def test_resuming_a_blocked_step_by_itself_is_a_loop(check: Check):
    again = {
        "name": "resume-by-itself", "from": "step-unfinished", "event": "turn-ended",
        "requires": "member", "as": "labeller", "to": "step-running", "run": "same-step",
    }
    flow = ignoring(plus(again), "nothing-moves-by-itself", remove="step-unfinished")
    errors = check(flow)
    assert "loop" in codes(errors)
    assert "resume-by-itself" in says(errors)


def test_planning_and_starting_over_by_itself_is_a_loop(check: Check):
    """Each lap starts a new plan, so nothing bounds it -- unlike advancing through one plan."""
    replan = {
        "name": "replan-by-itself", "from": "plan-complete", "event": "turn-ended",
        "requires": "member", "as": "labeller", "to": "planning", "run": "planner",
    }
    start = {
        "name": "start-by-itself", "from": "plan-proposed", "event": "turn-ended",
        "when": {"approval": "not-required"},
        "requires": "member", "as": "labeller", "to": "step-running", "run": "first-step",
    }
    flow = plus(replan, start)
    flow = ignoring(flow, "nothing-moves-by-itself", remove="plan-complete")
    flow = ignoring(flow, "nothing-moves-by-itself", remove="plan-proposed")
    flow["ignore"].append({
        "name": "hold-the-plan", "in": "plan-proposed", "event": "turn-ended",
        "when": {"approval": "required"},
    })
    errors = check(flow)
    assert "loop" in codes(errors)
    assert "starts the work over" in says(errors)
