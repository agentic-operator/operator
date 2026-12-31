"""S11, S16, S34: on workspaces of their own -- the budget cap, two workspaces on two code hosts
whose issue numbers collide, and a role's own budget on a capped workspace."""

from __future__ import annotations

import json
import secrets
import time
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from e2e.harness.plans import done, plan, step
from e2e.harness.scenario import Scenario
from e2e.mock.gitlab.hooks import payload, sign

pytestmark = pytest.mark.mocked_only

# A turn the cap stops ends once Claude Code gives up retrying the gateway's refusal -- about
# three minutes (docs/DESIGN.md#the-model-gateway) -- past a turn's usual deadline.
CAPPED_TURN = 480.0

WRONG_CONVERSATION = """import os, urllib.error, urllib.request
base = 'http://%s:%s' % (os.environ['AGENTIC_BROKER_HOST'], os.environ['AGENTIC_BROKER_PORT'])
token = open('/var/run/secrets/agentic-operator.github.io/broker/token').read().strip()
try:
    urllib.request.urlopen(urllib.request.Request(
        base + '/git/right-issue-1/info/refs?service=git-upload-pack',
        headers={'Authorization': 'Bearer ' + token}))
    print('BROKER FETCHED')
except urllib.error.HTTPError as refused:
    print('BROKER', refused.code, refused.read().decode())
"""


def test_s11_the_budget_cap_stops_a_turn_and_the_next(scenario_on: Callable[[str], Scenario],
                                                       ) -> None:
    """S11: the model gateway holds the cap. The call that crosses it completes,
    and the next is refused, 429: Claude Code, given no budget of its own, retries it, gives up
    and ends the turn in error, and the runner asks the gateway, which says the cap. The
    conversation records the gateway's count; the comment says only why, in the gateway's
    amounts, which tell spent from cap, and so does the reply to the next comment. The planner
    was stopped before it planned: the comment says that there is no plan, and that the budget
    has to be raised before a comment gets one. Closed and reopened, the issue is still past its
    cap, and its reopened conversation starts no turn: it is refused at once, not by the model
    gateway once a turn has started -- the gateway has not listed the issue's key again yet when
    the operator decides. Raised, the cap lets the work plan."""
    scenario = scenario_on("budget")
    scenario.open("S11 the budget cap", [{"bash": "true", "cost": 0.0044},
                                         plan(step("engineer", "Write.", [done()]))])
    last = scenario.turn(1, timeout=CAPPED_TURN)
    comment = next(str(n["body"]) for n in scenario.notes()
                   if str(n["id"]) == str(last["commentId"]))

    assert last["outcome"] == "budget-exhausted"
    assert abs(scenario.status()["spend"]["amount"] - 0.0044) < 1e-6
    assert "This issue has spent 0.0044 of its 0.0020 USD budget" in comment, comment
    assert "(the agent produced no text output)" not in comment
    assert "no structured plan" not in comment
    assert ("**There is no plan yet**, so there is nothing to approve or start.\n\n"
            "This issue's budget is spent. Once it is raised (`budget.perIssueHardCap` on the "
            "workspace):\n\nA comment from a member or above sends it to the planner."
            ) in comment, comment
    asked = scenario.comment("Please go on.")
    refused = scenario.note("**No turn started.**", after=asked)
    assert "0.0044 of its 0.0020 USD" in refused["body"], refused["body"]

    issue = int(scenario.issue or 0)
    scenario.host.close(scenario.project, issue, by="alice")
    scenario.wait("the conversation deleted",
                  lambda: scenario.stack.cluster.conversation(scenario.conversation) is None, 120)
    scenario.wait("its Jobs deleted",
                  lambda: scenario.stack.cluster.jobs(scenario.conversation) == [], 120)
    # Reopened at once, the gateway would still list the key; reopened later, as in use, not.
    scenario.wait("the model gateway no longer lists the issue's key",
                  lambda: not scenario.stack.cluster.gateway_lists_key(scenario.conversation),
                  120)
    scenario.host.reopen(scenario.project, issue, by="alice")
    again = scenario.note("**No turn started.**", after=int(refused["id"]))
    assert "0.0044 of its 0.0020 USD" in again["body"], again["body"]

    scenario.stack.cluster.patch_workspace("budget", {"budget": {"perIssueHardCap": 1.0}})
    scenario.ask("Plan it now.", [plan(step("engineer", "Write.", [done()]))])
    assert scenario.turn(1)["outcome"] == "plan-written"


