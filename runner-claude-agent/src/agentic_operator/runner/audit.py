"""What a turn's agent did, as audit records on the runner's stdout.

The runner hands every message of the agent's run to ``Audit``, which writes one JSON line per
block at the workspace's ``auditLogsVerbosity``: ``none`` writes nothing; ``actions`` each tool
call and what it acted on, and whether it failed, never what it carried; ``full`` everything the
agent was given and did. The cluster's log pipeline keeps the lines; the operator keeps nothing.

The records go through a logger of their own, ``agentic_operator.audit``, which does not reach
the root logger and is not subject to ``LOG_LEVEL``: the workspace's level alone decides.

Two things hold at every level. The secrets the pod holds -- its issue's model key, and the
broker's token, which the kubelet rotates during a long turn, so it is found by its shape --
never reach a record. And a record fits one container log line: containerd splits a longer one
into parts that a collector may keep as separate, unparseable lines.

The records are the agent's pod's own account: the runner and its agent are one user, and an
agent allowed a shell can write lines that look like these (docs/DESIGN.md#threat-model).
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from collections.abc import Mapping
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ServerToolResultBlock,
    ServerToolUseBlock,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from agentic_operator.common import jobs
from agentic_operator.common.logging import JsonFormatter, get_logger
from agentic_operator.models.crd import AuditLogsVerbosity

LOGGER = "agentic_operator.audit"

# The keys of a tool's input that name what it acts on, as the CLI the runner ships (2.1.358)
# spells them: a file, a notebook, a directory or search pattern, a command, a URL, a search, a
# skill, a subagent. Every other key -- a Write's content, an Edit's strings, a fetch's prompt --
# is what the tool carried, which ``actions`` leaves out.
TARGET_KEYS = ("file_path", "notebook_path", "path", "pattern", "command", "url", "query",
               "skill", "subagent_type")

# Under containerd's 16 KiB line, with room for the newline and the runtime's own framing.
LINE_BYTES = 16_000
TARGET_CHARS = 1_000
REDACTED = "[redacted]"

# The broker's token is a JWT: a header and a payload that are JSON objects (eyJ is "{" in
# base64url), and a signature. Also any Anthropic key, whatever the pod's own is.
_SECRET_SHAPES = re.compile(
    r"eyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|sk-ant-[A-Za-z0-9_-]+"
)


def _marker(left_out: int) -> str:
    return f"... [{left_out} characters not logged]"


def redact(text: str, known: tuple[str, ...] = ()) -> str:
    """``text`` with every secret in ``known``, and every string shaped like the pod's secrets,
    replaced by ``[redacted]``."""
    for secret in known:
        text = text.replace(secret, REDACTED)
    return _SECRET_SHAPES.sub(REDACTED, text)


# Half of a UTF-16 pair. The CLI cuts a tool's output by UTF-16 units and can split an emoji;
# half of one is not valid UTF-8, and a line holding it cannot be written.
_HALF_PAIR = re.compile("[\ud800-\udfff]")


def _whole(text: str) -> str:
    """``text`` with any half of a UTF-16 pair replaced by U+FFFD."""
    return _HALF_PAIR.sub("�", text)


def _cut(text: str, keep: int) -> str:
    """``text`` cut to its first ``keep`` characters, saying how many were left out."""
    if len(text) <= keep:
        return text
    return text[:keep] + _marker(len(text) - keep)


def _strings(value: Any, change: Any) -> Any:
    """``value`` with ``change`` applied to every string in it, keys too, however deep."""
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {change(str(key)): _strings(item, change) for key, item in value.items()}
    if isinstance(value, list):
        return [_strings(item, change) for item in value]
    return value


def _size(value: Any) -> int:
    """How many bytes ``value`` takes in a line, as the JSON formatter writes it."""
    return len(json.dumps(value, ensure_ascii=False, default=str).encode())


def _bytes(text: str) -> int:
    """How many bytes ``text`` takes as a JSON string in a line, without its quotes."""
    return _size(text) - 2


def _prefix(text: str, budget: int) -> str:
    """The longest start of ``text`` that takes at most ``budget`` bytes in a line: measured
    in bytes, so a script of wide characters keeps all the line has room for."""
    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if _bytes(text[:middle]) <= budget:
            low = middle
        else:
            high = middle - 1
    return text[:low]


def _get(value: Any, path: tuple[Any, ...]) -> Any:
    for key in path:
        value = value[key]
    return value


def _strings_in(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], str]]:
    """Every string value in ``value`` -- never a key -- with where it is."""
    if isinstance(value, str):
        return [(path, value)]
    items = value.items() if isinstance(value, dict) else enumerate(value) \
        if isinstance(value, list) else ()
    return [found for key, item in items for found in _strings_in(item, (*path, key))]


def _replace(value: Any, path: tuple[Any, ...], new: str) -> None:
    for key in path[:-1]:
        value = value[key]
    value[path[-1]] = new


def _result_text(content: str | list[dict[str, Any]] | None) -> str:
    """A tool's result as text: a list of blocks is its text, an image or any other block named
    by its type, never dumped."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return "\n".join(block.get("text", "") if block.get("type") == "text"
                     else f"[{block.get('type', 'block')}]" for block in content)


