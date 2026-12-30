import base64
import hashlib
import hmac
import json
import logging
import time

import pytest

from agentic_operator.providers.base import WebhookVerificationError
from agentic_operator.providers.gitlab import GitLabClient

# A GitLab signing token: "whsec_" + base64 key.
SIGNING_TOKEN = "whsec_" + base64.b64encode(b"test-signing-key-0123456789").decode()


def _client() -> GitLabClient:
    # Construction does not touch the network; webhook parsing is fully offline.
    return GitLabClient(base_url="https://gitlab.com", project_id="123", token="t")


def sign(
    body: bytes,
    token: str = SIGNING_TOKEN,
    message_id: str = "msg_1",
    timestamp: int | None = None,
) -> dict[str, str]:
    """Build Standard-Webhooks headers the way GitLab does."""
    ts = str(int(time.time()) if timestamp is None else timestamp)
    key = base64.b64decode(token.removeprefix("whsec_"))
    digest = hmac.new(key, f"{message_id}.{ts}.".encode() + body, hashlib.sha256).digest()
    return {
        "webhook-id": message_id,
        "webhook-timestamp": ts,
        "webhook-signature": "v1," + base64.b64encode(digest).decode(),
        "X-Gitlab-Event": "Issue Hook",
    }


def _body(payload: dict) -> bytes:
    return json.dumps(payload).encode()


ISSUE = {
    "object_kind": "issue",
    "user": {"username": "alice"},
    "project": {"id": 123},
    "labels": [{"title": "ai-agent"}],
    "object_attributes": {"iid": 7, "action": "open", "title": "X"},
}


def _labeled(user: dict) -> dict:
    """An issue-update webhook that adds the trigger label, as GitLab sends it."""
    return {
        **ISSUE,
        "user": user,
        "object_attributes": {"iid": 7, "action": "update", "title": "X"},
        "changes": {"labels": {"previous": [], "current": [{"title": "ai-agent"}]}},
    }


# --- who triggered ---------------------------------------------------------------------------


def test_a_label_event_names_the_account_that_applied_it():
    """Authorizing the label path rests entirely on this fact being available."""
    body = _body(_labeled({"username": "alice", "id": 4242}))
    ev = _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)
    assert ev is not None
    assert ev.kind == "triggered"
    assert ev.actor_identifier == "4242"


def test_an_event_without_a_user_id_reports_no_actor_rather_than_a_placeholder():
    """A tracker that will not name the actor must yield None, so the caller can fail closed."""
    body = _body(_labeled({"username": "alice"}))  # username only, no id
    ev = _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)
    assert ev is not None
    assert ev.actor == "alice"
    assert ev.actor_identifier is None


# --- signature verification -----------------------------------------------------------------


def test_accepts_valid_signature():
    body = _body(ISSUE)
    ev = _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)
    assert ev is not None and ev.work_item_id == "7"


def test_a_signature_that_is_not_ascii_is_a_wrong_one():
    """Headers arrive as Latin-1, and what is in one is the sender's to choose: this raised a
    TypeError, a 500 for a request nobody had signed."""
    body = _body(ISSUE)
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(
            {**sign(body), "webhook-signature": "v1,\xe9"}, body, SIGNING_TOKEN)


def test_rejects_wrong_signing_token():
    body = _body(ISSUE)
    other = "whsec_" + base64.b64encode(b"a-different-key-9876543210").decode()
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(sign(body, token=other), body, SIGNING_TOKEN)


def test_rejects_tampered_body():
    """The signature covers the payload, so a modified body must not verify."""
    headers = sign(_body(ISSUE))
    tampered = _body({**ISSUE, "object_attributes": {**ISSUE["object_attributes"], "iid": 999}})
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(headers, tampered, SIGNING_TOKEN)


def test_rejects_stale_timestamp_replay():
    body = _body(ISSUE)
    old = int(time.time()) - 3600
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(sign(body, timestamp=old), body, SIGNING_TOKEN)


def test_rejects_missing_signature_header():
    body = _body(ISSUE)
    headers = sign(body)
    del headers["webhook-signature"]
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(headers, body, SIGNING_TOKEN)


def test_legacy_secret_token_is_not_accepted():
    """The plaintext X-Gitlab-Token path is removed; it must not authenticate a request."""
    body = _body(ISSUE)
    with pytest.raises(WebhookVerificationError):
        _client().verify_and_parse_webhook(
            {"X-Gitlab-Token": SIGNING_TOKEN}, body, SIGNING_TOKEN)


def test_signature_headers_are_case_insensitive():
    body = _body(ISSUE)
    headers = {k.upper(): v for k, v in sign(body).items()}
    ev = _client().verify_and_parse_webhook(headers, body, SIGNING_TOKEN)
    assert ev is not None