def test_s34_no_budget_of_claude_codes_own_stops_a_capped_turn(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S34: on a capped workspace the model gateway alone says when the money is gone.
    Claude Code stops at a budget by its own prices, which are wrong for a model newer than it
    is, so the runner gives it none, the role's own included. The planner's role sets 0.001, and
    its first answer costs 0.004, within the cap of 0.01: the turn runs on to its plan. The
    issue's spend and the turn's are the gateway's count."""
    scenario = scenario_on("thrifty")
    scenario.open("S34 a role with a budget of its own", [
        {"bash": "true", "cost": 0.004}, plan(step("engineer", "Write.", [done()]))])
    last = scenario.turn(1)

    assert last["outcome"] == "plan-written", last
    spent = scenario.status()["spend"]["amount"]
    assert 0.004 <= spent < 0.005, spent
    assert abs(last["spend"]["amount"] - spent) < 1e-6, "the turn's spend is the gateway's"


def test_s16_each_workspace_hears_only_its_own_project(
        scenario_on: Callable[[str], Scenario]) -> None:
    """S16: two workspaces, two code hosts, each with issue #1. Each hears its own
    project's hooks only -- one from the other project is refused for its signature, or, signed
    with this workspace's own token, dropped -- and each turn's git, comments and merge request
    reach only its own code host. A runner asking the broker for the other conversation's
    repository is refused."""
    left, right = scenario_on("left"), scenario_on("right")
    work: list[dict[str, Any]] = [{"write": {"path": "w.md", "content": "w\n"}},
                                  {"bash": "git add -A && git commit -qm w"}]
    left.open("S16 left", [plan(step("engineer", "Write.", [
        *work, {"write": {"path": "probe.py", "content": WRONG_CONVERSATION}},
        {"bash": "python3 probe.py"}, done("the left's work")]))])
    right.open("S16 right", [plan(step("engineer", "Write.", [*work, done("the right's work")]))])
    assert (left.issue, right.issue) == (1, 1), "both start at issue #1"
    for side in (left, right):
        side.turn(1)
        side.comment("/go", by="bob")
    for side in (left, right):
        side.turn(2)

    cluster = left.stack.cluster
    assert (cluster.conversations("left"), cluster.conversations("right")) == (
        ["left-issue-1"], ["right-issue-1"])
    for side, own, other in ((left, "the left's work", "the right's work"),
                             (right, "the right's work", "the left's work")):
        head = side.host.branch_head(side.project, side.branch)
        assert side.status()["lastPush"]["commit"] == head
        with side.logged():
            assert [p["sha"] for p in side.host.pushes(side.project)
                    if p["ref"] == f"refs/heads/{side.branch}"] == [head]
        assert len(side.host.merge_requests(side.project, side.branch)) == 1
        said = "\n".join(str(n["body"]) for n in side.notes())
        assert own in said and other not in said, f"{side.workspace}'s issue #1: {said}"
    with left.logged():
        said = "\n".join(left.stack.model.tool_results(left.title))
        assert "BROKER 403" in said and "wrong-conversation" in said, said

    closing = payload("issue", project={"id": 1, "path_with_namespace": "other/right"},
                      user={"id": 9, "username": "alice"}, labels=["ai-agent"],
                      attributes={"iid": 1, "action": "close", "state": "closed"})
    body = json.dumps(closing).encode()
    url = f"{left.stack.receiver}/webhook/{left.stack.namespace}/left"
    tokens = {name: left.stack.workspaces[name]["signing"] for name in ("left", "right")}
    sent = {name: httpx.post(url, content=body, timeout=10, headers={
        "Content-Type": "application/json", "X-Gitlab-Event": "Issue Hook",
        **sign(body, token, f"msg_{secrets.token_hex(8)}", int(time.time()))}).status_code
        for name, token in tokens.items()}
    assert sent == {"right": 401, "left": 204}, sent
    assert cluster.conversation("left-issue-1") is not None, "another project's close deleted it"
