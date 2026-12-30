"""What GitLab runs as a quick action in a comment or a description, and what it keeps of the
text, for the tests.

GitLab 19.6.2's own extractor, ``lib/gitlab/quick_actions/extractor.rb``: ``\\r`` deleted, then a
line runs when it starts with ``/`` and a command's name, followed by a space and its argument,
or by the line's end; the line is taken out of what GitLab stores, and the text's end trimmed.
The names are GitLab CE 19.6.2's commands and substitutions, as its image defines them.

Wider than GitLab on purpose in where it reads: GitLab skips code, HTML and quote blocks and
inline code, and this reads every line. Narrower in one way: Ruby folds case through Unicode, so
GitLab reads ``/aßign`` as ``/assign`` -- runs nothing, since no command has that name, and takes
the line out of what it stores -- where Python's ``re`` matches no such line.
"""

from __future__ import annotations

import re

NAMES = (
    "add_child", "add_contacts", "add_email", "approve", "assign", "assign_reviewer", "award",
    "board_move", "clone", "close", "confidential", "convert_to_ticket", "copy_metadata",
    "create_merge_request", "done", "draft", "due", "duplicate", "epic", "estimate",
    "estimate_time", "internal_note", "label", "labels", "lock", "merge", "milestone", "move",
    "promote_to", "promote_to_incident", "react", "ready", "rebase", "relabel", "relate",
    "remove_child", "remove_contacts", "remove_due_date", "remove_email", "remove_estimate",
    "remove_label", "remove_milestone", "remove_parent", "remove_reviewer",
    "remove_time_estimate", "remove_time_spent", "remove_zoom", "reopen", "request_changes",
    "request_review", "reviewer", "run_pipeline", "set_parent", "severity", "shrug", "spend",
    "spend_time", "spent", "submit_review", "subscribe", "tableflip", "tag", "target_branch",
    "timeline", "title", "todo", "type", "unapprove", "unassign", "unassign_reviewer",
    "unlabel", "unlink", "unlock", "unsubscribe", "zoom",
)

# The extractor's pattern, in Python: Ruby's ^ and $ are always a line's.
_COMMAND = re.compile(
    r"^/(?P<cmd>" + "|".join(NAMES) + r")(?:[ ](?P<arg>[^\n]*))?(?:\s*\n|$)",
    re.IGNORECASE | re.MULTILINE,
)


def ran(text: str) -> list[tuple[str, str]]:
    """The quick actions GitLab would run in ``text``, in order: ``(name, argument)``."""
    return [(m["cmd"].lower(), (m["arg"] or "").strip())
            for m in _COMMAND.finditer(text.replace("\r", ""))]


def kept(text: str) -> str:
    """``text`` as GitLab stores it: each command's line taken out, the end trimmed."""
    return _COMMAND.sub("", text.replace("\r", "")).rstrip()
