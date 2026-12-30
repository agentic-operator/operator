"""The broker's web-fetch proxy: the one way out of a runner's pod to the web (release 3).

Claude Code's WebFetch runs in the pod, and the pod reaches nothing but the model gateway and the
broker (docs/DESIGN.md#the-broker). The runner points the CLI's ``HTTPS_PROXY`` here, on port
3128, with the pod's broker token as the proxy password. A tunnel is opened only:

- for a pod the broker takes, by its token -- the same review as every broker call;
- to a host the chart lists (``broker.fetchHosts``): exact names, or ``*.`` for any subdomain;
  the list is empty by default, which refuses every host;
- on port 443, at public addresses only: every address the name resolves to must be global, and
  the address checked is the address dialled, so an answer that changes between the two (DNS
  rebinding) cannot reach the cluster or the cloud's metadata.

TLS stays end to end: the proxy sees the host, never the page. One log line per request, with
the conversation, the turn, the host and what was decided -- never the token.

Hosts where anyone can post with their own account (github.com, gitlab.com, pastebins, package
registries that take uploads) do not belong on the list: an injected agent could post there, to
an attacker's account, whatever it read.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from agentic_operator.broker import identity
from agentic_operator.broker.identity import Refused
from agentic_operator.common.logging import get_logger

log = get_logger(__name__)

PORT = 3128
# A CONNECT's request line and headers: a few hundred bytes from any real client.
HEAD_LIMIT = 8192
HEAD_SECONDS = 10.0
CONNECT_SECONDS = 10.0
# A tunnel with nothing on it this long is closed.
IDLE_SECONDS = 300.0

Resolve = Callable[[str], list[str]]
Connect = Callable[[str, int], Awaitable[tuple[asyncio.StreamReader, asyncio.StreamWriter]]]
Review = Callable[[str, str], Any]


@dataclass(frozen=True)
class FetchHosts:
    """The hosts a pod may fetch from: exact names, and ``*.`` suffixes, which take any
    subdomain and not the name itself."""

    exact: frozenset[str]
    suffixes: tuple[str, ...]

    @classmethod
    def parse(cls, spec: str) -> FetchHosts:
        exact: set[str] = set()
        suffixes: list[str] = []
        for entry in spec.replace(",", " ").split():
            name = entry.lower().rstrip(".")
            if name.startswith("*."):
                suffixes.append(name[1:])
            elif name:
                exact.add(name)
        return cls(frozenset(exact), tuple(suffixes))

    def allows(self, host: str) -> bool:
        name = host.lower().rstrip(".")
        if not name:
            return False
        return name in self.exact or any(
            name.endswith(suffix) and len(name) > len(suffix) for suffix in self.suffixes)


def vetted(addresses: Iterable[str]) -> str | None:
    """The address to dial: the first, when every address is public; None otherwise."""
    found = list(addresses)
    if not found:
        return None
    for address in found:
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError:
            return None
        # An IPv4-mapped IPv6 address is judged by its IPv4 address (Python 3.13).
        if not ip.is_global:
            return None
    return found[0]


def _resolve(host: str) -> list[str]:
    infos = socket.getaddrinfo(host, PORT, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


async def _connect(address: str, port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection(address, port)


_REASONS = {200: "Connection established", 400: "Bad Request", 403: "Forbidden",
            405: "Method Not Allowed", 407: "Proxy Authentication Required",
            502: "Bad Gateway", 503: "Service Unavailable"}


class _Answer(Exception):
    """A request refused: its status and the one word the client is told."""

    def __init__(self, status: int, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _response(status: int, word: str = "") -> bytes:
    lines = [f"HTTP/1.1 {status} {_REASONS[status]}"]
    if status != 200:
        body = (word + "\n").encode()
        lines += [f"Content-Length: {len(body)}", "Content-Type: text/plain", "Connection: close"]
        if status == 407:
            lines.append('Proxy-Authenticate: Basic realm="agentic-broker"')
        return ("\r\n".join(lines) + "\r\n\r\n").encode() + body
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _target(head: bytes) -> tuple[str, str, dict[str, str]]:
    """The request's host and port, and its headers by lower-case name."""
    request_line, *lines = head.decode("latin-1").split("\r\n")
    parts = request_line.split(" ")
    if len(parts) != 3:
        raise _Answer(400, "malformed")
    method, target, _ = parts
    if method != "CONNECT":
        raise _Answer(405, "connect-only")
    host, sep, port = target.rpartition(":")
    if not sep or not host:
        raise _Answer(400, "malformed")
    headers = {}
    for line in lines:
        name, sep, value = line.partition(":")
        if sep:
            headers[name.strip().lower()] = value.strip()
    return host.removeprefix("[").removesuffix("]"), port, headers


