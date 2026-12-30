"""Asking OPA (README.md#the-decision-flow).

OPA holds the policy -- the operator's catalog, engine and validator, and the admin's flow --
and is the only thing that decides. Nothing here decides anything: each method asks one
question and returns the answer. An answer that cannot be had, or is not the shape the question
promises, raises ``PolicyError``, and a caller that gets one does nothing -- fail closed.

Read-only on purpose. The policy reaches OPA as files, checked before it can decide; there is
no method here that writes to OPA.
"""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from typing import Any


class PolicyError(Exception):
    """OPA could not be asked, or did not answer what was asked."""


class Opa:
    def __init__(self, url: str, timeout: float = 2.0) -> None:
        self._url = url.rstrip("/")
        self._timeout = timeout

    def decide(
        self,
        state: str,
        event: str,
        facts: Mapping[str, str],
        person: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """What ``event`` does in ``state``: OPA's decision document (README.md#the-decision-flow).

        ``person`` is the standing of whoever the rule that answers rests on. Leave it out the
        first time; when the answer is ``needs-person``, ask again with it.
        """
        question: dict[str, Any] = {"state": state, "event": event, "facts": dict(facts)}
        if person is not None:
            question["person"] = dict(person)
        answer = self._ask("agentic/engine/decision", question)
        if not isinstance(answer, dict) or not isinstance(answer.get("outcome"), str):
            raise PolicyError(f"OPA's decision is not a decision: {answer!r}")
        return answer

    def guidance(self, state: str, facts: Mapping[str, str]) -> list[dict[str, Any]]:
        """What a person can do from ``state``, and what each move needs."""
        answer = self._ask("agentic/engine/guidance", {"state": state, "facts": dict(facts)})
        if not isinstance(answer, list) or not all(isinstance(g, dict) for g in answer):
            raise PolicyError(f"OPA's guidance is not a list of moves: {answer!r}")
        return answer

    def catalog(self) -> dict[str, Any]:
        """The vocabulary OPA holds: what each state and event is (catalog.yaml)."""
        answer = self._ask("agentic/catalog", {})
        if not isinstance(answer, dict) or not isinstance(answer.get("states"), dict):
            raise PolicyError("OPA holds no catalog")
        return answer

    def facts_read(self) -> set[str]:
        """The facts the flow's rules test."""
        answer = self._ask("agentic/engine/facts_read", {})
        if not isinstance(answer, list):
            raise PolicyError(f"OPA's facts_read is not a list: {answer!r}")
        return {str(fact) for fact in answer}

    def revision(self) -> str:
        """Which policy OPA holds, as a short hash of its flow, catalog and Rego.

        Logged with every decision and recorded with every transition, so a decision can be
        traced to the policy that made it.
        """
        flow = self._ask("agentic/flow", {})
        catalog = self.catalog()
        modules = self._get("policies")
        texts = sorted(m.get("raw", "") for m in modules) if isinstance(modules, list) else []
        document = json.dumps({"flow": flow, "catalog": catalog, "rego": texts}, sort_keys=True)
        return hashlib.sha256(document.encode()).hexdigest()[:12]

    def healthy(self) -> bool:
        try:
            with urllib.request.urlopen(f"{self._url}/health", timeout=self._timeout):
                return True
        except (urllib.error.URLError, OSError):
            return False

    def errors(self) -> list[dict[str, Any]]:
        """Everything wrong with the flow OPA holds; empty when it is valid."""
        answer = self._ask("agentic/validate/errors", {})
        if not isinstance(answer, list) or not all(isinstance(e, dict) for e in answer):
            raise PolicyError(f"OPA's validation is not a list of errors: {answer!r}")
        return answer

    def _ask(self, path: str, question: Mapping[str, Any]) -> Any:
        request = urllib.request.Request(
            f"{self._url}/v1/data/{path}",
            data=json.dumps({"input": question}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:
                document = json.load(response)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise PolicyError(f"could not ask OPA for {path}: {type(exc).__name__}: {exc}") from exc
        if not isinstance(document, dict) or "result" not in document:
            # Undefined: the policy is not loaded, or does not define what was asked.
            raise PolicyError(f"OPA has no answer for {path}")
        return document["result"]

    def _get(self, path: str) -> Any:
        try:
            with urllib.request.urlopen(f"{self._url}/v1/{path}", timeout=self._timeout) as r:
                document = json.load(r)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise PolicyError(f"could not read OPA's {path}: {type(exc).__name__}") from exc
        return document.get("result") if isinstance(document, dict) else None
