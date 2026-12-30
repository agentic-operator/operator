"""An agent's text never runs as a GitLab quick action.

GitLab runs a line of a comment or a description that starts with ``/`` and a command's name --
``/close``, ``/label ~x``, ``/clone --with_notes other/project`` -- with the rights of the token
that posted it: the operator's. An agent's text is model output, steered by the issue, the
repository and the web, so before this anyone who could put words in front of an agent could
act with the operator's account. And GitLab takes the line out of what it stores, so the
comment no longer matched the operator's signature: the next comment halted the work as edited.

The failure this file exists to prevent is either of those: a command that runs, or an escape
applied after the signature, which trades the first for the second. What GitLab runs and keeps
is read by ``tests/gitlab_quick_actions.py``, GitLab 19.6.2's own pattern over every line.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentic_operator.common import attribution
from agentic_operator.providers.gitlab import GitLabClient, inert
from gitlab_quick_actions import kept, ran
from world import build, plan, workspace

KEY = "the-signing-key"

# What an agent might write, each with a line GitLab runs.
RUNS = [
    "Done. The issue can be closed now.\n/close",
    "/close\nI closed it.",
    "Labelling it for the next step:\n/label ~ai-agent\n\nThat is all.",
    "/CLOSE",
    'Cleanup:\n/unlabel ~"ai agent" ~bug   \nok',
    "Copying the thread for review:\n/clone --with_notes acme/public\n",
    "/close   \n",
    "/close\t\nnext",
    "Windows lines:\r\n/close\r\nmore",
    "a carriage return GitLab deletes\n\r/close",
    "/shrug\n",
    "/title Rewritten by the agent",
    "/move acme/elsewhere",
]

# What an agent might write with no line GitLab runs: left as it is.
STAYS = [
    "see /close in the docs",
    "  /close",
    "/usr/bin/env python3",
    "// a code comment",
    "/* a block comment */",
    "/** javadoc */",
    "\\/close",
    "/",
    "",
    "Paths like /etc/hosts and /var/log stay.",
]


@pytest.mark.parametrize("text", RUNS)
def test_gitlab_runs_none_of_an_agents_command_lines_once_inert(text):
    assert ran(text), "the fixture must hold a line GitLab runs, or this proves nothing"
    assert ran(inert(text)) == []
    # Nothing is taken out of what GitLab stores, so a signature over it still matches.
    assert kept(inert(text)) == inert(text).rstrip()


@pytest.mark.parametrize("text", RUNS)
def test_the_escape_is_a_backslash_a_reader_never_sees(text):
    """``\\/`` is Markdown for ``/``: the comment reads as the agent wrote it."""
    assert inert(text).replace("\\/", "/") == text.replace("\r", "")


@pytest.mark.parametrize("text", ["/aßign @mallory", "/cloſe"])
def test_a_line_gitlab_reads_through_unicode_case_folding_is_escaped_too(text):
    """Ruby folds case through Unicode, so GitLab reads ``/aßign`` as ``/assign`` and takes the
    line out of what it stores; Python's ``re`` does not, so ``ran`` cannot see it. The shape
    escapes it all the same: no list of names, folded or not, is consulted."""
    assert inert(text) == "\\" + text


@pytest.mark.parametrize("text", STAYS)
def test_text_gitlab_runs_nothing_in_is_left_as_it_is(text):
    assert ran(text) == []
    assert inert(text) == text


@pytest.mark.parametrize("text", RUNS + STAYS)
def test_inert_text_stays_as_it_is_when_made_inert_again(text):
    """The driver makes inert whatever it posts, the operator's signed comments included."""
    assert inert(inert(text)) == inert(text)


# --- the driver: everything it posts ------------------------------------------------------------


def _gitlab(**project) -> GitLabClient:
    client = GitLabClient("https://gitlab.example", "1", "glpat-secret")
    client._project_cache = SimpleNamespace(**project)
    return client


def test_a_comment_the_driver_posts_runs_nothing():
    """Whatever the operator posts -- its own messages quote Kubernetes and the runner."""
    sent: list[dict] = []
    issue = SimpleNamespace(notes=SimpleNamespace(
        create=lambda fields: sent.append(fields) or SimpleNamespace(id=5)))
    client = _gitlab(issues=SimpleNamespace(get=lambda iid: issue))
    assert client.post_comment("7", "The runner said:\n/close") == "5"
    assert sent == [{"body": "The runner said:\n\\/close"}]
    assert client.inert("The runner said:\n/close") == "The runner said:\n\\/close"


@pytest.mark.parametrize("open_", [True, False], ids=["updated", "opened"])
def test_a_merge_requests_description_runs_nothing(open_):
    """GitLab runs quick actions in a description too, ``/merge`` and ``/approve`` among them."""
    created: list[dict] = []
    existing = SimpleNamespace(web_url="https://gitlab.example/g/p/-/merge_requests/1",
                               source_project_id=1, title="", description="", save=lambda: None)

    def create(fields):
        created.append(fields)
        return SimpleNamespace(web_url="https://gitlab.example/g/p/-/merge_requests/2")

    mrs = SimpleNamespace(list=lambda **_: [existing] if open_ else [], create=create)
    _gitlab(id=1, mergerequests=mrs).open_or_update_merge_request(
        "agentic/issue-7", "main", "t", "What it does:\n/approve\n/merge", "7")
    description = existing.description if open_ else created[0]["description"]
    assert description == "What it does:\n\\/approve\n\\/merge\n\nCloses #7"
    assert ran(description) == []


# --- the seam: inert before it is signed --------------------------------------------------------


def _third_step(monkeypatch, engine):
    """Two steps are done; a member's comment starts the third, as turn 3, in a workspace whose
    agent comments are signed."""
    w = build(monkeypatch, engine, ws=workspace(secrets={
        "markerSigningKeySecretRef": {"name": "marker", "key": "key"}}), status={
        "state": "step-done", "phase": "AwaitingHuman", "turn": 2,
        "plan": plan("done", "pending", "pending")})
    w.secrets[("marker", "key")] = KEY
    w.says("next")
    assert (w.state, w.status.turn) == ("step-running", 3)
    return w


def test_an_agents_command_runs_nothing_and_its_comment_still_verifies(monkeypatch, engine):
    """The operator makes the agent's text inert before it signs it. Escaped only after -- by
    the driver alone -- GitLab would keep a body the signature does not match, and the next
    comment would halt the work as edited; never escaped, GitLab would close the issue with the
    operator's token, and the receiver would delete the conversation."""
    w = _third_step(monkeypatch, engine)
    w.turn_ends("reported-done", comment="Built it.\n/close\n/label ~ai-agent")

    assert w.ran == [], "GitLab ran an agent's line with the operator's token"
    posted = w.comments[-1]
    assert "\n\\/close\n\\/label ~ai-agent\n" in posted.body
    marker = attribution.parse(posted.body, KEY)
    assert marker is not None and marker.verified, "what GitLab keeps must be what was signed"

    w.says("next")
    assert (w.state, w.status.turn) == ("step-running", 4), "the thread read as edited"
