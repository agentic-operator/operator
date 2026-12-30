"""Level selection + model resolution.

Guards the bug found on the first cluster run: the operator asked for a hardcoded level "2",
the workspace only defined levels "1" and "3", and it silently fell back to a stale hardcoded
model instead of the configured one.
"""

import json

import kopf
import pytest

from agentic_operator.models.crd import AgentRoleSpec, AgentWorkspaceSpec
from agentic_operator.operator.main import _resolve_model_budget, _select_level

CONVERSATION_UID = "conv-uid"


def _conversation(status=None) -> kopf.Body:
    """An AgentConversation as kopf hands it to a handler -- what _route and _start_turn read."""
    return kopf.Body({
        "apiVersion": "agentic-operator.github.io/v1alpha1", "kind": "AgentConversation",
        "metadata": {"name": "conv", "namespace": "ns", "uid": CONVERSATION_UID},
        "spec": {"workspaceRef": "ws", "workItem": {"id": "7"}},
        "status": status or {},
    })


def _ws(seniority_models: dict) -> AgentWorkspaceSpec:
    return AgentWorkspaceSpec.model_validate(
        {
            "tracker": {"gitlab": {"projectId": "1"}},
            "scm": {"gitlab": {"projectId": "1"}},
            "secrets": {},
            "seniorityModels": seniority_models,
        }
    )


def _role(**kw) -> AgentRoleSpec:
    return AgentRoleSpec.model_validate(
        {"displayName": "E", "discipline": "engineering", "systemPromptTemplate": "x", **kw}
    )


def test_picks_lowest_declared_level_that_has_a_model():
    """The real-world shape: role declares [1, 3]; there is no level "2" anywhere."""
    ws = _ws({"1": {"model": "claude-sonnet-5", "budget": {"maxTurns": 40}},
              "3": {"model": "claude-opus-5", "budget": {"maxTurns": 80}}})
    role = _role(availableLevels=[1, 3])
    level = _select_level(ws, role, "engineer")
    assert level == "1"
    model, budget = _resolve_model_budget(ws, role, level, "engineer")
    assert model == "claude-sonnet-5"
    assert budget.max_turns == 40


def test_skips_declared_level_without_a_model():
    ws = _ws({"3": {"model": "claude-opus-5"}})
    role = _role(availableLevels=[1, 3])  # level 1 declared but unconfigured -> skip to 3
    assert _select_level(ws, role, "engineer") == "3"


def test_role_override_counts_as_configured():
    ws = _ws({})
    role = _role(availableLevels=[2], modelOverrideByLevel={"2": "claude-haiku-4-5"})
    level = _select_level(ws, role, "engineer")
    assert level == "2"
    model, _ = _resolve_model_budget(ws, role, level, "engineer")
    assert model == "claude-haiku-4-5"


def test_levels_are_not_capped_at_three():
    ws = _ws({"4": {"model": "claude-opus-5"}})
    role = _role(availableLevels=[4])
    assert _select_level(ws, role, "engineer") == "4"


def test_fails_loudly_when_no_level_has_a_model():
    """Must raise, not silently fall back to some hardcoded model."""
    ws = _ws({})
    role = _role(availableLevels=[1, 3])
    with pytest.raises(kopf.PermanentError) as exc:
        _select_level(ws, role, "engineer")
    assert "availableLevels" in str(exc.value)


def test_resolve_fails_loudly_for_unconfigured_level():
    ws = _ws({"1": {"model": "claude-sonnet-5"}})
    role = _role(availableLevels=[1])
    with pytest.raises(kopf.PermanentError):
        _resolve_model_budget(ws, role, "2", "engineer")


# --- the per-issue budget --------------------------------------------------------------------


def _budget_ws(cap=None, fx=1.0):
    from agentic_operator.models.crd import AgentWorkspaceSpec
    return AgentWorkspaceSpec.model_validate({
        "tracker": {"gitlab": {"projectId": "1"}},
        "scm": {"gitlab": {"projectId": "1"}},
        "secrets": {},
        "budget": {"currency": "EUR", "fxRate": fx, **({"perIssueHardCap": cap} if cap else {})},
    })


def test_no_cap_means_no_budget_bound():
    from agentic_operator.operator.main import _remaining_usd
    assert _remaining_usd(_budget_ws(cap=None), spent=99.0) is None


def test_the_cap_is_converted_from_the_workspace_currency_to_usd():
    """The owner budgets in their currency; Anthropic bills in USD. Skipping the conversion
    would silently hand a EUR figure to a USD budget -- under-spending at fx<1, over at fx>1."""
    from agentic_operator.operator.main import _remaining_usd
    # 5.00 EUR cap, 0.92 EUR per USD, 1.84 EUR already spent -> (5 - 1.84) / 0.92 = 3.4348 USD
    assert round(_remaining_usd(_budget_ws(cap=5.0, fx=0.92), spent=1.84), 4) == 3.4348


def test_an_exhausted_budget_leaves_nothing_to_spend():
    from agentic_operator.operator.main import _remaining_usd
    assert _remaining_usd(_budget_ws(cap=5.0), spent=5.0) == 0.0
    assert _remaining_usd(_budget_ws(cap=5.0), spent=7.5) < 0


