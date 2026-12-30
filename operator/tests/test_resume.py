"""Who acted, and what they may do: the facts a decision about a person rests on.

The receiver records who applied a label and never wakes a conversation for the operator's own
comments; the operator names who commented and looks their role up through the workspace's
map. What a role may then do is the policy's (tests/test_decisions.py, tests/policy).
"""


import json

import pytest

from agentic_operator.models.crd import AgentWorkspaceSpec
from agentic_operator.models.events import Comment
from agentic_operator.policy import authority, events, people

OPERATOR_ID = "4471"


HUMAN_ID = "99"


WORKSPACE = {
    "spec": {
        "tracker": {
            "gitlab": {
                "projectId": "1",
                "tokenSecretRef": {"name": "t", "key": "token"},
                "webhookSecretRef": {"name": "w", "key": "secret"},
                "operatorAccountIdentifier": OPERATOR_ID,
            }
        },
        "scm": {"gitlab": {"projectId": "1", "tokenSecretRef": {"name": "t", "key": "token"}}},
        "secrets": {},
        "triggerLabel": "ai-agent",
    }
}


def test_role_ordering():
    assert authority.at_least("owner", "approver")
    assert authority.at_least("approver", "approver")
    assert not authority.at_least("member", "approver")
    assert not authority.at_least("none", "member")


def test_unknown_role_is_treated_as_no_standing():
    assert not authority.at_least("wizard", "member")


def _standing(role=None, raises=None, account="99", mapping=None, require=True, own=None):
    spec = json.loads(json.dumps(WORKSPACE["spec"]))
    if mapping is not None:
        spec["tracker"]["gitlab"]["authority"] = mapping
    spec["tracker"]["gitlab"]["requireAttributedTrigger"] = require
    asked: list[str] = []

    def account_role(account_identifier):
        asked.append(account_identifier)
        if raises:
            raise raises
        return role

    standing = people.standing(account, account_role=account_role,
                               ws=AgentWorkspaceSpec.model_validate(spec), operator=own or {})
    return standing, asked


def test_a_developer_is_a_member():
    standing, _ = _standing("developer")
    assert standing.person == {"basis": "role", "role": "member"}


def test_a_reporter_is_nobody_and_says_why():
    """The map must actually gate spend, not just sit in the spec -- and a refusal must be able
    to say which tracker role it read and what that became."""
    standing, _ = _standing("reporter")
    assert standing.person == {"basis": "role", "role": "none"}
    assert (standing.facts["tracker_role"], standing.facts["map"]) == ("reporter", "default")


@pytest.mark.parametrize("asked, stranger", [
    (dict(role="none"), True),
    (dict(role="reporter"), True),
    (dict(role="planner", mapping={"planner": "member"}), False),
    (dict(role="developer"), False),
    (dict(raises=RuntimeError("api down")), False),
    (dict(account=None), False),
    (dict(account=OPERATOR_ID, own={OPERATOR_ID: "token"}), False),
], ids=["no-member", "mapped-to-none", "mapped-by-the-workspace", "member", "not-known",
        "nobody-named", "the-operators-own"])
def test_a_stranger_is_an_account_known_to_have_no_role(asked, stranger):
    """A stranger is not answered and not read, so nobody else may be taken for one: not
    a colleague whose role the tracker did not say, nor the operator's own account, whose
    refusal tells an admin that someone acts with its token."""
    standing, _ = _standing(**asked)
    assert standing.stranger is stranger


def test_an_unresolvable_role_is_a_failed_lookup_not_a_low_role():
    """If the role cannot be had, nothing is spent -- and that is a failure to decide, not a
    refusal: "your role is too low" and "the tracker did not answer" need different fixes."""
    standing, _ = _standing(raises=RuntimeError("api down"))
    assert standing.person == {"basis": "lookup-failed"}
    assert (standing.facts["basis"], standing.facts["error"]) == ("lookup", "RuntimeError")


def test_nobody_named_is_unattributed_and_nobody_is_looked_up():
    standing, asked = _standing("owner", account=None)
    assert standing.person == {"basis": "unattributed", "attribution-required": True}
    assert asked == []


def test_whether_attribution_is_required_is_the_workspaces():
    """The consumer's word has to reach the decision: with it false, an act nobody can be
    credited with is accepted -- so reading the wrong value silently inverts the decision."""
    standing, _ = _standing(account=None, require=False)
    assert standing.person["attribution-required"] is False


def test_the_consumer_map_overrides_the_driver_default():
    """A team that wants its planners to direct work says so, and it takes effect."""
    assert _standing("planner")[0].person["role"] == "none"
    assert _standing("planner", mapping={"planner": "member"})[0].person["role"] == "member"


def test_a_role_left_out_of_a_consumer_map_is_granted_nothing():
    """A supplied map REPLACES the default, so an omission is an omission."""
    standing, _ = _standing("developer", mapping={"owner": "owner"})
    assert (standing.person["role"], standing.facts["map"]) == ("none", "workspace")


WS = AgentWorkspaceSpec.model_validate({
    **WORKSPACE["spec"], "triage": {"roleName": "lead", "approvalCommand": "/go"}})


def _comment(author_id, body="please continue", system=False, cid="1", at=None):
    return Comment(id=cid, author="x", author_id=author_id, body=body, system=system,
                   created_at=at)


STRANGER = "66"