class Audit:
    """One turn's audit records, at ``verbosity``, each carrying ``context``: the turn's
    conversation, number, role, level and step."""

    def __init__(self, verbosity: AuditLogsVerbosity, context: Mapping[str, Any]) -> None:
        self.verbosity = verbosity
        self.context = dict(context)
        key = os.environ.get(jobs.ENV_MODEL_KEY, "")
        self.known = (key,) if key else ()
        self.log = logging.getLogger(LOGGER)
        # Set for each turn, on the stdout it writes to: one handler of its own, never the
        # root's, at a level LOG_LEVEL does not touch.
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        self.log.handlers[:] = [handler]
        self.log.propagate = False
        self.log.setLevel(logging.INFO)

    def prompt(self, system: str, user: str) -> None:
        """The prompts the agent was given: ``full`` only."""
        try:
            if self.verbosity == "full":
                self._write("prompt", {"system": system, "user": user})
        except Exception as exc:  # noqa: BLE001 -- a record lost must not cost the turn
            self._lost(exc)

    def message(self, message: Any) -> None:
        """One message of the agent's run: a record per block, as the level allows. Messages
        that are not the agent's work -- the CLI's system messages, the run's result, rate
        limits -- are the technical log's.

        Never raises: a record that cannot be written costs that record, never the agent's
        work, which the turn still delivers and reports."""
        try:
            self._message(message)
        except Exception as exc:  # noqa: BLE001 -- a record lost must not cost the turn
            self._lost(exc)

    def _lost(self, exc: Exception) -> None:
        # The error's type alone: its text can quote what the record held.
        _log.warning("an audit record could not be written", extra={"context": {
            "conversation": self.context.get("conversation"), "turn": self.context.get("turn"),
            "error": type(exc).__name__}})

    def _message(self, message: Any) -> None:
        if self.verbosity == "none":
            return
        if isinstance(message, AssistantMessage):
            by, blocks = "agent", message.content
        elif isinstance(message, UserMessage):
            if isinstance(message.content, str):
                self._text("user", message.content, message.parent_tool_use_id)
                return
            by, blocks = "user", message.content
        else:
            return
        for block in blocks:
            self._block(by, block, message.parent_tool_use_id)

    def _block(self, by: str, block: Any, parent: str | None) -> None:
        full = self.verbosity == "full"
        if isinstance(block, TextBlock):
            self._text(by, block.text, parent)
        elif isinstance(block, ThinkingBlock):
            if full:
                self._write("thinking", {"thinking": block.thinking}, parent)
        elif isinstance(block, (ToolUseBlock, ServerToolUseBlock)):
            fields: dict[str, Any] = {"tool": block.name, "id": block.id}
            if full:
                fields["input"] = block.input
            else:
                fields["target"] = {
                    key: _cut(self._clean(value), TARGET_CHARS)
                    for key in TARGET_KEYS
                    if isinstance(value := block.input.get(key), str)
                }
            self._write("tool-call", fields, parent)
        elif isinstance(block, ToolResultBlock):
            fields = {"id": block.tool_use_id, "error": bool(block.is_error)}
            if full:
                fields["content"] = _result_text(block.content)
            self._write("tool-result", fields, parent)
        elif isinstance(block, ServerToolResultBlock):
            kind = str(block.content.get("type", ""))
            fields = {"id": block.tool_use_id, "error": kind.endswith("_error")}
            if full:
                fields["content"] = block.content
            self._write("tool-result", fields, parent)

    def _text(self, by: str, text: str, parent: str | None) -> None:
        if self.verbosity == "full":
            self._write("text", {"text": text, "by": by}, parent)

    def _clean(self, text: str) -> str:
        """``text`` as a record may hold it: whole characters, no secret. Before any cut, so a
        cut never leaves half a secret behind."""
        return redact(_whole(text), self.known)

    def _write(self, kind: str, fields: dict[str, Any], parent: str | None = None) -> None:
        record: dict[str, Any] = {**self.context, "kind": kind,
                                  **_strings(fields, self._clean)}
        if parent:
            record["parent"] = parent
        self.log.info("audit", extra={"context": self._fitted(record)})

    def _fitted(self, record: dict[str, Any]) -> dict[str, Any]:
        """``record`` cut until its line fits ``LINE_BYTES``: its longest value first, to what
        the line has room for, saying how many characters were left out. Who and what the record
        is -- its turn, kind, tool and id -- is never cut. A record that still does not fit once
        every value is cut to its marker -- countless values, or long keys -- keeps only who and
        what, and says how large it was."""
        originals: dict[tuple[Any, ...], str] = {}  # each value cut, as it was
        spent: set[tuple[Any, ...]] = set()  # values cut to their marker alone
        while True:
            size = _size({"level": "INFO", "logger": LOGGER, "message": "audit",
                          "context": record})
            if size <= LINE_BYTES:
                return record
            values = {key: value for key, value in record.items() if key not in self._names}
            cuttable = [(_bytes(text), path) for path, text in _strings_in(values)
                        if path not in spent and _bytes(text) > _bytes(_marker(len(text)))]
            if not cuttable:
                return self._named(record, size)
            taking, path = max(cuttable, key=lambda found: found[0])
            original = originals.setdefault(path, _get(record, path))
            # What the value may take so the line fits, its marker included. Each cut shrinks
            # the line by at least what it was over, or leaves the value its marker alone.
            budget = taking - (size - LINE_BYTES) - _bytes(_marker(len(original)))
            kept = _prefix(original, budget) if budget > 0 else ""
            if not kept:
                spent.add(path)
            _replace(record, path, kept + _marker(len(original) - len(kept)))

    @property
    def _names(self) -> frozenset[str]:
        """The fields that say who and what a record is."""
        return frozenset({*self.context, "kind", "parent", "by", "tool", "id", "error"})

    def _named(self, record: dict[str, Any], size: int) -> dict[str, Any]:
        named = {key: value for key, value in record.items() if key in self._names}
        named["cut"] = f"a record of {size} bytes, not logged"
        return named


_log = get_logger(__name__)
