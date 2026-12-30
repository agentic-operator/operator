"""What a scenario drives: one issue on one workspace's code host, the conversation it starts,
and the record the run keeps of both. Every wait goes through ``wait_for``, its timeout saying
what the conversation looked like."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

from agentic_operator.common import attribution
from e2e.harness import NotExercised, records
from e2e.harness.cluster import Cluster
from e2e.harness.host import Host, ModelLog
from e2e.harness.records import Record, Turn
from e2e.harness.waits import wait_for
from e2e.mock.scripts import fenced

T = TypeVar("T")
TRIGGER = "ai-agent"
# A turn's deadline: the mocked model answers in milliseconds, the real one in minutes.
TURN_TIMEOUT = {"mocked": 180.0, "live": 600.0}
NOTE_TIMEOUT = 60.0


class Stack:
    """The stack bootstrap set up, as ``out/e2e/<profile>/stack.json`` describes it."""

    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text())
        self.data, self.profile = data, str(data["profile"])
        self.namespace, self.receiver = str(data["namespace"]), str(data["receiver"])
        self.cluster = Cluster(data["kubeconfig"], self.namespace)
        logged = self.profile == "mocked"
        self.hosts = {name: Host(url, data["tokens"][name], logged)  # each host's own tokens
                      for name, url in data["hosts"].items()}
        self.model = ModelLog(data.get("model") if logged else None)
        self.workspaces: dict[str, dict[str, Any]] = data["workspaces"]
        self.marker_key, self.secrets = str(data["marker_key"]), records.secrets_of(data)
        self.turn_timeout = TURN_TIMEOUT[self.profile]


class Scenario:
    def __init__(self, stack: Stack, record: Record, workspace: str = "main") -> None:
        self.stack, self.record, self.workspace = stack, record, workspace
        found = stack.workspaces[workspace]
        self.project, self.host = str(found["project"]), stack.hosts[found["host"]]
        self.issue: int | None = None
        self.title = ""

    @property
    def conversation(self) -> str:
        return f"{self.workspace}-issue-{self.issue}"

    @property
    def branch(self) -> str:
        return f"agent/issue-{self.issue}"

    # --- what a person does ---------------------------------------------------------------

    def open(self, title: str, script: list[dict[str, Any]] | None = None, *,
             by: str = "alice", labelled: bool = True, task: str | None = None) -> int:
        """A new issue, labelled to start the work: its script in the description for the
        mocked model, or -- for the real one, which follows no script -- ``task`` in words, as
        a person writes it."""
        self.title = title
        description = task if task is not None else "Scripted for the end-to-end suite.\n\n" + (
            fenced(script) if script else "Nothing to do.")
        self.issue = self.host.new_issue(self.project, title, description, by=by,
                                         labels=[TRIGGER] if labelled else [])
        self.record.issue, self.record.conversation = self.issue, self.conversation
        return self.issue

    def comment(self, body: str, *, by: str = "alice", internal: bool = False) -> int:
        """A comment, or an ``internal`` note: only the project's team reads it."""
        assert self.issue is not None, "no issue opened"
        return self.host.comment(self.project, self.issue, body, by=by, internal=internal)

    def ask(self, text: str, script: list[dict[str, Any]], *, by: str = "alice",
            last_line: str | None = None) -> int:
        """A comment carrying the next planning turn's script, ending with ``last_line``."""
        body = f"{text}\n\n{fenced(script)}"
        return self.comment(body if last_line is None else f"{body}\n{last_line}", by=by)

    # --- what there is --------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        found = self.stack.cluster.conversation(self.conversation) or {}
        status: dict[str, Any] = found.get("status") or {}
        return status

    def notes(self) -> list[dict[str, Any]]:
        assert self.issue is not None, "no issue opened"
        return self.host.notes(self.project, self.issue)

    def wait(self, what: str, check: Callable[[], T | None],
             timeout: float | None = None) -> T:
        """``check``'s first answer, by ``timeout`` -- a turn's deadline unless given."""
        return wait_for(f"{what} ({self.conversation})", check,
                        timeout=timeout or self.stack.turn_timeout,
                        context=lambda: self.stack.cluster.describe(self.conversation))

    def turn(self, number: int, *, timeout: float | None = None) -> dict[str, Any]:
        """Turn ``number``, once it reported, the operator posted its comment, and the decision
        on it was written: the next turn started, or the conversation parked or stopped. The
        operator hands a merge request over and says so before it writes that decision, so a
        read after this sees what the operator made of the turn, not the moment before.
        Recorded.

        An automatic advance can replace a turn as the last within seconds -- a mocked turn
        takes about three -- too fast to be sure to see: a middle turn is ``passed_turn``'s."""

        def reported() -> dict[str, Any] | None:
            status = self.status()
            last = status.get("lastTurn") or {}
            decided = (int(status.get("turn") or 0) > number
                       or status.get("phase") != "Running")
            return (last if last.get("turn") == number and last.get("commentId") and decided
                    else None)

        last = self.wait(f"turn {number} reported, posted and decided", reported, timeout)
        pushed = self.status().get("lastPush") or {}
        self._record(number, last.get("outcome"), int(last["commentId"]),
                     [str(pushed["commit"])] if pushed.get("turn") == number else [])
        return last

    def passed_turn(self, number: int) -> dict[str, Any]:
        """Turn ``number`` after a later turn replaced it as the last: what persists of it. Its
        comment -- the operator's note whose verified marker names the turn -- and whether
        that comment says it pushed; the step it ran, and the commit, while the last push is
        still its. Recorded."""

        def posted() -> dict[str, Any] | None:
            for note in self.notes():
                marker = attribution.parse(str(note["body"]), self.stack.marker_key)
                if marker is not None and marker.verified and marker.turn == number:
                    return note
            return None

        note = self.wait(f"turn {number}'s comment", posted)
        status = self.status()
        step: dict[str, Any] = next((s for s in status.get("plan") or []
                                     if str(s.get("commentId")) == str(note["id"])), {})
        pushed = status.get("lastPush") or {}
        commits = [str(pushed["commit"])] if pushed.get("turn") == number else []
        self._record(number, step.get("state"), int(note["id"]), commits)
        return {"turn": number, "commentId": str(note["id"]), "step": step,
                "pushed": "\n_Pushed " in f"\n{note['body']}", "commits": commits}

    def _record(self, number: int, outcome: str | None, note: int, commits: list[str]) -> None:
        job = self.stack.cluster.job(self.conversation, number)
        # A turn's Job is <conversation>-<role>-l<level>-t<turn> (common/jobs.py).
        name = str(job["metadata"]["name"]) if job else ""
        self.record.turns.append(Turn(
            number=number, role=name.split("-")[-3] if name else "", job=name,
            outcome=outcome, notes=[note], commits=commits))
        self.record.turns.sort(key=lambda kept: kept.number)  # stable: a reopened 1 stays after

    def note(self, prefix: str, *, after: int = 0,
             timeout: float = NOTE_TIMEOUT) -> dict[str, Any]:
        """The first note after note ``after`` whose text starts with ``prefix``."""

        def found() -> dict[str, Any] | None:
            return next((n for n in self.notes()
                         if int(n["id"]) > after and str(n["body"]).startswith(prefix)), None)

        return self.wait(f"a note starting {prefix!r}", found, timeout)

    @contextmanager
    def logged(self) -> Iterator[None]:
        """An assertion on a request log: in the live run, which has none, recorded as not
        exercised. In the mocked run the log is the evidence, and a missing one fails."""
        try:
            yield
        except NotExercised as missing:
            if self.stack.profile == "mocked":
                raise AssertionError(f"the mocked run must exercise this: {missing}") from missing
            self.record.not_exercised.append(str(missing))
