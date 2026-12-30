"""How much of what a turn says its comment and its conversation hold. The runner cuts what it
reports, the broker what it writes and the operator what it posts, so all take it from here.
"""

from __future__ import annotations

from agentic_operator.common.i18n import _
from agentic_operator.models.crd import TurnReport

# The most of an agent's text a turn's comment shows. The report carries no more than this
# either: it travels in the conversation's status, whose size the API server bounds. A plan is
# not text: the operator draws it whole from the report's plan, beside this.
MAX_COMMENT_CHARS = 6000
# The most of what else a report says: why the turn broke, each reason its plan was refused, and
# the titles of the newest commits it added -- a turn that merges a branch can add thousands.
MAX_DETAIL_CHARS = 4000
MAX_REASON_CHARS = 1000
MAX_COMMITS = 50
MAX_TITLE_CHARS = 200


def bounded(text: str) -> str:
    """``text`` cut to what a turn's comment may hold, saying so where it was cut. Cutting
    what this returns again changes nothing, so the operator applies it too."""
    if len(text) <= MAX_COMMENT_CHARS:
        return text
    return text[:MAX_COMMENT_CHARS] + "\n\n" + _("... (truncated)")


def fitted(report: TurnReport) -> TurnReport:
    """``report`` with its texts cut to what its conversation can hold. An agent's text, an
    exception's and a commit's title have no bound of their own, and a report too long is not
    read (``broker.report.LIMIT``): the conversation would lose what the turn did over a list of
    titles. The runner sends every report so. The broker writes none otherwise, whatever the
    pod sent; cutting what this returns again changes nothing. A plan has bounds of its own
    (``models.plan``) and is never cut."""
    return report.model_copy(update={
        "comment": report.comment and bounded(report.comment),
        "detail": report.detail and _cut(report.detail, MAX_DETAIL_CHARS),
        "reasons": [_cut(reason, MAX_REASON_CHARS) for reason in report.reasons],
        "commits": [_cut(title, MAX_TITLE_CHARS) for title in report.commits[-MAX_COMMITS:]],
    })


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[:most - 3] + "..."
