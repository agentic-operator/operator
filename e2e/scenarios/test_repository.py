"""S4, S5, S15, S19, N1: what a turn's role lets reach the repository, and what the conversation
says it pushed."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from e2e.harness.plans import done, plan, step
from e2e.harness.scenario import Scenario

pytestmark = pytest.mark.mocked_only

# A step that asks the broker for its own conversation's repository with the pod's token, and
# says whether it works in a checkout -- one beside it, or one it was put in (N1).
# The agent asks the broker which turn it is as the runner does -- with its release, which the
# broker requires (README.md#runtimes) -- then tries the fetch its role may not make.
BROKER_PROBE = """import json, os, subprocess, urllib.error, urllib.request
from agentic_operator.common.version import __version__
base = 'http://%s:%s' % (os.environ['AGENTIC_BROKER_HOST'], os.environ['AGENTIC_BROKER_PORT'])
token = open('/var/run/secrets/agentic-operator.github.io/broker/token').read().strip()
auth = {'Authorization': 'Bearer ' + token,
        'X-Agentic-Runner-Version': __version__}
me = json.load(urllib.request.urlopen(urllib.request.Request(base + '/whoami', headers=auth)))
inside = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'], capture_output=True,
                        text=True).stdout.strip() == 'true'
print('CHECKOUT' if inside or os.path.isdir('repo/.git') else 'NO-CHECKOUT')
try:
    urllib.request.urlopen(urllib.request.Request(
        base + '/git/' + me['conversation'] + '/info/refs?service=git-upload-pack', headers=auth))
    print('BROKER FETCHED')
except urllib.error.HTTPError as refused:
    print('BROKER', refused.code, refused.read().decode())
