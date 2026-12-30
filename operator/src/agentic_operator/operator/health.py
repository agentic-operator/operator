"""Readiness that reflects whether the operator can actually talk to the Kubernetes API.

The operator can be ``Running`` and pass its (process-level) liveness probe while kopf's watches
are broken -- e.g. an RBAC 403 on the CRD list -- leaving it silently inert. This module serves a
``/readyz`` endpoint that, on each probe, actively exercises the operator's OWN Kubernetes API
access (list CRDs + list its CRs) and reports NotReady when those calls do not return success. So a
broken API connection surfaces as NotReady/Degraded instead of green-but-dead.

Scope: it only ever calls the Kubernetes API server -- never Anthropic, GitLab, or any external
service. Readiness (not liveness) is used deliberately: a 403/unreachable API should pull the pod
out of service and show Degraded, not restart-thrash it (a restart cannot fix a permission error).
"""

from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from kubernetes import client
from kubernetes.client.exceptions import ApiException

from agentic_operator import kube
from agentic_operator.common.logging import get_logger

log = get_logger(__name__)

PROBE_PORT = 8081
_API_TIMEOUT = 5  # seconds; fail fast rather than hang the probe on a slow/unreachable API
_CACHE_TTL = 5.0  # seconds; avoid re-hitting the API on every probe

_lock = threading.Lock()
_cache: tuple[float, bool, str] | None = None  # (checked_at_monotonic, ready, detail)


def _probe_k8s_api() -> tuple[bool, str]:
    """Exercise the operator's representative Kubernetes API calls. Returns (ready, detail)."""
    checks: list[tuple[str, Any]] = [
        # The exact call kopf needs at startup to establish its watches (the reported 403).
        (
            "customresourcedefinitions",
            lambda: client.ApiextensionsV1Api().list_custom_resource_definition(
                limit=1, _request_timeout=_API_TIMEOUT
            ),
        ),
        # Access to our own custom resources (the operator's watch target).
        (
            kube.CONVERSATIONS,
            lambda: kube.custom_objects().list_cluster_custom_object(
                kube.GROUP, kube.VERSION, kube.CONVERSATIONS, limit=1, _request_timeout=_API_TIMEOUT
            ),
        ),
    ]
    for name, call in checks:
        try:
            call()
        except ApiException as exc:
            return False, f"list {name} -> {exc.status} {exc.reason}"
        except Exception as exc:  # connection refused / timeout / DNS -> not ready
            return False, f"list {name} -> {type(exc).__name__}: {exc}"
    return True, "kubernetes API reachable and authorized"


def readiness() -> tuple[bool, str]:
    """Cached readiness check (TTL ``_CACHE_TTL``)."""
    global _cache
    now = time.monotonic()
    with _lock:
        cached = _cache
    if cached is not None and now - cached[0] < _CACHE_TTL:
        return cached[1], cached[2]
    ready, detail = _probe_k8s_api()
    with _lock:
        _cache = (now, ready, detail)
    return ready, detail


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 -- http.server's required handler name
        if self.path.rstrip("/") != "/readyz":
            self.send_response(404)
            self.end_headers()
            return
        ready, detail = readiness()
        body = json.dumps({"ready": ready, "detail": detail}).encode()
        self.send_response(200 if ready else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            # kube-probe hangs up as soon as it has the status line, which is routine and not
            # a failure of anything. Left unhandled it prints a multi-line Python traceback
            # into an otherwise structured JSON log, often enough to bury real errors.
            return

    def log_message(self, fmt: str, *args: Any) -> None:
        # Silence the default per-request stderr logging.
        return


def serve_readiness(port: int = PROBE_PORT) -> None:
    """Start the readiness HTTP server in a background daemon thread."""
    server = ThreadingHTTPServer(("0.0.0.0", port), _Handler)
    threading.Thread(target=server.serve_forever, name="readiness", daemon=True).start()
    log.info("readiness server started", extra={"context": {"port": port, "path": "/readyz"}})
