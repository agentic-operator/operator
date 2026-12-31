"""The gate, the plan ingest, and what a staffed role is told.

The failure this file exists to prevent is a work role starting before anyone decided what
the work is -- which was the behaviour until now: the operator staffed the first name in a
list and the "plan" was written after the fact.
"""

from __future__ import annotations

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.models.plan import PlanProposal
from agentic_operator.runner import main as runner
from world import build, plan, workspace

CATALOGUE = {"engineer": [1, 3], "reviewer": [2], "triage": [1]}

WS = AgentWorkspaceSpec.model_validate(
    {
        "tracker": {"gitlab": {"projectId": "1"}},
        "scm": {"gitlab": {"projectId": "1"}},
        "secrets": {},
        "triage": {"roleName": "triage"},
    }
)


# --- the gate --------------------------------------------------------------------------------


def test_a_workspace_with_no_triage_role_says_so_rather_than_guessing(
    monkeypatch, engine, caplog
):
    """Staffing 'whatever role exists' would spend money on work nobody scoped.

    The policy says to plan; carrying that out needs a planner, and with none configured the
    turn is not started -- and the decision log must say so, not that it moved.
    """
    ws = workspace()
    ws["triage"] = {}
    w = build(monkeypatch, engine, ws=ws)
    with caplog.at_level("INFO"):
        w.created()
    [line] = [r for r in caplog.records if r.getMessage().startswith("decision")]
    assert line.__dict__["context"]["outcome"] == "not-started", "the log claimed it moved"
    assert "triage.roleName" in line.__dict__["context"]["reason"]
    assert not w.jobs and w.state is None
    [said] = w.said
    assert "No turn started" in said and "triage.roleName" in said, "the issue must say why"


# --- ingesting what the model returned -------------------------------------------------------


def _read(obj):
    return runner._read_plan(obj, catalogue=CATALOGUE, triage_role="triage")


def test_a_usable_plan_is_accepted():
    plan, reasons = _read(
        {"summary": "s", "complexity": 2,
         "steps": [{"role": "engineer", "level": 3, "objective": "build it"}]}
    )
    assert reasons == [] and plan is not None and plan.is_proposed


def test_questions_instead_of_a_plan_are_not_a_failure():
    """Triage still clarifying is the normal first turn, not a malformed response."""
    plan, reasons = _read({"summary": "which auth backend does this use?", "steps": []})
    assert reasons == [] and plan is not None and not plan.is_proposed


def test_a_plan_told_without_its_steps_is_refused_for_them():
    """Taken, it read as questions: the issue showed a plan in words, and none stood (#94). An
    empty list is an answer the planner gave; no list is a field it forgot."""
    plan, reasons = _read({"summary": "Two steps: build it, then have it reviewed."})
    assert plan is None and [r.split(":")[0] for r in reasons] == ["steps"], reasons


def test_a_plan_naming_a_role_that_does_not_exist_is_refused():
    _, reasons = _read({"summary": "s", "steps": [{"role": "ghost", "level": 1, "objective": "x"}]})
    assert any("ghost" in r for r in reasons)


def test_a_plan_staffing_a_level_the_role_does_not_offer_is_refused():
    _, reasons = _read(
        {"summary": "s", "steps": [{"role": "reviewer", "level": 3, "objective": "x"}]}
    )
    assert any("level 3" in r for r in reasons)


def test_triage_may_not_staff_itself():
    """Otherwise the plan is never empty, and the conversation plans forever."""
    _, reasons = _read(
        {"summary": "s", "steps": [{"role": "triage", "level": 1, "objective": "x"}]}
    )
    assert any("itself" in r for r in reasons)


def test_a_model_that_returned_nothing_is_reported_not_ignored():
    plan, reasons = _read(None)
    assert plan is None and reasons


def test_the_refusal_reasons_are_readable_by_the_model_that_must_fix_them():
    """They are posted to the issue for the next triage turn. Codes would not help it."""
    _, reasons = _read({"summary": "s", "steps": [{"role": "ghost", "level": 9, "objective": "x"}]})
    assert reasons and all(len(r) > 20 and " " in r for r in reasons)


# --- what the staffed role is told ------------------------------------------------------------


def _item():
    return runner.WorkItem(provider="gitlab", id="7", project_id="1", title="T", description="D")


def _steps(*objectives: tuple[str, str, str]) -> list[dict]:
    return [{"role": role, "level": 1, "order": i + 1, "state": state, "objective": objective}
            for i, (role, state, objective) in enumerate(objectives)]


def test_a_staffed_role_is_told_which_part_of_the_issue_is_its_own(monkeypatch, engine):
    """The whole path: the objective triage wrote into status reaches THIS step's prompt,
    through the input the operator writes and the runner reads.

    Without it every step reads the issue and redoes the previous step's work, and nothing
    about the prompt looks wrong.
    """
    from test_step_report import run_given

    # Steps one and three share role AND level, so only the position tells them apart: a
    # lookup by role and level hands the third step the first step's objective.
    w = build(monkeypatch, engine, status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 4, "plan": _steps(
            ("engineer", "done", "add the rate-limit middleware"),
            ("reviewer", "done", "review the middleware"),
            ("engineer", "pending", "fix what review found"))})
    w.says("next")
    prompt = run_given(monkeypatch, w.document(), {"outcome": "done", "summary": "x"})["prompt"]
    assert "fix what review found" in prompt
    assert "rate-limit" not in prompt, "the step was found by role and level, not by position"
    assert "review the middleware" not in prompt, "a role was given another role's objective"


