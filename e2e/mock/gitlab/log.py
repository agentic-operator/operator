"""What reached the mocked GitLab, and what it sent: the evidence a scenario asserts on.

Entries, in order, each with an ``id`` and ``at`` (UTC) and a ``kind``:

- ``rest``: an API call -- ``method``, ``path``, ``account``, ``status``;
- ``git``: a git request -- ``method``, ``path``, ``service``, ``account``, ``status``, and for a
  push the ``refs`` it changed, ref to new commit (None for a deleted ref);
- ``change``: what changed -- ``change`` (``issue.update``, ``note.create``,
  ``merge_request.open``, ...), ``project``, ``actor``, ``issue``, ``note``, ``merge_request``;
- ``hook``: a webhook sent -- ``url``, ``event``, ``project``, ``status`` (the receiver's answer)
  or ``error``.

Served at ``/_e2e/requests?since=<id>``, outside ``/api/v4``, so no provider calls it by accident.
"""

from __future__ import annotations

import threading
from typing import Any

from e2e.mock.gitlab.state import now


class RequestLog:
    def __init__(self) -> None:
        self._entries: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def add(self, **entry: Any) -> int:
        with self._lock:
            entry_id = len(self._entries) + 1
            self._entries.append({"id": entry_id, "at": now(), **entry})
            return entry_id

    def since(self, entry_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(entry) for entry in self._entries if entry["id"] > entry_id]
