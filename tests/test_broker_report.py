"""What the broker takes of a turn's report, held to what the rest of the operator says of one:
the catalog's outcomes, the conversation's schema, the report a runner sends, and the size of the
object the cluster stores.

The failure this file exists to prevent: a report the broker takes and the operator cannot carry
out. The conversation would say it is running for good, and no comment on the issue would move it.
The broker's own handling of a report is broker/tests/test_broker_report.py's.
"""


from __future__ import annotations

import json
from typing import Any

import pytest
import yaml

from agentic_operator.broker import report as broker_report
from agentic_operator.broker.identity import Caller
from agentic_operator.common.text import fitted
from agentic_operator.models.crd import (
    PLANNING_OUTCOMES,
    STEP_OUTCOMES,
    AgentConversationStatus,
    AgentWorkspaceSpec,
    PlanStep,
    SkillRecord,
    TurnReport,
)
from agentic_operator.models.plan import PlanProposal
from agentic_operator.policy import apply
from agentic_operator.runner import broker as runner_broker
from conftest import POLICY, ROOT

CATALOG = yaml.safe_load((POLICY / "catalog.yaml").read_text())
BRANCH = "agentic/issue-7"
# The most etcd takes for one object, and what a conversation holds beside its last report: its
# spec, its Kubernetes metadata, the names in its status.
ETCD = 1536 * 1024
BESIDE = 64 * 1024


def caller(step: int | None) -> Caller:
    source = {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "gl", "key": "t"}}}
    return Caller(namespace="agentic", pod="p", job="j", conversation="ws-issue-7", turn=3,
                  step=step, role="engineer", scm="write", branch=BRANCH,
                  workspace=AgentWorkspaceSpec.model_validate({"tracker": source, "scm": source}))


@pytest.mark.parametrize("state, reported", [("planning", PLANNING_OUTCOMES),
                                             ("step-running", STEP_OUTCOMES)])
def test_the_outcomes_a_report_may_carry_are_the_catalogs_for_its_kind_of_turn(state, reported):
    """An outcome no rule answers ends a turn with nothing to decide what follows; runner-lost
    is the operator's to say, from a Job that ended without a report. The broker's lists are the
    catalog's for the state such a turn runs in, and the runner reports every one of them
    (tests/test_runner.py)."""
    occurring = {e for e, v in CATALOG["events"].items()
                 if v["kind"] == "turn-outcome" and state in v["occurs-in"]}
    assert reported == occurring - {"runner-lost"}


def test_a_turn_runs_in_no_other_state():
    """A state added to the catalog in which turns run needs outcomes of its own above."""
    running = {s for s, v in CATALOG["states"].items() if v["kind"] == "running"}
    assert running == {"planning", "step-running"}


def test_a_plan_the_broker_takes_is_one_the_conversations_schema_takes():
    """The operator copies the plan and its rating from a report onto the conversation. The API
    server refuses a status past these bounds whole, whatever else it says."""
    crd = yaml.safe_load(
        (ROOT / "deploy/chart/agentic-operator/crds/agentconversation.yaml").read_text())
    status = crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"]["properties"]["status"]
    kept = status["properties"]
    contract = PlanProposal.model_json_schema()
    step = contract["$defs"]["PlanStepProposal"]["properties"]
    [rating] = [o for o in contract["properties"]["complexity"]["anyOf"] if o["type"] != "null"]

    in_plan = kept["plan"]["items"]["properties"]
    assert in_plan["objective"]["maxLength"] == step["objective"]["maxLength"]
    assert in_plan["level"]["minimum"] == step["level"]["minimum"]
    assert {k: kept["complexity"][k] for k in ("minimum", "maximum")} == {
        k: rating[k] for k in ("minimum", "maximum")}


# --- its size -------------------------------------------------------------------------------------


@pytest.mark.parametrize("outcome", ["plan-written", "plan-rejected", "turn-errored"])
def test_the_longest_report_a_runner_sends_is_one_the_broker_reads(monkeypatch, outcome):
    """Refused unread, a turn's whole report is lost over the length of one part of it. Every text
    past its bound, in characters of four bytes: the widest UTF-8 has."""
    wide = "\U00020000" * 10_000
    long: dict[str, Any] = {
        "plan-written": {"plan": [
            PlanStep(role="r" * 253, level=3, order=i + 1, objective=wide[:2000])
            for i in range(10)], "complexity": 3},
        "plan-rejected": {"detail": wide, "reasons": [wide] * 10},
        "turn-errored": {"detail": wide},
    }[outcome]
    sent: list[bytes] = []

    def _call(method: str, path: str, body: bytes) -> tuple[int, bytes]:
        sent.append(body)
        return 204, b""

    monkeypatch.setattr(runner_broker, "_call", _call)
    runner_broker.report(TurnReport(
        turn=3, outcome=outcome, comment=wide, commits=[wide] * 1000, branch=BRANCH,
        skills=[SkillRecord(name="s" * 253, version="v" * 100, commit="a" * 40)] * 20, **long))
    [body] = sent
    assert len(body) <= broker_report.LIMIT
    assert broker_report.check(body, caller(None)).outcome == outcome


@pytest.mark.parametrize("step, outcome, to", [(None, "plan-written", "plan-proposed"),
                                               (0, "turn-errored", "failed")])
def test_the_longest_report_the_broker_reads_leaves_a_conversation_the_cluster_stores(
        step, outcome, to):
    """What a pod can send at most, once the operator has folded it in: the plan as the
    conversation's -- or, a step's turn, beside the one it works on --, the detail as the
    status's message and a condition's. All of it in the one character that grows most: the API
    server writes a `<` as six bytes. Tried on one, with etcd: this is stored, and a report of
    256 KiB is stored as the broker writes it and refused as the operator does."""
    plan = [{"role": "<" * 253, "level": 1, "order": i + 1, "objective": "<" * 2000}
            for i in range(10)]
    sent: dict[str, Any] = {
        "turn": 3, "step": step, "outcome": outcome, "detail": "<" * 5000, "plan": plan,
        "skills": [{"name": "s", "version": "v", "commit": ""}]}
    sent["skills"][0]["commit"] = "<" * (broker_report.LIMIT - len(json.dumps(sent)))
    raw = json.dumps(sent).encode()
    assert len(raw) == broker_report.LIMIT
    report = fitted(broker_report.check(raw, caller(step)))

    status = AgentConversationStatus.model_validate({
        "state": "planning" if step is None else "step-running", "phase": "Running", "turn": 3,
        "plan": [] if step is None else plan})
    status.last_turn = report
    apply.fold(status, report)
    apply.move(status, {"rule": "r", "to": to}, event=outcome, actor=None,
               kinds={s: v["kind"] for s, v in CATALOG["states"].items()}, policy="p",
               detail=report.detail)
    assert len(status.plan) == 10
    written = json.dumps(status.model_dump(by_alias=True, exclude_none=True))
    assert len(written.replace("<", "\\u003c")) < ETCD - BESIDE
