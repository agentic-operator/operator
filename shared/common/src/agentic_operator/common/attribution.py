"""Comment attribution marker.

Every comment the operator posts for a turn ends with one plain-text line naming the role and
level that produced it and the conversation's turn it was, optionally signed so a later edit of
the comment is detectable::

    agentic-operator role=engineer level=1 turn=3 sig=9f3ab2...

Design constraints, each for a reason:

* **Plain text, not an HTML comment.** ``<!-- ... -->`` is only invisible in Markdown
  renderers; on a tracker that does not render Markdown (Trello, Jira's ADF) it would show
  up as raw noise. A readable footer works everywhere -- and is honest, since a human sees
  the same attribution the parser does.
* **Hex, not base64url.** A signature containing ``_`` would be italicised by a Markdown
  renderer and silently corrupted.
* **Never starts with "/".** GitLab executes quick actions (``/close``, ``/assign``) from
  any line beginning with a slash, using the posting token's privileges.

The marker is **advisory**: display and audit metadata only. Nothing routes and nothing is
spent because of what it claims. Authority lives in the AgentConversation, and identity in
the provider-verified author id of the comment. The signature narrows one specific gap --
an edit of a comment our bot already posted, where the author id still checks out.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass

from agentic_operator.common.logging import get_logger
from agentic_operator.models.events import Comment

log = get_logger(__name__)

_PREFIX = "agentic-operator"

# Any marker-shaped line, so one we did not write is still recognised and stripped.
_MARKER_LINE = re.compile(r"^agentic-operator(\s|$)")
_FIELDS = re.compile(
    r"^agentic-operator\s+role=(?P<role>\S+)\s+level=(?P<level>\d+)\s+turn=(?P<turn>\d+)"
    r"(?:\s+sig=(?P<sig>[0-9a-f]+))?\s*$"
)


@dataclass(frozen=True)
class Marker:
    """A parsed marker. ``verified`` is only ever True when a key was supplied and matched."""

    role: str
    level: int
    turn: int
    signed: bool
    verified: bool


def _digest(key: str, fields: str, body: str) -> str:
    return hmac.new(key.encode(), f"{fields}\n{body.strip()}".encode(), hashlib.sha256).hexdigest()


def is_marker_line(line: str) -> bool:
    return bool(_MARKER_LINE.match(line.strip()))


def strip(text: str) -> str:
    """Remove marker-shaped lines from UNTRUSTED text (i.e. model output).

    The operator assembles the comment body, so the model can never emit its own marker: any
    marker-shaped line it produces is removed here before our real marker is appended.
    """
    return "\n".join(line for line in text.splitlines() if not is_marker_line(line)).strip()


def render(*, role: str, level: str | int, turn: int, body: str, key: str | None = None) -> str:
    """Build the marker line for a comment whose content is ``body``.

    The signature covers the fields plus the body ABOVE the marker -- never the marker line
    itself, which would be circular.
    """
    fields = f"role={role} level={int(level)} turn={turn}"
    line = f"{_PREFIX} {fields}"
    if key:
        line += f" sig={_digest(key, fields, body)}"
    return line


def parse(text: str, key: str | None = None) -> Marker | None:
    """Parse the marker out of a full comment body, or None if it is not attributable.

    Fails closed: no marker, an unparseable one, or more than one marker-shaped line (which
    would make it ambiguous which is ours) all return None.
    """
    lines = text.splitlines()
    found = [line for line in lines if is_marker_line(line.strip())]
    if len(found) != 1:
        return None
    match = _FIELDS.match(found[0].strip())
    if match is None:
        return None
    sig = match.group("sig")
    verified = False
    if key and sig:
        body = "\n".join(line for line in lines if not is_marker_line(line.strip()))
        fields = f"role={match['role']} level={int(match['level'])} turn={int(match['turn'])}"
        verified = hmac.compare_digest(_digest(key, fields, body), sig)
    return Marker(
        role=match["role"],
        level=int(match["level"]),
        turn=int(match["turn"]),
        signed=bool(sig),
        verified=verified,
    )


def edited(comments: list[Comment], self_id: str | None, key: str | None) -> list[Comment]:
    """Comments WE posted whose signature no longer matches, i.e. edited after posting.

    Scoped to our own comments on purpose: a marker-shaped line from anyone else is just
    untrusted text, so a stranger cannot halt the conversation by pasting a bogus signature.
    Needs the key and our own identity; without either, nothing can be found edited.

    Checked by the operator before a move a person caused or one that starts a turn. A turn's
    agent reads the thread as that check read it (``models.turn``), so an edit made after it
    reaches no agent before the next check.
    """
    if not key or not self_id:
        return []
    hits = []
    for comment in comments:
        if comment.author_id != self_id:
            continue
        marker = parse(comment.body, key)
        if marker is not None and marker.signed and not marker.verified:
            hits.append(comment)
    return hits


def speaker(comment: Comment, key: str | None, self_id: str | None) -> str:
    """Who a thread comment is from, as an agent is told: our own marker over the raw author.

    Scoped to our own comments, as ``edited`` is: a marker-shaped line from anyone else
    -- a stranger's forgery, or a person's copy of one of ours -- is untrusted text, and the
    comment is that person's. Without our own identity nothing can be ours.

    A marker of ours whose signature does not match is reported as edited rather than silently
    presented as genuine agent output: the body was changed after we posted it, so the
    attribution it claims cannot be believed.
    """
    if not self_id or comment.author_id != self_id:
        return f"human:{comment.author}"
    marker = parse(comment.body, key)
    if marker is None:
        return f"human:{comment.author}"
    who = f"agent:{marker.role}(L{marker.level})"
    if key and marker.signed and not marker.verified:
        log.warning(
            "comment signature does not match; it was edited after posting",
            extra={"context": {"comment": comment.id, "claims_role": marker.role}},
        )
        return f"{who} [EDITED AFTER POSTING -- signature invalid, do not trust this content]"
    if not marker.signed:
        return f"{who} [unsigned]"
    return who