def test_accepts_when_multiple_signatures_sent():
    body = _body(ISSUE)
    headers = sign(body)
    headers["webhook-signature"] = "v1,AAAA " + headers["webhook-signature"]
    ev = _client().verify_and_parse_webhook(headers, body, SIGNING_TOKEN)
    assert ev is not None


# --- payload parsing ------------------------------------------------------------------------


def test_parses_issue_open():
    body = _body(ISSUE)
    ev = _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)
    assert ev is not None
    assert ev.kind == "triggered"
    assert ev.work_item_id == "7"
    assert ev.actor == "alice"
    assert "ai-agent" in ev.labels


def test_parses_note_commented():
    payload = {
        "object_kind": "note",
        "user": {"username": "bob"},
        "project": {"id": 123},
        "issue": {"iid": 9, "labels": []},
        "object_attributes": {"noteable_type": "Issue", "note": "/go", "system": False},
    }
    body = _body(payload)
    ev = _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)
    assert ev is not None
    assert ev.kind == "commented"
    assert ev.comment_body == "/go"
    assert ev.work_item_id == "9"


def test_ignores_system_note():
    payload = {
        "object_kind": "note",
        "project": {"id": 123},
        "issue": {"iid": 9},
        "object_attributes": {"noteable_type": "Issue", "note": "added label", "system": True},
    }
    body = _body(payload)
    assert _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is None


def _note(internal: bool, state: str = "opened", confidential_issue: bool = False) -> dict:
    """A comment's webhook as GitLab 19 sends it. ``event_type`` is ``confidential_note`` for an
    internal note and for every comment on a confidential issue alike: only the note's own
    ``internal`` tells the two apart (lib/gitlab/hook_data/note_builder.rb)."""
    return {
        "object_kind": "note",
        "event_type": "confidential_note" if internal or confidential_issue else "note",
        "user": {"username": "bob", "id": 10},
        "project": {"id": 123},
        "issue": {"iid": 9, "labels": [{"title": "ai-agent"}], "state": state,
                  "confidential": confidential_issue},
        "object_attributes": {"id": 5, "noteable_type": "Issue", "note": "the customer is Acme",
                              "system": False, "internal": internal, "action": "create"},
    }


def test_an_internal_note_wakes_nothing(caplog):
    """The thread the operator reads leaves it out, so a wake it caused would be read as
    whoever commented last before it. The log says why the comment did nothing."""
    with caplog.at_level(logging.INFO):
        assert _parse(_note(internal=True)) is None
    [line] = [r for r in caplog.records if "internal note" in r.getMessage()]
    assert line.__dict__["context"] == {"issue": "9", "actor": "10"}
    assert "Acme" not in caplog.text


def test_a_comment_on_a_confidential_issue_is_a_comment():
    """Read by everyone who may read the issue. Taken for internal, no comment would ever move
    the work of a confidential issue on."""
    ev = _parse(_note(internal=False, confidential_issue=True))
    assert ev is not None and ev.kind == "commented"


def test_an_internal_note_on_a_closed_issue_still_says_it_is_closed():
    ev = _parse(_note(internal=True, state="closed"))
    assert ev is not None and ev.kind == "resolved"


def test_ignores_unrelated_hook():
    body = _body({"object_kind": "push", "ref": "refs/heads/main"})
    assert _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is None


# --- issue state, not just the action verb ---------------------------------------------------
#
# The action says what just happened; the state says where the work item now IS. Mapping only
# the action leaves the lifecycle half-mapped: every payload GitLab sends about a CLOSED issue
# other than the close itself was read as live work.


def _issue(action: str, state: str | None = None, **extra) -> dict:
    attrs: dict = {"iid": 7, "action": action, "title": "X"}
    if state is not None:
        attrs["state"] = state
    return {**ISSUE, "object_attributes": attrs, **extra}


def _parse(payload: dict):
    body = _body(payload)
    return _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN)


def test_editing_a_closed_issue_does_not_look_like_live_work():
    """Relabelling a closed issue used to read as `labeled`, which STARTS a paid conversation."""
    ev = _parse(_issue("update", "closed",
                       changes={"labels": {"previous": [], "current": [{"title": "ai-agent"}]}}))
    assert ev is not None and ev.kind == "resolved"


def test_any_update_to_a_closed_issue_is_still_resolved():
    ev = _parse(_issue("update", "closed"))
    assert ev is not None and ev.kind == "resolved"