def test_the_planner_gets_no_objective_because_it_is_not_in_its_own_plan(monkeypatch, engine):
    from test_step_report import run_given

    w = build(monkeypatch, engine, status={
        "state": "plan-complete", "phase": "AwaitingHuman", "turn": 2,
        "plan": _steps(("engineer", "done", "build it"))})
    w.says("one more thing")
    assert w.input().objective is None
    prompt = run_given(monkeypatch, w.document(), {"summary": "s", "steps": []})["prompt"]
    assert "Your part of this" not in prompt


def test_the_objective_is_framed_as_scope_not_as_new_permission():
    """It is model-written text entering another agent's prompt."""
    prompt = runner._build_user_prompt(_item(), [], objective="do the thing")
    assert "does not widen what you are permitted to do" in prompt


def test_a_turn_with_no_objective_reads_as_it_always_did():
    assert "Your part of this" not in runner._build_user_prompt(_item(), [])


# --- what a planning turn records --------------------------------------------------------------


def _planned(monkeypatch, engine, outcome, **report):
    """The status once a planning turn reported ``outcome`` and the operator decided."""
    w = build(monkeypatch, engine, status={"state": "planning", "phase": "Running", "turn": 1})
    w.running("conv-lead-l1-t1")
    w.turn_ends(outcome, **report)
    return w.status


def test_a_planning_turn_records_the_plan_and_not_itself(monkeypatch, engine):
    """If triage appended its own step the plan would never be empty again, and every later
    turn would route back to triage instead of to the work."""
    status = _planned(monkeypatch, engine, "plan-written", plan=plan("pending"), complexity=2)
    assert [s.role for s in status.plan] == ["engineer"]
    assert status.plan[0].state == "pending"
    assert status.complexity == 2


def test_a_rejected_plan_leaves_the_conversation_unplanned(monkeypatch, engine):
    """So the next turn goes to triage again rather than staffing a plan nobody accepted."""
    status = _planned(monkeypatch, engine, "plan-rejected", reasons=["no role x"])
    assert status.plan == [] and status.state == "no-plan"
    assert status.waiting_for.reason == "PlanRejected"


def test_a_planner_asking_a_question_is_not_reported_as_a_failure(monkeypatch, engine):
    """Returning no steps is the DESIGNED way to say "this issue is not clear enough to plan".

    A planner searched the repo, found the issue's premise was false, correctly returned no
    steps -- and the status said PlanRejected, sending the reader hunting for a misconfigured
    role or an invalid level before they read the thread and found that nothing had failed.
    """
    status = _planned(monkeypatch, engine, "questions-asked")
    assert status.plan == []
    assert status.waiting_for.reason == "AwaitingClarification"


def test_the_two_no_plan_outcomes_are_never_the_same_reason(monkeypatch, engine):
    """They call for opposite responses: answer the question, or fix the configuration."""
    asking = _planned(monkeypatch, engine, "questions-asked").waiting_for.reason
    refused = _planned(monkeypatch, engine, "plan-rejected").waiting_for.reason
    assert asking != refused


def test_a_proposed_plan_says_so_where_a_human_reads_it(monkeypatch, engine):
    status = _planned(monkeypatch, engine, "plan-written", plan=plan("pending"))
    assert status.waiting_for.reason == "PlanProposed"


# --- what triage is told ----------------------------------------------------------------------


def test_triage_is_given_every_role_and_what_each_says_about_itself(monkeypatch, engine):
    """The operator lists the namespace's roles into the planner's input; the runner renders
    them as ``{{ Roles }}``, without the planner itself, and checks the plan against them."""
    from test_step_report import run_given

    w = build(monkeypatch, engine)
    w.crs[("agentroles", "engineer")]["spec"].update(
        availableLevels=[1, 3], triageHints="staff me for code")
    w.crs[("agentroles", "lead")]["spec"]["systemPromptTemplate"] = (
        "{% for r in Roles %}{{ r.name }}|{{ r.triageHints }}|{{ r.availableLevels }};"
        "{% endfor %}")
    w.created()  # lead is the workspace's planner
    assert [r.name for r in w.input().roles] == ["engineer", "lead", "reviewer", "triage"]

    seen = run_given(monkeypatch, w.document(), {"summary": "s", "steps": [
        {"role": "engineer", "level": 3, "objective": "build it"}]})
    roles = seen["options"].system_prompt.split(";")
    assert "engineer|staff me for code|[1, 3]" in roles
    assert not [r for r in roles if r.startswith("lead|")], "the planner must not offer itself"
    assert seen["written"]["lastTurn"]["outcome"] == "plan-written", (
        "the plan was checked against roles the planner was never told about")


def test_the_schema_handed_to_the_provider_is_the_one_we_validate_against():
    """A hint that has drifted from the contract fails every plan for no visible reason."""
    schema = PlanProposal.model_json_schema()
    kwargs = runner._ask_for({"model": "m"}, schema)
    assert kwargs["output_format"]["schema"] is schema
    assert kwargs["model"] == "m", "asking for structure must not drop the other options"

    # and the schema really does describe what unacceptable() enforces
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"summary", "steps"}
    step = schema["$defs"]["PlanStepProposal"]
    assert set(step["required"]) == {"role", "level", "objective"}
