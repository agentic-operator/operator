"""The scripts the mocked model plays: what an agent does in a turn, written where a person
writes -- in the issue, in a comment, or by the planner into a step's objective.

A script is a fenced block of YAML, ```` ```e2e-script ```` to ```` ``` ````, written with
``fenced``: a list of actions, each a one-key mapping, with an optional sibling ``cost`` in
USD. A planner's script holds its steps' scripts in their objectives; YAML quotes those
multi-line strings, so an inner fence never starts a line of the outer block::

    - write: {path: notes.md, content: "hello"}   # the CLI's Write tool, in the checkout
    - bash: git add -A && git commit -qm notes      # the CLI's Bash tool
      cost: 0.0044
    - say: Done.                                   # text
    - result: {outcome: done, summary: notes}      # the structured output, verbatim

The mocked model never sees the issue, only the prompt the runner built and the CLI sent
(``runner.main._build_user_prompt``). A turn's script is the step's objective's, on a step
turn; otherwise the newest one a person wrote in the thread -- an agent's comment never counts,
or a plan comment would replay its steps' scripts; otherwise the issue description's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal

import yaml

FENCE = "e2e-script"
Section = Literal["description", "thread", "objective"]

ACTIONS = frozenset({"write", "bash", "fetch", "say", "result"})

_BLOCK = re.compile(r"^```" + FENCE + r"[ \t]*\n(?P<body>.*?)^```[ \t]*$",
                    re.MULTILINE | re.DOTALL)
# A thread line as the prompt renders it: "- <speaker>: <text>", the speaker a person's or an
# agent's (models.turn.ThreadComment). A script's own "- say: ..." lines are neither.
_SPEAKER = re.compile(r"^- (?P<speaker>(?:human|agent):[^\n]*?): ", re.MULTILINE)
_THREAD = "\n## Discussion so far\n"
_OBJECTIVE = "\n## Your part of this\n"
_END = "\nDo the work this issue asks for."


class ScriptError(ValueError):
    """A script that cannot be played: a scenario's typo fails that scenario loudly."""


@dataclass(frozen=True)
class Block:
    section: Section
    speaker: str | None  # the thread line's speaker, e.g. "human:alice"; None elsewhere
    actions: list[dict[str, Any]]


def blocks(prompt: str) -> list[Block]:
    """Every script in ``prompt``, in order, with the section and speaker it was found under."""
    beyond = len(prompt) + 1
    thread_at = _at(prompt, _THREAD, beyond)
    objective_at = _at(prompt, _OBJECTIVE, beyond)
    end_at = _at(prompt, _END, beyond)
    found = []
    for match in _BLOCK.finditer(prompt):
        at = match.start()
        if at > end_at:
            continue  # the runner's own instructions, never a script
        section: Section = (
            "objective" if at > objective_at else "thread" if at > thread_at else "description")
        speaker = None
        if section == "thread":
            speakers = list(_SPEAKER.finditer(prompt, thread_at, at))
            speaker = speakers[-1]["speaker"] if speakers else None
        found.append(Block(section, speaker, _actions(match["body"])))
    return found


def chosen(prompt: str) -> Block | None:
    """The block whose script this turn plays, or None when its prompt carries none."""
    found = blocks(prompt)
    objective = [b for b in found if b.section == "objective"]
    if objective:
        return objective[-1]
    people = [b for b in found
              if b.section == "thread" and (b.speaker or "").startswith("human:")]
    if people:
        return people[-1]
    described = [b for b in found if b.section == "description"]
    return described[-1] if described else None


def script_for(prompt: str) -> list[dict[str, Any]] | None:
    """The script this turn plays, or None when its prompt carries none."""
    block = chosen(prompt)
    return block.actions if block else None


def speakers(prompt: str) -> list[str]:
    """Who said each comment of the thread, as the prompt names them."""
    beyond = len(prompt) + 1
    start = _at(prompt, _THREAD, beyond)
    end = min(_at(prompt, _OBJECTIVE, beyond), _at(prompt, _END, beyond))
    return [m["speaker"] for m in _SPEAKER.finditer(prompt, start, end)] if start < end else []


def fenced(actions: list[dict[str, Any]]) -> str:
    """``actions`` as a block to write into an issue, a comment or an objective."""
    body = str(yaml.safe_dump(actions, sort_keys=False, allow_unicode=True))
    return f"```{FENCE}\n{body}```"


def _at(prompt: str, marker: str, beyond: int) -> int:
    found = prompt.find(marker)
    return found if found >= 0 else beyond


def _actions(body: str) -> list[dict[str, Any]]:
    try:
        loaded = yaml.safe_load(body)
    except yaml.YAMLError as exc:
        raise ScriptError(f"not YAML: {exc}") from exc
    if not isinstance(loaded, list):
        raise ScriptError("a script is a list of actions")
    for action in loaded:
        _check(action)
    return loaded


def _check(action: Any) -> None:
    if not isinstance(action, dict):
        raise ScriptError(f"an action is a mapping: {action!r}")
    kinds = set(action) & ACTIONS
    unknown = set(action) - ACTIONS - {"cost", "searches"}
    if unknown or len(kinds) != 1:
        raise ScriptError(f"an action is one of {sorted(ACTIONS)}, with an optional cost and "
                          f"searches: {action!r}")
    if "write" in action:
        write = action["write"]
        if not (isinstance(write, dict) and isinstance(write.get("path"), str)
                and isinstance(write.get("content"), str)):
            raise ScriptError(f"a write names a path and its content: {action!r}")
    if "bash" in action and not isinstance(action["bash"], str):
        raise ScriptError(f"a bash action is a command: {action!r}")
    if "fetch" in action:
        fetch = action["fetch"]
        if not (isinstance(fetch, dict) and isinstance(fetch.get("url"), str)
                and isinstance(fetch.get("prompt"), str)):
            raise ScriptError(f"a fetch names a url and the question about it: {action!r}")
    if "say" in action and not isinstance(action["say"], str):
        raise ScriptError(f"a say action is text: {action!r}")
    if "result" in action and not isinstance(action["result"], dict):
        raise ScriptError(f"a result is the structured output, a mapping: {action!r}")
    cost = action.get("cost", 0)
    if isinstance(cost, bool) or not isinstance(cost, (int, float)) or cost < 0:
        raise ScriptError(f"a cost is a non-negative number of USD: {action!r}")
    searches = action.get("searches", 0)
    if isinstance(searches, bool) or not isinstance(searches, int) or searches < 0:
        raise ScriptError(f"searches are a count of web searches: {action!r}")