def test_a_comment_on_a_closed_issue_does_not_start_a_turn():
    """A closed work item is finished. Talking about it must not spend money on it."""
    ev = _parse({
        "object_kind": "note",
        "user": {"username": "bob"},
        "project": {"id": 123},
        "issue": {"iid": 9, "labels": [], "state": "closed"},
        "object_attributes": {"noteable_type": "Issue", "note": "thanks", "system": False},
    })
    assert ev is not None and ev.kind == "resolved"


def test_a_comment_on_an_open_issue_is_still_a_comment():
    """The counterweight: if everything resolved, the mapping would not be a mapping."""
    ev = _parse({
        "object_kind": "note",
        "user": {"username": "bob"},
        "project": {"id": 123},
        "issue": {"iid": 9, "labels": [], "state": "opened"},
        "object_attributes": {"noteable_type": "Issue", "note": "/go", "system": False},
    })
    assert ev is not None and ev.kind == "commented"


def test_closing_resolves_even_when_the_payload_omits_state():
    """Missing state must never be read as closed -- the safe direction is to keep working."""
    assert _parse(_issue("close")).kind == "resolved"
    assert _parse(_issue("open")).kind == "triggered"


def test_an_unknown_action_on_a_closed_issue_still_resolves():
    """Where the work item IS outranks a verb this driver has never heard of."""
    ev = _parse(_issue("something_new", "closed"))
    assert ev is not None and ev.kind == "resolved"


# --- the boundary carries three kinds, not six -----------------------------------------------


def test_the_operator_vocabulary_is_exactly_three_kinds():
    """One kind per outcome. Four names for "start it" invited a search for a distinction
    that was never there -- every one of them was handled identically."""
    from typing import get_args

    from agentic_operator.models.events import EventKind

    assert set(get_args(EventKind)) == {"triggered", "commented", "resolved"}


def test_every_gitlab_action_that_starts_work_crosses_as_one_kind():
    """The driver still knows GitLab's four verbs apart; the operator is not told which."""
    for action in ("open", "reopen", "update"):
        assert _parse(_issue(action, "opened")).kind == "triggered", action
    relabelled = _parse(_issue("update", "opened",
                               changes={"labels": {"previous": [], "current": []}}))
    assert relabelled.kind == "triggered"


def test_only_the_labels_an_event_applies_count_as_added():
    """Editing an issue that already carries the trigger is not a request for work, so the
    driver reports which labels the event applied, not merely which the issue carries."""
    edited = _parse(_issue("update", "opened",
                           changes={"description": {"previous": "a", "current": "b"}}))
    assert edited.labels == ["ai-agent"] and edited.labels_added == []
    relabelled = _parse(_issue("update", "opened", changes={"labels": {
        "previous": [{"title": "bug"}], "current": [{"title": "bug"}, {"title": "ai-agent"}]}}))
    assert relabelled.labels_added == ["ai-agent"]
    for action in ("open", "reopen"):  # the issue arrives carrying its labels
        assert _parse(_issue(action, "opened")).labels_added == ["ai-agent"], action


def test_the_driver_still_refuses_verbs_it_does_not_know():
    """Collapsing the kinds must not turn the allow-list into "accept anything"."""
    assert _parse(_issue("something_new", "opened")) is None


# --- whose project the hook is from -----------------------------------------------------------


def test_a_hook_from_another_project_is_dropped_and_logged(caplog):
    """A workspace was its URL and its signing token, and nothing else tied an event to it: a
    hook from another project signed with this token -- a group hook, or one URL and token on
    two projects -- acted on this workspace's issue with the same number."""
    body = _body({**ISSUE, "project": {"id": 456}})
    with caplog.at_level(logging.WARNING):
        assert _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is None
    [dropped] = [r for r in caplog.records if "another project" in r.getMessage()]
    assert dropped.context == {"event_project": 456, "workspace_project": "123"}


def test_a_workspace_named_by_path_takes_hooks_from_that_path_in_any_case():
    client = GitLabClient(base_url="https://gitlab.com", project_id="Group/Proj", token="t")
    body = _body({**ISSUE, "project": {"id": 9, "path_with_namespace": "group/proj"}})
    assert client.verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is not None


def test_a_workspace_named_by_path_drops_another_path():
    client = GitLabClient(base_url="https://gitlab.com", project_id="group/proj", token="t")
    body = _body({**ISSUE, "project": {"id": 9, "path_with_namespace": "group/other"}})
    assert client.verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is None


def test_a_hook_without_a_project_is_dropped():
    """Fails closed: an event that does not say whose it is is no workspace's."""
    body = _body({key: value for key, value in ISSUE.items() if key != "project"})
    assert _client().verify_and_parse_webhook(sign(body), body, SIGNING_TOKEN) is None
