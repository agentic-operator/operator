"""Structured logging.

Logs are emitted as single-line JSON on stdout (friendly to cluster log collectors) and are
always in English. Attach structured context via ``logger.info("msg", extra={"context": {...}})``.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

_CONFIGURED = False


class JsonFormatter(logging.Formatter):
    """Render log records as compact JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        context = getattr(record, "context", None)
        if context:
            payload["context"] = context
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def configure_logging(level: str | None = None) -> None:
    """Install the JSON handler on the root logger (idempotent)."""
    global _CONFIGURED
    if _CONFIGURED:
        return
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    resolved = level or os.getenv("LOG_LEVEL") or "INFO"
    root.setLevel(resolved.upper())
    _CONFIGURED = True


class _DropPaths(logging.Filter):
    """Drop uvicorn access lines for the given paths."""

    def __init__(self, paths: frozenset[str], from_message: bool = False) -> None:
        super().__init__()
        self._paths = paths
        # aiohttp formats the request into the message itself; uvicorn passes it as args.
        self._from_message = from_message

    def filter(self, record: logging.LogRecord) -> bool:
        if self._from_message:
            message = record.getMessage()
            return not any(f'" {p} ' in message or f" {p} HTTP" in message
                           for p in self._paths)
        # uvicorn.access formats with args = (client, method, path, http_version, status).
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3:
            return str(args[2]) not in self._paths
        return True


def quieten_access_logs(logger_name: str, quiet_paths: frozenset[str]) -> None:
    """Drop access-log lines for the given paths on an already-configured logger.

    kopf serves its liveness endpoint through aiohttp, which logs every probe. At a 20s period
    that is the entire content of the operator's log, so anything that matters is thousands of
    lines back.
    """
    configure_logging()
    logging.getLogger(logger_name).filters[:] = [_DropPaths(quiet_paths, from_message=True)]


def adopt_uvicorn_logs(quiet_paths: frozenset[str] = frozenset()) -> None:
    """Route uvicorn's own loggers through the JSON handler.

    uvicorn installs its own dictConfig at startup with ``propagate = False`` on
    ``uvicorn.access`` and ``uvicorn.error``, so those records never reach the root handler and
    come out as plain text -- two formats in one stream, which defeats a log collector parsing
    JSON. Call this after uvicorn has started, or its config replaces this one.

    ``quiet_paths`` drops access lines for the given paths. Liveness and readiness probes are
    logged every few seconds forever and bury everything that matters.
    """
    configure_logging()
    root_handlers = logging.getLogger().handlers
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        logger.handlers[:] = list(root_handlers)
        logger.propagate = False
        if name == "uvicorn.access" and quiet_paths:
            logger.filters[:] = [_DropPaths(quiet_paths)]


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger."""
    configure_logging()
    return logging.getLogger(name)