def test_the_turns_input_carries_no_money_figure(monkeypatch, engine):
    """The model gateway holds the cap on every call, and the operator reads what a turn
    spent there. A figure in the input would be handed to Claude Code as its own budget, which
    it measures at its own prices: once fifty times over for claude-haiku-5-5, stopping a turn at
    a fiftieth of the money left."""
    from world import build, workspace

    ws = workspace(budget={"currency": "EUR", "fxRate": 0.92, "perIssueHardCap": 5.0})
    w = build(monkeypatch, engine, ws=ws, status={"spend": {"amount": 1.84, "currency": "EUR"}})
    w.created()
    document = json.loads(w.document())
    assert w.jobs, "the turn did not start: it had money left"
    assert {"budgetRemainingUsd", "budget_remaining_usd", "spent"}.isdisjoint(document)


# --- conversation config: fields that shape the Job the operator creates ---------------------


def _full_ws(**conversation):
    from agentic_operator.models.crd import AgentWorkspaceSpec
    return AgentWorkspaceSpec.model_validate({
        "tracker": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "k"}}},
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "k"}}},
        "secrets": {},
        "triage": {"roleName": "triage"},
        "seniorityModels": {"1": {"model": "claude-haiku-4-5"}},
        "conversation": conversation,
    })


def _spawn(monkeypatch, engine, ws, plan=None, role_levels=(1,)):
    """Drive the operator's real handlers in a small world; return what it created and wrote.

    Through the kopf handlers and the real policy, so which turn starts is decided exactly as
    in production: no plan means the conversation was just created; a plan means a person
    commented on it while it waited -- and with no approval gate, that starts its first step.
    """
    from world import build, plan_posted

    spec = ws.model_dump(by_alias=True, exclude_none=True) if hasattr(ws, "model_dump") else ws
    if plan:
        status = {"state": "plan-proposed", "phase": "AwaitingHuman", "turn": 1,
                  "plan": [s.model_dump(by_alias=True, exclude_none=True) for s in plan]}
        w = build(monkeypatch, engine, ws=spec, status=status, role_levels=role_levels)
        plan_posted(w)
        w.says("go ahead")
    else:
        w = build(monkeypatch, engine, ws=spec, role_levels=role_levels)
        w.created()
    made = {"pvc": w.pvcs[-1], "job": w.jobs[-1], "input": w.input()}
    return made, w.conversation["status"]


def test_pvc_size_reaches_the_created_volume(monkeypatch, engine):
    made, _ = _spawn(monkeypatch, engine, _full_ws(pvcSize="7Gi"))
    assert made["pvc"]["spec"]["resources"]["requests"]["storage"] == "7Gi"


def test_storage_class_reaches_the_created_volume(monkeypatch, engine):
    made, _ = _spawn(monkeypatch, engine, _full_ws(pvcSize="1Gi", storageClassName="standard"))
    assert made["pvc"]["spec"]["storageClassName"] == "standard"


def test_no_storage_class_leaves_the_cluster_default(monkeypatch, engine):
    """Setting an empty string would bind to a StorageClass literally named "", not the default."""
    made, _ = _spawn(monkeypatch, engine, _full_ws(pvcSize="1Gi", storageClassName=""))
    assert "storageClassName" not in made["pvc"]["spec"]


def test_branch_prefix_names_the_branch(monkeypatch, engine):
    made, status = _spawn(monkeypatch, engine, _full_ws(branchPrefix="bot/issue-"))
    assert status["branch"] == "bot/issue-7"
    assert made["input"].branch == "bot/issue-7"


def test_base_branch_is_handed_to_the_runner(monkeypatch, engine):
    """The runner branches from it and targets the MR at it; a wrong value opens the MR
    against the wrong branch."""
    made, _ = _spawn(monkeypatch, engine, _full_ws(baseBranch="develop"))
    assert made["input"].base_branch == "develop"


def test_a_planned_step_is_staffed_at_the_level_triage_chose(monkeypatch, engine):
    """Re-picking the level here would silently overrule the plan a human read on the issue.

    _select_level takes the CHEAPEST level with a model, so a plan that says L3 would quietly
    run at L1: the wrong model, the wrong persona, and no sign of it anywhere.
    """
    from agentic_operator.models.crd import AgentWorkspaceSpec, PlanStep

    ws = AgentWorkspaceSpec.model_validate({
        "tracker": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "k"}}},
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "k"}}},
        "secrets": {},
        "triage": {"roleName": "triage"},
        "seniorityModels": {
            "1": {"model": "claude-haiku-4-5"},
            "3": {"model": "claude-opus-5"},
        },
    })
    plan = [PlanStep(role="engineer", level=3, order=1, objective="build it", state="pending")]
    made, status = _spawn(monkeypatch, engine, ws, plan=plan, role_levels=(1, 3))

    given = made["input"]
    assert given.level == 3, "the plan said L3 and the turn ran at another level"
    assert given.model == "claude-opus-5"
    assert made["job"]["metadata"]["name"].endswith("-engineer-l3-t2")
    assert status["plan"][0]["state"] == "running"
    assert status["plan"][0]["objective"] == "build it", "the plan lost its objective"


def test_staffing_a_planned_step_does_not_discard_the_rest_of_the_plan(monkeypatch, engine):
    """The operator records progress through the plan; it does not author it."""
    from agentic_operator.models.crd import PlanStep

    plan = [
        PlanStep(role="engineer", level=1, order=1, objective="build", state="pending"),
        PlanStep(role="reviewer", level=1, order=2, objective="review", state="pending"),
    ]
    _, status = _spawn(monkeypatch, engine, _full_ws(), plan=plan)
    written = status["plan"]
    assert [s["role"] for s in written] == ["engineer", "reviewer"]
    assert written[0]["state"] == "running" and written[1]["state"] == "pending"