def _heard(*thread, own=(OPERATOR_ID,), since=None):
    """What the operator makes of ``thread`` when a comment wakes it: the event, whose act it
    is, and which comment. ``STRANGER`` has no role here."""
    said = events.comment(list(thread), WS, own=own,
                          settled=events.settled(list(thread), own, since),
                          stranger=lambda account: account == STRANGER)
    return (said[0], said[1].author_id, said[1].id) if said else None


def test_whoever_spoke_last_is_the_actor():
    assert _heard(_comment(OPERATOR_ID, cid="1"), _comment(HUMAN_ID, cid="2")) == (
        "commented", HUMAN_ID, "2")


def test_what_was_said_before_the_operators_last_comment_asks_for_nothing_any_more():
    """It ends every turn with a comment and answers what it refuses, so what stands before its
    last one was acted on, answered or read by the turn that ended. Anybody can wake it again
    without saying a word -- GitLab sends a webhook for an edit, and a comment can be deleted
    before it is read -- and read as the latest, a colleague's old comment would start a turn on
    their authority for whoever did."""
    assert _heard(_comment(HUMAN_ID, cid="1"), _comment(OPERATOR_ID, cid="2")) is None


@pytest.mark.parametrize("own", [("1111", OPERATOR_ID), (OPERATOR_ID, "1111")])
def test_the_operators_own_comment_is_known_by_either_of_its_ids(own):
    """The one the workspace names, and the one the token acts as."""
    assert _heard(_comment(HUMAN_ID, cid="1"), _comment(OPERATOR_ID, cid="2"), own=own) is None
    assert _heard(_comment(OPERATOR_ID, cid="1"), own=own) is None


def test_a_comment_the_operator_posts_meanwhile_is_nobodys_request():
    """After a refusal the thread is read again in the same wake, and a turn that ended just then
    has its comment posted by another: it stands after all that was settled when this wake
    began."""
    before = [_comment(OPERATOR_ID, cid="1"), _comment(HUMAN_ID, cid="2")]
    settled = events.settled(before, {OPERATOR_ID}) | {"2"}  # answered: refused
    assert events.comment([*before, _comment(OPERATOR_ID, cid="3")], WS, own={OPERATOR_ID},
                          settled=settled, stranger=lambda account: False) is None


def test_a_system_note_is_not_someone_asking():
    thread = [_comment(OPERATOR_ID, cid="1"), _comment(HUMAN_ID, cid="2"),
              _comment(None, body="added label", system=True, cid="3")]
    assert _heard(*thread) == ("commented", HUMAN_ID, "2")
    assert _heard(thread[0], thread[2]) is None


def test_a_system_note_of_the_operators_account_is_no_comment_of_its_own():
    """A label it sets, a merge request it opens: GitLab notes both under its account. Neither
    answers what a person said before it."""
    assert _heard(_comment(OPERATOR_ID, cid="1"), _comment(HUMAN_ID, cid="2"),
                  _comment(OPERATOR_ID, "mentioned in merge request !3", system=True, cid="3")
                  ) == ("commented", HUMAN_ID, "2")


def test_an_unattributable_comment_has_an_actor_nobody_can_name():
    """A provider that will not name the author must fail closed, not skip the check."""
    assert _heard(_comment(OPERATOR_ID, cid="1"), _comment(None, cid="2")) == (
        "commented", None, "2")


def test_the_approval_command_is_its_own_event():
    assert _heard(_comment(OPERATOR_ID, "**Plan**", cid="1"), _comment(HUMAN_ID, " /GO ", cid="2"),
                  _comment("5", "thanks", cid="3")) == ("approval-command", HUMAN_ID, "2")


def test_a_stranger_does_not_hide_what_a_colleague_said():
    """The first is about the last word: anyone could keep a colleague from being heard by
    commenting right after them. The second about the first command: a stranger's would be
    refused in its place."""
    assert _heard(_comment(OPERATOR_ID, cid="1"), _comment(HUMAN_ID, cid="2"),
                  _comment(STRANGER, cid="3")) == ("commented", HUMAN_ID, "2")
    assert _heard(_comment(OPERATOR_ID, "**Plan**", cid="1"), _comment(STRANGER, "/go", cid="2"),
                  _comment(HUMAN_ID, "/go", cid="3")) == ("approval-command", HUMAN_ID, "3")


def test_a_stranger_alone_is_named_so_that_the_refusal_is_on_record():
    assert _heard(_comment(OPERATOR_ID, cid="1"), _comment(STRANGER, cid="2")) == (
        "commented", STRANGER, "2")


CREATED = "2026-12-28T10:00:00Z"  # as Kubernetes writes it: whole seconds


def test_what_was_said_before_the_conversation_existed_asked_it_for_nothing():
    """A label from someone without a role is refused without a word, so no comment of the
    operator's stands between what people wrote before it and the next wake."""
    old = _comment(HUMAN_ID, cid="1", at="2026-12-28T09:59:59.999Z")
    assert _heard(old, since=CREATED) is None
    assert _heard(old, _comment(STRANGER, cid="2", at="2026-12-28T10:05:00.000Z"),
                  since=CREATED) == ("commented", STRANGER, "2")
    # In the same second, and in another time zone.
    assert _heard(old, _comment(HUMAN_ID, cid="2", at="2026-12-28T10:00:00.250Z"),
                  since=CREATED) == ("commented", HUMAN_ID, "2")
    assert _heard(_comment(HUMAN_ID, cid="1", at="2026-12-28T11:30:00.000+01:00"),
                  since=CREATED) == ("commented", HUMAN_ID, "1")
    # A comment the tracker gives no time for cannot be told from an old one.
    assert _heard(_comment(HUMAN_ID, cid="1"), since=CREATED) is None
