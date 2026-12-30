"""Real git over smart HTTP, in-process: ``git http-backend`` behind a small ASGI app, served
by uvicorn in a thread -- the code host a broker forwards to, and the broker itself, in tests.

Each request's method, path and headers are recorded, so a test can say what reached the
server: the header a turn's git carried, the credential the broker added, a request that
should never have arrived.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import uvicorn


@dataclass
class Seen:
    method: str
    path: str
    query: str
    headers: dict[str, str]
    body: bytes


@dataclass
class GitBackend:
    """An ASGI app serving the bare repositories under ``root``, pushes included."""

    root: Path
    seen: list[Seen] = field(default_factory=list)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            return
        body = bytearray()
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
        query = scope.get("query_string", b"").decode()
        self.seen.append(Seen(scope["method"], scope["path"], query, headers, bytes(body)))
        env = {
            "PATH": os.environ.get("PATH", ""),
            "GIT_PROJECT_ROOT": str(self.root),
            "GIT_HTTP_EXPORT_ALL": "1",
            # http-backend lets a push through for an authenticated user.
            "REMOTE_USER": "tester",
            "REQUEST_METHOD": scope["method"],
            "PATH_INFO": scope["path"],
            "QUERY_STRING": query,
            "CONTENT_TYPE": headers.get("content-type", ""),
            "CONTENT_LENGTH": str(len(body)),
        }
        for name in ("git-protocol", "content-encoding"):
            if name in headers:
                env[f"HTTP_{name.upper().replace('-', '_')}"] = headers[name]
        # In a thread, with subprocess's own pipe handling: http-backend answers a GET without
        # reading its input, and an event loop's pipe to a process gone already can raise.
        done = await asyncio.to_thread(subprocess.run, ["git", "http-backend"], env=env,
                                       input=bytes(body), capture_output=True)
        out = done.stdout
        head, _, payload = out.partition(b"\r\n\r\n")
        if not _:
            head, _, payload = out.partition(b"\n\n")
        status, response = 200, []
        for line in head.decode(errors="replace").splitlines():
            name, _, value = line.partition(":")
            if name.lower() == "status":
                status = int(value.split()[0])
            elif name:
                response.append((name.strip().lower().encode(), value.strip().encode()))
        await send({"type": "http.response.start", "status": status, "headers": response})
        await send({"type": "http.response.body", "body": payload})


@contextmanager
def serve(app: Any) -> Iterator[str]:
    """``app`` on a free local port, for the length of the block. Yields its base URL."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", lifespan="auto"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline or not thread.is_alive():
            raise RuntimeError("the test server did not start")
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def bare(root: Path, name: str, *, branch: str = "main", files: dict[str, str] | None = None,
         tags: tuple[str, ...] = ()) -> Path:
    """A bare repository ``root/name`` with one commit on ``branch``, holding ``files``."""
    repo = root / name
    subprocess.run(["git", "init", "--bare", "-q", "-b", branch, str(repo)], check=True)
    seed = root / f".seed-{name}"
    subprocess.run(["git", "init", "-q", "-b", branch, str(seed)], check=True)
    for path, text in (files or {"README.md": "hello"}).items():
        (seed / path).parent.mkdir(parents=True, exist_ok=True)
        (seed / path).write_text(text)
    git = ["git", "-C", str(seed), "-c", "user.name=seed", "-c", "user.email=seed@example.com"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], check=True)
    for tag in tags:
        subprocess.run([*git, "tag", tag], check=True)
    subprocess.run([*git, "push", "-q", str(repo), branch, *tags], check=True)
    return repo
