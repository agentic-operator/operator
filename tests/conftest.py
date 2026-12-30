"""The top-level tests: the repository's root, and the decision policy's OPA, from the operator's
tests (operator/tests/opa_server.py, on this suite's pythonpath)."""

from __future__ import annotations

from pathlib import Path

from opa_server import POLICY, engine, opa, opa_url, put_flow  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