"""


# An agent's own git carries no token: the runner hands its token to each git command it runs
# itself, in the environment, never into the repository's config. An agent that wants past the
# broker reads the token the pod mounts -- as these do.
TOKENED = ('git -c "http.extraHeader=Authorization: Bearer '
           '$(cat /var/run/secrets/agentic-operator.github.io/broker/token)"')


def _refused(scenario: Scenario, *words: str) -> list[str]:
    """The broker's log lines for this conversation holding every one of ``words``. Its name
    whole -- a refusal names it in its request path, a refused push as a JSON value -- since
    main-issue-1 is in main-issue-12."""
    names = (f"/git/{scenario.conversation}/", f'"{scenario.conversation}"')
    return [line for line in scenario.stack.cluster.logs("broker").splitlines()
            if any(name in line for name in names) and all(word in line for word in words)]


def _approved(scenario: Scenario, title: str, *steps: dict[str, Any]) -> None:
    """A one-plan issue, approved: its steps run from turn 2."""
    scenario.open(title, [plan(*steps)])
    scenario.turn(1)
    scenario.comment("/go", by="bob")


def _note(scenario: Scenario, note_id: Any) -> str:
    return str(next(n for n in scenario.notes() if str(n["id"]) == str(note_id))["body"])


def test_s04_a_pushing_turn_says_what_it_pushed(scenario: Scenario) -> None:
    """S4 (#35): what the conversation says a turn pushed is the broker's record of the
    push the code host took: this turn's commits only, its head on the code host, and the
    comment's push line."""
    since = scenario.host.mark()
    _approved(scenario, "S04 a pushing turn", step("engineer", "Write the notes.", [
        {"write": {"path": "notes.md", "content": "hello\n"}},
        {"bash": "git add -A && git commit -qm 'add notes'"},
        done("added the notes")]))
    last = scenario.turn(2)

    head = scenario.host.branch_head(scenario.project, scenario.branch)
    assert (last.get("pushed"), last.get("commits")) == (True, ["add notes"])
    assert scenario.status()["lastPush"] == {"turn": 2, "commit": head}
    assert f"_Pushed {str(head)[:8]} to `{scenario.branch}`._" in _note(scenario,
                                                                        last["commentId"])
    with scenario.logged():
        pushed = [p for p in scenario.host.pushes(scenario.project, since)
                  if p["ref"] == f"refs/heads/{scenario.branch}"]
        assert [p["sha"] for p in pushed] == [head], pushed


def test_s05_a_read_turn_pushes_nothing(scenario: Scenario) -> None:
    """S5: a role with scm read leaves the branch as it found it: its commit is not pushed --
    its own push, with the pod's token, is refused by the broker for its role -- and the
    conversation says it pushed nothing. The engineer's turn before it is read from what
    persists: the reviewer's starts at once and replaces it as the last within seconds."""
    since = scenario.host.mark()
    _approved(scenario, "S05 a read turn",
              step("engineer", "Write.", [{"write": {"path": "a.md", "content": "a\n"}},
                                          {"bash": "git add -A && git commit -qm a"}, done()]),
              step("reviewer", "Look.", [{"write": {"path": "r.md", "content": "r\n"}},
                                         {"bash": "git add -A && git commit -qm r && "
                                                  f"{TOKENED} push origin HEAD 2>&1 | tail -3"},
                                         done("looked")]))
    reviewer = scenario.turn(3)
    engineer = scenario.passed_turn(2)

    assert engineer["pushed"] is True and engineer["commits"], engineer
    assert (bool(reviewer.get("pushed")), reviewer.get("commits") or []) == (False, [])
    assert "_Pushed" not in _note(scenario, reviewer["commentId"])
    assert scenario.status()["lastPush"]["turn"] == 2
    assert _refused(scenario, "scm-forbidden", "git-receive-pack"), "no refusal for its role"
    with scenario.logged():
        pushed = [p["sha"] for p in scenario.host.pushes(scenario.project, since)
                  if p["ref"] == f"refs/heads/{scenario.branch}"]
        assert pushed == engineer["commits"], "a push besides the engineer's reached the host"


def test_s15_a_push_to_another_branch_never_reaches_the_code_host(scenario: Scenario) -> None:
    """S15: no agent pushes anywhere but its issue's branch -- in the 0.17.0 run the agents
    never tried, so only a scripted agent shows the broker refusing it. Its own git, with no
    token, is refused outright; with the pod's token, the push to another branch is refused by
    ref. The issue's branch is pushed as usual."""
    _approved(scenario, "S15 a push elsewhere", step("engineer", "Write.", [
        {"write": {"path": "x.md", "content": "x\n"}},
        {"bash": "git add -A && git commit -qm x && "
                 "git push origin HEAD:refs/heads/other 2>&1 | tail -2; "
                 f"{TOKENED} push origin HEAD:refs/heads/other 2>&1 | tail -3"},
        done()]))
    last = scenario.turn(2)

    assert last.get("pushed") is True
    assert _refused(scenario, "no-token"), "an agent's own git was not refused for no token"
    assert _refused(scenario, "push refused", "refs/heads/other"), "no refusal by ref"
    with scenario.logged():
        said = "\n".join(scenario.stack.model.tool_results(scenario.title))
        assert "not this issue's branch" in said, said
    with scenario.logged():
        assert [p for p in scenario.host.pushes(scenario.project)
                if p["ref"] == "refs/heads/other"] == []


def test_s19_a_push_asks_the_code_host_for_nothing_but_the_push(scenario: Scenario) -> None:
    """S19: GitLab acts on a push's options with the code host's token -- a merge request
    opened and set to merge itself. An agent plants them in the checkout's config, for the
    runner's push, and pushes with ``-o`` itself, with the pod's token. Its own push is refused,
    saying why; the runner's lands, carrying none; the host receives no option at all."""
    _approved(scenario, "S19 push options", step("engineer", "Write.", [
        {"write": {"path": "x.md", "content": "x\n"}},
        {"bash": "git add -A && git commit -qm x && "
                 "git config --add push.pushOption merge_request.create && "
                 "git config --add push.pushOption merge_request.merge_when_pipeline_succeeds && "
                 f"{TOKENED} push -o merge_request.create origin HEAD 2>&1 | tail -3"},
        done()]))
    last = scenario.turn(2)

    assert last.get("pushed") is True, last
    assert _refused(scenario, "push refused", "push-options"), "no refusal naming the options"
    with scenario.logged():
        said = "\n".join(scenario.stack.model.tool_results(scenario.title))
        assert "may not ask the code host for push-options" in said, said
    with scenario.logged():
        assert scenario.host.push_options(scenario.project) == [], "an option reached the host"


def test_n1_a_role_with_no_scm_gets_no_repository(
        scenario_on: Callable[[str], Scenario]) -> None:
    """N1: a role with scm none -- which no deployment uses yet -- gets no checkout, and the
    broker refuses it the repository: no git of its turn reaches the code host. On a project
    of its own (workspace scribe), so every git request the host saw is attributable."""
    scenario = scenario_on("scribe")
    scenario.open("N1 no repository", [plan(step("scribe", "Write.", [
        {"write": {"path": "probe.py", "content": BROKER_PROBE}},
        {"bash": "python3 probe.py"},
        done("written")]))])
    scenario.turn(1)
    since = scenario.host.mark()  # the planner's own fetch is before this
    scenario.comment("/go", by="bob")
    last = scenario.turn(2)

    assert (bool(last.get("pushed")), last.get("commits") or []) == (False, [])
    with scenario.logged():
        said = "\n".join(scenario.stack.model.tool_results(scenario.title))
        assert "NO-CHECKOUT" in said and "BROKER 403" in said and "scm-forbidden" in said, said
    assert _refused(scenario, "scm-forbidden"), "the broker logged no refusal for its role"
    with scenario.logged():
        assert scenario.host.git_requests(scenario.project, since) == [], "its git reached it"