def _token(headers: dict[str, str]) -> str:
    """The proxy password: the pod's token."""
    scheme, _, credentials = headers.get("proxy-authorization", "").partition(" ")
    if scheme.lower() != "basic" or not credentials:
        raise _Answer(407, "credentials-required")
    try:
        _, sep, token = base64.b64decode(credentials, validate=True).decode().partition(":")
    except (binascii.Error, UnicodeDecodeError):
        raise _Answer(407, "credentials-required") from None
    if not sep or not token:
        raise _Answer(407, "credentials-required")
    return token


async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
    try:
        while data := await asyncio.wait_for(source.read(65536), IDLE_SECONDS):
            sink.write(data)
            await sink.drain()
    except (TimeoutError, ConnectionError, OSError):
        pass
    finally:
        with contextlib.suppress(Exception):
            sink.close()


async def _serve_one(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *,
                     hosts: FetchHosts, namespace: str, resolve: Resolve, connect: Connect,
                     review: Review) -> None:
    context: dict[str, Any] = {}
    try:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_SECONDS)
        except TimeoutError:
            return
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            raise _Answer(400, "malformed") from None
        host, port, headers = _target(head)
        token = _token(headers)
        try:
            caller = await asyncio.to_thread(review, token, namespace)
        except Refused as exc:
            status = 503 if exc.status >= 500 else 407 if exc.reason == "token-refused" else 403
            raise _Answer(status, exc.reason) from None
        context.update(conversation=caller.conversation, turn=caller.turn, host=host)
        if port != "443":
            raise _Answer(403, "port-not-443")
        if not hosts.allows(host):
            raise _Answer(403, "host-not-listed")
        try:
            addresses = await asyncio.to_thread(resolve, host)
        except OSError:
            raise _Answer(502, "unresolvable") from None
        address = vetted(addresses)
        if address is None:
            raise _Answer(403, "not-public")
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                connect(address, 443), CONNECT_SECONDS)
        except (TimeoutError, OSError):
            raise _Answer(502, "unreachable") from None
        writer.write(_response(200))
        await writer.drain()
        log.info("fetch", extra={"context": {**context, "decision": "tunnelled"}})
        await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
    except _Answer as answer:
        log.warning("fetch", extra={"context": {**context, "decision": answer.reason,
                                                "status": answer.status}})
        with contextlib.suppress(Exception):
            writer.write(_response(answer.status, answer.reason))
            await writer.drain()
    finally:
        with contextlib.suppress(Exception):
            writer.close()


async def serve(host: str, port: int, *, hosts: FetchHosts, namespace: str,
                resolve: Resolve = _resolve, connect: Connect = _connect,
                review: Review = identity.resolve) -> asyncio.Server:
    """Listen on ``host``:``port`` for runner pods' CONNECTs, in the running event loop."""
    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _serve_one(reader, writer, hosts=hosts, namespace=namespace, resolve=resolve,
                         connect=connect, review=review)

    return await asyncio.start_server(_handle, host, port, limit=HEAD_LIMIT)
