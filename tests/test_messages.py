"""What the operator and the runner say to people goes through gettext.

The owner's rule: text a person reads is localised, even while it exists in one language, so a
translation needs no code change. Each message is checked to come out of ``_()`` -- one written
as a bare string would read fine in English and stay English forever.
"""


from __future__ import annotations

import pytest

from agentic_operator.common import text as common_text
from agentic_operator.operator import messages
from agentic_operator.runner import messages as runner_messages


@pytest.fixture
def marked(monkeypatch):
    """Translate everything into a marked form, so untranslated text stands out."""
    monkeypatch.setattr(messages, "_", lambda text: f"<<{text}>>")
    monkeypatch.setattr(runner_messages, "_", lambda text: f"<<{text}>>")
    monkeypatch.setattr(common_text, "_", lambda text: f"<<{text}>>")


def test_the_other_messages_are_translatable(marked):
    guidance = [{"event": "commented", "rule": "r", "requires": "member", "run": "next-step"},
                {"event": "approval-command", "rule": "a", "requires": "approver",
                 "to": "plan-approved"}]
    texts = [
        messages.approved(True, ""),
        messages.approved(False, "after").split("\n\n")[0],
        *messages.halted("why", "", stopped=True).split("\n\n")[::2],
        *messages.next_steps(guidance, "/go").split("\n"),
        messages.next_steps([], None),
        *messages.next_steps(guidance, "/go", spent=True).split("\n\n"),
        messages.no_plan("", has_one=False), messages.no_plan("", has_one=True),
        messages.merge_request_title("Expose metrics"),
        *messages.merge_request_ready("https://mr/1", "agentic/issue-7", False, "").split("\n\n"),
        messages.merge_request_ready("https://mr/1", "agentic/issue-7", True, "").split("\n\n")[0],
        *[part for reason, facts in (
            ("budget-exhausted", {"spent": 5.1, "cap": 5.0, "currency": "USD"}),
            ("no-model", {"role": "engineer", "level": "3"}),
            ("no-planner", {}), ("too-large", {"size": 2_000_000, "limit": 1_048_576}),
            ("thread-edited", {"count": 1, "ids": "5"}),
            ("something-else", {}))
          for part in messages.not_started(reason, facts, "").split("\n\n")],
        runner_messages.cut_off("the agent produced no result"),
        messages.merge_request(["feat: x"] * 60).split("\n\n")[0],
        messages.merge_request(["feat: x"] * 60).split("\n\n")[2],
        messages.merge_request([]),
        runner_messages.outcome_unknown(), runner_messages.plan_unreadable(),
        runner_messages.outcome_unknown_note(["x"]).split("\n")[1],
        runner_messages.no_result(), runner_messages.errored("error_x"),
        runner_messages.budget_exhausted(), runner_messages.turn_cap_reached(3),
        messages.thread_edited(1, "5"),
        messages.comment_not_posted("ConnectionError"),
        messages.turn_comment("Engineer", 1, "x", 0.2, "USD").split("\n")[-1],
        messages.turn_comment("Engineer", 1, "x", None, "USD").split("\n")[-1],
        messages.turn_comment("Engineer", 1, "x", 0.2, "USD", capped=(5.1, 5.0)).split("\n")[-1],
        common_text.bounded("x" * 7000).split("\n")[-1],
    ]
    for text in texts:
        assert text.startswith("<<"), text
